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

from diligraph import db, families, match, resolve  # noqa: E402
from diligraph.sources import _records, leie  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "leie" / "UPDATED.csv"
PERSON_MARKERS = ("ZZTEST", "19700101", "1970-01-01", "19650505", "1965-05-05", "1999999999", "TEST LANE")


def everything(con) -> str:
    """Every value of every table, as one string."""
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


def dump(con):
    rec = [tuple(r) for r in con.execute("SELECT * FROM record ORDER BY record_id")]
    par = [tuple(r) for r in con.execute("SELECT * FROM record_party ORDER BY record_id, party_seq")]
    return rec, par


class LeieTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, path=FIXTURE, con=None, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(leie, "_now", return_value=now):
            return leie.load(con or self.con, {"leie": path}, **kw)

    def by_title(self, title, con=None):
        return (con or self.con).execute("SELECT * FROM record WHERE title = ? ORDER BY addr_city", (title,)).fetchall()

    def party(self, record_id):
        return self.con.execute("SELECT * FROM record_party WHERE record_id = ?", (record_id,)).fetchall()

    def rows(self):
        with open(FIXTURE, newline="") as fh:
            return list(csv.reader(fh))

    def write(self, rows, name="UPDATED.csv"):
        path = self.tmp / name
        with open(path, "w", newline="") as fh:
            csv.writer(fh, lineterminator="\r\n").writerows(rows)
        return path


class ParsingTests(LeieTestCase):
    def test_record_fields(self):
        stats = self.load()
        (r,) = self.by_title("101 FIRST CARE PHARMACY INC")
        self.assertEqual(r["source_id"], "hhs_oig_leie")
        self.assertEqual(r["record_id"], f"hhs_oig_leie:{r['native_id']}")
        self.assertRegex(r["native_id"], r"^[0-9a-f]{20}$")
        self.assertEqual((r["record_type"], r["agency"], r["status"]), ("exclusion", "HHS-OIG", "Excluded"))
        self.assertEqual(r["event_date"], "2022-03-20")
        self.assertIsNone(r["resolved_date"])
        self.assertIsNone(r["amount_usd"])
        self.assertEqual(r["official_url"], "https://exclusions.oig.hhs.gov/")
        self.assertIn("section 1128(b)(8) of the Social Security Act (42 U.S.C. 1320a-7(b)(8)): Entities controlled "
                      "by a sanctioned individual.", r["summary"])
        self.assertIn("Permissive exclusion", r["summary"])
        self.assertIn("Listed by OIG as: OTHER BUSINESS / PHARMACY.", r["summary"])
        self.assertIn("OIG publishes no page per exclusion", r["summary"])
        self.assertEqual((r["addr_city"], r["addr_state"], r["addr_postal"]), ("NEW YORK", "NY", "10040"))
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["official_url_kind"], "search_landing_page")
        self.assertEqual(extra["excltype"], "1128b8")
        (p,) = self.party(r["record_id"])
        self.assertEqual((p["party_seq"], p["role"], p["name_as_written"], p["name_norm"]),
                         (0, "respondent", "101 FIRST CARE PHARMACY INC", "101 FIRST CARE PHARMACY"))
        self.assertEqual(p["addr_street"], "C/O 609 W 191ST STREET, APT D")
        self.assertEqual(json.loads(p["identifiers_json"]), {"npi": "1972902351"})
        src = self.con.execute("SELECT * FROM source WHERE source_id = 'hhs_oig_leie'").fetchone()
        self.assertEqual(src["refresh_cadence"], "monthly")
        self.assertEqual(src["last_fetched_at"], "2026-11-28T06:00:00Z")
        self.assertEqual(stats["columns_missing"], [])
        self.assertEqual(stats["columns_unexpected"], [])

    def test_counts_and_stats(self):
        stats = self.load()
        self.assertEqual(stats["rows_read"], 17)
        self.assertEqual(stats["individual_rows_skipped"], 2)
        self.assertEqual(stats["business_rows_naming_a_person_skipped"], 1)
        self.assertEqual(stats["rows_skipped"], {"duplicate_key": 1})
        self.assertEqual(stats["rows_loaded"], 13)
        self.assertEqual(stats["records_inserted"], 13)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record").fetchone()[0], 13)
        self.assertEqual(stats["excltype_unmapped"], {"1128Aa": 1, "BRCH SA": 1})
        self.assertEqual(stats["reindate_values"], {"0": 13})   # business rows read, duplicate included
        self.assertEqual(stats["reindate_real_dates"], 1)
        self.assertEqual(stats["dob_present_on_business_rows"], 0)
        self.assertEqual(stats["busname_at_max_length"], 2)
        self.assertEqual(stats["zip_zero_padded"], 3)    # NJ 7666, PR 919, MA 2110
        self.assertEqual(stats["state_other_shape"], {})
        self.assertEqual(stats["npi_present"], 5)      # duplicate row included

    def test_zip_codes_get_their_zeros_back(self):
        self.load()
        self.assertEqual(self.by_title("A & H VITAMINS SUPPLY CORP")[0]["addr_postal"], "07666")
        self.assertEqual(self.by_title("BEMI AMBULANCE SERVICE")[0]["addr_postal"], "00919")
        foreign = self.by_title("UPHILL MEDICAL ASSOCIATES")[0]
        self.assertIsNone(foreign["addr_postal"])
        self.assertEqual(foreign["addr_state"], "XX")
        self.assertEqual(json.loads(self.by_title("A & H VITAMINS SUPPLY CORP")[0]["extra_json"])["zip_as_written"], "7666")
        self.assertEqual(leie.zip5("02110-1234"), "02110")
        self.assertIsNone(leie.zip5("0"))

    def test_unmapped_code_is_given_raw(self):
        self.load()
        r = self.by_title("ASSURE HOLDINGS CORP")[0]
        self.assertIn("exclusion type BRCH SA as written in the list", r["summary"])
        mandatory = self.by_title("A & H VITAMINS SUPPLY CORP")[0]["summary"]
        self.assertIn("Mandatory exclusion under section 1128(a)(1)", mandatory)
        self.assertIn("Conviction of program-related crimes. Minimum Period: 5 years", mandatory)

    def test_reinstatement_and_waiver_only_from_real_dates(self):
        self.load()
        r = self.by_title("QUANTRELL HOME CARE LLC")[0]
        self.assertEqual(r["status"], "Reinstated 2023-07-01")
        self.assertEqual(r["resolved_date"], "2023-07-01")
        self.assertIn("OIG lists a waiver dated 2018-04-01 for MA.", r["summary"])
        self.assertEqual(leie.parse_date("0"), None)
        self.assertEqual(leie.parse_date("00000000"), None)
        self.assertEqual(leie.parse_date("20231301"), None)

    def test_same_business_at_two_locations_is_two_records(self):
        self.load()
        rows = self.by_title("DUNN MEDICAL, INC")
        self.assertEqual([r["addr_city"] for r in rows], ["GREENWOOD", "SELMA"])
        self.assertNotEqual(rows[0]["native_id"], rows[1]["native_id"])

    def test_missing_required_column_raises(self):
        rows = self.rows()
        i = rows[0].index("BUSNAME")
        path = self.write([[c for j, c in enumerate(r) if j != i] for r in rows])
        with self.assertRaises(ValueError):
            self.load(path)


class PrivacyTests(LeieTestCase):
    def test_individuals_and_dob_are_never_stored(self):
        self.load()
        text = everything(self.con)
        for marker in PERSON_MARKERS:
            self.assertNotIn(marker, text)
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(record_party)")}
        self.assertNotIn("dob", {c.lower() for c in cols})
        for (extra,) in self.con.execute("SELECT extra_json FROM record"):
            self.assertNotIn("dob", (extra or "").lower())

    def test_dob_on_a_business_row_is_counted_not_stored(self):
        rows = self.rows()
        dob = rows[0].index("DOB")
        rows[1][dob] = "19800202"
        stats = self.load(self.write(rows))
        self.assertEqual(stats["dob_present_on_business_rows"], 1)
        self.assertNotIn("19800202", everything(self.con))
        self.assertNotIn("1980-02-02", everything(self.con))


class ReloadTests(LeieTestCase):
    def test_idempotent_reload(self):
        self.load()
        before = dump(self.con)
        stats = self.load(now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_withdrawn"]), (0, 0, 0))
        self.assertEqual(stats["records_unchanged"], 13)
        self.assertEqual(dump(self.con), before)
        self.assertEqual(self.con.execute("SELECT count(*) FROM capture").fetchone()[0], 1)

    def test_row_gone_from_the_file_is_withdrawn_then_restored(self):
        self.load()
        rows = self.rows()
        without = [r for r in rows if "101 FIRST CARE PHARMACY INC" not in r]
        stats = self.load(self.write(without, "less.csv"), now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        r = self.by_title("101 FIRST CARE PHARMACY INC")[0]
        self.assertEqual(r["withdrawn_at"], "2026-12-28T06:00:00Z")
        self.assertEqual(self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NOT NULL").fetchone()[0], 1)
        stats = self.load(now="2027-01-28T06:00:00Z")
        self.assertEqual((stats["records_restored"], stats["records_withdrawn"]), (1, 0))
        self.assertIsNone(self.by_title("101 FIRST CARE PHARMACY INC")[0]["withdrawn_at"])

    def test_a_truncated_file_withdraws_nothing(self):
        self.load()
        stats = self.load(self.write(self.rows()[:3], "short.csv"), now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 0)
        self.assertIn("not withdrawn", stats["withdrawal_skipped"])
        self.assertEqual(self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NOT NULL").fetchone()[0], 0)

    def test_limit_never_withdraws(self):
        self.load()
        stats = self.load(limit=2, now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["rows_read"], 2)
        self.assertEqual(stats["records_withdrawn"], 0)

    def test_changed_party_clears_its_matches(self):
        self.load()
        r = self.by_title("ZYLOTEX MEDICAL SUPPLY INC")[0]
        self.con.execute("INSERT INTO entity (entity_id, legal_name, name_norm, created_at, updated_at) "
                         "VALUES ('de_x', 'X', 'X', 't', 't')")
        self.con.execute("INSERT INTO record_match (record_id, party_seq, entity_id, method, grade, confidence, "
                         "decided_by, decided_at) VALUES (?, 0, 'de_x', 'name_only', 'B', 0.8, 'rule:v6', 't')",
                         (r["record_id"],))
        rows = self.rows()
        npi = rows[0].index("NPI")
        for row in rows:
            if "ZYLOTEX MEDICAL SUPPLY INC" in row:
                row[npi] = "0"           # NPI is not in the key: same record, changed party
        stats = self.load(self.write(rows), now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_updated"], stats["matches_cleared"]), (1, 1))
        self.assertIsNone(self.party(r["record_id"])[0]["identifiers_json"])


class MatchTests(unittest.TestCase):
    """rule:v6: the party's own address corroborates (no facility needed)."""

    def run_match(self, hq_city, hq_postal):
        con = new_db()
        self.addCleanup(con.close)
        g = gleif(con, "5493000000000000L001", "Zylotex Medical Supply Inc", hq_city=hq_city, hq_state="OH",
                  hq_postal=hq_postal)
        with mock.patch.object(leie, "_now", return_value="2026-11-28T06:00:00Z"):
            leie.load(con, {"leie": FIXTURE})
        resolve.run(con)
        own = families.prepare(con)
        match.run(con, own)
        rid = con.execute("SELECT record_id FROM record WHERE title = 'ZYLOTEX MEDICAL SUPPLY INC'").fetchone()[0]
        return g, con.execute("SELECT entity_id, grade, method, evidence, decided_by FROM record_match "
                              "WHERE record_id = ?", (rid,)).fetchall()

    def test_party_address_corroborates_to_grade_a(self):
        g, rows = self.run_match("Akron", "44308")
        self.assertEqual(len(rows), 1)
        self.assertEqual(tuple(rows[0])[:3], (g, "A", "name_address"))
        self.assertIn("party's own address AKRON, OH 44308 = HQ of Zylotex Medical Supply Inc", rows[0]["evidence"])
        self.assertEqual(rows[0]["decided_by"], match.DECIDED_BY)

    def test_zip_alone_corroborates(self):
        g, rows = self.run_match("Fairlawn", "44308")
        self.assertEqual(tuple(rows[0])[1:3], ("A", "name_address"))

    def test_other_city_is_not_corroborated(self):
        g, rows = self.run_match("Columbus", "43215")
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0]["grade"], "A")
        self.assertEqual(rows[0]["method"], "name_only")

    def test_own_address_sources_name_the_loaders(self):
        from diligraph.sources import violations
        self.assertLessEqual({leie.SOURCE_ID, violations.SOURCE_ID}, set(match.OWN_ADDRESS_SOURCES))


class HelperTests(unittest.TestCase):
    def test_native_id_ignores_case_and_spacing(self):
        self.assertEqual(_records.native_id("Acme  Inc", "x"), _records.native_id("ACME INC ", "X"))
        self.assertNotEqual(_records.native_id("ACME", "A"), _records.native_id("ACME", "B"))


if __name__ == "__main__":
    unittest.main()
