"""CPSC settlement agreements from the Federal Register. Fixture: 7 of the 20 real results of
the route-check sample (2026-11-29), verbatim, two of them prehearing notices."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import cpsc_penalties as cp  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "cpsc_penalties" / "page_001.json"


class CpscTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self):
        body = FIX.read_bytes()
        calls = []

        def fake(url, **kw):
            calls.append(url)
            return http.Response(url, 200, {}, body)
        with mock.patch.object(cp._routesb.http, "fetch", side_effect=fake):
            # the fixture says total_pages 13 (of 20 each): every page is asked
            paths = cp.fetch(self.tmp / "run")
        return paths, calls

    def test_fetch_and_load(self):
        paths, calls = self.fetch()
        self.assertEqual(len(calls), 13)
        self.assertIn("per_page=100", calls[0])
        self.assertIn("conditions%5Btype%5D%5B%5D=NOTICE", calls[0])
        with mock.patch.object(cp, "_now", return_value="2026-11-29T06:00:00Z"):
            stats = cp.load(self.con, {"page_001": paths["page_001"], "fetch_log": paths["fetch_log"]})
        self.assertEqual(stats["records_loaded"], 5)
        self.assertEqual(stats["records_skipped"], {"not_a_settlement": 2})
        parties = {r[0] for r in self.con.execute("SELECT name_as_written FROM record_party")}
        self.assertEqual(parties, {"Johnson Health Tech", "Daikin Comfort Technologies Manufacturing, Inc.",
                                   "Shimano, Inc.", "Shimano North America Holding, Inc.", "Whirlpool Corporation",
                                   "Segway Powersports Inc."})
        rec = self.con.execute("SELECT * FROM record WHERE native_id='2026-16010'").fetchone()
        self.assertEqual((rec["agency"], rec["record_type"], rec["event_date"], rec["amount_usd"]),
                         ("CPSC", "civil_penalty_settlement", "2026-08-06", None))
        self.assertEqual(rec["official_url"], "https://www.federalregister.gov/documents/2026/08/06/2026-16010/johnson-health-tech")
        self.assertEqual(json.loads(rec["extra_json"])["penalty_stated"], "$16,875,000")

    def test_company_text(self):
        self.assertEqual(cp.company_text("Settlement Agreement With Core Health & Fitness, LLC", ""),
                         "Core Health & Fitness, LLC")
        self.assertEqual(cp.company_text("EKO Development, Ltd. and EKO USA, LLC, Provisional Acceptance of a "
                                         "Settlement Agreement and Order", ""), "EKO Development, Ltd. and EKO USA, LLC")
        self.assertIsNone(cp.company_text("Notice of Prehearing Conference", "settlement agreement"))


if __name__ == "__main__":
    unittest.main()
