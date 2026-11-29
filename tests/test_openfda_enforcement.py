import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import _health  # noqa: E402
from diligraph.sources import openfda_enforcement as fda  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "openfda_enforcement"
PATHS = {f"{c}_0001": FIX / f"{c}_enforcement_0001.json.zip" for c in ("drug", "device", "food")}


def results(cat):
    with zipfile.ZipFile(FIX / f"{cat}_enforcement_0001.json.zip") as zf:
        return json.loads(zf.read(zf.namelist()[0]))["results"]


class FdaTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=None, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(fda, "_now", return_value=now):
            return fda.load(self.con, paths or PATHS, **kw)

    def rec(self, nid):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (nid,)).fetchone()

    def write_zip(self, cat, items, name=None):
        path = self.tmp / (name or f"{cat}_enforcement_0001.json.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(f"{cat}-enforcement-0001-of-0001.json", json.dumps({"meta": {"results": {"total": 1}},
                                                                            "results": items}))
        return path


class ParsingTests(FdaTestCase):
    def test_record_fields(self):
        stats = self.load()
        self.assertEqual(stats["records_loaded"], 10)
        self.assertEqual(stats["by_category"], {"drug": 4, "device": 3, "food": 3})
        r = self.rec("D-0176-2027")
        self.assertEqual(r["record_id"], "openfda_enforcement:D-0176-2027")
        self.assertEqual((r["record_type"], r["agency"], r["status"]), ("recall", "FDA", "Ongoing"))
        self.assertTrue(r["title"].startswith("Class II recall D-0176-2027: ORL Organic Oral Care"))
        self.assertEqual(r["event_date"], "2026-10-12")
        self.assertTrue(r["summary"].startswith("Cross-contamination"))
        self.assertIsNone(r["amount_usd"])
        self.assertEqual(r["official_url"],
                         'https://api.fda.gov/drug/enforcement.json?search=recall_number:%22D-0176-2027%22')
        extra = json.loads(r["extra_json"])
        self.assertEqual((extra["report_date"], extra["event_id"], extra["category"]),
                         ("2026-11-18", "100140", "drug"))

    def test_party_address(self):
        self.load()
        p = self.con.execute("SELECT * FROM record_party WHERE record_id='openfda_enforcement:Z-0443-2027'").fetchone()
        self.assertEqual((p["role"], p["name_as_written"]), ("respondent", "IMRIS Imaging Inc"))
        self.assertEqual((p["addr_street"], p["addr_city"], p["addr_state"], p["addr_postal"]),
                         ("1230 Chaska Creek Way Ste 100", "Chaska", "MN", "55318-2707"))
        p = self.con.execute("SELECT * FROM record_party WHERE record_id='openfda_enforcement:H-0208-2027'").fetchone()
        self.assertEqual(p["addr_street"], "165 California Road; Box 312")

    def test_long_title_is_cut(self):
        self.load()
        r = self.rec("Z-0409-2027")
        self.assertTrue(r["title"].endswith(" ..."))
        self.assertLess(len(r["title"]), 200)

    def test_floor_and_persons_and_foreign_state(self):
        base = results("drug")[0]
        items = [dict(base, recall_number="D-OLD", report_date="20151230"),
                 dict(base, recall_number="D-WEB", recalling_firm="IBeautiStore.com"),
                 dict(base, recall_number="D-PER", recalling_firm="Mana Bakery"),
                 dict(base, recall_number="D-FOR", recalling_firm="Acme Pharma GmbH", country="Germany",
                      state="Bavaria")]
        stats = self.load({"drug": self.write_zip("drug", items)})
        self.assertEqual(stats["records_skipped"], {"before_floor": 1})
        self.assertEqual(stats["persons_skipped"], {"website_name": 1, "no_organisation_word": 1})
        self.assertIsNotNone(self.rec("D-WEB"))
        self.assertEqual(self.con.execute(
            "SELECT count(*) FROM record_party WHERE record_id='openfda_enforcement:D-WEB'").fetchone()[0], 0)
        p = self.con.execute("SELECT * FROM record_party WHERE record_id='openfda_enforcement:D-FOR'").fetchone()
        self.assertIsNone(p["addr_state"])
        self.assertEqual(json.loads(self.rec("D-FOR")["extra_json"])["firm_state_as_written"], "Bavaria")

    def test_idempotent_and_withdrawal_needs_all_categories(self):
        self.load()
        stats = self.load()
        self.assertEqual(stats["records_unchanged"], 10)
        stats = self.load({"drug_0001": PATHS["drug_0001"]})
        self.assertIn("withdrawal_skipped", stats)
        self.assertEqual(stats["records_withdrawn"], 0)

    def test_limit(self):
        stats = self.load(limit=2)
        self.assertEqual(stats["records_loaded"], 2)


class StreamTests(unittest.TestCase):
    def test_results_array_is_streamed_in_small_chunks(self):
        items = [{"a": i, "s": "x" * 50} for i in range(30)]
        text = json.dumps({"meta": {"results": {"skip": 0}}, "results": items})
        got = list(_health.iter_json_results(io.StringIO(text), chunk=16))
        self.assertEqual(got, items)

    def test_cut_file_ends_quietly(self):
        text = json.dumps({"results": [{"a": 1}, {"a": 2}]})[:-8]
        self.assertEqual(list(_health.iter_json_results(io.StringIO(text), chunk=8)), [{"a": 1}])

    def test_no_results(self):
        with self.assertRaises(ValueError):
            list(_health.iter_json_results(io.StringIO((FIX / "drug_skip_404.json").read_text())))


class FetchTests(FdaTestCase):
    def test_partitions_from_index_with_fallback(self):
        index = json.loads((FIX / "download_index_cut.json").read_text())
        urls = fda.partition_urls(index)
        self.assertEqual(urls["food"], ["https://download.open.fda.gov/food/enforcement/food-enforcement-0001-of-0001.json.zip"])
        self.assertEqual(urls["drug"], [fda.DEFAULT_FILES["drug"]])

    def test_fetch(self):
        def fake(url, dest, **kw):
            Path(dest).write_bytes((FIX / "download_index_cut.json").read_bytes() if url == fda.DOWNLOAD_INDEX else b"z")
            return {"status": 200}
        with mock.patch.object(fda.http, "download", side_effect=fake) as dl:
            out = fda.fetch(self.tmp)
        self.assertEqual(dl.call_count, 4)
        self.assertEqual(sorted(out), ["device_0001", "drug_0001", "food_0001"])
        self.assertTrue(out["food_0001"].name.startswith("food"))


if __name__ == "__main__":
    unittest.main()
