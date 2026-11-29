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
from diligraph.sources import _dolapi, dol_whd  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "dol_whd"
KEY = "whd-secret-987"
ROWS = json.loads((FIX / "enforcement_0000.json").read_text())["data"]


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class WhdTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def paths(self, **kw):
        m = {"mode": "plain", "floor": "2024-11-28", "pages": []}
        m.update(kw)
        path = self.tmp / "manifest.json"
        path.write_text(json.dumps(m))
        return {"manifest": path, "enforcement_0000.json": FIX / "enforcement_0000.json"}

    def load(self, paths=None, **kw):
        with mock.patch.object(dol_whd, "_now", return_value="2026-11-28T06:00:00Z"):
            return dol_whd.load(self.con, paths or self.paths(), **kw)


class LoadTests(WhdTestCase):
    def test_record_fields(self):
        stats = self.load()
        self.assertEqual(stats["rows_read"], 20)
        r = self.con.execute("SELECT * FROM record WHERE native_id = '1442957'").fetchone()
        self.assertEqual(r["record_id"], "dol_whd:1442957")
        self.assertEqual((r["record_type"], r["agency"], r["title"], r["name_as_written"]),
                         ("compliance_action", "WHD", "Weaver Market", "Weaver Markets, Inc."))
        self.assertEqual((r["amount_usd"], r["amount_kind"], r["status"]), (990.0, "penalty", None))
        self.assertEqual(r["event_date"], "2006-06-30")
        self.assertEqual(r["official_url"], "https://www.dol.gov/agencies/whd/data")
        extra = json.loads(r["extra_json"])
        self.assertEqual((extra["official_url_kind"], extra["event_date_basis"]), ("dataset_page", "findings_end_date"))
        self.assertEqual(extra["trade_name"], "Weaver Market")

    def test_back_wages_are_not_amount(self):
        self.load()
        r = self.con.execute("SELECT * FROM record WHERE native_id = '1460300'").fetchone()
        self.assertIsNone(r["amount_usd"])
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["back_wages_agreed_usd"], 12136.0)
        self.assertEqual(extra["amounts_by_act"], {"flsa_bw_atp_amt": 12136.0, "flsa_ot_bw_atp_amt": 12136.0})
        p = self.con.execute("SELECT * FROM record_party WHERE record_id = 'dol_whd:1460300'").fetchone()
        self.assertEqual((p["name_as_written"], p["addr_street"], p["addr_city"], p["addr_state"], p["addr_postal"],
                          p["naics"]),
                         ("Central Avenue Bakery, Inc.", "679 Central Avenue", "Pawtucket", "RI", "02861", "311811"))

    def test_cases_without_money_skipped(self):
        stats = self.load()
        self.assertEqual(stats["rows_skipped"]["no_back_wages_or_penalty"], 10)
        self.assertIsNone(self.con.execute("SELECT 1 FROM record WHERE native_id = '1428484'").fetchone())

    def test_persons_never_stored(self):
        stats = self.load()
        self.assertGreaterEqual(sum(stats["persons_skipped"].values()), 3)
        text = everything(self.con).upper()
        self.assertNotIn("ZZTEST", text)
        self.assertNotIn("CBC CO", text)       # sole proprietor "John Zztest d/b/a CBC Company"

    def test_window_applied_in_filtered_mode(self):
        stats = self.load(self.paths(mode="filtered", floor="2007-01-01"))
        self.assertGreater(stats["rows_skipped"]["outside_window"], 0)
        dates = [r[0] for r in self.con.execute("SELECT event_date FROM record")]
        self.assertTrue(dates and all(d > "2007-01-01" for d in dates))

    def test_idempotent(self):
        self.load()
        stats = self.load()
        self.assertEqual(stats["records_inserted"] + stats["records_updated"], 0)


class FakeClock:
    def __init__(self):
        self.t = 5000.0

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FetchTests(WhdTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        _dolapi.reset_pacing()
        self.addCleanup(_dolapi.reset_pacing)
        self.cache = self.tmp / "cache"
        self.calls, self.times = [], []

    def fake(self, script=(), rows=None):
        script = list(script)
        rows_all = ROWS if rows is None else rows

        def answer(url, **kw):
            self.calls.append(url)
            self.times.append(self.clock.t)
            self.clock.t += 5
            q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
            self.assertEqual(q["X-API-KEY"], KEY)
            if script:
                status = script.pop(0)
                if status != 200:
                    return http.Response(url, status, {}, b'{"message": "error"}')
            f = json.loads(q["filter_object"])
            rows = [r for r in rows_all if (r.get(f["field"]) or 0) > f["value"]]
            rows.sort(key=lambda r: r.get(q["sort_by"]) or "9999", reverse=True)
            off, lim = int(q["offset"]), int(q["limit"])
            return http.Response(url, 200, {}, json.dumps({"data": rows[off:off + lim]}).encode())
        return answer

    def fetch(self, fake, budget=None, key=KEY):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict("os.environ", {"DOL_API_KEY": key, "DILIGRAPH_CACHE": str(self.cache)}))
            stack.enter_context(mock.patch.object(http, "fetch", side_effect=fake))
            stack.enter_context(mock.patch.object(_dolapi, "_clock", self.clock.clock))
            stack.enter_context(mock.patch.object(_dolapi, "_sleep", self.clock.sleep))
            stack.enter_context(mock.patch.dict(dol_whd.QUERIES["cmp"], {"limit": 2}))
            stack.enter_context(mock.patch.dict(dol_whd.QUERIES["bw"], {"limit": 2, "value": 10000}))
            if budget is not None:
                stack.enter_context(mock.patch.object(_dolapi, "CALL_BUDGET", budget))
            return dol_whd.fetch(self.tmp / "out")

    def stored(self):
        return [json.loads(line) for line in (self.cache / "dol_whd" / "cases.jsonl").read_text().splitlines()]

    def test_both_queries_fill_store_and_load(self):
        paths = self.fetch(self.fake())
        m = json.loads(paths["manifest"].read_text())
        self.assertEqual(m["stop_reason"], "nothing_left")
        self.assertTrue(all(c["done"] for c in m["cursors"].values()))
        ids = sorted(c["case_id"] for c in self.stored())
        self.assertEqual(ids, [1442957, 1460300, 1475069])      # persons (and "Sweetness Sweets") left out
        self.assertEqual(m["skipped_at_fetch"]["persons"], 4)
        self.assertTrue(all('"bw_atp_amt": 0.0' not in line for line in
                            (self.cache / "dol_whd" / "cases.jsonl").read_text().splitlines()))
        self.assertTrue(any("cmp_assd" in c and "sort_by=findings_end_date" in c and "sort=desc" in c
                            for c in self.calls))
        gaps = [b - a for a, b in zip(self.times, self.times[1:])]
        self.assertTrue(all(g >= 35 for g in gaps), gaps)
        stats = self.load(paths)
        self.assertEqual(stats["rows_loaded"], 3)
        self.assertEqual(stats["fetch"]["store"], {"cases": 3})
        self.assertEqual(stats["fetch"]["oldest_date_reached"], {"cmp": "2006-06-30", "bw": "2006-11-18"})
        r = self.con.execute("SELECT * FROM record WHERE native_id = '1442957'").fetchone()
        self.assertEqual((r["record_id"], r["amount_usd"], r["title"]), ("dol_whd:1442957", 990.0, "Weaver Market"))
        text = everything(self.con).upper() + (self.cache / "dol_whd" / "cases.jsonl").read_text().upper()
        self.assertNotIn("ZZTEST", text)
        self.assertNotIn("CBC CO", text)
        for f in list(self.cache.rglob("*")) + list((self.tmp / "out").rglob("*")):
            if f.is_file():
                self.assertNotIn(KEY, f.read_text())
        self.assertNotIn(KEY, json.dumps(stats))

    def test_duplicates_across_queries(self):
        both = [dict(ROWS[13], bw_atp_amt=99999.0)]      # Weaver: penalty and large back wages
        self.fetch(self.fake(rows=both))
        self.assertEqual([c["case_id"] for c in self.stored()], [1442957])

    def test_cursor_resumes_across_runs(self):
        companies = [dict(r, cmp_assd=100.0, bw_atp_amt=20000.0) for r in ROWS
                     if not any(_dolapi.person_reason(r[c] or "") for c in ("legal_name", "trade_nm") if r[c])]
        paths = self.fetch(self.fake(rows=companies), budget=2)
        m = json.loads(paths["manifest"].read_text())
        self.assertEqual((m["stop_reason"], m["cursors"]["cmp"]["offset"], m["cursors"]["bw"]["offset"]),
                         ("call_budget", 2, 2))
        self.calls.clear()
        paths = self.fetch(self.fake(rows=companies), budget=4)
        offsets = [(json.loads(parse_qs(urlparse(c).query)["filter_object"][0])["field"],
                    parse_qs(urlparse(c).query)["offset"][0]) for c in self.calls]
        self.assertEqual(offsets, [("cmp_assd", "0"), ("bw_atp_amt", "0"), ("cmp_assd", "2"), ("bw_atp_amt", "2")])
        m = json.loads(paths["manifest"].read_text())
        self.assertEqual(m["head"]["cmp"]["stop"], "reached_known_rows")
        self.assertEqual(m["cursors"]["cmp"]["offset"], 4)

    def test_429_twice_stops_and_store_loads(self):
        self.fetch(self.fake())
        self.calls.clear()
        self.times.clear()
        paths = self.fetch(self.fake(script=[429, 429, 200]))
        self.assertEqual(len(self.calls), 2)
        self.assertGreaterEqual(self.times[1] - self.times[0] - 5, 60)
        m = json.loads(paths["manifest"].read_text())
        self.assertTrue(m["stop_reason"].startswith("rate_limited"))
        self.assertEqual(self.load(paths)["rows_loaded"], 3)

    def test_502_retried_once_then_query_stops(self):
        paths = self.fetch(self.fake(script=[502, 502]))
        m = json.loads(paths["manifest"].read_text())
        self.assertEqual(m["session"]["statuses"][:2], [502, 502])
        self.assertEqual(m["backfill"]["cmp"]["stop"], "http_502")
        self.assertTrue(m["cursors"]["bw"]["done"])     # the other query went on

    def test_store_loads_without_fetch(self):
        self.fetch(self.fake())
        self.calls.clear()
        paths = self.fetch(self.fake(), key="")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.load(paths)["rows_loaded"], 3)

    def test_key_in_body_is_scrubbed(self):
        def fake(url, **kw):
            return http.Response(url, 200, {}, json.dumps({"data": [dict(ROWS[13], trade_nm="Weaver " + KEY)]}).encode())
        paths = self.fetch(fake)
        self.assertNotIn(KEY, (self.cache / "dol_whd" / "cases.jsonl").read_text())
        self.assertNotIn(KEY, paths["manifest"].read_text())

    def test_missing_key(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(_dolapi.MissingKeyError):
                dol_whd.fetch(self.tmp)


if __name__ == "__main__":
    unittest.main()
