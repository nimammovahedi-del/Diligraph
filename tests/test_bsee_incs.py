"""BSEE incidents of noncompliance. Fixture: the header and 10 real rows of
INCSRawData/mv_incs_by_oper.txt (second-round sample), zipped as BSEE ships it."""
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import bsee_incs as bs  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "bsee_incs" / "INCSRawData.zip"


class BseeTest(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, path):
        with mock.patch.object(bs, "_now", return_value="2026-11-29T06:00:00Z"):
            return bs.load(self.con, {"zip": path})

    def test_load(self):
        stats = self.load(FIX)
        self.assertEqual((stats["rows_read"], stats["operator_years"], stats["records_loaded"]), (10, 3, 3))
        rec = self.con.execute("SELECT * FROM record WHERE native_id='03035-2022'").fetchone()
        self.assertEqual(rec["title"], "Incidents of noncompliance 2022: Fieldwood Energy Offshore LLC (11 INCs)")
        self.assertEqual(rec["summary"], "8 warnings, 3 component shut-ins, 0 facility shut-ins on 6 dates")
        self.assertEqual((rec["event_date"], rec["record_type"], rec["agency"]), ("2022-03-17", "noncompliance_summary",
                                                                                 "BSEE"))
        self.assertEqual(json.loads(rec["extra_json"])["first_issue_date"], "2022-01-12")
        party = self.con.execute("SELECT identifiers_json FROM record_party WHERE record_id=?",
                                 (rec["record_id"],)).fetchone()[0]
        self.assertEqual(json.loads(party), {"bsee_company_number": "03035"})

    def test_operator_names(self):
        self.assertIsNone(bs.operator_reason("Peregrine Oil & Gas II, LLC"))
        self.assertIsNone(bs.operator_reason("LLOG Exploration Offshore, L.L.C."))
        self.assertIsNone(bs.operator_reason("WesternGeco"))
        self.assertIsNotNone(bs.operator_reason("The Estate of Zztest J. Person"))
        self.assertIsNotNone(bs.operator_reason("B. E. Zztest III"))

    def test_wrong_header(self):
        path = Path(tempfile.mkdtemp()) / "INCSRawData.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("INCSRawData/mv_incs_by_oper.txt", '"A","B"\r\n1,2\r\n')
        with self.assertRaises(bs.LayoutError):
            self.load(path)


if __name__ == "__main__":
    unittest.main()
