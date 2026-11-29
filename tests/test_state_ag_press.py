"""State AG press releases naming a company settled with or sued. Fixtures: real listing
entries (Texas: 3 releases, Washington: 2, California feed: 2 items), the individual in the
OpenAI headline renamed "Zztest" and the press office contact blanked; the other offices answer
404 here."""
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
from diligraph.sources import _notices, _routesb, state_ag_press as sa  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "state_ag_press"
FILES = {"TX": "tx.html", "WA": "wa.html", "CA": "ca.xml"}


def fake_fetch(url, **kw):
    for state, name in FILES.items():
        if url == sa.STATES[state][1]:
            return http.Response(url, 200, {}, (FIX / name).read_bytes())
    return http.Response(url, 404, {}, b"")


class StateAgTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self):
        with mock.patch.dict(os.environ, {_routesb.ENV_CACHE: str(self.tmp / "store")}), \
                mock.patch.object(sa.http, "fetch", side_effect=fake_fetch):
            return sa.fetch(self.tmp / "run")

    def test_listings(self):
        tx = sa.parse_listing("tx", (FIX / "tx.html").read_text(encoding="utf-8"), sa.STATES["TX"][1])
        self.assertEqual(len(tx), 3)
        self.assertEqual([t["date"] for t in tx], ["2026-10-29", "2026-10-23", "2026-10-22"])
        self.assertTrue(tx[0]["url"].startswith("https://www.texasattorneygeneral.gov/news/releases/"))
        wa = sa.parse_listing("wa", (FIX / "wa.html").read_text(encoding="utf-8"), sa.STATES["WA"][1])
        self.assertEqual([w["date"] for w in wa], ["2026-11-13", "2026-11-13"])
        self.assertTrue(all(w["summary"] for w in wa))

    def test_names(self):
        self.assertEqual(sa.candidates("Paxton Secures $45 Million Settlement with Big Pharma Company Gilead to "
                                       "Protect Texas Medicaid"), ["Gilead"])
        self.assertEqual(sa.candidates("James Sues Over Forced Labor and Trafficking at Rochester Holiday Inn"), [])
        self.assertEqual(sa.candidates("AG Wilson Announces $183.5 Million Multistate Settlement With Rent-to-Own "
                                       "Company"), [])
        self.assertEqual(sa.candidates("Acme Widgets, Inc. to Pay $2 Million"), ["Acme Widgets, Inc."])
        self.assertIsNotNone(sa.name_reason("Sam Zztest"))
        self.assertIsNone(sa.name_reason("Lululemon"))

    def test_fetch_and_load(self):
        paths = self.fetch()
        items = {i["url"].rsplit("/", 1)[-1][:40]: i for i in json.loads(paths["items"].read_text())["items"]}
        self.assertEqual(len(items), 4, list(items))
        dump = paths["items"].read_text()
        self.assertNotIn("Zztest", dump)
        self.assertNotIn("press-office-contact", dump)
        with mock.patch.object(sa, "_now", return_value="2026-11-29T06:00:00Z"):
            stats = sa.load(self.con, paths)
        self.assertEqual(stats["records_loaded"], 4)
        names = {r[0] for r in self.con.execute("SELECT name_as_written FROM record_party")}
        self.assertEqual(names, {"OpenAI", "Gilead", "Acima Digital LLC", "InnovAge Holding Corporation"})
        rec = self.con.execute("SELECT * FROM record WHERE title LIKE '%OpenAI%'").fetchone()
        self.assertEqual(rec["title"], "TX Attorney General action naming OpenAI and others")
        self.assertEqual((rec["agency"], rec["record_type"], rec["event_date"]), ("TX AG", "state_ag_action",
                                                                                   "2026-10-23"))
        ca = self.con.execute("SELECT * FROM record WHERE agency='CA AG'").fetchone()
        self.assertEqual(json.loads(ca["extra_json"])["amount_stated"], "$36 Million")
        self.assertTrue(ca["official_url"].startswith("https://oag.ca.gov/news/press-releases/"))

    def test_store_keeps_items(self):
        self.fetch()
        with mock.patch.dict(os.environ, {_routesb.ENV_CACHE: str(self.tmp / "store")}), \
                mock.patch.object(sa.http, "fetch", return_value=http.Response("x", 404, {}, b"")):
            with self.assertRaises(RuntimeError):
                sa.fetch(self.tmp / "run2")      # no office answered: an error, the store is kept
        self.assertEqual(len(_routesb.Store(sa.SOURCE_ID).items), 0)   # not under this env outside the patch
        with mock.patch.dict(os.environ, {_routesb.ENV_CACHE: str(self.tmp / "store")}):
            self.assertEqual(len(_routesb.Store(sa.SOURCE_ID).items), 4)


if __name__ == "__main__":
    unittest.main()
