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

    def test_steps_and_matching_report(self):
        import json

        from entity_fixture import gleif as add_gleif
        con = db.create()
        gleif.load(con, {"lei2": FIX / "gleif" / "lei2.csv", "rr": FIX / "gleif" / "rr.csv"})
        echo.load(con, {"cases": FIX / "echo" / "case_downloads.zip"})
        add_gleif(con, "5493000000000000TX01", "Textron Inc.", hq_state="RI", hq_city="Providence")
        report: dict = {}
        self.assertFalse(build.run_steps(con, report))
        self.assertEqual(set(report["steps"]), {"resolve", "match", "families"})
        self.assertTrue(all("stats" in e for e in report["steps"].values()))
        matching = build.match_report(con)
        self.assertEqual({r["grade"] for r in matching["matches_by_grade"]}, {"C"})   # single-token name
        (row,) = matching["audit_sample"]["C"]
        self.assertEqual(row["party"], "TEXTRON, INC.")
        self.assertEqual(row["entity_sources"], ["gleif_lei"])
        self.assertIn("lei:5493000000000000TX01", row["entity_identifiers"])
        self.assertEqual(matching["top_families"], [])          # no A/B records
        # the size guard trims the audit sample, never the rest
        report["matching"] = matching
        row["evidence"] = "x" * 5000
        text = build.fit_report(report, limit=len(json.dumps(report, indent=1)) - 2000)
        self.assertIn("report_trimmed", json.loads(text))
        self.assertIn("steps", json.loads(text))

    def test_a_failing_step_does_not_stop_the_others(self):
        from unittest import mock
        con = db.create()
        report: dict = {}
        with mock.patch.object(build.resolve, "run", side_effect=RuntimeError("boom")):
            self.assertTrue(build.run_steps(con, report))
        self.assertEqual(report["steps"]["resolve"]["error"], "boom")
        self.assertIn("stats", report["steps"]["match"])
        self.assertIn("stats", report["steps"]["families"])


    def test_probes_and_stratified_b_sample(self):
        from entity_fixture import case, gleif as add_gleif, new_db, sec as add_sec
        con = new_db()
        g = add_gleif(con, "5493000000000000WM01", "Walmart Inc.", jurisdiction="US", hq_state="AR")
        s = add_sec(con, 104169, "Walmart Inc.", jurisdiction="US-DE", hq_state="AR")
        add_sec(con, 104170, "WALMART INC /OLD/", jurisdiction="US-DE", hq_state="AR")   # blocks rule 3
        for i in range(25):
            add_gleif(con, f"54930000000000{i:04d}NU", f"Zentrix Plovo {i} GmbH", hq_state="DE-BY")
            case(con, 100 + i, [f"ZENTRIX PLOVO {i} GMBH"])          # B on a non-US entity: flagged
            add_gleif(con, f"54930000000000{i:04d}US", f"Quarnel Ostrum {i} Inc", hq_state="OH")
            case(con, 200 + i, [f"QUARNEL OSTRUM {i} INC"])          # plain B
        case(con, 300, ["WAL-MART INC"])
        build.run_steps(con, {})
        rep = build.match_report(con)
        probe = rep["probes"]["WALMART"]
        self.assertEqual(probe["entities_total"], 3)
        self.assertEqual(probe["parties"], 0)                         # WAL-MART keys to "WAL MART"
        line = next(x for x in probe["entities"] if x.startswith(s))
        self.assertIn("resolve:refused:rule2=jurisdiction_differs,rule3=key_on_several_sec", line)
        self.assertIn("cik:0000104169", line)
        self.assertTrue(any(x.startswith(g) for x in probe["entities"]))
        self.assertIn("GENERAL ELECTRIC", rep["probes"])
        b = rep["audit_sample"]["B"]
        self.assertEqual(len(b), 50)
        self.assertEqual([r["flags"] for r in b[:20]], [["non_us_entity"]] * 20)
        self.assertEqual(rep["audit_flagged_counts"]["B"], 25)


if __name__ == "__main__":
    unittest.main()
