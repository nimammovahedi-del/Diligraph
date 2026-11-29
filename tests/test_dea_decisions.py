"""DEA registrant decisions. Fixture: built in the Federal Register API shape of the CPSC sample
with titles of the form seen in the route check ("<registrant>; Decision and Order"), names
replaced by "Zztest"."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import dea_decisions as dea  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "dea_decisions" / "page_001.json"


class DeaTest(unittest.TestCase):
    def test_load_keeps_organisations_only(self):
        con = db.create()
        self.addCleanup(con.close)
        with mock.patch.object(dea, "_now", return_value="2026-11-29T06:00:00Z"):
            stats = dea.load(con, {"page_001": FIX})
        names = {r[0] for r in con.execute("SELECT name_as_written FROM record_party")}
        self.assertEqual(names, {"Zztest Care Pharmacy, LLC", "Zztest Wholesale Drug Co., Inc."})
        self.assertEqual(stats["persons_skipped"], 2)
        self.assertEqual(stats["records_skipped"]["no_registrant_in_title"], 1)
        rec = con.execute("SELECT * FROM record WHERE native_id='2026-20002'").fetchone()
        self.assertEqual((rec["agency"], rec["record_type"], rec["event_date"]), ("DEA", "registration_decision",
                                                                                 "2026-09-15"))
        self.assertNotIn("Wright", " ".join(str(v) for r in con.execute("SELECT * FROM record") for v in tuple(r)))

    def test_credential(self):
        self.assertTrue(dea.person_with_credential("Jane Zztest, N.P."))
        self.assertTrue(dea.person_with_credential("Mary Ann Zztest, APRN"))
        self.assertFalse(dea.person_with_credential("Zztest Medical Group, P.A."))

    def test_fetch_failure_raises(self):
        from diligraph import http
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(dea._routesb.http, "fetch", return_value=http.Response("u", 503, {}, b"")):
            with self.assertRaises(RuntimeError):
                dea.fetch(tmp)


if __name__ == "__main__":
    unittest.main()
