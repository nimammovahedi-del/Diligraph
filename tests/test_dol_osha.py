import contextlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import _dolapi, dol_osha  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "dol_osha"
KEY = "test-key-123/abc"
VIOLATIONS = json.loads((FIX / "violation_0000.json").read_text())["data"]
INSPECTIONS = json.loads((FIX / "inspection_0000.json").read_text())["data"]


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class OshaTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def manifest(self, **kw):
        m = {"mode": "filtered", "violation_mode": "filtered", "inspection_mode": "filtered",
             "floor": "2025-11-28", "pages": []}
        m.update(kw)
        path = self.tmp / "manifest.json"
        path.write_text(json.dumps(m))
        return path

    def fixture_paths(self, **kw):
        return {"manifest": self.manifest(**kw), "violation_0000.json": FIX / "violation_0000.json",
                "inspection_0000.json": FIX / "inspection_0000.json"}

    def load(self, paths=None, **kw):
        with mock.patch.object(dol_osha, "_now", return_value="2026-11-28T06:00:00Z"):
            return dol_osha.load(self.con, paths or self.fixture_paths(), **kw)


class LoadTests(OshaTestCase):
    def test_record_fields(self):
        stats = self.load()
        self.assertEqual(stats["rows_loaded"], 5)
        r = self.con.execute("SELECT * FROM record WHERE native_id = '304854094'").fetchone()
        self.assertEqual(r["record_id"], "dol_osha:304854094")
        self.assertEqual((r["record_type"], r["agency"], r["title"]), ("inspection", "OSHA", "K O PRODUCTS CO"))
        self.assertEqual((r["event_date"], r["resolved_date"], r["status"]), ("2004-06-14", "2004-06-21", None))
        self.assertEqual(r["official_url"],
                         "https://www.osha.gov/ords/imis/establishment.inspection_detail?id=304854094")
        # 3 items in the window; the deleted item (99,999) and the 2020 item (55,555) are left out
        self.assertEqual((r["amount_usd"], r["amount_kind"]), (2000.0, "penalty"))
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["citation_items"], 3)
        self.assertEqual(extra["initial_penalty_total"], 3750.0)
        self.assertEqual(extra["official_url_kind"], "inspection_detail_page")
        self.assertEqual(stats["violation_rows_deleted_flag"], 2)
        self.assertEqual(stats["violation_rows_outside_window"], 1)
        p = self.con.execute("SELECT * FROM record_party WHERE record_id = 'dol_osha:304854094'").fetchone()
        self.assertEqual((p["role"], p["name_as_written"], p["addr_street"], p["addr_city"], p["addr_state"],
                          p["addr_postal"], p["sic"], p["naics"]),
                         ("respondent", "K O PRODUCTS CO", "2225 M 139", "BENTON HARBOR", "MI", "49022", "3465", "336370"))

    def test_naics_zero_dropped(self):
        self.load()
        p = self.con.execute("SELECT naics FROM record_party WHERE record_id = 'dol_osha:15545338'").fetchone()
        self.assertIsNone(p["naics"])

    def test_persons_and_unpenalised_not_stored(self):
        stats = self.load()
        self.assertEqual(stats["persons_skipped"], {"first_name": 1})
        self.assertEqual(stats["rows_skipped"], {"no_penalty_in_fetched_violations": 1})
        self.assertNotIn("ZZTEST", everything(self.con).upper())

    def test_idempotent(self):
        self.load()
        stats = self.load()
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_unchanged"]), (0, 0, 5))

    def test_plain_mode_ignores_window(self):
        stats = self.load(self.fixture_paths(mode="plain", violation_mode="plain"))
        r = self.con.execute("SELECT amount_usd FROM record WHERE native_id = '304854094'").fetchone()
        self.assertEqual(r["amount_usd"], 57555.0)    # the 2020 item counts when no window was applied
        self.assertEqual(stats["mode"], "plain")

    def test_limit(self):
        stats = self.load(limit=2)
        self.assertEqual(stats["inspection_rows_read"], 2)


class FakeClock:
    """Stands in for _dolapi._clock / _dolapi._sleep: sleeping moves the clock."""

    def __init__(self):
        self.t = 1000.0
        self.sleeps = []

    def clock(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class FakeDol:
    """Answers like the DOL API: limit/offset, sort_by desc (nulls first), filter_object gt and
    in. ``script`` forces the status of the next calls; ``max_limit`` answers 413 above it."""

    def __init__(self, clock, *, script=(), max_limit=None, extra_violations=(), apply_filter=True):
        self.clock, self.script, self.max_limit = clock, list(script), max_limit
        self.violations = list(VIOLATIONS) + list(extra_violations)
        self.apply_filter = apply_filter
        self.calls, self.times = [], []

    def __call__(self, url, **kw):
        self.calls.append(url)
        self.times.append(self.clock.t)
        self.clock.t += 5          # each call takes 5 s
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        assert q.get("X-API-KEY") == KEY
        assert kw.get("retries") == 0
        if self.script:
            status = self.script.pop(0)
            if status != 200:
                return http.Response(url, status, {}, b'{"message": "Too Many Requests"}')
        if self.max_limit and int(q["limit"]) > self.max_limit:
            return http.Response(url, 413, {}, b"Your request exceeds the current maximum payload size of 6 MB.")
        endpoint = u.path.split("/")[-2]
        rows = self.violations if endpoint == "violation" else INSPECTIONS
        if "filter_object" in q and self.apply_filter:
            f = json.loads(q["filter_object"])
            if f["operator"] == "gt":
                rows = [r for r in rows if (r.get(f["field"]) or 0) > f["value"]]
            elif f["operator"] == "in":
                rows = [r for r in rows if r[f["field"]] in f["value"]]
        if "sort_by" in q:
            field = q["sort_by"]
            rows = sorted(rows, key=lambda r: (r.get(field) is not None, r.get(field) or "", r.get("citation_id") or ""),
                          reverse=True)
            rows = [r for r in rows if r.get(field) is None] + [r for r in rows if r.get(field) is not None]
        off, lim = int(q.get("offset", 0)), int(q.get("limit", 10))
        return http.Response(url, 200, {}, json.dumps({"data": rows[off:off + lim]}).encode())


class FetchTests(OshaTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        _dolapi.reset_pacing()
        self.addCleanup(_dolapi.reset_pacing)
        self.cache = self.tmp / "cache"

    def fetch(self, fake, budget=None, key=KEY):
        patches = [mock.patch.dict("os.environ", {"DOL_API_KEY": key, "DILIGRAPH_CACHE": str(self.cache)}),
                   mock.patch.object(http, "fetch", side_effect=fake),
                   mock.patch.object(_dolapi, "_clock", self.clock.clock),
                   mock.patch.object(_dolapi, "_sleep", self.clock.sleep),
                   mock.patch.object(dol_osha, "PENALTY_FLOOR", 500),
                   mock.patch.dict(dol_osha.VIOLATION_SPEC, {"value": 500, "limit": 4})]
        if budget is not None:
            patches.append(mock.patch.object(_dolapi, "CALL_BUDGET", budget))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            return dol_osha.fetch(self.tmp / "out")

    def manifest_of(self, paths):
        return json.loads(Path(paths["manifest"]).read_text())

    def assert_no_key(self, *dirs):
        for d in dirs:
            for f in Path(d).rglob("*"):
                if f.is_file():
                    self.assertNotIn("test-key-123", f.read_text(errors="replace"), f)

    def test_first_run_fills_store_and_loads(self):
        fake = FakeDol(self.clock)
        paths = self.fetch(fake)
        m = self.manifest_of(paths)
        self.assertEqual(m["stop_reason"], "nothing_left")
        self.assertTrue(m["cursor"]["done"])
        self.assertEqual(m["store"]["inspections"], 5)
        self.assertEqual(m["store"]["pending_inspections"], 0)
        self.assertEqual(m["store"]["not_kept"], {"person": 1})
        self.assertEqual(m["session"]["calls"], len(fake.calls))
        self.assertLessEqual(len(fake.calls), _dolapi.CALL_BUDGET)
        self.assertTrue(all("sort_by=issuance_date" in c for c in fake.calls if "/violation/" in c))
        insp_calls = [c for c in fake.calls if "/inspection/" in c]
        self.assertEqual(len(insp_calls), 1)
        self.assertEqual(Path(paths["store_inspections"]).parent, self.cache / "dol_osha")
        stats = self.load(paths)
        self.assertEqual(stats["rows_loaded"], 5)
        self.assertEqual(stats["fetch"]["stop_reason"], "nothing_left")
        self.assertEqual(stats["fetch"]["calls"], len(fake.calls))
        self.assertEqual(stats["fetch"]["oldest_date_reached"], "2020-01-01")
        r = self.con.execute("SELECT amount_usd, extra_json FROM record WHERE native_id = '304854094'").fetchone()
        self.assertEqual(r["amount_usd"], 57555.0)    # items above the floor: 01010 (2,000) and 09002 (55,555)
        self.assertEqual(json.loads(r["extra_json"])["penalty_item_floor"], 500)
        self.assert_no_key(self.cache, self.tmp / "out")
        self.assertNotIn("test-key-123", everything(self.con))
        self.assertNotIn("test-key-123", json.dumps(stats))

    def test_person_never_stored(self):
        self.fetch(FakeDol(self.clock))
        text = "".join(f.read_text() for f in (self.cache / "dol_osha").iterdir())
        self.assertNotIn("ZZTEST", text.upper().replace("NO PENALTY ZZTEST", ""))
        self.assertIn('"999000001": "person"', text)

    def test_pacing_between_calls(self):
        fake = FakeDol(self.clock)
        self.fetch(fake)
        gaps = [b - a for a, b in zip(fake.times, fake.times[1:])]
        self.assertTrue(gaps and all(g >= 30 + 5 for g in gaps), gaps)   # 30 s after the previous call ended

    def test_pacing_shared_with_whd(self):
        from diligraph.sources import dol_whd
        fake = FakeDol(self.clock)
        self.fetch(fake)
        last_end = fake.times[-1] + 5
        whd_times = []

        def whd(url, **kw):
            whd_times.append(self.clock.t)
            return http.Response(url, 200, {}, b'{"data": []}')
        with mock.patch.dict("os.environ", {"DOL_API_KEY": KEY, "DILIGRAPH_CACHE": str(self.cache)}), \
                mock.patch.object(http, "fetch", side_effect=whd), \
                mock.patch.object(_dolapi, "_clock", self.clock.clock), \
                mock.patch.object(_dolapi, "_sleep", self.clock.sleep):
            dol_whd.fetch(self.tmp / "whd")
        self.assertGreaterEqual(whd_times[0] - last_end, 30)

    def test_429_waits_and_retries_once(self):
        fake = FakeDol(self.clock, script=[429])
        paths = self.fetch(fake)
        self.assertGreaterEqual(fake.times[1] - (fake.times[0] + 5), 60)
        self.assertEqual(fake.calls[0], fake.calls[1])
        m = self.manifest_of(paths)
        self.assertEqual(m["session"]["statuses"][:2], [429, 200])
        self.assertEqual(m["stop_reason"], "nothing_left")

    def test_429_twice_stops_and_store_still_loads(self):
        self.fetch(FakeDol(self.clock))
        fake = FakeDol(self.clock, script=[429] * 20)
        paths = self.fetch(fake)
        self.assertEqual(len(fake.calls), 2)
        m = self.manifest_of(paths)
        self.assertTrue(m["stop_reason"].startswith("rate_limited"))
        stats = self.load(paths)
        self.assertEqual(stats["rows_loaded"], 5)
        self.assertTrue(stats["fetch"]["stop_reason"].startswith("rate_limited"))

    def test_429_with_empty_store_fails_without_key(self):
        with self.assertRaises(_dolapi.SourceError) as ctx:
            self.fetch(FakeDol(self.clock, script=[429] * 20))
        self.assertIn("429", str(ctx.exception))
        self.assertNotIn("test-key-123", str(ctx.exception))

    def test_cursor_resumes_across_runs(self):
        fake = FakeDol(self.clock)
        paths = self.fetch(fake, budget=2)
        m = self.manifest_of(paths)
        self.assertEqual(m["stop_reason"], "call_budget")
        self.assertEqual(m["cursor"]["offset"], 8)
        self.assertFalse(m["cursor"]["done"])
        fake2 = FakeDol(self.clock)
        paths = self.fetch(fake2, budget=3)
        offsets = [parse_qs(urlparse(c).query)["offset"][0] for c in fake2.calls if "/violation/" in c]
        self.assertEqual(offsets[0], "0")                   # head pass, stopped at known rows
        self.assertEqual(offsets[1], "8")                   # backfill resumed, not restarted
        m = self.manifest_of(paths)
        self.assertEqual(m["head"]["stop"], "reached_known_rows")

    def test_head_pass_picks_up_new_rows(self):
        self.fetch(FakeDol(self.clock))
        new = dict(VIOLATIONS[0], citation_id="03001", issuance_date="2026-11-20T00:00:00", initial_penalty=9000.0,
                   current_penalty=9000.0)
        fake = FakeDol(self.clock, extra_violations=[new])
        paths = self.fetch(fake)
        self.assertEqual(len([c for c in fake.calls if "/violation/" in c]), 1)
        stats = self.load(paths)
        r = self.con.execute("SELECT amount_usd FROM record WHERE native_id = '304854094'").fetchone()
        self.assertEqual(r["amount_usd"], 57555.0 + 9000.0)
        self.assertEqual(stats["rows_loaded"], 5)

    def test_store_loads_without_fetch(self):
        self.fetch(FakeDol(self.clock))
        fake = FakeDol(self.clock)
        paths = self.fetch(fake, key="")
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.manifest_of(paths)["stop_reason"], "missing_key")
        self.assertEqual(self.load(paths)["rows_loaded"], 5)

    def test_413_halves_limit(self):
        fake = FakeDol(self.clock, max_limit=2)
        with mock.patch.object(_dolapi, "MIN_LIMIT", 2):
            paths = self.fetch(fake)
        limits = [parse_qs(urlparse(c).query)["limit"][0] for c in fake.calls if "/violation/" in c]
        self.assertEqual(limits[:2], ["4", "2"])
        m = self.manifest_of(paths)
        self.assertEqual(m["cursor"]["limit"], 2)
        self.assertIn(413, m["session"]["statuses"])

    def test_inspection_batch_url_under_limit(self):
        batch = dol_osha._batch(list(range(300000000, 300002000)), KEY)
        self.assertGreater(len(batch), 100)
        url = _dolapi.public_url("OSHA", "inspection", dol_osha._inspection_params(batch))
        self.assertLessEqual(len(url) + len("&X-API-KEY=") + len(KEY) + 4, _dolapi.MAX_URL_CHARS)

    def test_missing_inspection_is_not_asked_again(self):
        ghost = dict(VIOLATIONS[0], activity_nr=777000001, citation_id="01001", initial_penalty=5000.0)
        paths = self.fetch(FakeDol(self.clock, extra_violations=[ghost]))
        self.assertEqual(self.manifest_of(paths)["store"]["not_kept"], {"person": 1, "not_in_inspection_table": 1})
        fake = FakeDol(self.clock, extra_violations=[ghost])
        self.fetch(fake)
        self.assertFalse([c for c in fake.calls if "/inspection/" in c])

    def test_filter_ignored_is_not_stored(self):
        paths = self.fetch(FakeDol(self.clock, apply_filter=False))
        m = self.manifest_of(paths)
        self.assertEqual((m["stop_reason"], m["backfill"]["stop"]), ("errors", "filter_not_applied"))
        self.assertEqual((m["cursor"]["offset"], m["store"]["violation_inspections"]), (0, 0))

    def test_not_in_build_cache(self):
        from diligraph import build      # the build must not skip these for 20 hours: they keep their own store
        self.assertFalse({"dol_osha", "dol_whd"} & build.CACHED_COLLECTORS)

    def test_missing_key(self):
        with mock.patch.dict("os.environ", {"DOL_API_KEY": "", "DILIGRAPH_CACHE": str(self.cache)}):
            with self.assertRaises(_dolapi.MissingKeyError) as ctx:
                dol_osha.fetch(self.tmp)
        self.assertIn("DOL_API_KEY", str(ctx.exception))

    def test_exception_never_carries_key(self):
        def boom(url, **kw):
            raise ValueError("bad url " + url)
        with self.assertRaises(_dolapi.SourceError) as ctx:
            self.fetch(boom)
        self.assertNotIn("test-key-123", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assert_no_key(self.cache, self.tmp / "out")


class PersonTests(unittest.TestCase):
    def test_person_reason(self):
        for name in ("JOHN SMITH", "Israel Garza", "SMITH, JOHN A.", "John Smith d/b/a Smith Roofing",
                     "Estate of Mary Jones", "Smith, individually", "YONG C LEE"):
            self.assertIsNotNone(_dolapi.person_reason(name), name)
        for name in ("K O PRODUCTS CO", "WAUBEKA MILL INC", "Dragon Dynasty Oriental Mart", "Quiznos",
                     "Smith & Wesson", "Healthcare Services Group, Inc."):
            self.assertIsNone(_dolapi.person_reason(name), name)


if __name__ == "__main__":
    unittest.main()
