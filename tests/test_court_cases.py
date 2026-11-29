import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import build as build_mod, db, http  # noqa: E402
from diligraph.sources import court_cases as cc  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "court_cases"
PAGES = {"page_0000": FIX / "page_a.json", "page_0001": FIX / "page_b.json"}
PERSONS = ("Quintus", "Marlow", "MARLOW", "Petra", "QUILL", "Quill", "Hollinby", "555-010")
TOKEN = "tok3n" + "Abc123xyz789secretvalue"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


def results(name):
    return json.loads((FIX / name).read_text())["results"]


def new_stats():
    return {"skipped": {}, "persons_skipped": 0, "government_skipped": 0}


class NamesTest(unittest.TestCase):
    def test_address_and_contact_cut_away(self):
        raw = ("Tesk Technologies Inc. 100 Example Street, 4th Floor, Springfield, ZZ 00000 "
               "(Quintus MARLOW Quill; +1 555-010- 0199)")
        self.assertEqual(cc.clean_name(raw), "Tesk Technologies Inc.")
        self.assertEqual(cc.clean_name("Tesk, Inc One Tesk Park Way, Springfield, ZZ 00000; 555-010-0199"), "Tesk, Inc")
        self.assertEqual(cc.clean_name("Acme Corp 555-010-0199"), "Acme Corp")
        self.assertEqual(cc.clean_name("Acme Inc., et al."), "Acme Inc.")
        self.assertEqual(cc.clean_name("2232 Sunrise HWY Auto LLC"), "2232 Sunrise HWY Auto LLC")

    def test_contact_details_dropped(self):
        mail = "qm" + chr(64) + "example.invalid"
        self.assertIsNone(cc.clean_name(f"Acme Holdings {mail}"))
        self.assertIsNone(cc.clean_name("Acme Holdings call 555-010-0199"))
        self.assertIsNone(cc.clean_name("www.acme-holdings.example"))
        st = new_stats()
        item = dict(results("page_a.json")[6], caseName=f"United States v. Acme Holdings {mail}", party=[])
        self.assertIsNone(cc.prepare(item, st))

    def test_plaintiffs(self):
        self.assertEqual(cc.plaintiff_agency("United States of America"), "DOJ")
        self.assertEqual(cc.plaintiff_agency("USA"), "DOJ")
        self.assertEqual(cc.plaintiff_agency("U.S. Securities and Exchange Commission"), "SEC")
        self.assertEqual(cc.plaintiff_agency("UNITED STATES SECURITIES AND EXCHANGE COMMISSION"), "SEC")
        self.assertEqual(cc.plaintiff_agency("Consumer Financial Protection Bureau"), "CFPB")
        self.assertEqual(cc.plaintiff_agency("Commodity Futures Trading Commission"), "CFTC")
        self.assertEqual(cc.plaintiff_agency("Equal Employment Opportunity Commission"), "EEOC")
        self.assertIsNone(cc.plaintiff_agency("AMBERSLEY BANK"))
        self.assertIsNone(cc.plaintiff_agency("State of Texas"))


class PrepareTest(unittest.TestCase):
    def prep(self, item):
        st = new_stats()
        return cc.prepare(item, st), st

    def test_docket_type_filter(self):
        a = results("page_a.json")
        for i, why in ((5, "docket_type_mj"), (11, "docket_type_po")):
            row, st = self.prep(a[i])
            self.assertIsNone(row)
            self.assertEqual(st["skipped"], {why: 1})
        row, st = self.prep(results("page_b.json")[1])
        self.assertEqual(st["skipped"], {"docket_type_mc": 1})
        row, st = self.prep(dict(a[0], docketNumber="2:08-sw-00189"))
        self.assertEqual(st["skipped"], {"docket_type_sw": 1})
        row, st = self.prep(dict(a[0], docketNumber="26-01383"))
        self.assertEqual(st["skipped"], {"docket_type_other": 1})

    def test_skips(self):
        a = results("page_a.json")
        for i, why in ((4, "defendant_no_organisation_word"), (7, "sealed"), (8, "plaintiff_not_agency"),
                       (9, "in_rem"), (10, "relator_or_miller_act"), (13, "criminal_closed_on_filing_day")):
            row, st = self.prep(a[i])
            self.assertIsNone(row, why)
            self.assertEqual(st["skipped"], {why: 1})
        row, st = self.prep(results("page_b.json")[0])                 # SEC v. Hollinby
        self.assertIsNone(row)
        self.assertEqual(st["persons_skipped"], 1)

    def test_trimmed_defendant(self):
        row, _ = self.prep(results("page_a.json")[6])
        self.assertEqual(row["defendant"], "Tesk Technologies Inc.")
        self.assertEqual(row["caseName"], "United States v. Tesk Technologies Inc.")
        self.assertEqual(row["party"], ["Tesk Technologies Inc."])
        text = json.dumps(row)
        for bit in PERSONS + ("Example Street", "00000"):
            self.assertNotIn(bit, text)

    def test_party_list_extends_case_name(self):
        row, _ = self.prep(results("page_b.json")[4])
        self.assertEqual(row["defendant"], "Norland Ridge Partners, LLC")
        self.assertEqual(row["caseName"], "Securities and Exchange Commission v. Norland Ridge")

    def test_dotted_legal_form(self):
        row, _ = self.prep(results("page_b.json")[3])
        self.assertEqual(row["defendant"], "Cvet Topco, L.P.")
        self.assertEqual(row["agency"], "FTC")

    def test_prepared_rows_prepare_the_same(self):
        for name in ("page_a.json", "page_b.json"):
            for item in results(name):
                row = cc.prepare(item)
                if row is not None:
                    self.assertEqual(cc.prepare(row), row)
                    self.assertTrue(all(cc._strictnames.org_reason(cc._DOTTED.sub(
                        lambda m: m.group(1).replace(".", ""), p)) is None for p in row["party"]))


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=PAGES, **kw):
        with mock.patch.object(cc, "_now", return_value="2026-11-29T06:00:00Z"):
            return cc.load(self.con, paths, **kw)

    def test_load(self):
        st = self.load()
        self.assertEqual(st["rows_read"], 21)
        self.assertEqual(st["records_loaded"], 8)
        self.assertEqual(st["duplicate_docket_ids"], 1)
        self.assertEqual(st["duplicate_dockets_same_case"], 1)
        self.assertEqual(st["records_by_type"], {"court_case_criminal": 2, "court_case_civil": 6})
        self.assertEqual(st["records_by_agency"], {"DOJ": 4, "SEC": 2, "FTC": 1, "EEOC": 1})
        rec = self.con.execute("SELECT * FROM record WHERE record_id = ?",
                               ("court_cases:moed:4:26-cr-00521",)).fetchone()
        self.assertEqual(rec["title"], "United States v. Ambersley Widgets, Inc. (E.D. Mo., No. 4:26-cr-00521)")
        self.assertEqual(rec["record_type"], "court_case_criminal")
        self.assertEqual(rec["agency"], "DOJ")
        self.assertEqual(rec["status"], "open")
        self.assertEqual(rec["event_date"], "2026-10-28")
        self.assertIsNone(rec["amount_usd"])
        self.assertEqual(rec["summary"], cc.CASE_NOTE)
        self.assertTrue(rec["official_url"].startswith("https://www.courtlistener.com/docket/9001/"))
        extra = json.loads(rec["extra_json"])
        self.assertEqual(extra["docket_ids"], [9001, 9002])
        self.assertTrue(extra["defendant_in_party_list"])
        closed = self.con.execute("SELECT status, resolved_date FROM record WHERE native_id = 'njd:3:26-cv-15085'").fetchone()
        self.assertEqual(tuple(closed), ("closed", "2026-11-25"))
        parties = {(p["name_as_written"], p["role"]) for p in self.con.execute("SELECT * FROM record_party")}
        self.assertEqual(parties, {
            ("Ambersley Widgets, Inc.", "defendant"), ("ORRVALE HEALTH CARE LLC", "defendant"),
            ("Tesk Technologies Inc.", "defendant"), ("KELLAN CHEMICAL CORPORATION", "defendant"),
            ("BRINDLE CAPITAL MANAGEMENT LLC", "defendant"), ("Cvet Topco, L.P.", "defendant"),
            ("Norland Ridge Partners, LLC", "defendant"), ("Fenwick Logistics, Inc.", "defendant")})
        dump = everything(self.con)
        for bit in PERSONS + ("Example Street", "SEALED", "APPROXIMATELY", "Destry"):
            self.assertNotIn(bit, dump)

    def test_idempotent(self):
        self.load()
        st = self.load()
        self.assertEqual(st["records_unchanged"], 8)
        self.assertEqual(st["records_withdrawn"], 0)

    def test_limit(self):
        st = self.load(limit=2)
        self.assertEqual(st["rows_read"], 2)
        self.assertEqual(st["records_loaded"], 1)


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = self.tmp / "cache"
        for name, value in (("_sleep", lambda s: None), ("QUERIES", (("sec", "SEC", "q-sec"), ("ftc", "FTC", "q-ftc")))):
            p = mock.patch.object(cc, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.calls = []

    def env(self, token=TOKEN):
        values = {cc.ENV_CACHE: str(self.store)}
        if token:
            values[cc.TOKEN_ENV] = token
        p = mock.patch.dict(os.environ, values)
        p.start()
        self.addCleanup(p.stop)
        if not token:
            os.environ.pop(cc.TOKEN_ENV, None)

    def page(self, rows, nxt=None):
        return json.dumps({"count": 99, "next": nxt, "results": rows}).encode()

    def rows(self, start, day, n=2):
        """Company cases filed on ``day`` (ISO), docket ids from ``start``."""
        base = results("page_b.json")[5]
        return [dict(base, docket_id=start + i, docketNumber=f"2:26-cv-{start + i:05d}",
                     docket_absolute_url=f"/docket/{start + i}/x/", dateFiled=day) for i in range(n)]

    def fake(self, answers):
        def fetch(url, **kw):
            self.calls.append((url, kw))
            ans = answers(url, len(self.calls))
            if isinstance(ans, int):
                return http.Response(url, ans, {}, b'{"detail": "Request was throttled."}')
            return http.Response(url, 200, {}, ans)
        return mock.patch.object(http, "fetch", side_effect=fetch)

    def test_store_and_cursors_across_two_builds(self):
        self.env()

        def first(url, n):
            if "filed_before" not in url:
                return self.page(self.rows(n * 100, "2026-11-20"))
            if "filed_before=11%2F21%2F2026" in url:
                return self.page(self.rows(n * 100, "2026-10-01"))
            return self.page([])                              # reached the start
        with mock.patch.object(cc, "MAX_REQUESTS", 4), self.fake(first):
            paths = cc.fetch(self.tmp / "a")
        state = json.loads((self.store / "court_cases" / "state.json").read_text())
        self.assertEqual(state["cursors"]["sec"], {"newest": "2026-11-20", "oldest": "2026-10-01"})
        self.assertEqual(len(self.calls), 4)                  # two heads, one date page each
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["stop_reason"], "request_budget")
        self.assertEqual(log["queries"]["sec"]["date_pages"], 1)
        kept = json.loads(paths[cc.STORE_KEY].read_text())["results"]
        self.assertEqual(len(kept), 8)
        for k, v in self.calls:
            self.assertNotIn(TOKEN, k)
            self.assertEqual(v["headers"]["Authorization"], f"Token {TOKEN}")
            self.assertEqual(v["retries"], 0)
        self.calls.clear()

        def second(url, n):
            if "filed_before" not in url:
                return self.page(self.rows(5000 + n * 100, "2026-11-28"))      # all newer than the store
            if "filed_before=11%2F29%2F2026" in url:                           # head continues
                return self.page(self.rows(6000 + n * 100, "2026-11-25"))
            if "filed_before=10%2F02%2F2026" in url:                           # backfill from the cursor
                return self.page([])
            return self.page(self.rows(7000 + n * 100, "2026-11-19"))
        with self.fake(second):
            paths = cc.fetch(self.tmp / "b")
        state = json.loads((self.store / "court_cases" / "state.json").read_text())
        self.assertEqual(state["cursors"]["sec"], {"newest": "2026-11-28", "oldest": "2026-10-01", "done": True})
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["stop_reason"], "done")
        self.assertEqual(log["queries"]["sec"]["head_pages"], 3)
        self.assertEqual(log["kept"]["before"], 8)
        kept = json.loads(paths[cc.STORE_KEY].read_text())["results"]
        self.assertEqual(len(kept), 8 + 12)
        con = db.create()
        self.addCleanup(con.close)
        st = cc.load(con, paths)
        self.assertEqual(st["records_loaded"], 20)
        self.assertEqual(st["store_rows"], 20)

    def test_falls_back_to_next_when_date_paging_stalls(self):
        self.env()
        nxt = "https://www.courtlistener.com/api/rest/v4/search/?cursor=c2&q=q-sec&type=r"

        def answers(url, n):
            if "cursor=c2" in url:
                return self.page(self.rows(900, "2026-08-01"))
            if "filed_before=08%2F02%2F2026" in url:
                return self.page([])
            if "filed_before" in url:
                return self.page(self.rows(800, "2026-11-20"), nxt)            # no older rows
            return self.page(self.rows(n * 100, "2026-11-20"))
        with mock.patch.object(cc, "QUERIES", (("sec", "SEC", "q-sec"),)), \
                mock.patch.object(cc, "MAX_REQUESTS", 4), self.fake(answers):
            paths = cc.fetch(self.tmp)
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["queries"]["sec"]["next_pages"], 1)
        self.assertEqual(log["queries"]["sec"]["fallback_to_next"], 1)
        self.assertEqual(log["cursors"]["sec"]["oldest"], "2026-08-01")
        self.assertIn("cursor=c2", self.calls[2][0])
        self.assertIn("filed_before=08%2F02%2F2026", self.calls[3][0])

    def test_429_keeps_the_store(self):
        self.env()
        with self.fake(lambda url, n: self.page(self.rows(n * 10, "2026-11-20"))), \
                mock.patch.object(cc, "MAX_REQUESTS", 2):
            cc.fetch(self.tmp / "a")
        self.calls.clear()
        with self.fake(lambda url, n: 429):
            paths = cc.fetch(self.tmp / "b")
        self.assertEqual(len(self.calls), 1)
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["stop_reason"], "rate_limited (HTTP 429)")
        self.assertEqual(len(json.loads(paths[cc.STORE_KEY].read_text())["results"]), 4)
        con = db.create()
        self.addCleanup(con.close)
        self.assertEqual(cc.load(con, paths)["records_loaded"], 4)
        state = json.loads((self.store / "court_cases" / "state.json").read_text())
        self.assertEqual(state["cursors"]["sec"]["oldest"], "2026-11-20")

    def test_missing_token(self):
        self.env()
        with self.fake(lambda url, n: self.page(self.rows(n * 10, "2026-11-20"))), \
                mock.patch.object(cc, "MAX_REQUESTS", 1):
            cc.fetch(self.tmp / "a")
        self.calls.clear()
        self.env(token=None)
        with self.fake(lambda url, n: self.page([])):
            paths = cc.fetch(self.tmp / "b")
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["stop_reason"], "no_token")
        self.assertEqual(len(json.loads(paths[cc.STORE_KEY].read_text())["results"]), 2)

    def test_token_never_in_outputs(self):
        self.env()
        sample = json.loads((FIX / "page_a.json").read_text())

        def answers(url, n):
            if n == 1:
                return json.dumps(sample).encode()
            raise OSError(f"proxy said Authorization: Token {TOKEN} refused")
        with self.fake(answers):
            paths = cc.fetch(self.tmp / "a")
        log = json.loads(paths["fetch_log"].read_text())
        self.assertIn("[token]", log["stop_reason"])
        con = db.create()
        self.addCleanup(con.close)
        st = cc.load(con, paths)
        written = [p.read_text() for p in self.tmp.rglob("*") if p.is_file()]
        for text in written + [json.dumps(st), everything(con)]:
            self.assertNotIn(TOKEN, text)
        # no store, first answer a refusal: the error says so without the token
        shutil.rmtree(self.store)
        os.environ.pop(cc.ENV_CACHE)
        with self.fake(lambda url, n: 401):
            with self.assertRaises(RuntimeError) as err:
                cc.fetch(self.tmp / "c")
        self.assertNotIn(TOKEN, str(err.exception))

    def test_query_urls(self):
        url = cc.search_url('caseName:"Federal Trade Commission v." AND docketNumber:cv', "2026-10-02")
        self.assertTrue(url.startswith(cc.API_URL + "?type=r&order_by=dateFiled+desc&q="))
        self.assertIn("filed_before=10%2F02%2F2026", url)
        self.assertIsNone(cc._safe_next("https://evil.example/api/rest/v4/search/?cursor=x"))


class RegistrationTest(unittest.TestCase):
    def test_registered_as_optional_agency_collector(self):
        self.assertIs(build_mod.AGENCY_COLLECTORS["court_cases"], cc)
        self.assertIn("court_cases", build_mod.OPTIONAL_COLLECTORS)

    def test_query_constants(self):
        keys = [q[0] for q in cc.QUERIES]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(cc.MAX_REQUESTS, 40)
        self.assertEqual({q[1] for q in cc.QUERIES}, {"DOJ", "SEC", "FTC", "CFPB", "CFTC", "EEOC"})


if __name__ == "__main__":
    unittest.main()
