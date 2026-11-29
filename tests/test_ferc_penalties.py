"""FERC civil penalty actions from archived year pages. Fixtures: the table head and 4 of the 11
real rows of the 2025 page and 1 of the 7 rows of the 2026 page (gzip, as the archive sends
them), the individual in the Voltus row renamed "Zztest"."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import _routesb, ferc_penalties as fp  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "ferc_penalties"
CALLS = []


def fake_fetch(url, **kw):
    CALLS.append(url)
    for year in (2025, 2026):
        if url == _routesb.WAYBACK_PREFIX + fp.YEAR_URL.format(year=year):
            return http.Response(f"https://web.archive.org/web/20261001000000id_/{fp.YEAR_URL.format(year=year)}",
                                 200, {}, (FIX / f"year_{year}.html.gz").read_bytes())
    return http.Response(url, 404, {}, b"")


class FercTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)
        CALLS.clear()

    def fetch(self, store):
        with mock.patch.dict(os.environ, {_routesb.ENV_CACHE: str(store)}), \
                mock.patch.object(_routesb.http, "fetch", side_effect=fake_fetch), \
                mock.patch.object(_routesb.time, "sleep"), mock.patch.object(fp, "date") as d:
            d.today.return_value = date(2026, 11, 29)
            d.side_effect = lambda *a, **k: date(*a, **k)
            return fp.fetch(self.tmp / "run")

    def test_fetch_and_load(self):
        store = self.tmp / "cache"
        paths = self.fetch(store)
        self.assertEqual(len(CALLS), 20)                       # 2026 back to 2007
        kept = (store / "ferc_penalties" / "kept.jsonl").read_text()
        self.assertNotIn("Zztest", kept)
        with mock.patch.object(fp, "_now", return_value="2026-11-29T06:00:00Z"):
            stats = fp.load(self.con, paths)
        self.assertEqual(stats["records_loaded"], 4)           # LADWP is a city utility: not kept
        rec = self.con.execute("SELECT * FROM record WHERE native_id='IN25-8-000@2025-09-03'").fetchone()
        self.assertEqual((rec["agency"], rec["record_type"], rec["event_date"], rec["amount_usd"], rec["amount_kind"]),
                         ("FERC", "civil_penalty_action", "2025-09-03", 370000.0, "civil penalty"))
        self.assertTrue(rec["official_url"].startswith("https://cms.ferc.gov/media/20250903-192ferc61205"))
        extra = json.loads(rec["extra_json"])
        self.assertEqual((extra["dockets"], extra["citation"], extra["archive_captured"]),
                         (["IN25-8-000"], "192 FERC ¶ 61,205", "2026-10-01"))
        voltus = self.con.execute("SELECT * FROM record WHERE native_id='IN21-10-000@2025-01-06'").fetchone()
        self.assertEqual(voltus["title"], "Voltus, Inc. and others, Docket No. IN21-10-000, 190 FERC ¶ 61,008")
        self.assertIsNone(voltus["amount_usd"])
        ae = self.con.execute("SELECT amount_usd FROM record WHERE title LIKE 'American Efficient%'").fetchone()
        self.assertEqual(ae[0], 722000000.0)
        n = self.con.execute("SELECT count(*) FROM record_party WHERE record_id LIKE 'ferc_penalties:%'").fetchone()[0]
        self.assertEqual(n, 1 + 1 + 1 + 6)
        # the next build asks only the current and previous year plus years never read
        CALLS.clear()
        self.fetch(store)
        self.assertEqual(len(CALLS), 20)
        self.assertEqual(json.loads((store / "ferc_penalties" / "state.json").read_text())["years_read"], [2025, 2026])

    def test_penalty(self):
        self.assertEqual(fp.penalty("Civil penalty of $40,000 to the United States Treasury; disgorgement of $32,000"),
                         40000.0)
        self.assertIsNone(fp.penalty("Restitution of $5,000,000."))
        self.assertIsNone(fp.penalty("civil penalty of $1; civil penalty of $2"))


if __name__ == "__main__":
    unittest.main()
