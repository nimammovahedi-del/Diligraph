"""DOJ Corporate Crime Case Database.

Fixture: 4 of the 12 case cards of the real first page and its pager, copied verbatim; the
individuals named in one overview renamed "Zztest".
"""
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import doj_corporate_crime as cc  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "doj_corporate_crime" / "page_000.html"
EMPTY = b"<html><body><div class='results-count'>190 Results</div></body></html>"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class CorporateCrimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)
        patcher = mock.patch.object(cc.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)
        ka = mock.patch.object(cc._routes_a, "fetch_keepalive",
                               return_value=http.Response("", 0, {}, b"Connection refused"))
        self.keepalive = ka.start()
        self.addCleanup(ka.stop)

    def fetch(self, answers):
        """answers: url -> (status, body); urls not listed answer an empty page."""
        calls = []
        self.headers_seen = []

        def fake(url, **kw):
            calls.append(url)
            self.headers_seen.append(kw.get("headers") or {})
            status, body = answers.get(url, (200, EMPTY))
            return http.Response(url, status, {}, body)

        with mock.patch.object(cc.http, "fetch", side_effect=fake):
            paths = cc.fetch(self.tmp / "run")
        return paths, calls

    def load(self, paths, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(cc, "_now", return_value=now):
            return cc.load(self.con, paths, **kw)

    def test_names(self):
        self.assertEqual(cc.names("United States v. MSC Shipmanagement Limited, et al."), ["MSC Shipmanagement Limited"])
        self.assertEqual(cc.names("U.S. v. Qual-Tran Products Company LLC"), ["Qual-Tran Products Company LLC"])
        self.assertEqual(cc.opening_date("On September 1, 2026, Yenkin ... pleaded guilty"), "2026-09-01")
        self.assertIsNone(cc.opening_date("The court sentenced ... on May 1, 2026"))

    def test_fetch_follows_pager_and_load(self):
        body = FIX.read_bytes()
        paths, calls = self.fetch({cc.LIST_URL: (200, body), cc.LIST_URL + "?page=1": (200, body)})
        self.assertEqual(calls, [cc.LIST_URL, cc.LIST_URL + "?page=1", cc.LIST_URL + "?page=2"])
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["complete"], True)
        stats = self.load(paths)
        self.assertEqual(stats["records_skipped"].get("duplicate"), 4)     # the same cards twice
        recs = {r["native_id"]: r for r in self.con.execute("SELECT * FROM record")}
        self.assertEqual(len(recs), 4)
        y = recs["enrd/case/united-states-v-yenkin-majestic-paint-corporation"]
        self.assertEqual((y["agency"], y["record_type"], y["event_date"]), ("DOJ", "corporate_case", "2026-09-01"))
        self.assertEqual(y["official_url"],
                         "https://www.justice.gov/enrd/case/united-states-v-yenkin-majestic-paint-corporation")
        extra = json.loads(y["extra_json"])
        self.assertEqual(extra["federal_court"], "Ohio, Southern District")
        self.assertEqual(extra["component"], "ENRD - Environmental Crimes Section")
        self.assertIsNone(recs["atr/case/oxford-road-llc"]["event_date"])
        roles = {r[0] for r in self.con.execute("SELECT DISTINCT role FROM record_party")}
        self.assertEqual(roles, {"defendant"})
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertIsNone(y["summary"])

    def test_ordinary_accept_headers_sent_first(self):
        body = FIX.read_bytes()
        paths, calls = self.fetch({cc.LIST_URL: (200, body)})
        self.assertEqual(self.headers_seen[0].get("Accept-Language"), "en-US,en;q=0.9")
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["shapes"][0], "browserish")

    def test_keepalive_used_when_headers_refused(self):
        body = FIX.read_bytes()
        self.keepalive.side_effect = lambda url, **kw: http.Response(url, 200 if url == cc.LIST_URL else 0, {},
                                                                     body if url == cc.LIST_URL else b"")
        paths, calls = self.fetch({cc.LIST_URL: (400, b"Bad Request"), cc.LIST_URL + "?page=1": (200, EMPTY)})
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["shapes"], ["keepalive", "browserish"])   # page 1: keep-alive refused
        self.assertIn("page_000", paths)

    def test_refused_first_page(self):
        with self.assertRaises(cc.FetchError) as ctx:
            self.fetch({cc.LIST_URL: (403, b"Access Denied")})
        self.assertIn("HTTP 403", str(ctx.exception))

    def test_retry_then_success(self):
        seq = iter([403, 400, 200])
        body = FIX.read_bytes()

        def fake(url, **kw):
            if url == cc.LIST_URL:
                return http.Response(url, next(seq), {}, body)
            return http.Response(url, 200, {}, EMPTY)

        with mock.patch.object(cc.http, "fetch", side_effect=fake):
            paths = cc.fetch(self.tmp / "run")
        self.assertIn("page_000", paths)

    def test_later_page_refused_with_most_pages_unread_fails(self):
        body = FIX.read_bytes()                       # the pager lists 16 pages
        self.assertEqual(cc.pages_listed(body.decode()), 16)
        with self.assertRaises(cc.FetchError) as ctx:
            self.fetch({cc.LIST_URL: (200, body), cc.LIST_URL + "?page=1": (403, b"")})
        self.assertIn("only 1 of the 16 pages", str(ctx.exception))
        self.assertIn("HTTP 403", str(ctx.exception))

    def test_later_page_refused_keeps_first_and_no_withdrawal(self):
        body = re.sub(rb"\?page=\d+", b"?page=1", FIX.read_bytes())   # a pager of two pages: half is read
        self.assertEqual(cc.pages_listed(body.decode()), 2)
        paths, _ = self.fetch({cc.LIST_URL: (200, body), cc.LIST_URL + "?page=1": (403, b"")})
        log = json.loads(paths["fetch_log"].read_text())
        self.assertFalse(log["complete"])
        stats = self.load(paths)
        self.assertIn("withdrawal_skipped", stats)
        self.assertEqual(stats["records_loaded"], 4)


if __name__ == "__main__":
    unittest.main()
