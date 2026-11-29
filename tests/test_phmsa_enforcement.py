"""PHMSA pipeline enforcement cases (page-data JSON of the enforcement data site).

Fixture: the route check kept only the first 400 bytes of the file, so the fixture holds the one
real case seen there (EnLink, verbatim) and three cases built in the same shape ("Zztest" names):
a company, a city (government) and a person-like operator name.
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
from diligraph.sources import phmsa_enforcement as ph  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "phmsa_enforcement" / "cases.json"


class PhmsaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, body=None, status=200):
        body = FIX.read_bytes() if body is None else body
        with mock.patch.object(ph.http, "fetch", return_value=http.Response(ph.DATA_URL, status, {}, body)):
            return ph.fetch(self.tmp / "run")

    def load(self, paths, **kw):
        with mock.patch.object(ph, "_now", return_value="2026-11-29T06:00:00Z"):
            return ph.load(self.con, paths, **kw)

    def test_load(self):
        stats = self.load(self.fetch())
        self.assertEqual((stats["cases_in_file"], stats["records_loaded"]), (4, 2))
        self.assertEqual((stats["government_skipped"], stats["persons_skipped"]), (1, 1))
        rec = self.con.execute("SELECT * FROM record WHERE native_id='32026022NOPV'").fetchone()
        self.assertEqual(rec["title"], "Notice of probable violation 32026022NOPV: ENLINK PROCESSING SERVICES, LLC")
        self.assertEqual((rec["agency"], rec["status"], rec["event_date"], rec["resolved_date"], rec["amount_usd"]),
                         ("PHMSA", "OPEN", "2026-11-02", None, None))
        self.assertEqual(rec["official_url"], ph.LIST_PAGE)
        extra = json.loads(rec["extra_json"])
        self.assertEqual((extra["region"], extra["official_url_kind"]), ("Central", "list_page"))
        party = self.con.execute("SELECT * FROM record_party WHERE record_id=?", (rec["record_id"],)).fetchone()
        self.assertEqual(party["role"], "respondent")
        self.assertEqual(json.loads(party["identifiers_json"]), {"phmsa_operator_id": "32005"})
        wl = self.con.execute("SELECT resolved_date, title FROM record WHERE native_id='42025001W'").fetchone()
        self.assertEqual(wl[0], "2025-03-10")
        self.assertTrue(wl[1].startswith("Warning letter"))
        self.assertIsNone(self.con.execute("SELECT 1 FROM record_party WHERE name_as_written LIKE '%Smith%'").fetchone())

    def test_idempotent_and_withdrawal(self):
        paths = self.fetch()
        self.load(paths)
        again = self.load(paths)
        self.assertEqual((again["records_inserted"], again["records_unchanged"]), (0, 2))
        doc = json.loads(FIX.read_text())
        doc["result"]["data"]["postgres"]["sc_cases"] = doc["result"]["data"]["postgres"]["sc_cases"][:1]
        stats = self.load(self.fetch(json.dumps(doc).encode()))
        self.assertEqual(stats["records_withdrawn"], 1)

    def test_amount_only_from_a_named_field(self):
        self.assertEqual(ph._amount({"assessedPenalty": 125000}), (125000.0, "assessed penalty"))
        self.assertEqual(ph._amount({"proposedPenalty": 125000}), (None, None))
        self.assertEqual(ph._amount({"consentOrder": "Y"}), (None, None))

    def test_fetch_refuses_other_shapes(self):
        with self.assertRaises(RuntimeError):
            self.fetch(b'{"result": {}}')
        with self.assertRaises(RuntimeError):
            self.fetch(b"", status=403)


if __name__ == "__main__":
    unittest.main()
