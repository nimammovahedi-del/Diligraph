"""DOJ Corporate Crime Case Database: live pages, archive copies and seed pages in one store.

Fixtures: ``page_000.html`` holds 4 of the 12 case cards of the real first page and its pager,
copied verbatim; the individuals named in one overview renamed "Zztest". The two Markdown files
are renderings of the same cards (headings with labels, and a table), as a page reader returns them.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import _routesb  # noqa: E402
from diligraph.sources import doj_corporate_crime as cc  # noqa: E402

FIXDIR = Path(__file__).resolve().parent / "fixtures" / "doj_corporate_crime"
FIX = FIXDIR / "page_000.html"
MD_BLOCKS = FIXDIR / "page_000_blocks.md"
MD_TABLE = FIXDIR / "page_001_table.md"
TWO_PAGES = re.sub(rb"\?page=\d+", b"?page=1", FIX.read_bytes())       # a pager of two pages
EMPTY = b"<html><body><div class='results-count'>190 Results</div></body></html>"
TODAY = date(2026, 11, 30)
WB_TS = "20261020101010"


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
        self.seeds = self.tmp / "seeds"
        self.seeds.mkdir()
        patches = [
            mock.patch.object(cc.time, "sleep"),
            mock.patch.object(_routesb.time, "sleep"),
            mock.patch.object(cc._routes_a, "fetch_keepalive",
                              return_value=http.Response("", 0, {}, b"Connection refused")),
            mock.patch.dict(os.environ, {"DILIGRAPH_CACHE": str(self.tmp / "cache")}),
            mock.patch.object(cc, "SEED_DIR", self.seeds),
            mock.patch.object(cc, "_today", side_effect=lambda: self.today),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.today = TODAY
        self.store = self.tmp / "cache" / cc.SOURCE_ID

    def fetch(self, live=None, archive=None):
        """live / archive: url -> (status, body); anything not listed is refused (400 / 404)."""
        live, archive = live or {}, archive or {}
        self.calls = []

        def fake(url, **kw):
            self.calls.append(url)
            if url.startswith(_routesb.WAYBACK_PREFIX):
                status, body = archive.get(url[len(_routesb.WAYBACK_PREFIX):], (404, b""))
                return http.Response(url.replace("2026id_", WB_TS + "id_"), status, {}, body)
            status, body = live.get(url, (400, b"Bad Request"))
            return http.Response(url, status, {}, body)

        with mock.patch.object(cc.http, "fetch", side_effect=fake):
            return cc.fetch(self.tmp / "run")

    def load(self, paths, now="2026-11-30T06:00:00Z"):
        with mock.patch.object(cc, "_now", return_value=now):
            return cc.load(self.con, paths)

    def live_requests(self):
        return [u for u in self.calls if not u.startswith(_routesb.WAYBACK_PREFIX)]

    def archive_requests(self):
        return [u for u in self.calls if u.startswith(_routesb.WAYBACK_PREFIX)]

    def records(self):
        return {r["native_id"]: r for r in self.con.execute("SELECT * FROM record")}

    # ------------------------------------------------------------ parsing

    def test_names(self):
        self.assertEqual(cc.names("United States v. MSC Shipmanagement Limited, et al."), ["MSC Shipmanagement Limited"])
        self.assertEqual(cc.names("U.S. v. Qual-Tran Products Company LLC"), ["Qual-Tran Products Company LLC"])
        self.assertEqual(cc.opening_date("On September 1, 2026, Yenkin ... pleaded guilty"), "2026-09-01")
        self.assertIsNone(cc.opening_date("The court sentenced ... on May 1, 2026"))

    def test_pager_with_absolute_links(self):
        body = FIX.read_text().replace('href="?page=', 'href="' + cc.LIST_URL + '?page=')
        self.assertEqual(cc.pages_listed(body), 16)

    def test_committed_seed_pages_parse(self):
        seeds = cc.seed_pages(Path(__file__).resolve().parents[1] / "pipeline" / "diligraph" / "curated" / "doj_ccdb_pages")
        self.assertTrue(seeds)
        for n, info in seeds.items():
            cards, listed = cc.parse_any(Path(info["file"]).read_text(encoding="utf-8"), info["kind"])
            self.assertTrue(cards, info["file"])
            self.assertEqual(listed, 16, info["file"])

    def test_markdown_blocks_match_the_html(self):
        html_cards = cc.parse_page(FIX.read_text())
        md_cards = cc.parse_markdown(MD_BLOCKS.read_text())
        self.assertEqual([(c["href"], c["title"], c["court"], c["component"]) for c in md_cards],
                         [(c["href"], c["title"], c["court"], c["component"]) for c in html_cards])
        self.assertEqual(cc.opening_date(md_cards[1]["overview"]), "2026-09-01")
        self.assertEqual(cc.md_pages_listed(MD_BLOCKS.read_text()), 16)

    def test_markdown_table_by_header(self):
        cards = cc.parse_markdown(MD_TABLE.read_text())
        self.assertEqual([c["title"] for c in cards][:3], ["Oxford Road, LLC",
                                                           "United States v. Yenkin Majestic Paint Corporation",
                                                           "U.S. v. Qual-Tran Products Company LLC"])
        y = cards[1]
        self.assertEqual((y["href"], y["court"], y["component"], cc.parse_card_date(y["date"])),
                         ("/enrd/case/united-states-v-yenkin-majestic-paint-corporation", "Ohio, Southern District",
                          "ENRD - Environmental Crimes Section", "2026-09-01"))
        self.assertEqual(cc.parse_card_date(cards[2]["date"]), "2026-07-15")
        self.assertEqual(cc.md_pages_listed(MD_TABLE.read_text()), 16)

    # ------------------------------------------------------------ layer 1: live

    def test_live_pages_saved_and_loaded(self):
        paths = self.fetch(live={cc.LIST_URL: (200, TWO_PAGES), cc.LIST_URL + "?page=1": (200, TWO_PAGES)})
        state = json.loads(paths["state"].read_text())
        self.assertEqual(state["pages_listed"], 2)
        self.assertEqual(sorted(p.name for p in (self.store / "pages").iterdir()),
                         ["page-00-live.html", "page-01-live.html"])
        stats = self.load(paths)
        self.assertEqual((stats["pages_live"], stats["pages_archive"], stats["pages_seed"]), (2, 0, 0))
        self.assertEqual(stats["pages_missing"], [])
        self.assertEqual(stats["records_skipped"].get("duplicate"), 4)     # the same cards twice
        self.assertEqual(stats["records_loaded"], 4)
        y = self.records()["enrd/case/united-states-v-yenkin-majestic-paint-corporation"]
        self.assertEqual((y["agency"], y["record_type"], y["event_date"]), ("DOJ", "corporate_case", "2026-09-01"))
        self.assertEqual(y["official_url"],
                         "https://www.justice.gov/enrd/case/united-states-v-yenkin-majestic-paint-corporation")
        extra = json.loads(y["extra_json"])
        self.assertEqual((extra["federal_court"], extra["page_from"]), ("Ohio, Southern District", "live"))
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertEqual(self.archive_requests(), [])

    def test_fresh_live_pages_not_asked_again(self):
        live = {cc.LIST_URL: (200, TWO_PAGES), cc.LIST_URL + "?page=1": (200, TWO_PAGES)}
        self.fetch(live=live)
        self.today = date(2026, 12, 3)
        self.fetch(live=live)
        self.assertEqual(self.live_requests(), [])
        self.today = date(2026, 12, 9)
        self.fetch(live=live)
        self.assertIn(cc.LIST_URL, self.live_requests())

    def test_live_stops_after_three_refusals_then_archive(self):
        with self.assertRaises(cc.FetchError) as ctx:
            self.fetch()
        self.assertIn("HTTP 400", str(ctx.exception))
        live_pages = {u for u in self.live_requests()}
        self.assertEqual(live_pages, {cc.LIST_URL, cc.LIST_URL + "?page=1", cc.LIST_URL + "?page=2"})
        self.assertEqual(len(self.archive_requests()), cc.DEFAULT_PAGES)
        self.assertEqual(self.archive_requests()[0], _routesb.WAYBACK_PREFIX + cc.LIST_URL)

    def test_one_page_in_the_store_is_enough(self):
        self.fetch(live={cc.LIST_URL: (200, FIX.read_bytes())})            # page 0 only; the pager lists 16
        self.today = date(2026, 12, 20)
        paths = self.fetch()                                               # everything refused
        stats = self.load(paths)
        self.assertEqual(stats["pages_live"], 1)
        self.assertEqual(stats["pages_missing"], list(range(1, 16)))
        self.assertEqual(stats["records_loaded"], 4)
        self.assertIn("HTTP 400", stats["last_error"])
        self.assertIn("never withdrawn", stats["withdrawal_skipped"])

    def test_missing_page_never_withdraws(self):
        both = {cc.LIST_URL: (200, TWO_PAGES), cc.LIST_URL + "?page=1": (200, re.sub(
            rb'<article class="news-content-listing node-case">.*?</article>', b"", TWO_PAGES, count=1, flags=re.S))}
        self.load(self.fetch(live=both))
        shutil.rmtree(self.store)
        self.load(self.fetch(live={cc.LIST_URL + "?page=1": both[cc.LIST_URL + "?page=1"]}),
                  now="2026-12-07T06:00:00Z")
        withdrawn = self.con.execute("SELECT COUNT(*) FROM record WHERE withdrawn_at IS NOT NULL").fetchone()[0]
        self.assertEqual(withdrawn, 0)

    # ------------------------------------------------------------ layer 2: archive

    def test_archive_copy_used_then_replaced_by_live(self):
        paths = self.fetch(archive={cc.LIST_URL: (200, TWO_PAGES)})
        stats = self.load(paths)
        self.assertEqual((stats["pages_live"], stats["pages_archive"]), (0, 1))
        self.assertEqual(stats["pages_missing"], [1])
        o = self.records()["atr/case/oxford-road-llc"]
        extra = json.loads(o["extra_json"])
        self.assertEqual(extra["page_from"], "archive")
        self.assertEqual(extra["capture_date"], "2026-10-20")
        self.assertTrue(extra["archive_url"].startswith("https://web.archive.org/web/" + WB_TS))
        self.assertEqual(o["official_url"], "https://www.justice.gov/atr/case/oxford-road-llc")
        self.assertIn(_routesb.WAYBACK_PREFIX + cc.LIST_URL + "?page=1", self.archive_requests())
        # the next build reads page 0 live: the live copy takes the archive copy's place
        paths = self.fetch(live={cc.LIST_URL: (200, TWO_PAGES)})
        self.assertEqual(self.archive_requests(),                           # only the page still missing
                         [_routesb.WAYBACK_PREFIX + cc.LIST_URL + "?page=1"])
        stats = self.load(paths)
        self.assertEqual(stats["pages_live"], 1)
        extra = json.loads(self.records()["atr/case/oxford-road-llc"]["extra_json"])
        self.assertEqual(extra["page_from"], "live")
        self.assertNotIn("archive_url", extra)

    def test_archive_page_without_cards_is_refused(self):
        with self.assertRaises(cc.FetchError):
            self.fetch(archive={cc.LIST_URL: (200, b"<html>Wayback Machine: page not archived</html>")})

    def test_archive_cap(self):
        with mock.patch.object(cc, "DEFAULT_PAGES", 30):
            with self.assertRaises(cc.FetchError):
                self.fetch()
        self.assertEqual(len(self.archive_requests()), cc.ARCHIVE_MAX)

    # ------------------------------------------------------------ layer 3: seeds and precedence

    def test_seed_markdown_alone_is_enough(self):
        shutil.copy(MD_BLOCKS, self.seeds / "page-00-2026-12-01.md")
        shutil.copy(MD_TABLE, self.seeds / "page-01.md")
        paths = self.fetch()
        stats = self.load(paths)
        self.assertEqual((stats["pages_seed"], stats["pages_live"]), (2, 0))
        self.assertEqual(stats["persons_skipped"], 1)                     # "Zztest Person" in the table
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        extra = json.loads(self.records()["atr/case/oxford-road-llc"]["extra_json"])
        self.assertEqual(extra["page_from"], "seed")
        archived = [u for u in self.archive_requests() if u.endswith(("database", "?page=1"))]
        self.assertEqual(archived, [])                                      # seeded pages are not asked of the archive

    def test_precedence(self):
        live_old = {"file": "a", "fetched": "2026-11-01"}
        live_new = {"file": "a", "fetched": "2026-11-28"}
        arch = {"file": "b", "captured": "2026-10-20", "fetched": "2026-11-29"}
        seed_new = {"file": "s", "kind": "md", "saved": "2026-11-15"}
        seed_old = {"file": "s", "kind": "md", "saved": "2026-10-01"}
        seed_undated = {"file": "s", "kind": "html", "saved": None}
        self.assertEqual(cc.choose({"live": live_new}, seed_new, TODAY)[0], "live")      # fresh live wins
        self.assertEqual(cc.choose({"live": live_old}, seed_new, TODAY)[0], "seed")      # seed newer than stored
        self.assertEqual(cc.choose({"live": live_old}, seed_old, TODAY)[0], "live")      # stored newer than seed
        self.assertEqual(cc.choose({"archive": arch}, seed_old, TODAY)[0], "seed")       # seed beats archive
        self.assertEqual(cc.choose({"archive": arch}, seed_undated, TODAY)[0], "seed")
        self.assertEqual(cc.choose({"live": live_old}, seed_undated, TODAY)[0], "live")
        self.assertEqual(cc.choose({"live": live_old, "archive": arch}, None, TODAY)[0], "live")
        self.assertEqual(cc.choose({"archive": arch}, None, TODAY)[0], "archive")
        self.assertIsNone(cc.choose({}, None, TODAY))

    def test_seed_file_names(self):
        for name in ("page-03-2026-12-01.html", "page-3.md", "page-12-2026-12-01.md", "notes.md", "page-03.txt"):
            (self.seeds / name).write_text("x")
        seeds = cc.seed_pages()
        self.assertEqual(sorted(seeds), [3, 12])
        self.assertEqual((Path(seeds[3]["file"]).name, seeds[3]["saved"]), ("page-03-2026-12-01.html", "2026-12-01"))


if __name__ == "__main__":
    unittest.main()
