import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import _pagestore, eeoc_press  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "eeoc_press"
PAGES = {"page_0000": FIX / "page_0001.html"}


def lead(text):
    return eeoc_press.dateline_names(text)


class ParseTest(unittest.TestCase):
    def test_parse_page(self):
        items = eeoc_press.parse_page((FIX / "page_0001.html").read_text())
        self.assertEqual(len(items), 12)                      # the event item is not a press release
        first = items[0]
        self.assertEqual(first["path"], "/newsroom/wagner-equipment-pay-200000-settle-eeoc-disability-and-retaliation-discrimination-suit")
        self.assertEqual(first["date"], "2026-10-13")
        self.assertTrue(first["lead"].startswith("DENVER — Aurora, Colorado-based Wagner Equipment"))
        self.assertEqual(items[1]["path"], "/newsroom/il-fornaio-pay-3-million-eeoc-sexual-harassment-suit")
        self.assertEqual(_pagestore.displaying((FIX / "page_0001.html").read_text()), (25, 48, 7633))

    def test_dateline(self):
        self.assertEqual(lead("MIAMI — El Dorado Furniture Corporation, a Florida furniture company, agreed to pay"),
                         ["El Dorado Furniture Corporation"])
        self.assertEqual(lead("SAN ANTONIO — Benson Enterprises, Inc., the operator of dealerships, will pay $1"),
                         ["Benson Enterprises, Inc."])
        self.assertEqual(lead("TAMPA, Fla. — Renovation Flooring, LLC and Payfin Enterprises, LLC, located in X, "
                              "agreed to pay"), ["Renovation Flooring, LLC", "Payfin Enterprises, LLC"])
        self.assertEqual(lead("NEWARK, N.J. — Piscataway, New Jersey-based Novadoz Pharmaceuticals agreed to pay"),
                         ["Novadoz Pharmaceuticals"])
        self.assertEqual(lead("ALEXANDRIA, Va. — United Parcel Service, Inc. (UPS), a national company, violated"),
                         ["United Parcel Service, Inc."])
        self.assertEqual(lead("BOSTON — Atlantic Property Management Corporation and its affiliate, Diversified "
                              "Funding, Inc., will pay"), ["Atlantic Property Management Corporation"])
        self.assertEqual(lead("OKLAHOMA CITY –— Sunrooms and More Design Center, LLC, an Edmond company, will pay"),
                         ["Sunrooms and More Design Center, LLC"])
        self.assertEqual(lead("HOUSTON — A large healthcare provider will pay $650,000"), [])
        self.assertEqual(lead("WASHINGTON — The EEOC today released its data"), [])
        self.assertEqual(lead("No dateline here, Acme Inc. will pay"), [])


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=PAGES, **kw):
        with mock.patch.object(eeoc_press, "_now", return_value="2026-11-29T06:00:00Z"):
            return eeoc_press.load(self.con, paths, **kw)

    def test_load(self):
        st = self.load()
        self.assertEqual(st["items_read"], 12)
        self.assertEqual(st["records_loaded"], 8)
        self.assertEqual(st["skipped"], {"no_organisation": 3, "not_a_case": 1})
        rows = {r["title"]: r for r in self.con.execute("SELECT * FROM record")}
        rec = rows["Il Fornaio to Pay $3 Million in EEOC Sexual Harassment Suit"]
        self.assertEqual(rec["record_type"], "press_release")
        self.assertEqual(rec["agency"], "EEOC")
        self.assertEqual(rec["amount_usd"], 3_000_000)
        self.assertEqual(rec["amount_kind"], "amount_in_headline")
        self.assertEqual(rec["event_date"], "2026-10-13")
        self.assertEqual(rec["official_url"], "https://www.eeoc.gov/newsroom/il-fornaio-pay-3-million-eeoc-sexual-harassment-suit")
        self.assertEqual(json.loads(rec["extra_json"])["case_kind"], "settlement")
        two = rows["Renovation Flooring and Payfin Enterprises to Pay $175,000 in EEOC Sexual Harassment and "
                   "Retaliation Suit"]
        self.assertIsNone(two["amount_usd"])                  # two companies: the figure is not one company's
        ups = rows["EEOC Sues UPS for Disability Discrimination"]
        self.assertEqual(json.loads(ups["extra_json"])["case_kind"], "suit filed")
        parties = {(p["name_as_written"], p["role"]) for p in self.con.execute("SELECT * FROM record_party")}
        self.assertIn(("United Parcel Service, Inc.", "defendant"), parties)
        self.assertIn(("Southwest LTC Management Services", "defendant"), parties)
        self.assertNotIn("Wagner Equipment", {p[0] for p in parties})
        self.assertEqual({p[1] for p in parties}, {"defendant"})

    def test_idempotent(self):
        self.load()
        st = self.load()
        self.assertEqual(st["records_unchanged"], 8)
        self.assertEqual(st["records_withdrawn"], 0)


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.page = (FIX / "page_0001.html").read_text()
        p = mock.patch.object(eeoc_press, "REQUEST_DELAY", 0)
        p.start()
        self.addCleanup(p.stop)

    def test_store_and_page_urls(self):
        calls = []

        def fake(url, **kw):
            calls.append(url)
            page = int(url.split("page=")[-1])
            first = page * 24 + 1
            body = self.page.replace("Displaying 25 - 48 of 7633", f"Displaying {first} - {first + 23} of 120")
            body = body.replace("il-fornaio-pay-3-million", f"il-fornaio-pay-3-million-p{page}")
            return http.Response(url, 200, {}, body.encode())

        store = self.tmp / "cache"
        with mock.patch.dict(os.environ, {_pagestore.ENV_CACHE: str(store)}), \
                mock.patch.object(eeoc_press, "MAX_PAGES", 4), \
                mock.patch.object(http, "fetch", side_effect=fake):
            eeoc_press.fetch(self.tmp / "a")
            self.assertEqual(json.loads((store / "eeoc_press" / "state.json").read_text())["next_offset"], 96)
            paths = eeoc_press.fetch(self.tmp / "b")
        self.assertEqual(calls[0], "https://www.eeoc.gov/newsroom/search?keys=&field_content_category_target_id=All&page=0")
        state = json.loads((store / "eeoc_press" / "state.json").read_text())
        self.assertEqual(state["next_offset"], "done")
        kept = json.loads(paths["store"].read_text())["items"]
        self.assertTrue(all("Wagner" not in k["title"] for k in kept))     # no company could be read: not kept
        self.assertIn("/newsroom/il-fornaio-pay-3-million-p4-eeoc-sexual-harassment-suit", {k["path"] for k in kept})
        con = db.create()
        self.addCleanup(con.close)
        st = eeoc_press.load(con, paths)
        self.assertEqual(st["fetch_log"]["page_size"], 24)
        self.assertGreater(st["records_loaded"], 8)


if __name__ == "__main__":
    unittest.main()
