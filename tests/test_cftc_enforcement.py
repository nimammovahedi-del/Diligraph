"""CFTC enforcement actions list.

Fixtures: the table rows of the real page 0 (rows 1-4) and rows 8-10 as page 1, copied verbatim
with the pager cut to two pages; individuals' names (link texts and document file names)
replaced by "Zztest ...".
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
from diligraph.sources import cftc_enforcement as cftc  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "cftc_enforcement"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class CftcTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, store=None, sub="run", overrides=None):
        pages = {cftc.page_url(0): (FIX / "page_0000.html").read_bytes(),
                 cftc.page_url(1): (FIX / "page_0001.html").read_bytes()}
        pages.update(overrides or {})
        self.calls = []

        def fake(url, **kw):
            self.calls.append(url)
            body = pages.get(url)
            if body is None or isinstance(body, int):
                return http.Response(url, body or 404, {}, b"no")
            return http.Response(url, 200, {}, body)

        env = {"DILIGRAPH_CACHE": str(store)} if store else {}
        with mock.patch.object(cftc.http, "fetch", side_effect=fake), mock.patch.dict(os.environ, env, clear=False):
            if not store:
                os.environ.pop("DILIGRAPH_CACHE", None)
            return cftc.fetch(self.tmp / sub)

    def load(self, paths, **kw):
        with mock.patch.object(cftc, "_now", return_value="2026-11-28T06:00:00Z"):
            return cftc.load(self.con, paths, **kw)

    def test_parse_and_names(self):
        parsed = cftc.parse_page((FIX / "page_0000.html").read_text())
        self.assertEqual(parsed["last_page"], 1)
        self.assertEqual(len(parsed["rows"]), 4)
        self.assertEqual(cftc.document_names(" Complaint, CFTC v. Backward Hat Capital Fund LP, et al."),
                         (["Backward Hat Capital Fund LP"], "defendant", "Complaint"))
        self.assertEqual(cftc.document_names("Consent Order: Zztest-Coto and Global Financial Institution LLC"),
                         (["Zztest-Coto", "Global Financial Institution LLC"], "respondent", "Consent Order"))
        names, _, _ = cftc.document_names("Order: Acme Trading LLC and Beta Comm…")
        self.assertEqual(names, ["Acme Trading LLC"])          # the cut name is dropped

    def test_fetch_and_load(self):
        paths = self.fetch()
        self.assertEqual(self.calls, [cftc.page_url(0), cftc.page_url(1)])
        stats = self.load(paths)
        rows = {r["native_id"]: r for r in self.con.execute("SELECT * FROM record")}
        self.assertEqual(sorted(rows), ["9299-26", "9304-26", "9328-26"])
        rec = rows["9328-26"]
        self.assertEqual(rec["agency"], "CFTC")
        self.assertEqual(rec["record_type"], "enforcement_action")
        self.assertEqual(rec["event_date"], "2026-11-20")
        self.assertEqual(rec["official_url"], "https://www.cftc.gov/PressRoom/PressReleases/9328-26")
        extra = json.loads(rec["extra_json"])
        self.assertEqual(extra["documents_total"], 4)
        parties = [tuple(r) for r in self.con.execute(
            "SELECT record_id, role, name_as_written FROM record_party ORDER BY record_id")]
        self.assertEqual(parties, [("cftc_enforcement:9299-26", "respondent", "Global Financial Institution LLC"),
                                   ("cftc_enforcement:9304-26", "respondent", "Cash FX Group"),
                                   ("cftc_enforcement:9328-26", "defendant", "Backward Hat Capital Fund LP")])
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertGreaterEqual(stats["persons_skipped"], 10)
        self.assertEqual(stats["records_skipped"]["no_organisation_named"], 4)

    def test_store_continues_archive(self):
        store = self.tmp / "cache"
        with mock.patch.object(cftc, "HEAD_PAGES", 1), mock.patch.object(cftc, "TIME_BUDGET_SECONDS", -1):
            paths = self.fetch(store=store, sub="a")          # the budget stops after page 0
        state = json.loads((store / SOURCE_DIR / "state.json").read_text())
        self.assertEqual(state["next_page"], 1)
        self.assertEqual(sorted(k for k in paths if k.startswith("page_")), ["page_0000"])
        with mock.patch.object(cftc, "HEAD_PAGES", 1):
            paths = self.fetch(store=store, sub="b")
        self.assertEqual(self.calls, [cftc.page_url(0), cftc.page_url(1)])
        state = json.loads((store / SOURCE_DIR / "state.json").read_text())
        self.assertEqual(state["next_page"], "done")
        with mock.patch.object(cftc, "HEAD_PAGES", 1):
            paths = self.fetch(store=store, sub="c")          # archive done: the head only
        self.assertEqual(self.calls, [cftc.page_url(0)])
        self.assertIn("page_0001", paths)                     # read again from the store
        self.load(paths)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record").fetchone()[0], 3)

    def test_idempotent(self):
        paths = self.fetch()
        self.load(paths)
        stats = self.load(paths)
        self.assertEqual(stats["records_unchanged"], 3)


SOURCE_DIR = cftc.SOURCE_ID

if __name__ == "__main__":
    unittest.main()
