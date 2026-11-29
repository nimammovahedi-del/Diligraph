"""Federal Register consent decree notices (DOJ).

Fixtures: ``y2026_p001.json`` is a cut of the real API response (8 of its 20 results, count and
total_pages edited; one defendant who is an individual renamed "Zztest ..."). ``y2019_p001.json``
holds one real result of the same response with its number and date edited, as a second year.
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
from diligraph.sources import _notices, fedreg_consent_decrees as fr  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "fedreg_consent_decrees"
EMPTY = json.dumps({"count": 0, "total_pages": 0, "results": []}).encode()


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class CaptionTest(unittest.TestCase):
    def test_title_caption(self):
        item = {"title": "United States v. KKR & Co. Inc., et al.; Proposed Final Judgment and Competitive Impact "
                         "Statement"}
        self.assertEqual(fr.caption(item), ("KKR & Co. Inc., et al.", "title"))

    def test_excerpt_caption_needs_terminator(self):
        cut = {"title": "Notice of Lodging", "excerpts": "and should refer to United States et al. v. Nucor Steel"}
        self.assertIsNone(fr.caption(cut))
        cited = {"title": "Notice", "excerpts": "See also United States v. BNS, Inc., 858 F.2d 456, 464 (9th Cir.)"}
        self.assertIsNone(fr.caption(cited))
        ok = {"title": "Notice", "excerpts": 'in the lawsuit entitled <span class="match">United States</span> v. '
                                             'Steri-Tech, Inc., Civil Action No. 3:25-cv-01319.'}
        self.assertEqual(fr.caption(ok), ("Steri-Tech, Inc.", "excerpt"))

    def test_defendant_split(self):
        names = fr.defendant_names("Real Estate Remediation, LLC; Zztest Blakeney; GB Services, LLC; and G&H "
                                   "Ventures, LLC")
        self.assertEqual(names, ["Real Estate Remediation, LLC", "Zztest Blakeney", "GB Services, LLC",
                                 "G&H Ventures, LLC"])


class FedRegTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, overrides=None):
        pages = {fr.page_url(2026, 1): (FIX / "y2026_p001.json").read_bytes(),
                 fr.page_url(2019, 1): (FIX / "y2019_p001.json").read_bytes()}
        pages.update(overrides or {})
        self.calls = []

        def fake(url, **kw):
            self.calls.append(url)
            body = pages.get(url, EMPTY)
            if isinstance(body, int):
                return http.Response(url, body, {}, b"error")
            return http.Response(url, 200, {}, body)

        with mock.patch.object(fr.http, "fetch", side_effect=fake), \
                mock.patch.object(fr, "_now_year", return_value=2026), mock.patch.object(fr, "FIRST_YEAR", 2018):
            return fr.fetch(self.tmp / "run")

    def load(self, paths, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(fr, "_now", return_value=now):
            return fr.load(self.con, paths, **kw)

    def test_fetch_windows_by_year(self):
        paths = self.fetch()
        self.assertEqual(len(self.calls), 9)            # 2026 .. 2018, one page each
        self.assertIn("conditions%5Bpublication_date%5D%5Byear%5D=2026", self.calls[0])
        self.assertIn("conditions%5Bterm%5D=%22consent+decree%22", self.calls[0])
        self.assertIn("conditions%5Bagencies%5D%5B%5D=justice-department", self.calls[0])
        log = json.loads(paths["fetch_log"].read_text())
        self.assertTrue(log["complete"])

    def test_load(self):
        stats = self.load(self.fetch())
        self.assertEqual(stats["records_read"], 9)
        ids = [r[0] for r in self.con.execute("SELECT native_id FROM record ORDER BY native_id")]
        self.assertEqual(ids, ["2019-01234", "2026-17200", "2026-18136", "2026-18820", "2026-20112", "2026-22832",
                               "2026-23678"])
        rec = self.con.execute("SELECT * FROM record WHERE native_id='2026-23678'").fetchone()
        self.assertEqual(rec["record_type"], "consent_decree_notice")
        self.assertEqual(rec["agency"], "DOJ")
        self.assertEqual(rec["event_date"], "2026-11-20")
        self.assertTrue(rec["official_url"].startswith("https://www.federalregister.gov/documents/2026/11/20/"
                                                       "2026-23678/"))
        self.assertIsNone(rec["amount_usd"])
        parties = [tuple(r) for r in self.con.execute(
            "SELECT record_id, role, name_as_written FROM record_party ORDER BY record_id, party_seq")]
        self.assertIn(("fedreg_consent_decrees:2026-23678", "defendant", "Morton Thiokol, Inc."), parties)
        self.assertIn(("fedreg_consent_decrees:2026-18136", "defendant", "KKR & Co. Inc."), parties)
        names = [p[2] for p in parties if p[0].endswith("2026-17200")]
        self.assertEqual(names, ["Real Estate Remediation, LLC", "GB Services, LLC", "G&H Ventures, LLC"])
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertGreaterEqual(stats["persons_skipped"], 1)
        self.assertGreaterEqual(stats["government_skipped"], 1)            # City of Akron
        self.assertEqual(stats["records_skipped"].get("no_caption"), 1)

    def test_idempotent_and_withdrawal(self):
        paths = self.fetch()
        self.load(paths)
        before = [tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")]
        stats = self.load(paths, now="2026-11-29T06:00:00Z")
        self.assertEqual(stats["records_unchanged"], 7)
        self.assertEqual(stats["records_withdrawn"], 0)
        self.assertEqual(before, [tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")])

    def test_incomplete_fetch_withdraws_nothing(self):
        self.load(self.fetch())
        paths = self.fetch({fr.page_url(2019, 1): 500})
        stats = self.load(paths, now="2026-11-29T06:00:00Z")
        self.assertIn("withdrawal_skipped", stats)
        live = self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0]
        self.assertEqual(live, 7)

    def test_first_page_failure_raises(self):
        with self.assertRaises(RuntimeError):
            self.fetch({fr.page_url(2026, 1): 503})

    def test_title_caption_with_individual_is_rebuilt(self):
        item = {"document_number": "2026-00001", "publication_date": "2026-01-02", "html_url": "https://x/y",
                "title": "United States v. Acme Holdings Corp. and Zztest Person; Proposed Final Judgment"}
        stats = _notices.new_stats(caption_from={})
        nid, rec, ps = fr.build(item, stats)
        self.assertEqual(rec["title"], "United States v. Acme Holdings Corp. and others; Proposed Final Judgment")
        self.assertEqual([p["name"] for p in ps], ["Acme Holdings Corp."])

    def test_limit(self):
        stats = self.load(self.fetch(), limit=3)
        self.assertEqual(stats["records_read"], 3)


class NotesHelperTest(unittest.TestCase):
    def test_split_keeps_joined_names(self):
        self.assertEqual(_notices.split_names("The Fidelity and Deposit Company of Maryland"),
                         ["The Fidelity and Deposit Company of Maryland"])
        self.assertEqual(_notices.split_names("Industrial and Commercial Bank of China Ltd."),
                         ["Industrial and Commercial Bank of China Ltd."])
        self.assertEqual(_notices.split_names("Zztest-Coto and Global Financial Institution LLC"),
                         ["Zztest-Coto", "Global Financial Institution LLC"])
        self.assertEqual(_notices.split_names("Goldman Sachs Group and Goldman Sachs Bank USA"),
                         ["Goldman Sachs Group", "Goldman Sachs Bank USA"])


if __name__ == "__main__":
    unittest.main()
