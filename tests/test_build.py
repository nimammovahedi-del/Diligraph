import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

from diligraph import build, db  # noqa: E402
from diligraph.sources import echo, gleif  # noqa: E402

FIX = ROOT / "tests" / "fixtures"


class BuildSummaryTests(unittest.TestCase):
    def test_summary_runs_over_both_collectors(self):
        con = db.create()
        gleif.load(con, {"lei2": FIX / "gleif" / "lei2.csv", "rr": FIX / "gleif" / "rr.csv"})
        echo.load(con, {"cases": FIX / "echo" / "case_downloads.zip"})
        summary = build.summarise(con)
        self.assertEqual(summary["tables"]["record"], 19)
        self.assertGreater(summary["tables"]["entity"], 0)
        overlap = summary["name_overlap"][0]
        self.assertGreater(overlap["party_names"], 0)
        self.assertLessEqual(overlap["names_unique_in_registry"], overlap["names_in_registry"])
        self.assertTrue(all(r["official_url"].startswith("https://") for r in summary["sample_records"]))


if __name__ == "__main__":
    unittest.main()
