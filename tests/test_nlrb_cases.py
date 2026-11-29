"""NLRB recent filings (CA charges against employers).

Fixtures: ``page_0000.html`` is a cut of the real list (the result header and 5 of its 20
filing blocks, copied verbatim). ``page_0001.html`` has two blocks of the same shape written
for the test: a company case with "Date Closed" / "Reason Closed" fields (not in the sample;
their labels are assumed) and a case named after an individual ("Zztest Person").
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import nlrb_cases as nlrb  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "nlrb_cases"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class NlrbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, pages=None, store=None, sub="run"):
        pages = pages or {nlrb.page_url(0): (FIX / "page_0000.html").read_bytes(),
                          nlrb.page_url(1): (FIX / "page_0001.html").read_bytes(),
                          nlrb.page_url(2): b"<html><body>no filings</body></html>"}
        self.calls = []

        def fake(url, **kw):
            self.calls.append(url)
            if url not in pages:
                return http.Response(url, 404, {}, b"no")
            return http.Response(url, 200, {}, pages[url])

        with mock.patch.object(nlrb.http, "fetch", side_effect=fake), \
                mock.patch.object(nlrb, "_now", return_value="2026-11-28T06:00:00Z"), \
                mock.patch.dict(os.environ, {"DILIGRAPH_CACHE": str(store)} if store else {}):
            if not store:
                os.environ.pop("DILIGRAPH_CACHE", None)
            return nlrb.fetch(self.tmp / sub)

    def load(self, paths, **kw):
        with mock.patch.object(nlrb, "_now", return_value="2026-11-28T06:00:00Z"):
            return nlrb.load(self.con, paths, **kw)

    def test_parse(self):
        parsed = nlrb.parse_page((FIX / "page_0000.html").read_text())
        self.assertEqual(parsed["total"], 522607)
        self.assertEqual(len(parsed["filings"]), 5)
        f = parsed["filings"][0]
        self.assertEqual((f["name"], f["case_number"], f["href"]), ("Cutting Edge Elite", "10-CA-400063",
                                                                     "/case/10-CA-400063"))
        self.assertEqual(f["fields"]["Location"], "Kennesaw, GA")
        self.assertEqual(nlrb.location("Saratoga Springs, NY"), ("Saratoga Springs", "NY"))
        self.assertEqual(nlrb.case_type("19-CB-400111"), "CB")

    def test_load(self):
        paths = self.fetch()
        self.assertEqual(self.calls, [nlrb.page_url(0), nlrb.page_url(1), nlrb.page_url(2)])
        stats = self.load(paths)
        rows = {r["native_id"]: r for r in self.con.execute("SELECT * FROM record")}
        self.assertEqual(sorted(rows), ["03-CA-400114", "21-CA-399990"])
        rec = rows["21-CA-399990"]
        self.assertEqual(rec["record_type"], "charge_filed")
        self.assertEqual(rec["agency"], "NLRB")
        self.assertEqual(rec["status"], "Closed")
        self.assertEqual(rec["event_date"], "2026-11-20")
        self.assertEqual(rec["resolved_date"], "2026-11-25")
        self.assertEqual(rec["official_url"], "https://www.nlrb.gov/case/21-CA-399990")
        self.assertEqual((rec["addr_city"], rec["addr_state"]), ("Carson", "CA"))
        extra = json.loads(rec["extra_json"])
        self.assertEqual(extra["reason_closed"], "Withdrawal Non-adjusted")
        party = self.con.execute("SELECT * FROM record_party WHERE record_id='nlrb_cases:21-CA-399990'").fetchone()
        self.assertEqual((party["role"], party["name_as_written"], party["addr_city"], party["addr_state"]),
                         ("respondent", "Acme Widget Company, LLC", "Carson", "CA"))
        self.assertEqual(rows["03-CA-400114"]["status"], "Open")
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertEqual(stats["records_skipped"]["case_type_CB"], 1)
        self.assertEqual(stats["government_skipped"], 1)          # U.S. Postal Service
        self.assertEqual(stats["persons_skipped"], 3)              # two names without an org word, one person

    def test_store_keeps_older_filings(self):
        store = self.tmp / "cache"
        self.load(self.fetch(store=store, sub="a"))
        only_first = {nlrb.page_url(0): (FIX / "page_0000.html").read_bytes(),
                      nlrb.page_url(1): b"<html><body>no filings</body></html>"}
        paths = self.fetch(pages=only_first, store=store, sub="b")
        self.assertIn("kept", paths)
        con2 = db.create()
        self.addCleanup(con2.close)
        with mock.patch.object(nlrb, "_now", return_value="2026-11-29T06:00:00Z"):
            stats = nlrb.load(con2, paths)
        ids = sorted(r[0] for r in con2.execute("SELECT native_id FROM record"))
        self.assertEqual(ids, ["03-CA-400114", "21-CA-399990"])    # the second from the store
        self.assertGreater(stats["kept_read"], 0)
        kept = con2.execute("SELECT extra_json FROM record WHERE native_id='21-CA-399990'").fetchone()[0]
        self.assertEqual(json.loads(kept)["status_seen_at"], "2026-11-28T06:00:00Z")


if __name__ == "__main__":
    unittest.main()
