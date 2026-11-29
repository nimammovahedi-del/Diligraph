"""NHTSA defect investigations. Fixture: 5 real rows of FLAT_INV.txt (second-round sample,
summaries cut at 300 characters) and one built row with a person-like name ("John Zztest")."""
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import nhtsa_investigations as inv  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "nhtsa_investigations" / "FLAT_INV.zip"


class InvTest(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, path):
        with mock.patch.object(inv, "_now", return_value="2026-11-29T06:00:00Z"):
            return inv.load(self.con, {"flat": path})

    def test_load(self):
        stats = self.load(FIX)
        self.assertEqual((stats["rows_read"], stats["investigations"], stats["records_loaded"]), (6, 4, 3))
        self.assertEqual(stats["persons_skipped"], 1)
        rec = self.con.execute("SELECT * FROM record WHERE native_id='AQ25002'").fetchone()
        self.assertEqual(rec["title"], "Audit query AQ25002: Tesla, Inc., Compliance with Standing General Order "
                                       "2021-01 Reporting Requirements")
        self.assertEqual((rec["event_date"], rec["resolved_date"], rec["record_type"]),
                         ("2025-08-20", None, "defect_investigation"))
        self.assertIn("\u201cODI\u201d", rec["summary"])               # UTF-8 read as UTF-8
        old = self.con.execute("SELECT * FROM record WHERE native_id='C85007'").fetchone()
        self.assertEqual((old["event_date"], old["resolved_date"]), ("1985-06-19", "1989-05-18"))
        self.assertEqual(json.loads(old["extra_json"])["recall_campaigns"], ["66V003000", "66V178000"])
        pace = self.con.execute("SELECT extra_json FROM record WHERE native_id='AQ08001'").fetchone()[0]
        self.assertEqual(json.loads(pace)["model_years"], ["2003", "2004"])
        party = self.con.execute("SELECT role, name_as_written FROM record_party WHERE record_id=?",
                                 (rec["record_id"],)).fetchone()
        self.assertEqual(tuple(party), ("manufacturer", "Tesla, Inc."))

    def test_wrong_layout_fails(self):
        buf = Path(tempfile.mkdtemp()) / "FLAT_INV.zip"
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("FLAT_INV.txt", "1\tPE24001\tX\r\n")
        with self.assertRaises(inv.LayoutError):
            self.load(buf)


if __name__ == "__main__":
    unittest.main()
