import csv
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from entity_fixture import gleif, new_db  # noqa: E402

from diligraph import db, export, families, match, resolve  # noqa: E402
from diligraph.sources import violations  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "violations" / "multi_agency_violators.csv"
EIN = "98-7654321"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


def dump(con):
    rec = [tuple(r) for r in con.execute("SELECT * FROM record ORDER BY record_id")]
    par = [tuple(r) for r in con.execute("SELECT * FROM record_party ORDER BY record_id, party_seq")]
    return rec, par


def fixture_rows():
    with open(FIXTURE, newline="") as fh:
        return list(csv.reader(fh))


class ViolationsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, path=FIXTURE, con=None, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(violations, "_now", return_value=now):
            return violations.load(con or self.con, {"violations": path}, **kw)

    def write(self, rows, name="v.csv"):
        path = self.tmp / name
        with open(path, "w", newline="") as fh:
            csv.writer(fh, lineterminator="\n").writerows(rows)
        return path

    def by_title(self, title, con=None):
        return (con or self.con).execute("SELECT * FROM record WHERE title = ?", (title,)).fetchone()


class ParsingTests(ViolationsTestCase):
    def test_summary_record(self):
        stats = self.load()
        r = self.by_title("BRENNTAG PACIFIC INC.")
        self.assertEqual(r["source_id"], "fastdol_cross_agency")
        self.assertEqual((r["record_type"], r["agency"]), ("violation_summary", "Multiple agencies (FastDOL compilation)"))
        self.assertIsNone(r["event_date"])
        self.assertIsNone(r["status"])
        self.assertIsNone(r["amount_usd"])                 # the file has no total column; nothing is summed
        self.assertEqual(stats["amount_basis"], "none (no total column)")
        self.assertEqual(r["official_url"], "https://huggingface.co/datasets/FastDOLz/cross-agency-federal-violations")
        self.assertEqual(r["summary"], (
            "Summary row of a third-party compilation (FastDOL Cross-Agency Federal Violations), not a single "
            "enforcement action; figures as published for this employer location. Agencies with violations: 5. "
            "OSHA: 21 violations, $9,985 penalties, 0 fatalities. WHD: 1 case, $4,547.72 back wages. "
            "MSHA: 1 violation, $162 penalties. EPA: 3 quarters in non-compliance, $0 penalties. NLRB: 5 cases. "
            "SAM.gov debarment flag: no. Parent company per FastDOL: Brenntag Pacific, Inc."))
        self.assertEqual((r["addr_city"], r["addr_state"], r["addr_postal"]), ("SANTA FE SPRINGS", "CA", "90670"))
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["figures"]["msha_penalties"], 162)
        self.assertEqual(extra["figures"]["whd_backwages"], 4547.72)
        self.assertNotIn("risk_score", r["extra_json"])
        p = self.con.execute("SELECT * FROM record_party WHERE record_id = ?", (r["record_id"],)).fetchone()
        self.assertEqual((p["party_seq"], p["role"], p["name_as_written"], p["name_norm"], p["naics"]),
                         (0, "respondent", "BRENNTAG PACIFIC INC.", "BRENNTAG PACIFIC", "492110"))
        self.assertIsNone(p["identifiers_json"])
        src = self.con.execute("SELECT * FROM source WHERE source_id = 'fastdol_cross_agency'").fetchone()
        self.assertIn("CC BY 4.0", src["licence"])
        self.assertIn("FastDOL (2026), Cross-Agency Federal Violations Database", src["licence"])

    def test_header_mapping_is_reported(self):
        stats = self.load()
        self.assertEqual(len(stats["columns_mapped"]), 19)
        self.assertEqual(stats["columns_ignored"], ["risk_score"])
        self.assertEqual(stats["columns_unmapped"], [])
        self.assertEqual(stats["columns_dropped_by_rule"], [])
        self.assertIn("osha_inspections", stats["canonical_missing"])
        self.assertIn("total_penalties", stats["canonical_missing"])

    def test_unknown_column_is_reported_not_stored(self):
        rows = fixture_rows()
        rows[0].append("Mystery Metric")
        for row in rows[1:]:
            row.append("424242")
        stats = self.load(self.write(rows))
        self.assertEqual(stats["columns_unmapped"], ["Mystery Metric"])
        self.assertNotIn("424242", everything(self.con))

    def test_aliases_and_a_total_column(self):
        rows = fixture_rows()
        rows[0] = [{"employer_name": "Employer Name", "zip": "ZIP Code", "state": "STATE"}.get(h, h) for h in rows[0]]
        rows[0].append("total_penalties")
        for row in rows[1:]:
            row.append("1000.5")
        stats = self.load(self.write(rows))
        self.assertEqual(stats["columns_mapped"]["employer_name"], "Employer Name")
        self.assertEqual(stats["columns_mapped"]["zip"], "ZIP Code")
        r = self.by_title("BRENNTAG PACIFIC INC.")
        self.assertEqual((r["amount_usd"], r["amount_kind"]), (1000.5, "penalty_total"))
        self.assertIn("Total penalties in the file: $1,000.50.", r["summary"])

    def test_name_prefix_zip_and_bad_cells(self):
        stats = self.load()
        r = self.by_title("HOUSE OF RAEFORD FARMS, INC.")
        self.assertEqual(json.loads(r["extra_json"])["employer_name_raw"], "153952 - HOUSE OF RAEFORD FARMS, INC.")
        self.assertEqual(stats["names_numeric_prefix_removed"], 1)
        self.assertEqual(self.by_title("ALUMINUM SHAPES, LLC.")["addr_postal"], "08110")
        self.assertEqual(stats["zip_zero_padded"], 1)
        self.assertEqual(stats["naics_float_form"], 7)
        bad = self.by_title("ZZTEST BADCELLS INC")
        self.assertIsNone(bad["addr_postal"])
        self.assertEqual(set(stats["bad_values"]), {"zip", "naics_code", "osha_violations", "debarred"})
        self.assertEqual(stats["bad_values"]["zip"]["samples"], ["7700A"])
        self.assertNotIn("OSHA:", bad["summary"])
        self.assertEqual(stats["rows_skipped"], {"duplicate_key": 1})
        self.assertEqual(stats["duplicate_key_samples"], ["QUORVANT PLASTICS LLC | AKRON | OH | 44308"])
        self.assertEqual((stats["rows_read"], stats["rows_loaded"]), (8, 7))

    def test_missing_required_column_raises(self):
        rows = [[c for j, c in enumerate(r) if j != 2] for r in fixture_rows()]   # drop state
        with self.assertRaises(ValueError):
            self.load(self.write(rows))


class EinTests(ViolationsTestCase):
    def with_ein(self):
        rows = fixture_rows()
        rows[0].insert(1, "EIN")
        for row in rows[1:]:
            row.insert(1, EIN)
        return self.write(rows, "ein.csv")

    def test_ein_column_is_never_stored(self):
        stats = self.load(self.with_ein())
        self.assertEqual(stats["columns_dropped_by_rule"], ["EIN"])
        self.assertEqual(stats["rows_loaded"], 7)
        self.assertNotIn(EIN, everything(self.con))
        self.assertNotIn("9876", everything(self.con))

    def test_ein_never_reaches_the_export(self):
        con = new_db()
        self.addCleanup(con.close)
        gleif(con, "5493000000000000Q001", "Quorvant Plastics LLC", hq_city="Akron", hq_state="OH", hq_postal="44308")
        self.load(self.with_ein(), con=con)
        resolve.run(con)
        own = families.prepare(con)
        match.run(con, own)
        families.run(con, own)
        out = self.tmp / "site"
        export.run(con, out, page_families=5, built_at="2026-12-01T06:00:00Z", own=own)
        text = "".join(p.read_text() for p in out.rglob("*") if p.is_file() and p.suffix != ".woff2")
        self.assertIn("QUORVANT PLASTICS LLC", text)
        self.assertNotIn(EIN, text)


class ReloadTests(ViolationsTestCase):
    def test_idempotent_reload(self):
        self.load()
        before = dump(self.con)
        stats = self.load(now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_unchanged"]), (0, 0, 7))
        self.assertEqual(dump(self.con), before)

    def test_new_counts_update_the_same_record(self):
        self.load()
        rid = self.by_title("BRENNTAG PACIFIC INC.")["record_id"]
        rows = fixture_rows()
        i = rows[0].index("osha_violations")
        rows[1][i] = "22"
        stats = self.load(self.write(rows), now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_updated"], stats["records_inserted"]), (1, 0))
        r = self.by_title("BRENNTAG PACIFIC INC.")
        self.assertEqual(r["record_id"], rid)
        self.assertIn("OSHA: 22 violations", r["summary"])
        self.assertEqual(r["first_seen_at"], "2026-11-28T06:00:00Z")
        self.assertEqual(r["updated_at"], "2026-12-28T06:00:00Z")

    def test_row_gone_is_withdrawn_then_restored(self):
        self.load()
        rows = [r for r in fixture_rows() if not r[0].startswith("SET ENTERPRISES")]
        stats = self.load(self.write(rows), now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertEqual(self.by_title("SET ENTERPRISES, INC.")["withdrawn_at"], "2026-12-28T06:00:00Z")
        stats = self.load(now="2027-01-28T06:00:00Z")
        self.assertEqual(stats["records_restored"], 1)
        self.assertIsNone(self.by_title("SET ENTERPRISES, INC.")["withdrawn_at"])


class MatchAndExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = new_db()
        self.addCleanup(self.con.close)
        self.g = gleif(self.con, "5493000000000000Q001", "Quorvant Plastics LLC", hq_city="Akron", hq_state="OH",
                       hq_postal="44308")
        with mock.patch.object(violations, "_now", return_value="2026-11-28T06:00:00Z"):
            violations.load(self.con, {"violations": FIXTURE})
        resolve.run(self.con)
        self.own = families.prepare(self.con)
        match.run(self.con, self.own)
        families.run(self.con, self.own)

    def test_party_address_corroborates(self):
        rows = self.con.execute("""SELECT m.entity_id, m.grade, m.method, m.evidence FROM record_match m
                                   JOIN record r USING (record_id) WHERE r.title = 'QUORVANT PLASTICS LLC'""").fetchall()
        self.assertEqual([tuple(r)[:3] for r in rows], [(self.g, "A", "name_address")])
        self.assertIn("party's own address AKRON, OH 44308", rows[0]["evidence"])

    def test_export_labels_the_row_as_a_summary(self):
        out = self.tmp / "site"
        export.run(self.con, out, page_families=5, built_at="2026-12-01T06:00:00Z", own=self.own)
        slug = self.con.execute("SELECT slug FROM family WHERE top_entity_id = ?", (self.g,)).fetchone()[0]
        c = json.loads((out / "api/v1/company" / f"{slug}.json").read_text())
        (rec,) = c["records"]
        self.assertEqual(rec["record_type"], "violation_summary")
        self.assertEqual(rec["summary_label"], export.SUMMARY_TYPES["violation_summary"])
        self.assertIn("OSHA: 4 violations, $12,500 penalties", rec["summary"])
        self.assertIsNone(rec["penalty_usd"])
        self.assertEqual(c["totals"]["penalty_total_usd"], 0)
        self.assertEqual([s["source_id"] for s in c["sources"]], ["fastdol_cross_agency"])
        self.assertIn("CC BY 4.0", c["sources"][0]["licence"])
        page = (out / "c" / slug / "index.html").read_text()
        row = next(r for r in page.split("<tbody>", 1)[1].split("<tr ") if "QUORVANT" in r)
        self.assertIn(">summary, undated</td>", row)
        self.assertIn(">Summary across agencies, not a single enforcement action</strong>", row)
        self.assertIn("Multiple agencies (FastDOL compilation)", row)
        self.assertIn("Licence: CC BY 4.0. Attribution: FastDOL (2026)", page)

    def test_figures_are_structured_per_agency_and_counted_apart(self):
        out = self.tmp / "site"
        export.run(self.con, out, page_families=5, built_at="2026-12-01T06:00:00Z", own=self.own)
        slug = self.con.execute("SELECT slug FROM family WHERE top_entity_id = ?", (self.g,)).fetchone()[0]
        (rec,) = json.loads((out / "api/v1/company" / f"{slug}.json").read_text())["records"]
        osha = next(p for p in rec["summary_parts"] if p["agency"] == "OSHA")
        items = {i["key"]: (i["value"], i["money"]) for i in osha["items"]}
        self.assertEqual(items["osha_violations"], (4, False))
        self.assertEqual(items["osha_penalties"], (12500, True))
        for p in rec["summary_parts"]:                 # only agencies with a non-zero figure, no zero items
            self.assertTrue(p["items"])
            self.assertTrue(all(i["value"] for i in p["items"]))
        page = (out / "c" / slug / "index.html").read_text()
        row = next(r for r in page.split("<tbody>", 1)[1].split("<tr ") if "QUORVANT" in r)
        self.assertIn('<p class="sp-h">OSHA</p>', row)
        self.assertNotIn('<span class="small">Summary row of a third-party', row)   # the prose is a title only
        agencies = (out / "agencies/index.html").read_text()
        self.assertNotIn('data-ag="employer-summaries"', agencies)
        self.assertIn('href="/agencies/employer-summaries/"', agencies)
        osha_panel = agencies.split('id="osha"', 1)[1].split('<section class="wrap sec tight ag-panel"', 1)[0]
        self.assertIn("Employer summaries (compiled by FastDOL)", osha_panel)
        self.assertIn(">official records, confirmed</p>", osha_panel)
        self.assertIn("QUORVANT", (out / "agencies/employer-summaries/index.html").read_text().upper())


if __name__ == "__main__":
    unittest.main()
