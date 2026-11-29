"""DOT aviation enforcement orders, from the archived list. Fixture: the table head and 4 of the
10 rows of the real capture (2026-10), the two complaint rows' complainants renamed "Zztest"."""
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
from diligraph.sources import _routesb, dot_aviation_orders as dot  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "dot_aviation_orders" / "orders_page0.html"
ARCHIVE = "https://web.archive.org/web/20261101000000id_/" + dot.LIST_URL


def fake_fetch(url, **kw):
    if url == _routesb.WAYBACK_PREFIX + dot.LIST_URL:
        return http.Response(ARCHIVE, 200, {}, FIX.read_bytes())
    return http.Response(url, 404, {}, b"")


class DotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, store):
        with mock.patch.dict(os.environ, {_routesb.ENV_CACHE: str(store)}), \
                mock.patch.object(_routesb.http, "fetch", side_effect=fake_fetch), \
                mock.patch.object(_routesb.time, "sleep"):
            return dot.fetch(self.tmp / "run")

    def test_fetch_and_load(self):
        store = self.tmp / "cache"
        paths = self.fetch(store)
        self.assertNotIn("Zztest", (store / "dot_aviation_orders" / "kept.jsonl").read_text())
        with mock.patch.object(dot, "_now", return_value="2026-11-29T06:00:00Z"):
            stats = dot.load(self.con, paths)
        self.assertEqual(stats["records_loaded"], 2)
        rec = self.con.execute("SELECT * FROM record WHERE native_id='2026-10-10'").fetchone()
        self.assertEqual((rec["title"], rec["event_date"], rec["agency"], rec["record_type"]),
                         ("KLM Royal Dutch Airlines - Order 2026-10-10", "2026-10-23", "DOT", "consent_order"))
        self.assertEqual(rec["official_url"], "https://www.transportation.gov/airconsumer/KLM-Order-2026-10-10")
        self.assertEqual(json.loads(rec["extra_json"])["archive_captured"], "2026-11-01")
        names = {r[0] for r in self.con.execute("SELECT name_as_written FROM record_party")}
        self.assertEqual(names, {"KLM Royal Dutch Airlines", "Air France"})

    def test_titles(self):
        self.assertEqual(dot.respondent("Frontier Airlines, Inc. - Consent Order 2025-1-3"), "Frontier Airlines, Inc.")
        self.assertIsNone(dot.respondent("Complaint of Zztest v. Avianca Order of Dismissal 2026-7-1"))
        self.assertFalse(dot.is_carrier("Zztest Person"))

    def test_no_capture_raises(self):
        with mock.patch.object(_routesb.http, "fetch", return_value=http.Response("u", 404, {}, b"")), \
                mock.patch.object(_routesb.time, "sleep"), mock.patch.dict(os.environ, {_routesb.ENV_CACHE: ""}):
            with self.assertRaises(RuntimeError):
                dot.fetch(self.tmp / "x")


if __name__ == "__main__":
    unittest.main()
