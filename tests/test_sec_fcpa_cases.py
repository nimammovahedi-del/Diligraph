"""SEC FCPA cases list.

Fixture: the 2024 section of the real page and a few items of the 2019 and 2010 sections and
two 2015/2019 items (the "/" cases), copied verbatim; individuals' names renamed "Zztest".
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import sec_fcpa_cases as fcpa  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "sec_fcpa_cases" / "fcpa_cases.html"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class FcpaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, body=None, status=200):
        body = FIX.read_bytes() if body is None else body
        with mock.patch.object(fcpa.http, "fetch", return_value=http.Response(fcpa.LIST_URL, status, {}, body)) as m:
            paths = fcpa.fetch(self.tmp / "run")
        m.assert_called_once()
        self.assertEqual(m.call_args[0][0], fcpa.LIST_URL)
        return paths

    def load(self, paths, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(fcpa, "_now", return_value=now):
            return fcpa.load(self.con, paths, **kw)

    def test_dates(self):
        self.assertEqual(fcpa.us_date("11/20/24"), "2024-11-20")
        self.assertEqual(fcpa.us_date("12/19/2024"), "2024-12-19")
        self.assertEqual(fcpa.us_date("8/30/78"), "1978-08-30")

    def test_load(self):
        stats = self.load(self.fetch())
        recs = {r["title"]: r for r in self.con.execute("SELECT * FROM record")}
        moog = recs["SEC FCPA case: Moog Inc."]
        self.assertEqual((moog["agency"], moog["record_type"], moog["event_date"]), ("SEC", "fcpa_case", "2024-10-11"))
        self.assertEqual((moog["amount_usd"], moog["amount_kind"]), (1500000.0, "payment"))
        self.assertTrue(moog["official_url"].startswith("https://www.sec.gov/newsroom/press-releases/"))
        self.assertIsNone(recs["SEC FCPA case: AAR CORP."]["amount_usd"])      # several figures
        self.assertIsNone(moog["summary"])
        self.assertIn("SEC FCPA case: Ericsson", recs)                          # "The multinational ... company"
        self.assertIn("SEC FCPA case: Quad/Graphics, Inc.", recs)
        self.assertIn("SEC FCPA case: Montedison, S.p.A.", recs)
        self.assertIn("SEC FCPA case: Immucor Inc. and others", recs)
        self.assertEqual(recs["SEC FCPA case: UTStarcom Inc."]["event_date"], "2009-12-31")
        self.assertEqual(json.loads(recs["SEC FCPA case: UTStarcom Inc."]["extra_json"])["year_section"], "2010")
        parties = {r[0] for r in self.con.execute("SELECT name_as_written FROM record_party")}
        for absent in ("PBSJ Corporation", "Freight Forwarding Companies", "Westport", "KBR", "Halliburton"):
            self.assertFalse(any(absent in p for p in parties), absent)
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertGreaterEqual(stats["records_skipped"]["no_organisation_named"], 5)
        self.assertGreaterEqual(stats["kept_by_description"], 1)

    def test_fetch_error(self):
        with mock.patch.object(fcpa.http, "fetch", return_value=http.Response(fcpa.LIST_URL, 403, {}, b"")):
            with self.assertRaises(RuntimeError):
                fcpa.fetch(self.tmp / "run")


if __name__ == "__main__":
    unittest.main()
