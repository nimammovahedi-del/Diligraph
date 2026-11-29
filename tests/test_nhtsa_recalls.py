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
from diligraph.sources import nhtsa_recalls as nhtsa  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "nhtsa_recalls" / "FLAT_RCL_POST_2010.zip"


def fixture_lines():
    with zipfile.ZipFile(FIX) as zf:
        return zf.read("FLAT_RCL_POST_2010.txt").decode("cp1252").splitlines()


class NhtsaTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, path=FIX, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(nhtsa, "_now", return_value=now):
            return nhtsa.load(self.con, {"flat": path}, **kw)

    def rec(self, nid):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (nid,)).fetchone()

    def parties(self, nid):
        return [(p["role"], p["name_as_written"]) for p in self.con.execute(
            "SELECT * FROM record_party WHERE record_id = ? ORDER BY party_seq", (f"nhtsa_recalls:{nid}",))]

    def write_txt(self, lines, name="flat.txt"):
        path = self.tmp / name
        path.write_bytes(("\r\n".join(lines) + "\r\n").encode("cp1252"))
        return path


class ParsingTests(NhtsaTestCase):
    def test_one_record_per_campaign(self):
        stats = self.load()
        self.assertEqual((stats["rows_read"], stats["campaigns"], stats["records_loaded"]), (40, 10, 10))
        r = self.rec("10V484000")
        self.assertEqual(r["record_id"], "nhtsa_recalls:10V484000")
        self.assertEqual((r["record_type"], r["agency"]), ("recall", "NHTSA"))
        self.assertEqual(r["title"], "CARRIAGE, INC recall 10V484000: EQUIPMENT")
        self.assertEqual(r["event_date"], "2010-10-14")
        self.assertTrue(r["summary"].startswith("CARRIAGE IS RECALLING CERTAIN RECREATIONAL VEHICLES"))
        self.assertEqual(r["official_url"], "https://api.nhtsa.gov/recalls/campaignNumber?campaignNumber=10V484000")
        self.assertIsNone(r["amount_usd"])
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["recall_type"], "V")
        self.assertEqual(extra["potentially_affected"], 394)
        self.assertEqual(extra["makes"], ["CARRIAGE"])
        self.assertIn("2002", extra["model_years"])
        self.assertEqual(extra["owner_notification_date"], "2011-01-28")
        self.assertGreater(extra["vehicle_rows"], 1)

    def test_manufacturer_parties(self):
        self.load()
        self.assertEqual(self.parties("10V484000"),
                         [("manufacturer", "CARRIAGE, INC"), ("manufacturer", "Carriage Industries")])
        # MFGTXT "Carriage, Inc." has the same name key as MFGNAME: not repeated
        self.assertEqual(self.parties("10V449000"),
                         [("manufacturer", "ASTON MARTIN"), ("manufacturer", "Aston Martin The Americas")])

    def test_person_like_manufacturer_is_skipped(self):
        line = fixture_lines()[0].split("\t")
        line[7] = "SMITH, JOHN"
        line[14] = "John A Smith"
        stats = self.load(self.write_txt(["\t".join(line)]))
        self.assertEqual(sum(stats["persons_skipped"].values()), 2)
        self.assertEqual(self.parties("10V484000"), [])
        self.assertIsNotNone(self.rec("10V484000"))

    def test_layout_change_fails_loudly(self):
        line = fixture_lines()[0]
        with self.assertRaisesRegex(nhtsa.LayoutError, "first row has 28 tab-separated fields"):
            self.load(self.write_txt([line.rsplit("\t", 1)[0]]))
        good = fixture_lines()
        bad = [g.rsplit("\t", 1)[0] for g in good] * 3
        with self.assertRaises(nhtsa.LayoutError):
            self.load(self.write_txt(good[:1] + bad))

    def test_plain_text_file_reads_the_same(self):
        self.load()
        stats = self.load(self.write_txt(fixture_lines()))
        self.assertEqual(stats["records_unchanged"], 10)

    def test_withdrawal_and_limit(self):
        self.load()
        stats = self.load(limit=3)
        self.assertEqual(stats["records_loaded"], 3)
        self.assertEqual(stats["records_withdrawn"], 0)
        lines = [l for l in fixture_lines() if "\t10V506000\t" not in l]
        stats = self.load(self.write_txt(lines))
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertIsNotNone(self.rec("10V506000")["withdrawn_at"])

    def test_fetch(self):
        with mock.patch.object(nhtsa.http, "download", return_value={"status": 200}) as dl:
            out = nhtsa.fetch(self.tmp)
        self.assertEqual(dl.call_args.args[0], nhtsa.FLAT_URL)
        self.assertEqual(out["flat"].name, "FLAT_RCL_POST_2010.zip")


if __name__ == "__main__":
    unittest.main()
