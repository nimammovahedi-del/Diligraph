import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import cms_nursing_penalties as cms  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "cms_nursing_penalties"
CSV_PATHS = {"penalties_csv": FIX / "penalties.csv", "providers_csv": FIX / "providers.csv",
             "index": FIX / "datasets_index.json"}


class CmsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=None, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(cms, "_now", return_value=now):
            return cms.load(self.con, paths or CSV_PATHS, **kw)

    def rec(self, nid):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (nid,)).fetchone()

    def parties(self, nid):
        return list(self.con.execute("SELECT * FROM record_party WHERE record_id = ? ORDER BY party_seq",
                                     (f"cms_nursing_penalties:{nid}",)))


class ParsingTests(CmsTestCase):
    def test_fine_record(self):
        stats = self.load()
        self.assertEqual(stats["records_loaded"], 25)
        self.assertEqual(stats["penalty_types"], {"Fine": 22, "Payment Denial": 3})
        r = self.rec("fine-38063")
        self.assertEqual(r["record_id"], "cms_nursing_penalties:fine-38063")
        self.assertEqual((r["record_type"], r["agency"]), ("penalty", "CMS"))
        self.assertEqual(r["title"], "Fine: MERRY WOOD LODGE")
        self.assertEqual(r["event_date"], "2024-09-01")
        self.assertEqual((r["amount_usd"], r["amount_kind"]), (182968.0, "fine"))
        self.assertEqual(r["official_url"], "https://data.cms.gov/provider-data/dataset/g6vv-u9sr")
        self.assertIsNone(r["status"])
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["official_url_kind"], "dataset_page")
        self.assertEqual(extra["ccn"], "015019")
        self.assertEqual(extra["processing_date"], "2026-10-01")

    def test_party_carries_its_own_address(self):
        self.load()
        p = self.parties("fine-38063")
        self.assertEqual(len(p), 1)
        self.assertEqual((p[0]["role"], p[0]["name_as_written"]), ("respondent", "MERRY WOOD LODGE"))
        self.assertEqual((p[0]["addr_street"], p[0]["addr_city"], p[0]["addr_state"], p[0]["addr_postal"]),
                         ("280 MT HEBRON ROAD", "ELMORE", "AL", "36025"))
        self.assertEqual(json.loads(p[0]["identifiers_json"]), {"cms_ccn": "015019"})

    def test_payment_denial(self):
        self.load()
        r = self.rec("pd-015019-2024-09-01-2024-10-01")
        self.assertEqual(r["title"], "Payment Denial: MERRY WOOD LODGE")
        self.assertIsNone(r["amount_usd"])
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["payment_denial_length_in_days"], "42")

    def test_csv_and_api_pages_give_the_same_records(self):
        self.load()
        stats = self.load({"penalties_page_000": FIX / "penalties_page_000.json"})
        self.assertEqual(stats["records_unchanged"], 25)

    def test_legal_business_name_is_a_second_party(self):
        providers = cms.read_providers(FIX / "providers.csv")
        self.assertEqual(providers["015014"]["legal_business_name"], "ARRINGTON VALLEY HEALTHCARE, INC.")
        row = json.loads((FIX / "penalties_page_000.json").read_text())["results"][0]
        stats = cms._new_stats()
        _, parties = cms.build_row(row, {"015019": {"legal_business_name": "ELMORE CARE OPERATIONS, LLC"}},
                                   cms.LANDING_URL, stats)
        self.assertEqual([p["name"] for p in parties], ["MERRY WOOD LODGE", "ELMORE CARE OPERATIONS, LLC"])
        self.assertEqual(parties[1]["state"], "AL")
        # same name key (legal form only differs): no second party
        _, parties = cms.build_row(row, {"015019": {"legal_business_name": "Merry Wood Lodge, LLC"}},
                                   cms.LANDING_URL, stats)
        self.assertEqual(len(parties), 1)

    def test_person_like_names_are_skipped(self):
        row = json.loads((FIX / "penalties_page_000.json").read_text())["results"][0]
        stats = cms._new_stats()
        for name in ("SMITH, JOHN", "Dr. John Smith"):
            rec, parties = cms.build_row(dict(row, provider_name=name), {}, cms.LANDING_URL, stats)
            self.assertEqual(parties, [])
            self.assertIsNotNone(rec)
        self.assertEqual(sum(stats["persons_skipped"].values()), 2)

    def test_csv_without_required_column_fails(self):
        bad = self.tmp / "bad.csv"
        bad.write_text("Provider Name,State\nX,AL\n")
        with self.assertRaises(ValueError):
            self.load({"penalties_csv": bad})

    def test_rows_leaving_the_window_are_kept(self):
        self.load()
        cut = self.tmp / "cut.csv"
        lines = (FIX / "penalties.csv").read_text().splitlines()
        cut.write_text("\n".join(lines[:3]) + "\n")
        stats = self.load({"penalties_csv": cut})
        self.assertEqual(stats["records_withdrawn"], 0)
        n = self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0]
        self.assertEqual(n, 25)

    def test_dataset_info(self):
        info = cms.dataset_info(FIX / "datasets_index.json", "g6vv-u9sr")
        self.assertTrue(info["csv"].endswith(".csv"))
        self.assertEqual(info["landing"], cms.LANDING_URL)
        self.assertTrue(cms.dataset_info(FIX / "datasets_index.json", "4pq5-n9py")["csv"].endswith(".csv"))
        self.assertEqual(cms.dataset_info(FIX / "datasets_index.json", "nope"), {"csv": None, "landing": None})


class FetchTests(CmsTestCase):
    def test_fetch_downloads_index_then_csvs(self):
        def fake_download(url, dest, **kw):
            src = {cms.INDEX_URL: FIX / "datasets_index.json"}.get(url)
            Path(dest).write_bytes(src.read_bytes() if src else b"x")
            return {"status": 200}
        with mock.patch.object(cms.http, "download", side_effect=fake_download) as dl, \
                mock.patch.object(cms.http, "fetch") as fetch:
            out = cms.fetch(self.tmp)
        urls = [c.args[0] for c in dl.call_args_list]
        self.assertEqual(urls[0], cms.INDEX_URL)
        self.assertTrue(urls[1].endswith(".csv") and "Penalties" in urls[1])
        self.assertEqual(len(urls), 3)
        self.assertEqual(set(out), {"index", "penalties_csv", "providers_csv"})
        fetch.assert_not_called()

    def test_fetch_pages_the_api_without_a_csv(self):
        index = self.tmp / "idx.json"
        index.write_text("[]")
        body = (FIX / "penalties_page_000.json").read_bytes()

        def fake_download(url, dest, **kw):
            Path(dest).write_bytes(index.read_bytes())
            return {"status": 200}
        with mock.patch.object(cms.http, "download", side_effect=fake_download), \
                mock.patch.object(cms.http, "fetch", return_value=http.Response("u", 200, {}, body)) as fetch:
            out = cms.fetch(self.tmp)
        self.assertEqual(fetch.call_count, 1)      # 25 rows < PAGE: one page
        self.assertIn("offset=0", fetch.call_args.args[0])
        self.assertIn("penalties_page_000", out)


if __name__ == "__main__":
    unittest.main()
