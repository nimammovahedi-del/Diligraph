"""NYDFS enforcement actions list.

Fixture: the header row and 10 of the 121 rows of the real table, copied verbatim; the
individuals named in two rows renamed "Zztest ...".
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
from diligraph.sources import nydfs_enforcement as dfs  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "nydfs_enforcement" / "enforcement_actions.html"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class NydfsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, body=None, status=200):
        body = FIX.read_bytes() if body is None else body
        with mock.patch.object(dfs.http, "fetch", return_value=http.Response(dfs.LIST_URL, status, {}, body)):
            return dfs.fetch(self.tmp / "run")

    def load(self, paths, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(dfs, "_now", return_value=now):
            return dfs.load(self.con, paths, **kw)

    def test_names(self):
        self.assertEqual(dfs.names("Department of Financial Services Issues Consent Order to Goldman Sachs Group and "
                                   "Goldman Sachs Bank USA"), ["Goldman Sachs Group", "Goldman Sachs Bank USA"])
        self.assertEqual(dfs.names("Department of Financial Services Issues Amended Consent Order Pursuant to BL "
                                   "Section 39 to First Central Savings Bank"), ["First Central Savings Bank"])
        self.assertEqual(dfs.names("Department of Financial Services Issues Consent Order to Bank Hapoalim, B.M. and "
                                   "Bank Hapoalim, B.M., New York Branches"),
                         ["Bank Hapoalim B.M.", "Bank Hapoalim B.M."])
        self.assertEqual(dfs.names("Department of Financial Services lifts the Consent Order issued to United "
                                   "International Bank that has been in effect since July 1, 2013."),
                         ["United International Bank"])
        self.assertEqual(dfs.names("Order Granting Temporary Relief to Covid-19 Affected Regulated Entities"), [])

    def test_load(self):
        stats = self.load(self.fetch())
        titles = {r["title"]: r for r in self.con.execute("SELECT * FROM record")}
        self.assertEqual(stats["rows_on_list"], 10)
        rocket = titles["Department of Financial Services Issues Consent Order to Rocket Mortgage, LLC"]
        self.assertEqual(rocket["agency"], "NYDFS")
        self.assertEqual(rocket["event_date"], "2026-11-19")
        self.assertEqual(rocket["official_url"],
                         "https://www.dfs.ny.gov/industry-guidance/enforcement-discipline/"
                         "ea20261119-order-rocket-mortgage")
        rhine = titles["Department of Financial Services Issues Consent Order to Rhinebeck Bank"]
        self.assertEqual(rhine["status"], "Satisfaction Date: 2026-04-22")
        self.assertEqual(json.loads(rhine["extra_json"])["category"], "Banks and Trusts")
        names = sorted(r[0] for r in self.con.execute("SELECT name_as_written FROM record_party"))
        self.assertIn("MH Pillars, Inc. D/B/A Payza", names)
        self.assertIn("Blue Global LLC", names)
        self.assertIn("The Fidelity and Deposit Company of Maryland", names)
        self.assertIn("Industrial and Commercial Bank of China Ltd.", names)
        self.assertNotIn("Swedbank", names)                     # no organisation word: not loaded
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertIn("Department of Financial Services Issues Order of Cease and Desist to MH Pillars, Inc. D/B/A "
                      "Payza; Obopay, Inc. and other respondents", titles)
        self.assertGreaterEqual(stats["persons_skipped"], 3)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record_party WHERE name_as_written LIKE '%Zztest%'")
                         .fetchone()[0], 0)

    def test_withdrawal(self):
        self.load(self.fetch())
        n = self.con.execute("SELECT count(*) FROM record").fetchone()[0]
        body = FIX.read_text()
        start = body.index("<tr><td>2026-11-19")
        body = body[:start] + body[body.index("</tr>", start) + 5:]
        stats = self.load(self.fetch(body.encode()), now="2026-11-29T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        live = self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0]
        self.assertEqual(live, n - 1)

    def test_fetch_error(self):
        with self.assertRaises(RuntimeError):
            self.fetch(b"", status=503)


if __name__ == "__main__":
    unittest.main()
