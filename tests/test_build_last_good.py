"""The build's last good copy of each optional source (build._collect)."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

from diligraph import build  # noqa: E402


class FakeSource:
    """fetch writes ``data/list.json`` and ``manifest.json`` (which names it, read relative to
    itself like cfpb_enforcement does); load reports ``records_loaded`` = the list length."""

    def __init__(self):
        self.records = ["a", "b", "c", "d"]
        self.fetch_error = None
        self.load_error = None
        self.fetches = 0
        self.loaded = []

    def fetch(self, tmp_dir):
        self.fetches += 1
        if self.fetch_error:
            raise self.fetch_error
        tmp_dir = Path(tmp_dir)
        (tmp_dir / "data").mkdir(parents=True, exist_ok=True)
        (tmp_dir / "data" / "list.json").write_text(json.dumps(self.records))
        (tmp_dir / "manifest.json").write_text(json.dumps({"list": "data/list.json"}))
        return {"manifest": tmp_dir / "manifest.json"}

    def load(self, con, paths):
        if self.load_error:
            raise self.load_error
        mpath = Path(paths["manifest"])
        records = json.loads((mpath.parent / json.loads(mpath.read_text())["list"]).read_text())
        self.loaded.append(records)
        return {"records_loaded": len(records)}


class LastGoodCopyTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cache = self.dir / "cache"
        self.src = FakeSource()
        for patcher in (mock.patch.dict(os.environ),
                        mock.patch.dict(build.COLLECTORS, {"fake": self.src}),
                        mock.patch.object(build, "OPTIONAL_COLLECTORS", build.OPTIONAL_COLLECTORS | {"fake"})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.runs = 0

    def run_build(self, cache=True):
        self.runs += 1
        report = self.dir / f"report{self.runs}.json"
        tmp = self.dir / f"tmp{self.runs}"   # a fresh fetch directory each build, as on the runner
        argv = ["--db", str(self.dir / "db.sqlite"), "--report", str(report), "--tmp", str(tmp),
                "--only", "fake", "--no-steps"] + (["--cache", str(self.cache)] if cache else [])
        with contextlib.redirect_stderr(io.StringIO()):
            code = build.main(argv)
        return code, json.loads(report.read_text())

    def test_success_stores_a_copy_with_file_names_kept(self):
        code, report = self.run_build()
        self.assertEqual(code, 0)
        entry = report["collectors"]["fake"]
        self.assertTrue(entry["last_good"]["saved"])
        self.assertNotIn("from_cache", entry)
        index = json.loads((self.cache / "fake" / "index.json").read_text())
        self.assertEqual(index["records_loaded"], 4)
        self.assertEqual(index["files"], {"manifest": "files/manifest.json"})
        self.assertTrue((self.cache / "fake" / "files" / "data" / "list.json").is_file())
        self.assertEqual(report["cache_copies"]["fake"], entry["last_good"]["bytes"])
        self.assertEqual(report["cache_bytes"], build._tree_bytes(self.cache))

    def test_failed_fetch_loads_the_stale_copy(self):
        self.run_build()
        self.src.fetch_error = ConnectionRefusedError("[Errno 111] Connection refused")
        code, report = self.run_build()
        self.assertEqual(code, 0)
        entry = report["collectors"]["fake"]
        self.assertEqual(entry["from_cache"], "stale")
        self.assertIn("Connection refused", entry["fetch_error"])
        self.assertEqual(entry["failed_step"], "fetch")
        self.assertIsInstance(entry["cache_age_hours"], float)
        self.assertNotIn("error", entry)
        self.assertEqual(entry["stats"]["records_loaded"], 4)
        self.assertEqual(self.src.loaded[-1], ["a", "b", "c", "d"])

    def test_stale_copy_of_any_age(self):
        self.run_build()
        index_path = self.cache / "fake" / "index.json"
        index = json.loads(index_path.read_text())
        index["saved_at"] = time.time() - 30 * 24 * 3600
        index_path.write_text(json.dumps(index))
        self.src.fetch_error = OSError("refused")
        _, report = self.run_build()
        entry = report["collectors"]["fake"]
        self.assertEqual(entry["from_cache"], "stale")
        self.assertGreater(entry["cache_age_hours"], 700)

    def test_failed_load_of_fresh_files_loads_the_stale_copy(self):
        self.run_build()
        self.src.records = ["x"] * 10
        self.src.load_error = ValueError("layout changed")
        real_load = FakeSource.load

        def load_once_bad(con, paths):   # the fresh files fail, the stored copy loads
            if self.src.load_error:
                err, self.src.load_error = self.src.load_error, None
                raise err
            return real_load(self.src, con, paths)

        with mock.patch.object(self.src, "load", side_effect=load_once_bad):
            _, report = self.run_build()
        entry = report["collectors"]["fake"]
        self.assertEqual((entry["from_cache"], entry["failed_step"]), ("stale", "load"))
        self.assertIn("layout changed", entry["fetch_error"])
        self.assertEqual(self.src.loaded[-1], ["a", "b", "c", "d"])

    def test_no_copy_reports_the_error_as_before(self):
        self.src.fetch_error = ConnectionRefusedError("Connection refused")
        code, report = self.run_build()
        self.assertEqual(code, 0)
        entry = report["collectors"]["fake"]
        self.assertTrue(entry["optional"])
        self.assertIn("Connection refused", entry["error"])
        self.assertNotIn("from_cache", entry)
        self.assertNotIn("failed_step", entry)

    def test_without_cache_nothing_is_kept(self):
        _, report = self.run_build(cache=False)
        self.assertNotIn("last_good", report["collectors"]["fake"])
        self.assertNotIn("cache_bytes", report)
        self.assertFalse(self.cache.exists())

    def test_oversize_copy_is_skipped(self):
        with mock.patch.object(build, "LAST_GOOD_MAX_BYTES", 10):
            _, report = self.run_build()
        entry = report["collectors"]["fake"]
        self.assertFalse(entry["last_good"]["saved"])
        self.assertGreater(entry["last_good"]["bytes"], 10)
        self.assertIn("over 10 bytes", entry["last_good"]["reason"])
        self.assertFalse((self.cache / "fake").exists())

    def test_a_much_smaller_result_keeps_the_larger_copy(self):
        self.src.records = [str(n) for n in range(100)]
        self.run_build()
        saved_at = json.loads((self.cache / "fake" / "index.json").read_text())["saved_at"]
        self.src.records = [str(n) for n in range(12)]
        _, report = self.run_build()
        entry = report["collectors"]["fake"]
        self.assertEqual(entry["from_cache"], "kept_larger")
        self.assertEqual((entry["records_loaded_new"], entry["records_loaded_kept"]), (12, 100))
        self.assertEqual(entry["stats"]["records_loaded"], 100)
        self.assertEqual(len(self.src.loaded[-1]), 100)              # the old copy was loaded last
        index = json.loads((self.cache / "fake" / "index.json").read_text())
        self.assertEqual((index["records_loaded"], index["saved_at"]), (100, saved_at))
        # half or more replaces it
        self.src.records = [str(n) for n in range(50)]
        _, report = self.run_build()
        self.assertNotIn("from_cache", report["collectors"]["fake"])
        self.assertEqual(json.loads((self.cache / "fake" / "index.json").read_text())["records_loaded"], 50)

    def test_own_store_collectors_are_left_alone(self):
        with mock.patch.object(build, "OWN_STORE_COLLECTORS", build.OWN_STORE_COLLECTORS | {"fake"}):
            store = self.cache / "fake"
            store.mkdir(parents=True)
            (store / "state.json").write_text('{"next_offset": 40}')
            _, report = self.run_build()
            self.assertNotIn("last_good", report["collectors"]["fake"])
            self.assertEqual(sorted(p.name for p in store.iterdir()), ["state.json"])
            self.src.fetch_error = OSError("refused")
            _, report = self.run_build()
            self.assertIn("refused", report["collectors"]["fake"]["error"])
            self.assertEqual((store / "state.json").read_text(), '{"next_offset": 40}')

    def test_own_store_list_matches_the_sources(self):
        sources = ROOT / "pipeline" / "diligraph" / "sources"
        own = set()
        for name, module in build.COLLECTORS.items():
            if name == "fake":
                continue
            text = (sources / f"{module.__name__.rsplit('.', 1)[1]}.py").read_text()
            if any(s in text for s in ("store_dir(", "ENV_CACHE", "_pagestore.")):
                own.add(name)
        self.assertEqual(own, set(build.OWN_STORE_COLLECTORS))
        self.assertTrue(build.OWN_STORE_COLLECTORS <= build.OPTIONAL_COLLECTORS)
        self.assertFalse(build.OWN_STORE_COLLECTORS & build.CACHED_COLLECTORS)
        for name in ("occ_enforcement", "fincen_enforcement", "aftermath", "form5500"):
            self.assertTrue(build._keeps_last_good(name), name)
        for name in ("sam_exclusions", "doj_press", "dol_osha", "echo", "edgar", "doj_corporate_crime"):
            self.assertFalse(build._keeps_last_good(name), name)


class CachedCollectorsTests(LastGoodCopyTests.__base__):
    """CACHED_COLLECTORS keep their 20-hour fresh shortcut and numbered copy, unchanged."""

    def setUp(self):
        LastGoodCopyTests.setUp(self)
        patcher = mock.patch.object(build, "CACHED_COLLECTORS", build.CACHED_COLLECTORS | {"fake"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.src.fetch = mock.Mock(side_effect=self.fetch_files)
        self.fetch_error = None

    run_build = LastGoodCopyTests.run_build

    def fetch_files(self, tmp_dir):
        if self.fetch_error:
            raise self.fetch_error
        tmp_dir = Path(tmp_dir)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        (tmp_dir / "list.json").write_text(json.dumps(["a", "b"]))
        (tmp_dir / "manifest.json").write_text(json.dumps({"list": "list.json"}))
        return {"list": tmp_dir / "list.json", "manifest": tmp_dir / "manifest.json"}

    def test_fresh_shortcut_and_failure_fallback(self):
        # the numbered copy cannot follow a manifest; load the list key directly
        self.src.load = mock.Mock(return_value={"records_loaded": 2})
        _, report = self.run_build()
        entry = report["collectors"]["fake"]
        self.assertNotIn("from_cache", entry)
        self.assertNotIn("last_good", entry)
        index = json.loads((self.cache / "fake" / "index.json").read_text())
        self.assertEqual(index["files"], {"list": "0000.json", "manifest": "0001.json"})
        self.assertNotIn("records_loaded", index)

        _, report = self.run_build()                       # younger than CACHE_FRESH_HOURS: no request
        self.assertEqual(report["collectors"]["fake"]["from_cache"], "fresh")
        self.assertEqual(self.src.fetch.call_count, 1)

        index["saved_at"] = time.time() - (build.CACHE_FRESH_HOURS + 1) * 3600
        (self.cache / "fake" / "index.json").write_text(json.dumps(index))
        self.fetch_error = OSError("429 Too Many Requests")
        _, report = self.run_build()
        entry = report["collectors"]["fake"]
        self.assertEqual(self.src.fetch.call_count, 2)
        self.assertEqual(entry["from_cache"], "after_failure")
        self.assertIn("429", entry["fetch_error"])
        self.assertNotIn("error", entry)

        # a much smaller result still replaces the copy (the kept_larger rule is not theirs)
        self.fetch_error = None
        self.src.load = mock.Mock(return_value={"records_loaded": 0})
        _, report = self.run_build()
        self.assertNotIn("from_cache", report["collectors"]["fake"])
        self.assertGreater(json.loads((self.cache / "fake" / "index.json").read_text())["saved_at"],
                           index["saved_at"])


if __name__ == "__main__":
    unittest.main()
