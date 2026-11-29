"""OFCCP conciliation agreements list.

Fixture: the FY 2025 Financial table whole and 8 rows of the FY 2024 Financial and
Non-Financial tables, each under its real heading, copied verbatim.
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
from diligraph.sources import ofccp_conciliation as ofccp  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "ofccp_conciliation" / "conciliation_agreements.html"


class OfccpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, body=None, status=200):
        body = FIX.read_bytes() if body is None else body
        with mock.patch.object(ofccp.http, "fetch", return_value=http.Response(ofccp.LIST_URL, status, {}, body)):
            return ofccp.fetch(self.tmp / "run")

    def load(self, paths, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(ofccp, "_now", return_value=now):
            return ofccp.load(self.con, paths, **kw)

    def test_clean_name(self):
        self.assertEqual(ofccp.clean_name("Avis Budget Group, Inc. - Miami"), ("Avis Budget Group, Inc.", "Miami"))
        self.assertEqual(ofccp.clean_name("CyraCom International, Inc. (Houston)"),
                         ("CyraCom International, Inc.", "(Houston)"))
        self.assertEqual(ofccp.clean_name("Intercontinental Exchange – ICE Data Services, Inc.")[0],
                         "Intercontinental Exchange – ICE Data Services, Inc.")
        self.assertEqual(ofccp.clean_name("US Foods, Inc. (July 2019) and Addendum (September 2023)")[0],
                         "US Foods, Inc.")
        self.assertEqual(ofccp.month_date("11/24"), "2024-11-01")
        self.assertEqual(ofccp.month_date("9/21"), "2021-09-01")
        self.assertIsNone(ofccp.month_date("13/21"))

    def test_load(self):
        stats = self.load(self.fetch())
        self.assertEqual(stats["rows_on_list"], 7)
        self.assertEqual(stats["listed_twice"], 1)              # Four Rivers: financial and non-financial
        recs = {r["name_as_written"]: r for r in self.con.execute("SELECT * FROM record")}
        abiomed = recs["Abiomed, Inc."]
        self.assertEqual((abiomed["agency"], abiomed["record_type"], abiomed["event_date"]),
                         ("OFCCP", "conciliation_agreement", "2024-11-01"))
        self.assertEqual(abiomed["official_url"], "https://www.dol.gov/sites/dolgov/files/OFCCP/foia/files/"
                                                  "2024-11-05_Abiomed_CA_208301_NE_Redacted.pdf")
        self.assertIn("compliance review", abiomed["summary"])
        extra = json.loads(abiomed["extra_json"])
        self.assertEqual((extra["agreement_kind"], extra["fiscal_year"]), ("financial", 2025))
        self.assertIn("first day of that month", extra["date_note"])
        four = json.loads(recs["Four Rivers Nuclear Partnership, LLC"]["extra_json"])
        self.assertEqual(len(four["listed_under"]), 2)
        cyra = recs["CyraCom International, Inc. (Houston)"]
        self.assertEqual(json.loads(cyra["extra_json"])["name_note"], "(Houston)")
        party = {r[0] for r in self.con.execute("SELECT name_as_written FROM record_party")}
        self.assertIn("CyraCom International, Inc.", party)
        self.assertNotIn("CyraCom International, Inc. (Houston)", party)
        self.assertEqual(stats["records_loaded"], 6)

    def test_fetch_error(self):
        with self.assertRaises(RuntimeError):
            self.fetch(b"", status=500)


if __name__ == "__main__":
    unittest.main()
