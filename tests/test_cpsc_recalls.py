import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import cpsc_recalls as cpsc  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "cpsc_recalls" / "cpsc_recalls_2026.json"


class CpscTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=None, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(cpsc, "_now", return_value=now):
            return cpsc.load(self.con, paths or {"recalls_2026": FIXTURE}, **kw)

    def items(self):
        return json.loads(FIXTURE.read_text())

    def write(self, items, name="cpsc_recalls_2026.json"):
        path = self.tmp / name
        path.write_text(json.dumps(items))
        return path

    def rec(self, nid):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (nid,)).fetchone()

    def parties(self, nid):
        return [(p["role"], p["name_as_written"]) for p in self.con.execute(
            "SELECT * FROM record_party WHERE record_id = ? ORDER BY party_seq", (f"cpsc_recalls:{nid}",))]


class ParsingTests(CpscTestCase):
    def test_record_fields(self):
        stats = self.load()
        r = self.rec("27093")
        self.assertEqual(r["record_id"], "cpsc_recalls:27093")
        self.assertEqual((r["record_type"], r["agency"]), ("recall", "CPSC"))
        self.assertTrue(r["title"].startswith("Fidlock GmbH Recalls Hermetic Dry Bags"))
        self.assertTrue(r["official_url"].startswith("https://cpsc.gov/Recalls/2027/Fidlock-GmbH-Recalls"))
        self.assertIsNone(r["status"])
        self.assertIsNone(r["amount_usd"])
        self.assertIsNone(r["summary"])
        self.assertRegex(r["event_date"], r"^2026-\d\d-\d\d$")
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["parties"][0], {"name": "Fidlock GmbH", "role": "manufacturer",
                                               "location": "Hannover, Germany"})
        self.assertTrue(extra["sold_at"][0].startswith("Sold At:"))
        self.assertTrue(extra["hazards"])
        self.assertEqual(stats["items_read"], 8)
        self.assertEqual(stats["records_loaded"], 8)
        self.assertEqual(stats["bad_dates"], 0)

    def test_roles(self):
        self.load()
        self.assertEqual(self.parties("27093"), [("manufacturer", "Fidlock GmbH"), ("importer", "Fidlock USA")])
        # the recalling firm listed as retailer is a party; the "Sold Online At" text is not
        self.assertEqual(self.parties("27096"),
                         [("retailer", "Guangzhou Shian Trading Co., Ltd., dba CHE-US/CHESLICR")])
        self.assertEqual(self.parties("27074"), [("importer", "Titan Imports, Inc., dba U.S. Titan"),
                                                 ("retailer", "Moshin, LLC., dba. X-PRO")])
        self.assertEqual(self.parties("27098"), [("distributor", "Hardline Group, dba Cipton")])
        names = " ".join(n for (n,) in self.con.execute("SELECT name_as_written FROM record_party"))
        for shop in ("Amazon", "Dicks", "Target", "Sold"):
            self.assertNotIn(shop, names)

    def test_places_are_cut_from_names(self):
        self.load()
        self.assertEqual(self.parties("27012"), [("distributor", 'Dollar Tree Stores, Inc. ("Dollar Tree")')])
        self.assertEqual(self.parties("27027"), [("distributor", "Papablic, Inc., doing business as Papablic")])
        self.assertEqual(cpsc.split_firm("Bank of America, N.A., of Charlotte, North Carolina"),
                         ("Bank of America, N.A.", "Charlotte, North Carolina"))
        self.assertEqual(cpsc.split_firm("Airiva LLC, dba Gizoon Direct, of City of Industry, California"),
                         ("Airiva LLC, dba Gizoon Direct", "City of Industry, California"))
        self.assertEqual(cpsc.split_firm("Ningbo Lanchez E-Commerce Co., Ltd. of China"),
                         ("Ningbo Lanchez E-Commerce Co., Ltd.", "China"))
        self.assertEqual(cpsc.split_firm("Sanven Technology Ltd., Rancho Cucamonga, California."),
                         ("Sanven Technology Ltd.", "Rancho Cucamonga, California"))
        self.assertEqual(cpsc.split_firm("Bank of America"), ("Bank of America", None))

    def test_firm_without_company_word_is_skipped(self):
        stats = self.load()
        self.assertEqual(self.parties("26780"), [])
        self.assertEqual(stats["persons_skipped"], {"no_organisation_word": 1})
        self.assertEqual(stats["recalls_without_party"], 1)
        self.assertIsNotNone(self.rec("26780"))

    def test_sales_text(self):
        self.assertTrue(cpsc.is_sales_text("Sold Online At:\nAmazon.com from May 2025 for about $20."))
        self.assertTrue(cpsc.is_sales_text("Vevorstores nationwide and online at www.vevor.com"))
        self.assertFalse(cpsc.is_sales_text("Moshin, LLC., dba. X-PRO, of Carrollton, Texas"))

    def test_one_party_per_firm(self):
        items = self.items()
        item = next(i for i in items if i["RecallNumber"] == "27093")
        item["Distributors"] = [{"Name": "Fidlock GmbH, of Hannover, Germany", "CompanyID": "77"}]
        stats = self.load({"r": self.write(items)})
        self.assertEqual(stats["duplicate_firm_roles"], 1)
        self.assertEqual(self.parties("27093"), [("manufacturer", "Fidlock GmbH"), ("importer", "Fidlock USA")])


class ReloadTests(CpscTestCase):
    def test_idempotent_reload(self):
        self.load()
        before = [tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")]
        stats = self.load(now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_withdrawn"]), (0, 0, 0))
        self.assertEqual([tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")], before)

    def test_recall_in_two_year_files_is_one_record(self):
        items = self.items()
        stats = self.load({"recalls_2025": self.write(items[:3], "cpsc_recalls_2025.json"),
                           "recalls_2026": FIXTURE})
        self.assertEqual(stats["duplicate_ids"], 3)
        self.assertEqual(stats["files"], 2)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record").fetchone()[0], 8)

    def test_recall_gone_is_withdrawn_and_cut_file_withdraws_nothing(self):
        self.load()
        items = [i for i in self.items() if i["RecallNumber"] != "27093"]
        stats = self.load({"r": self.write(items)}, now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        raw = FIXTURE.read_text()
        cut = self.tmp / "cut_2026.json"
        cut.write_text(raw[: len(raw) // 2])
        stats = self.load({"r": cut}, now="2027-01-28T06:00:00Z")
        self.assertEqual(stats["files_incomplete"], ["cut_2026.json"])
        self.assertEqual(stats["records_withdrawn"], 0)


class FetchTests(unittest.TestCase):
    def test_yearly_requests_from_the_floor(self):
        self.assertEqual(cpsc.years(date(2026, 11, 28)), list(range(cpsc.FLOOR_YEAR, 2027)))
        self.assertEqual(cpsc.year_url(2024), "https://www.saferproducts.gov/RestWebServices/Recall?format=json"
                                              "&RecallDateStart=2024-01-01&RecallDateEnd=2024-12-31")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(cpsc, "years", return_value=[2025, 2026]), \
                mock.patch.object(cpsc.http, "download", return_value={"status": 200}) as dl:
            paths = cpsc.fetch(tmp)
        self.assertEqual([c[0][0] for c in dl.call_args_list], [cpsc.year_url(2025), cpsc.year_url(2026)])
        self.assertEqual(sorted(paths), ["recalls_2025", "recalls_2026"])


if __name__ == "__main__":
    unittest.main()
