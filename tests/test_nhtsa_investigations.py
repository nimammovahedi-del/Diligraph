"""NHTSA defect investigations. Fixture: a zip built in the GUESSED 11-field INV layout (the
route check did not decode the real file), names "Zztest"."""
import io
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
        self.assertEqual((stats["rows_read"], stats["investigations"], stats["records_loaded"]), (4, 3, 2))
        self.assertEqual(stats["persons_skipped"], 1)
        rec = self.con.execute("SELECT * FROM record WHERE native_id='PE24001'").fetchone()
        self.assertEqual(rec["title"], "Preliminary evaluation PE24001: Zztest Motor Company, Air bag inflator rupture")
        self.assertEqual((rec["event_date"], rec["resolved_date"], rec["record_type"]),
                         ("2024-01-05", "2024-09-01", "defect_investigation"))
        self.assertIn("MODEL B", rec["extra_json"])
        party = self.con.execute("SELECT role FROM record_party WHERE record_id=?", (rec["record_id"],)).fetchone()
        self.assertEqual(party[0], "manufacturer")

    def test_wrong_layout_fails(self):
        buf = Path(tempfile.mkdtemp()) / "FLAT_INV.zip"
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("FLAT_INV.txt", "1\tPE24001\tX\r\n")
        with self.assertRaises(inv.LayoutError):
            self.load(buf)


if __name__ == "__main__":
    unittest.main()
