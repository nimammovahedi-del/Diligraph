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
        self.assertIn(f"resolve:refused:key_on_several_sec (gleif {g})", line)
        self.assertIn("cik:0000104169", line)
        self.assertTrue(any(x.startswith(g) for x in probe["entities"]))
        self.assertIn("GENERAL ELECTRIC", rep["probes"])
        b = rep["audit_sample"]["B"]
        self.assertEqual(len(b), 50)
        self.assertEqual([r["flags"] for r in b[:20]], [["non_us_entity"]] * 20)
        self.assertEqual(rep["audit_flagged_counts"]["B"], 25)

    def test_family_checks_and_probe_chains(self):
        from entity_fixture import case, gleif as add_gleif, link, new_db
        con = new_db()
        # Union Carbide pattern: only stale links to an unrelated group -> standalone, link shown
        uc = add_gleif(con, "QE84C8O80MNLK8IFRL44", "Union Carbide Corporation", hq_state="TX", hq_city="Houston")
        pru = add_gleif(con, "5PRBRS5FEH7NREC8OR45", "Prudential Financial, Inc.", hq_state="NJ")
        link(con, uc, pru, "ultimate_parent", start="2018-06-27", confidence=0.3)
        # OxyChem pattern: current owner since 2026, records from before
        oxy = add_gleif(con, "254900BJCLE4N8FQ1991", "Occidental Chemical Corporation", hq_state="TX", hq_city="Dallas")
        brk = add_gleif(con, "5493000C01ZX7D35SD85", "Berkshire Hathaway Inc.", hq_state="NE")
        link(con, oxy, brk, "ultimate_parent", start="2026-01-02")
        for i in range(3):
            case(con, 400 + i, ["UNION CARBIDE CORPORATION"], [("PLANT", "HOUSTON", "TX", None)])
            case(con, 410 + i, ["OCCIDENTAL CHEMICAL CORPORATION"], [("PLANT", "DALLAS", "TX", None)])
        build.run_steps(con, {})
        rep = build.match_report(con)
        checks = {c["family_id"]: c for c in rep["family_checks"]}
        self.assertNotIn("df_" + pru[3:], checks)
        uc_check = checks["df_" + uc[3:]]["top_members"][0]
        self.assertEqual(uc_check["chain"], [])
        self.assertIn("Prudential Financial", uc_check["ignored_stale_links"][0])
        oxy_check = checks["df_" + brk[3:]]["top_members"][0]
        self.assertEqual(oxy_check["owned_since"], "2026-01-02")
        self.assertEqual(oxy_check["ab_records_before_owned_since"], 3)
        self.assertTrue(oxy_check["chain"][0].startswith("ultimate_parent: Occidental Chemical Corporation"))
        self.assertIn("2026-01-02..open conf 0.95 gleif_rr", oxy_check["chain"][0])
        line = next(x for x in rep["probes"]["OCCIDENTAL CHEMICAL"]["entities"] if x.startswith(oxy))
        self.assertIn("chain: ultimate_parent: Occidental Chemical Corporation", line)
        uc_line = next(x for x in rep["probes"]["UNION CARBIDE"]["entities"] if x.startswith(uc))
        self.assertIn("ignored stale: ultimate_parent", uc_line)
        flagged = [r for g in rep["audit_sample"].values() for r in g
                   if "event_predates_recorded_ownership" in r["flags"]]
        self.assertEqual(len(flagged), 3)

    def test_export_and_audit_steps(self):
        import json
        import shutil
        import tempfile

        from entity_fixture import case, gleif as add_gleif, new_db
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        con = new_db()
        self.addCleanup(con.close)
        add_gleif(con, "254900BJCLE4N8FQ1991", "Occidental Chemical Corporation", hq_state="TX", hq_city="Dallas")
        for i in range(3):
            case(con, 410 + i, ["OCCIDENTAL CHEMICAL CORPORATION"], [("PLANT", "DALLAS", "TX", None)])
        report: dict = {"started_at": "2026-12-01T06:00:00Z"}
        self.assertFalse(build.run_steps(con, report, site_dir=tmp / "site", audit_path=tmp / "audit" / "sample.json"))
        self.assertEqual(list(report["steps"]), ["resolve", "match", "families", "export", "audit"])
        self.assertEqual(report["steps"]["export"]["stats"]["page_families"], 1)
        self.assertTrue((tmp / "site" / "c" / "occidental-chemical-corporation" / "index.html").is_file())
        index = json.loads((tmp / "site" / "api" / "v1" / "index.json").read_text())
        self.assertEqual(index["built_at"], "2026-12-01T06:00:00Z")
        self.assertEqual(report["steps"]["audit"]["stats"]["rows"], 3)
        self.assertEqual(len(json.loads((tmp / "audit" / "sample.json").read_text())), 3)
        # a failing export is reported and does not stop the audit
        from unittest import mock
        with mock.patch.object(build.export, "run", side_effect=RuntimeError("too many files")):
            self.assertTrue(build.run_steps(con, report, site_dir=tmp / "site2", audit_path=tmp / "a2.json"))
        self.assertEqual(report["steps"]["export"]["error"], "too many files")
        self.assertIn("stats", report["steps"]["audit"])


class NewSourcesTests(unittest.TestCase):
    def test_collectors_url_checks_and_summary(self):
        from unittest import mock

        from diligraph.sources import leie, violations
        self.assertIs(build.COLLECTORS["leie"], leie)
        self.assertIs(build.COLLECTORS["violations"], violations)
        con = db.create()
        echo.load(con, {"cases": FIX / "echo" / "case_downloads.zip"})
        leie.load(con, {"leie": FIX / "leie" / "UPDATED.csv"})
        violations.load(con, {"violations": FIX / "violations" / "multi_agency_violators.csv"})
        summary = build.summarise(con)
        by_source = {(r["source_id"], r["record_type"]): r["n"] for r in summary["records_by_source"]}
        self.assertEqual(by_source[("hhs_oig_leie", "exclusion")], 13)
        self.assertEqual(by_source[("fastdol_cross_agency", "violation_summary")], 7)
        seen = []

        def fake_fetch(url, **kw):
            seen.append(url)
            return build.http.Response(url, 200, {}, b"<title>t</title>")
        with mock.patch.object(build.http, "fetch", side_effect=fake_fetch):
            checks = build.check_urls(con)
        self.assertEqual([c["record_id"].split(":")[0] for c in checks],
                         ["epa_echo_cases"] * 3 + ["hhs_oig_leie", "fastdol_cross_agency"])
        self.assertEqual(seen[3:], [leie.SEARCH_URL, violations.DATASET_URL])


if __name__ == "__main__":
    unittest.main()
