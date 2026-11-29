"""NRC escalated enforcement actions issued to reactor licensees (letter pages).

``letter_b.html`` is a cut of the real letter B page (3 plants, 9 actions, descriptions
shortened); ``index.html`` holds three letter links cut from the real reactor index. The test
of an action listed under two plants builds a second page from the first in the test.
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.http import Response  # noqa: E402
from diligraph.sources import nrc_enforcement as nrc  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "nrc_enforcement"
LETTER_B = FIXTURES / "letter_b.html"
INDEX = FIXTURES / "index.html"


class NrcTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=None, now="2026-11-29T06:00:00Z"):
        with mock.patch.object(nrc, "_now", return_value=now):
            return nrc.load(self.con, paths or {"letter_b": LETTER_B})

    def rec(self, native_id):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (native_id,)).fetchone()

    def parties(self, record_id):
        return [tuple(r) for r in self.con.execute(
            "SELECT role, name_as_written FROM record_party WHERE record_id = ? ORDER BY party_seq", (record_id,))]


class ParsingTests(NrcTestCase):
    def test_letter_links(self):
        links = nrc.letter_links(INDEX.read_text(encoding="utf-8"))
        self.assertEqual([x for x, _ in links], ["a", "b", "c"])
        self.assertEqual(links[1][1], nrc.INDEX_URL + "/b")

    def test_rows(self):
        rows = nrc.parse_page(LETTER_B.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 9)
        multi = next(r for r in rows if "EA-00-045" in r["numbers"])
        self.assertEqual(multi["numbers"], ["EA-00-045", "EA-00-053"])
        self.assertEqual(multi["facility"], "Beaver Valley 1 & 2")
        self.assertEqual(multi["dockets"], ["050-00334", "050-00412"])
        self.assertEqual(multi["action"]["action_type"], "NOV")
        self.assertEqual(multi["action"]["severity"], "SL III")

    def test_counts(self):
        stats = self.load()
        self.assertEqual(stats["rows_read"], 9)
        self.assertEqual(stats["records_loaded"], 9)
        self.assertEqual(stats["amounts_loaded"], 1)
        self.assertEqual(stats["penalty_text_not_loaded"], 1)
        self.assertEqual(stats["persons_skipped"], 0)

    def test_record_fields(self):
        self.load()
        r = self.rec("EA-12-254")
        self.assertEqual(r["record_type"], "enforcement_action")
        self.assertEqual(r["agency"], "NRC")
        self.assertEqual(r["title"], "EA-12-254: ORDER, Beaver Valley 1 & 2")
        self.assertEqual(r["event_date"], "2013-02-20")
        self.assertEqual(r["official_url"], "https://www.nrc.gov/docs/ML1233/ML12335A270.pdf")
        self.assertIsNone(r["summary"])
        self.assertEqual(self.parties(r["record_id"]), [("facility", "Beaver Valley 1 & 2")])

    def test_civil_penalty(self):
        self.load()
        r = self.rec("EA-96-462")
        self.assertEqual(r["amount_usd"], 100000.0)
        self.assertEqual(r["amount_kind"], "proposed civil penalty")
        self.assertTrue(r["official_url"].endswith("/reactor-licensees/ea96462"))
        w = self.rec("EA-95-252")
        self.assertIsNone(w["amount_usd"])
        self.assertEqual(json.loads(w["extra_json"])["civil_penalty_text"], "$ 80,000 W/drawal of CP")

    def test_semicolon_numbers_and_note(self):
        self.load()
        r = self.rec("EA-09-009")
        self.assertEqual(json.loads(r["extra_json"])["action_numbers"], ["EA-09-009", "EA-09-203"])
        o = self.rec("EA-02-124")
        self.assertEqual(self.parties(o["record_id"]), [("facility", "Byron 1 & 2")])
        self.assertEqual(json.loads(o["extra_json"])["plant_note"],
                         "ORDER applies to multiple Exelon and AmerGen facilities")
        white = self.rec("EA-11-014")            # "NOV (White)" in one line
        self.assertEqual(white["title"], "EA-11-014: NOV (White), Byron 2")

    def test_action_under_two_plants_is_one_record(self):
        text = LETTER_B.read_text(encoding="utf-8").replace("Byron 1 &amp; 2", "Clinton Power Station")
        other = self.tmp / "letter_c.html"
        other.write_text(text, encoding="utf-8")
        stats = self.load({"letter_b": LETTER_B, "letter_c": other})
        self.assertEqual(stats["rows_merged"], 9)
        r = self.rec("EA-02-124")
        self.assertEqual(self.parties(r["record_id"]), [("facility", "Byron 1 & 2"),
                                                        ("facility", "Clinton Power Station")])

    def test_idempotent(self):
        self.load()
        stats = self.load(now="2026-11-30T06:00:00Z")
        self.assertEqual(stats["records_unchanged"], 9)


class FetchTests(NrcTestCase):
    def fake(self, status_for, index_status=200):
        def fetch(url, **kw):
            if url == nrc.INDEX_URL:
                return Response(url, index_status, {}, INDEX.read_bytes() if index_status == 200 else b"")
            status = status_for(url)
            return Response(url, status, {}, LETTER_B.read_bytes() if status == 200 else b"")
        return fetch

    def test_failed_letter_recorded(self):
        with mock.patch.object(nrc.http, "fetch", side_effect=self.fake(lambda u: 404 if u.endswith("/a") else 200)), \
                mock.patch.object(nrc.time, "sleep"):
            paths = nrc.fetch(self.tmp)
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["failed"], {"a": 404})
        self.assertEqual(sorted(k for k in paths if k.startswith("letter_")), ["letter_b", "letter_c"])
        stats = self.load(paths)
        self.assertEqual(stats["withdrawal_skipped"], "not every letter page was read")

    def test_index_refused_falls_back_to_letters(self):
        with mock.patch.object(nrc.http, "fetch", side_effect=self.fake(lambda u: 200, index_status=403)), \
                mock.patch.object(nrc.time, "sleep"):
            paths = nrc.fetch(self.tmp)
        self.assertEqual(len([k for k in paths if k.startswith("letter_")]), 26)
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["letters_from"], "LETTERS constant")

    def test_every_letter_failing_raises(self):
        with mock.patch.object(nrc.http, "fetch", side_effect=self.fake(lambda u: 403)), \
                mock.patch.object(nrc.time, "sleep"):
            with self.assertRaises(nrc.FetchError):
                nrc.fetch(self.tmp)


if __name__ == "__main__":
    unittest.main()
