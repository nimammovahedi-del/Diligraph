import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http, match  # noqa: E402
from diligraph.sources import _strictnames, doj_press  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "doj_press"
PAGES = {"page_0000": FIX / "page_0000.json", "page_0001": FIX / "page_0001.json"}
PERSONS = ("Quintus Marlow",)


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


def stats():
    return {"persons_skipped": 0, "government_skipped": 0, "candidates_rejected": {}}


class TitleOrgsTest(unittest.TestCase):
    def names(self, title):
        return [(o["name"], o["role"]) for o in doj_press.title_orgs(title, stats())]

    def test_markers_come_from_org_markers(self):
        self.assertLessEqual(doj_press.END_WORDS, match.ORG_MARKERS)
        self.assertLessEqual(_strictnames.STRONG_WORDS, match.ORG_MARKERS)

    def test_subject_company(self):
        self.assertEqual(self.names("Acme Widgets Inc. Agrees to Pay $5 Million to Resolve Allegations"),
                         [("Acme Widgets Inc.", "defendant")])
        self.assertEqual(self.names("Wells Fargo Bank, N.A. Agrees to Pay $3 Billion"),
                         [("Wells Fargo Bank, N.A.", "defendant")])
        self.assertEqual(self.names("Cantella & Co., Inc. and Its Owner Charged"),
                         [("Cantella & Co., Inc.", "defendant")])
        self.assertEqual(self.names("Acme Pharma Ltd. and Beta Chemicals Co. Charged"),
                         [("Acme Pharma Ltd.", "defendant"), ("Beta Chemicals Co.", "defendant")])
        self.assertEqual(self.names("Houston-Based Delta Energy Corporation Settles"),
                         [("Delta Energy Corporation", "defendant")])

    def test_object_after_cue_is_defendant(self):
        self.assertEqual(self.names("Justice Department Sues Beta Logistics LLC Over Discrimination"),
                         [("Beta Logistics LLC", "defendant")])
        self.assertEqual(self.names("U.S. Attorney's Office Reaches Settlement With Gamma Health Services, LLC"),
                         [("Gamma Health Services, LLC", "defendant")])

    def test_employer_or_victim_is_mentioned(self):
        self.assertEqual(self.names("Former Acme Corp. Employee Sentenced for Fraud"), [("Acme Corp.", "mentioned")])
        self.assertEqual(self.names("Man Sentenced for Robbing First Citizens Bank"),
                         [("First Citizens Bank", "mentioned")])
        self.assertEqual(self.names("Pfizer Inc.'s Subsidiary Pays $1 Million"), [("Pfizer Inc.", "mentioned")])

    def test_not_names(self):
        for title in ("Two Members of Mail Theft Ring Plead Guilty to Bank Fraud Charges",
                      "Texas Company Pleads Guilty", "Logistics Company Fined", "Man Robs Bank",
                      "Federal Reserve Bank Employee Charged", "Biloxi Man Convicted of Tax Evasion",
                      "Kalamazoo Pharmacy Agrees to Pay $195,000", "a Houston company pleads guilty",
                      "Denver CO Man Charged"):
            self.assertEqual(self.names(title), [], title)

    def test_government_counted(self):
        st = stats()
        doj_press.title_orgs("Federal Reserve Bank Employee Charged", st)
        self.assertEqual(st["government_skipped"], 1)


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=PAGES, **kw):
        with mock.patch.object(doj_press, "_now", return_value="2026-11-28T06:00:00Z"):
            return doj_press.load(self.con, paths, **kw)

    def test_load(self):
        st = self.load()
        self.assertEqual(st["releases_read"], 12)
        self.assertEqual(st["records_loaded"], 3)
        self.assertEqual(st["duplicates"], 1)
        self.assertEqual(st["releases_without_org"], 8)
        self.assertEqual(st["api_count"], "276736")
        self.assertEqual(st["date_range"], ["2026-11-25", "2026-11-27"])
        rec = self.con.execute("SELECT * FROM record WHERE record_id = ?",
                               ("doj_press:b84ebddf-b318-4008-b3ca-00788e795e61",)).fetchone()
        self.assertEqual(rec["title"], "U.S. Attorney's Office Reaches Settlement With Orrvale Health Services, LLC")
        self.assertEqual(rec["record_type"], "press_release")
        self.assertEqual(rec["agency"], "DOJ")
        self.assertIsNone(rec["amount_usd"])
        self.assertTrue(rec["official_url"].startswith("https://www.justice.gov/usao-nv/pr/"))
        self.assertRegex(rec["event_date"], r"^2026-11-2\d$")
        extra = json.loads(rec["extra_json"])
        self.assertIn("components", extra)
        parties = {(p["name_as_written"], p["role"]) for p in self.con.execute("SELECT * FROM record_party")}
        self.assertEqual(parties, {("Ambersley Widgets Inc.", "defendant"), ("Tesk Logistics LLC", "mentioned"),
                                   ("Orrvale Health Services, LLC", "defendant")})
        party_text = " ".join(r[0] for r in self.con.execute("SELECT name_as_written FROM record_party"))
        for person in PERSONS:
            self.assertNotIn(person, party_text)

    def test_idempotent_and_never_withdraws(self):
        self.load()
        st = self.load({"page_0000": PAGES["page_0000"]})
        self.assertEqual(st["records_withdrawn"], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0], 3)
        st = self.load()
        self.assertEqual(st["records_unchanged"], 3)

    def test_limit(self):
        st = self.load(limit=5)
        self.assertEqual(st["releases_read"], 5)
        self.assertEqual(st["records_loaded"], 1)


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.object(doj_press, "TITLE_QUERIES", ())   # newest-first paging only
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_store_continues_between_builds(self):
        calls = []

        def fake(url, **kw):
            calls.append(url)
            n = 50 if "parameters" in url and "page=3" not in url else 3
            items = [{"uuid": f"u{len(calls)}-{i}", "title": "Acme Widgets Inc. Agrees to Pay $1 Million" if i == 0
                      else "Local Man Sentenced", "date": "1700000000", "url": "https://www.justice.gov/x"}
                     for i in range(n)]
            return http.Response(url, 200, {}, json.dumps({"results": items}).encode())

        store = self.tmp / "cache"
        with mock.patch.dict(os.environ, {doj_press.ENV_CACHE: str(store)}), \
                mock.patch.object(doj_press, "TITLE_QUERIES", ("Inc.",)), \
                mock.patch.object(doj_press, "MAX_PAGES", 4), \
                mock.patch.object(http, "fetch", side_effect=fake):
            first = doj_press.fetch(self.tmp / "a")
            state = json.loads((store / "doj_press" / "state.json").read_text())
            self.assertEqual(state["cursors"], {"Inc.": 3})          # newest, two head pages, one deeper
            second = doj_press.fetch(self.tmp / "b")
        state = json.loads((store / "doj_press" / "state.json").read_text())
        self.assertEqual(state["cursors"], {"Inc.": "done"})
        self.assertIn("page=3", calls[-1])
        kept = json.loads(second[doj_press.STORE_KEY].read_text())["results"]
        self.assertEqual(len(kept), 8)                               # one company headline per page, both builds
        self.assertTrue(all("Acme" in k["title"] for k in kept))
        self.assertEqual(len(json.loads(first[doj_press.STORE_KEY].read_text())["results"]), 4)

    def test_title_queries(self):
        calls = []

        def fake(url, **kw):
            calls.append(url)
            return http.Response(url, 200, {}, self.page(3))

        with mock.patch.object(doj_press, "TITLE_QUERIES", ("Inc.", "agrees to pay")), \
                mock.patch.object(http, "fetch", side_effect=fake):
            paths = doj_press.fetch(self.tmp)
        self.assertEqual(len(calls), 3)
        self.assertNotIn("parameters", calls[0])
        self.assertIn("parameters[title]=Inc.", calls[1])
        self.assertIn("parameters[title]=agrees+to+pay", calls[2])
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["queries"]["Inc."], {"pages": 1, "stop": "short_page"})

    def page(self, n):
        return json.dumps({"metadata": {"resultset": {"count": "9"}},
                           "results": [{"uuid": f"u{i}"} for i in range(n)]}).encode()

    def test_pages_until_short_page(self):
        bodies = [self.page(50), self.page(50), self.page(3)]
        calls = []

        def fake(url, **kw):
            calls.append(url)
            return http.Response(url, 200, {}, bodies[len(calls) - 1])

        with mock.patch.object(http, "fetch", side_effect=fake):
            paths = doj_press.fetch(self.tmp)
        self.assertEqual(len(calls), 3)
        self.assertNotIn("page=", calls[0])
        self.assertIn("page=2", calls[2])
        for url in calls:
            self.assertIn("fields=title,date,url,uuid,component,topic,number", url)
            self.assertIn("pagesize=50", url)
        self.assertEqual(sorted(k for k in paths if k.startswith("page_")), ["page_0000", "page_0001", "page_0002"])
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["stop_reason"], "short_page")

    def test_page_cap(self):
        with mock.patch.object(doj_press, "MAX_PAGES", 2), \
                mock.patch.object(http, "fetch", side_effect=lambda url, **kw: http.Response(url, 200, {}, self.page(50))):
            paths = doj_press.fetch(self.tmp)
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["stop_reason"], "page_cap")

    def test_failures(self):
        with mock.patch.object(http, "fetch", side_effect=lambda url, **kw: http.Response(url, 503, {}, b"")):
            with self.assertRaises(RuntimeError):
                doj_press.fetch(self.tmp)
        bodies = [http.Response("u", 200, {}, self.page(50)), http.Response("u", 429, {}, b"")]
        with mock.patch.object(http, "fetch", side_effect=bodies):
            paths = doj_press.fetch(self.tmp)
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["stop_reason"], "page 1: HTTP 429")


if __name__ == "__main__":
    unittest.main()
