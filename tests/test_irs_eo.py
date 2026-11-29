import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import irs_eo  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "irs_eo" / "eo1.csv"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class IrsEoTests(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def test_floor_subordinates_and_counts(self):
        stats = irs_eo.load(self.con, {"eo1": FIXTURE})
        self.assertEqual(stats["rows_read"], 116)
        self.assertEqual(stats["skipped"]["below_income_floor"], 75)
        self.assertEqual(stats["skipped"]["subordinate_chapter"], 16)
        self.assertEqual(stats["entities"], 23)
        self.assertTrue(all(int(k) >= irs_eo.MIN_INCOME_CD for k in stats["kept_by_income_cd"]))
        names = {r[0] for r in self.con.execute("SELECT legal_name FROM entity")}
        self.assertIn("BRIDGTON HOSPITAL", names)
        self.assertIn("BANGOR SYMPHONY ORCHESTRA", names)
        self.assertNotIn("PALMER SECOND BAPTIST CHURCH", names)              # income code 0
        self.assertFalse(any(n.startswith("BENEVOLENT & PROTECTIVE ORDER OF ELKS") for n in names))  # chapters

    def test_mapping(self):
        irs_eo.load(self.con, {"eo1": FIXTURE})
        e = self.con.execute("SELECT * FROM entity WHERE legal_name = 'BRIDGTON HOSPITAL'").fetchone()
        ein = self.con.execute("SELECT value FROM entity_identifier WHERE entity_id = ? AND scheme = 'ein'",
                               (e["entity_id"],)).fetchone()[0]
        self.assertEqual(e["entity_id"], db.stable_id("de", "irs_eo_ein", ein))
        self.assertEqual((e["entity_kind"], e["status"], e["hq_city"], e["hq_state"]),
                         ("nonprofit", "active", "BRIDGTON", "ME"))
        self.assertRegex(e["hq_postal"], r"^\d{5}-\d{4}$")
        authority = self.con.execute("SELECT entity_kind FROM entity WHERE legal_name LIKE 'ZZTEST COUNTY%'").fetchone()
        self.assertEqual(authority[0], "government")

    def test_persons_and_care_of_names_are_never_stored(self):
        stats = irs_eo.load(self.con, {"eo1": FIXTURE})
        self.assertEqual(stats["skipped"]["no_organisation_word"], 1)       # ZZTEST ROBERT JONES TR
        self.assertEqual(stats["skipped"]["ein_malformed"], 1)
        text = everything(self.con)
        self.assertNotIn("ROBERT JONES", text)
        self.assertNotIn("% ", text)                                        # ICO column
        self.assertNotIn("SOUSA", text)

    def test_rerun_changes_nothing(self):
        irs_eo.load(self.con, {"eo1": FIXTURE})
        again = irs_eo.load(self.con, {"eo1": FIXTURE})
        self.assertEqual(set(again["changes"].values()), {0})
        self.assertEqual(again["entities_not_in_this_file"], 0)

    def test_missing_columns_raise(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        bad = tmp / "eo2.csv"
        bad.write_text("EIN,NAME\n123456789,X HOSPITAL\n")
        with self.assertRaises(ValueError):
            irs_eo.load(self.con, {"eo2": bad})

    def test_fetch_reads_the_four_region_files(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        seen = []

        def fake(url, dest, **kw):
            seen.append(url)
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_text("x")
        with mock.patch.object(irs_eo.http, "download", side_effect=fake):
            paths = irs_eo.fetch(tmp)
        self.assertEqual(sorted(paths), ["eo1", "eo2", "eo3", "eo4"])
        self.assertEqual(seen[0], "https://www.irs.gov/pub/irs-soi/eo1.csv")


if __name__ == "__main__":
    unittest.main()
