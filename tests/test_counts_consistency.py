"""One "records" number on every surface (records_confirmed: confirmed, no summary rows, a matter filed
under several case numbers once), summaries shown apart, and same-matter amounts counted once."""
import csv
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from entity_fixture import NOW, case, gleif, new_db, sec
from test_export import add_match, lei

from diligraph import export, families  # noqa: E402

BIG = 3_352_250_000.0


def summary_row(con, n, eid):
    """A BSEE operator-year summary (undated, a summary type) matched B."""
    con.execute("INSERT OR IGNORE INTO source (source_id, name, publisher, home_url, licence, access, refresh_cadence)"
                " VALUES ('bsee_incs', 'b', 'p', 'https://example.gov', 'pd', 'bulk', 'daily')")
    rid = f"bsee_incs:{n}"
    con.execute("INSERT INTO record (record_id, source_id, native_id, record_type, agency, title, event_date, amount_usd,"
                " amount_kind, name_as_written, official_url, first_seen_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, "bsee_incs", str(n), "noncompliance_summary", "BSEE", f"Operator year {n}", None, 5000.0,
                 "penalty", "BRAVO PETRO INC", f"https://example.gov/bsee/{n}", NOW, NOW))
    con.execute("INSERT INTO record_party (record_id, party_seq, role, name_as_written, name_norm) "
                "VALUES (?,0,'respondent','BRAVO PETRO INC','BRAVO PETRO')", (rid,))
    add_match(con, rid, 0, eid, "B")
    return rid


def fixture():
    con = new_db()
    top = sec(con, 77, "Bravo Petro Inc", hq_city="Houston", hq_state="TX")
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('ticker','BRV',?,'sec_edgar')",
                (top,))
    other = gleif(con, lei(77), "Other Small Corp", hq_state="OH")
    ids = {}
    for n, date, amount in ((1, "2015-01-01", 1000.0), (2, "2016-01-01", 2000.0), (3, "2017-01-01", None),
                            (4, "2010-08-04", BIG), (5, "2010-08-04", BIG),        # one matter, two case numbers
                            (6, "2011-02-02", BIG),                                 # same amount, another date
                            (7, "2012-01-01", 250000.0), (8, "2012-03-01", 250000.0)):  # one DOJ docket
        rid = case(con, n, ["BRAVO PETRO INC"], event_date=date, amount=amount)
        con.execute("UPDATE record SET agency = 'EPA' WHERE record_id = ?", (rid,))
        add_match(con, rid, 0, top, "B")
        ids[n] = rid
    for n in (7, 8):
        con.execute("UPDATE record SET extra_json = ? WHERE record_id = ?",
                    (json.dumps({"doj_docket": "90-5-1-1-0001", "conclusions": [{"n": "1"}]}), ids[n]))
    s1, s2 = summary_row(con, 1, top), summary_row(con, 2, top)
    r = case(con, 20, ["OTHER SMALL CORP"], event_date="2014-01-01")
    add_match(con, r, 0, other, "B")
    families.run(con)
    return con, top, ids, (s1, s2)


class CountsConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con, self.top, self.ids, self.summ = fixture()
        self.addCleanup(self.con.close)
        self.out = self.tmp / "site"
        self.stats = export.run(self.con, self.out, page_families=2, built_at="2026-12-01T06:00:00Z")
        self.slug = self.con.execute("SELECT slug FROM family WHERE top_entity_id = ?", (self.top,)).fetchone()[0]

    def read(self, rel):
        return (self.out / rel).read_text(encoding="utf-8")

    def test_every_surface_shows_the_same_numbers(self):
        n, s = 6, 2          # 3 + matter (4,5) once + 6 + docket matter (7,8) once; 2 summaries apart
        c = json.loads(self.read(f"api/v1/company/{self.slug}.json"))
        t = c["totals"]
        self.assertEqual((t["records_confirmed"], t["summaries"], t["same_matter_folded"], t["record_count"]),
                         (n, s, 2, 10))
        self.assertEqual(t["penalty_total_usd"], 1000 + 2000 + BIG + BIG + 250000 + 2 * 5000)
        self.assertEqual(t["penalty_folded_usd"], BIG + 250000)
        self.assertEqual(sum(v["records_confirmed"] for v in t["by_agency"].values()), n)
        self.assertEqual(sum(v["records_confirmed"] for v in t["by_decade"].values()), n)
        self.assertEqual(sum(m["records_confirmed"] for m in c["members"]), n)
        recs = {r["record_id"]: r for r in c["records"]}
        self.assertEqual(recs[self.ids[5]]["same_matter_as"], self.ids[4])
        self.assertEqual(recs[self.ids[5]]["same_matter_label"], export.SAME_MATTER_LABEL)
        self.assertEqual(recs[self.ids[8]]["same_matter_as"], self.ids[7])
        self.assertEqual(recs[self.ids[7]]["same_matter_basis"], "doj_docket")
        self.assertEqual(recs[self.ids[4]]["same_matter_basis"], "date_amount")
        self.assertNotIn("same_matter_as", recs[self.ids[6]])           # another date: a separate matter

        # company page: header caption, At a glance, description, one row per matter
        page = self.read(f"c/{self.slug}/index.html")
        self.assertIn(f"{n} confirmed records + {s} summaries, counted apart", page)
        glance = page[page.index('id="h-glance"'):page.index('id="h-look"')]
        self.assertIn(f'<p class="numeral sm">{n}</p>', glance)
        self.assertIn(f"Plus {s} undated summaries, counted apart", glance)
        self.assertIn(f"and {n} public records tied to any member", page)
        table = page[page.index('<table class="recs" id="recs">'):]
        table = table[:table.index("</table>")]
        self.assertEqual(table.count("<tr data-p="), 10 - 2)
        self.assertIn("Also filed as:", table)
        self.assertEqual(table.count(export.SAME_MATTER_LABEL), 2)
        self.assertEqual(page.count(f"${BIG:,.0f}"), 2 + 2)    # two rows (4 and 6), each in the table and glance

        # directory, landing, state, compare, agencies
        listing = {f["slug"]: f for f in json.loads(self.read("api/v1/companies.json"))}
        self.assertEqual((listing[self.slug]["records_confirmed"], listing[self.slug]["summaries"]), (n, s))
        for rel in ("companies/index.html", "index.html"):
            self.assertIn(f'data-r="{n}"', self.read(rel), rel)
        self.assertIn(f'<td class="r">{n}<br><span class="small muted">+ {s} summaries</span>',
                      self.read("states/tx/index.html"))
        self.assertIn(f"Bravo Petro Inc ({n})", self.read("compare/index.html"))
        ag = self.read("agencies/index.html")
        self.assertIn(f'<td class="r">{n}</td>', ag)                 # EPA panel row
        self.assertIn("summary rows, counted apart", ag)            # BSEE panel

        # search rows: [name, slug, tier, record_count, records_confirmed]
        shard = json.loads(self.read("search/br.json"))
        self.assertIn(["Bravo Petro Inc", self.slug, "page", 10, n], shard)

        # CSV: the rows that make up the number
        rows = list(csv.DictReader(io.StringIO(self.read(f"api/v1/company/{self.slug}.csv"))))
        self.assertEqual(sum(1 for r in rows if r["counted_in_records"] == "yes"), n)
        self.assertEqual(sum(1 for r in rows if r["counted_in_records"].startswith("no: summary")), s)
        self.assertEqual(sum(1 for r in rows if r["counted_in_records"].startswith("no: same matter")), 2)

        # API index counts and the export stats
        idx = json.loads(self.read("api/v1/index.json"))
        self.assertEqual(idx["counts"]["page_records_confirmed"], n + 1)        # + Other Small Corp's one
        st = self.stats
        self.assertEqual((st["same_matter_groups"], st["same_matter_records_folded"]), (2, 2))
        self.assertEqual(st["amount_removed_from_totals"], BIG + 250000)
        self.assertEqual(st["same_matter_by_basis"], {"date_amount": 1, "doj_docket": 1})
        top = st["same_matter_largest"][0]
        self.assertEqual((top["amount"], top["date"], top["record_ids"]), (BIG, "2010-08-04", [self.ids[4], self.ids[5]]))

        # largest amounts and latest records on the landing page: the matter once (case 4, never case 5)
        home = self.read("index.html")
        self.assertIn("enforcement-case-report?id=4\"", home)
        self.assertNotIn("enforcement-case-report?id=5\"", home)

    def test_summary_types_and_small_amounts_are_never_grouped(self):
        recs = [{"record_id": f"x:{i}", "source": "s", "agency": "A", "event_date": "2020-01-01", "penalty_usd": amt,
                 "record_type": rt, "title": "t", "official_url": "https://x"}
                for i, (amt, rt) in enumerate(((9999.0, "enforcement"), (9999.0, "enforcement"),
                                                (50000.0, "noncompliance_summary"), (50000.0, "noncompliance_summary")))]
        self.assertEqual(export.same_matter(recs, {}), [])
        other_src = [dict(recs[0], penalty_usd=20000.0), dict(recs[1], penalty_usd=20000.0, source="t")]
        self.assertEqual(export.same_matter(other_src, {}), [])


if __name__ == "__main__":
    unittest.main()
