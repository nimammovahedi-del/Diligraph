"""FinCEN enforcement actions list.

Fixture: the table head and 12 of the 120 rows of the real table, copied verbatim; the
individuals named in three rows renamed "Zztest ...".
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
from diligraph.sources import fincen_enforcement as fin  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "fincen_enforcement" / "enforcement_actions.html"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class FincenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, body=None, status=200):
        body = FIX.read_bytes() if body is None else body
        with mock.patch.object(fin.http, "fetch", return_value=http.Response(fin.LIST_URL, status, {}, body)):
            return fin.fetch(self.tmp / "run")

    def load(self, paths, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(fin, "_now", return_value=now):
            return fin.load(self.con, paths, **kw)

    def test_names(self):
        self.assertEqual(fin.names("In the Matter of TD Bank, N.A. and TD Bank USA, N.A."),
                         ["TD Bank, N.A.", "TD Bank USA, N.A."])
        self.assertEqual(fin.names("In the Matter of Capital One, National Association"),
                         ["Capital One, National Association"])
        self.assertEqual(fin.names("In the Matter of Wachovia Bank, National Association, Charlotte, North Carolina"),
                         ["Wachovia Bank, National Association"])
        self.assertEqual(fin.names("In the Matter of Korea Exchange Bank, New York, New York"), ["Korea Exchange Bank"])
        self.assertEqual(fin.names("In the Matter of Doha Bank, New York Branch"), ["Doha Bank"])
        self.assertEqual(fin.names("In the Matter of Binance Holdings Limited, et. al. d/b/a Binance and Binance.com"),
                         ["Binance Holdings Limited d/b/a Binance and Binance.com"])
        self.assertEqual(fin.names("In the Matter of Artichoke Joe’s, a California Corporation d/b/a Artichoke "
                                   "Joe’s Casino"),
                         ["Artichoke Joe’s, a California Corporation d/b/a Artichoke Joe’s Casino"])
        self.assertEqual(fin.names("In the Matter of King Mail & Wireless Inc., and Ali Al Zztest"), ["Ali Al Zztest"])

    def test_load(self):
        stats = self.load(self.fetch())
        self.assertEqual(stats["rows_on_list"], 12)
        recs = {r["title"]: r for r in self.con.execute("SELECT * FROM record")}
        boa = recs["In the Matter of Bank of America, N.A."]
        self.assertEqual((boa["agency"], boa["record_type"], boa["event_date"]), ("FinCEN", "enforcement_action",
                                                                                  "2026-10-13"))
        self.assertEqual(boa["official_url"], "https://www.fincen.gov/system/files/2026-10/BoA-Consent-Order-"
                                              "Execution-Final.pdf")
        extra = json.loads(boa["extra_json"])
        self.assertEqual((extra["matter_number"], extra["financial_institution"]), ("2026-03", "Depository Institutions"))
        self.assertIn("In the Matter of Lee’s Snack Shop, Inc. and other respondents", recs)
        self.assertIn("Paxful, Inc. and Paxful USA, Inc.", recs)
        hsbc = self.con.execute("SELECT count(*) FROM record WHERE title LIKE '%HSBC%'").fetchone()[0]
        self.assertEqual(hsbc, 2)                          # same matter number, two orders
        parties = {r[0] for r in self.con.execute("SELECT name_as_written FROM record_party")}
        self.assertIn("Lee’s Snack Shop, Inc.", parties)
        self.assertNotIn("Eurobank", parties)
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertGreaterEqual(stats["persons_skipped"], 2)
        self.assertGreaterEqual(stats["records_skipped"]["no_organisation_named"], 3)
        roles = {r[0] for r in self.con.execute("SELECT DISTINCT role FROM record_party")}
        self.assertEqual(roles, {"respondent"})

    def test_withdrawal(self):
        self.load(self.fetch())
        n = self.con.execute("SELECT count(*) FROM record").fetchone()[0]
        body = FIX.read_text(encoding="utf-8")
        start = body.index("<tr", body.index("<tbody"))
        body = body[:start] + body[body.index("</tr>", start) + 5:]
        stats = self.load(self.fetch(body.encode()), now="2026-11-30T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        live = self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0]
        self.assertEqual(live, n - 1)

    def test_fetch_error(self):
        with self.assertRaises(RuntimeError):
            self.fetch(b"", status=403)


if __name__ == "__main__":
    unittest.main()
