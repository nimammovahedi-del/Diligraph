import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import _orgnames, fda_warning_letters as fda  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fda_warning_letters" / "warning-letters.json"
LETTERS = "https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/warning-letters/"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class FdaTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, path=FIXTURE, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(fda, "_now", return_value=now):
            return fda.load(self.con, {"letters": path}, **kw)

    def items(self):
        return json.loads(FIXTURE.read_text())

    def write(self, items, name="letters.json"):
        path = self.tmp / name
        path.write_text(json.dumps(items))
        return path

    def rec(self, slug):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (slug,)).fetchone()


class ParsingTests(FdaTestCase):
    def test_record_fields(self):
        stats = self.load()
        r = self.rec("hawaiian-ono-services-inc-514302-01102017")
        self.assertEqual(r["record_id"], "fda_warning_letters:hawaiian-ono-services-inc-514302-01102017")
        self.assertEqual((r["record_type"], r["agency"], r["title"]),
                         ("warning_letter", "FDA", "Hawaiian Ono Services, Inc."))
        self.assertEqual(r["event_date"], "2017-01-10")
        self.assertEqual(r["addr_state"], "HI")
        self.assertIsNone(r["status"])
        self.assertIsNone(r["amount_usd"])
        self.assertEqual(r["official_url"], LETTERS + "hawaiian-ono-services-inc-514302-01102017")
        self.assertEqual(r["summary"], "FDA warning letter from San Francisco District Office. Subject: Seafood "
                                       "HACCP/CGMP for Foods/Adulterated/Insanitary Conditions.")
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["posted_date"], "2017-01-17")
        self.assertEqual(extra["issuing_office"], "San Francisco District Office")
        (p,) = self.con.execute("SELECT * FROM record_party WHERE record_id = ?", (r["record_id"],)).fetchall()
        self.assertEqual((p["role"], p["name_as_written"], p["name_norm"], p["addr_state"]),
                         ("respondent", "Hawaiian Ono Services, Inc.", "HAWAIIAN ONO SERVICES", "HI"))
        self.assertEqual(stats["items_read"], 16)
        self.assertEqual(stats["records_loaded"], 10)
        self.assertEqual(stats["parties_stored"], 10)
        self.assertEqual(stats["bad_dates"], 0)

    def test_entities_are_unescaped(self):
        self.load()
        self.assertEqual(self.rec("becton-dickinson-company-535770-01112018")["title"], "Becton Dickinson & Company")
        self.assertEqual(self.rec("abbotts-compounding-pharmacy-inc-506776-04042017")["title"],
                         "Abbott's Compounding Pharmacy, Inc.")

    def test_closeout_letter_and_topics(self):
        self.load()
        extra = json.loads(self.rec("walters-pharmacy-inc-506596-01112017")["extra_json"])
        self.assertEqual(extra["closeout_letter"], {"url": LETTERS + "walters-pharmacy-inc-05092018",
                                                    "date": "2018-05-17"})
        topics = [json.loads(r[0]).get("product_topics") for r in self.con.execute("SELECT extra_json FROM record")]
        self.assertIn("Food & Beverages", topics)

    def test_skips_are_counted(self):
        stats = self.load()
        self.assertEqual(stats["records_skipped"], {"recipient_not_an_organisation": 6})
        self.assertEqual(stats["persons_skipped"], {"personal_marker": 2, "no_organisation_word": 2,
                                                    "website_name": 1, "first_name_without_legal_form": 1})
        self.assertEqual(self.rec("vapor-alley-533801-07282017")["title"], "Vapor Alley")   # VAPOR is a business word

    def test_dates(self):
        self.assertEqual(fda.us_date("01/06/2017"), "2017-01-06")
        self.assertIsNone(fda.us_date("2017-01-06"))
        self.assertIsNone(fda.us_date(""))


class PrivacyTests(FdaTestCase):
    def test_people_are_never_stored(self):
        self.load()
        text = everything(self.con).upper()
        self.assertNotIn("ZZ", text)
        self.assertNotIn("SNUFFSTORE", text)


class StreamingTests(FdaTestCase):
    def test_small_chunks_give_the_same_items(self):
        whole = self.items()
        for chunk in (7, 64, 1000):
            reader = _orgnames.ArrayReader(FIXTURE, chunk=chunk)
            self.assertEqual(list(reader), whole)
            self.assertTrue(reader.complete)

    def test_cut_file_loads_but_withdraws_nothing(self):
        self.load()
        raw = FIXTURE.read_text()
        cut = self.tmp / "cut.json"
        cut.write_text(raw[: raw.index("becton-dickinson") + 200])     # ends mid-record
        stats = self.load(cut, now="2026-12-28T06:00:00Z")
        self.assertFalse(stats["file_complete"])
        self.assertIn("nothing withdrawn", stats["withdrawal_skipped"])
        self.assertEqual(stats["records_withdrawn"], 0)
        self.assertEqual(stats["records_unchanged"], 2)

    def test_not_an_array_raises(self):
        with self.assertRaises(ValueError):
            self.load(self.write({"a": 1}))


class ReloadTests(FdaTestCase):
    def test_idempotent_reload(self):
        self.load()
        before = [tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")]
        stats = self.load(now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_withdrawn"]), (0, 0, 0))
        self.assertEqual(stats["records_unchanged"], 10)
        self.assertEqual([tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")], before)

    def test_letter_gone_is_withdrawn(self):
        self.load()
        items = [i for i in self.items() if "hawaiian-ono" not in i["path"]]
        stats = self.load(self.write(items), now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertEqual(self.rec("hawaiian-ono-services-inc-514302-01102017")["withdrawn_at"], "2026-12-28T06:00:00Z")

    def test_limit_never_withdraws(self):
        self.load()
        stats = self.load(limit=3, now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["items_read"], 3)
        self.assertEqual(stats["records_withdrawn"], 0)


class FetchTests(unittest.TestCase):
    def test_fetch_downloads_the_json(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(fda.http, "download", return_value={"status": 200}) as dl:
            paths = fda.fetch(tmp)
        self.assertEqual(dl.call_args[0][0], "https://www.fda.gov/files/api/datatables/static/warning-letters.json")
        self.assertEqual(paths, {"letters": tmp / "warning-letters.json"})


class OrgTestTests(unittest.TestCase):
    def test_org_reason(self):
        ok = ["Fox Ridge Farm Inc dba Wilsons Orchard", "Dougherty's Pharmacy", "PT Anugerah Lestari Abadi",
              "Shanxi Yuhe Sheng Maoyi Youxian Gongsi, dba VQQQ", "Bank of America, N.A.", "Taylor Farm, Inc."]
        for name in ok:
            self.assertIsNone(_orgnames.org_reason(name), name)
        cases = {"Zztest Qperson, M.D.": "personal_marker", "Zzlast (nmi) Zzfirst": "personal_marker",
                 "Zzfirst Zzlast": "no_organisation_word", "www.example-vapes.com": "website_name",
                 "Mary Zztest Farms": "first_name_without_legal_form", "Estate of Zztest Holdings": "estate_or_trustee",
                 "Zztest Holdings, individually": "personal_marker", "": "empty_name"}
        for name, reason in cases.items():
            self.assertEqual(_orgnames.org_reason(name), reason, name)

    def test_state_code(self):
        self.assertEqual(_orgnames.state_code("New Jersey"), "NJ")
        self.assertEqual(_orgnames.state_code("tx"), "TX")
        self.assertIsNone(_orgnames.state_code("Zhejiang"))


if __name__ == "__main__":
    unittest.main()
