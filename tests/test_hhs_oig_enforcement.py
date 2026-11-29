import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import _health  # noqa: E402
from diligraph.sources import hhs_oig_enforcement as oig  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "hhs_oig_enforcement"
PATHS = {"cmp_page_001": FIX / "cmp_page_001.html", "cmp_page_002": FIX / "cmp_page_002.html",
         "cia_page_001": FIX / "cia_page_001.html"}


class OigTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=None, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(oig, "_now", return_value=now):
            return oig.load(self.con, paths or PATHS, **kw)

    def rec(self, nid):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (nid,)).fetchone()

    def names(self, nid):
        return [p["name_as_written"] for p in self.con.execute(
            "SELECT * FROM record_party WHERE record_id = ? ORDER BY party_seq", (f"hhs_oig_enforcement:{nid}",))]


class CmpTests(OigTestCase):
    def test_cmp_record(self):
        stats = self.load()
        self.assertEqual(stats["records_loaded"], 60)
        nid = ("cmp:access-home-care-solutions-agreed-to-pay-375000-for-allegedly-violating-the-civil-monetary-"
               "penalties-law-by-employing-an-excluded-individual")
        r = self.rec(nid)
        self.assertEqual((r["record_type"], r["agency"]), ("civil_monetary_penalty", "HHS-OIG"))
        self.assertEqual(r["event_date"], "2026-10-02")
        self.assertEqual(r["official_url"], "https://oig.hhs.gov/fraud/enforcement/" + nid[4:] + "/")
        self.assertIsNone(r["amount_usd"])        # $375,000 is only in the headline
        self.assertIsNone(r["status"])
        self.assertEqual(json.loads(r["extra_json"])["tags"], ["CMP and Affirmative Exclusions"])
        self.assertEqual(self.names(nid), ["Access Home Care Solutions"])

    def test_exclusion_type(self):
        self.load()
        self.assertEqual(self.rec("cmp:vana-hospice-was-excluded-for-20-years")["record_type"], "exclusion")
        r = self.rec("cmp:diagnostic-health-services-james-jackson-and-michael-herman-agreed-to-pay-128000-and-be-"
                     "excluded-for-10-years-for-allegedly-violating-the-civil-monetary-penalties-law-by-paying-"
                     "remuneration-to-providers")
        self.assertEqual(r["record_type"], "civil_monetary_penalty")

    def test_persons_are_never_stored(self):
        stats = self.load()
        self.assertGreater(sum(stats["persons_skipped"].values()), 30)
        stored = {r[0] for r in self.con.execute("SELECT name_as_written FROM record_party")}
        for person in ("Steven Murphy, MD", "Rolando Montoya Torres", "Jorge Alberto Bencomo Castro", "John Bains",
                       "Dr. Nathan Hanflink", "Alfred Beshai, MD", "H. Brady Millican, III", "Gil Raviv",
                       "Bianca Riddle", "Dr. Hari P. Saini, MD", "Sandeep Bajaj, M.D."):
            self.assertNotIn(person, stored)
        self.assertFalse(any("Picciano" in s or "Raviv" in s or "Montoya" in s for s in stored))
        # mixed headline: the organisations are kept, the people are not
        nid = [r[0] for r in self.con.execute("SELECT native_id FROM record WHERE native_id LIKE 'cmp:steven-murphy%'")][0]
        self.assertEqual(self.names(nid), ["Murphy Medical Associates", "Diagnostic and Medical Specialists of Greenwich"])
        self.assertEqual(self.names("cmp:jorge-alberto-bencomo-castro-was-excluded-for-20-years"), [])

    def test_dates(self):
        self.assertEqual(oig.parse_date("Oct. 14, 2026"), "2026-10-14")
        self.assertEqual(oig.parse_date("July 24, 2026"), "2026-07-24")
        self.assertEqual(oig.parse_date("Sept. 3, 2025"), "2025-09-03")
        self.assertEqual(oig.parse_date("Nov 05, 2026"), "2026-11-05")
        self.assertIsNone(oig.parse_date("soon"))

    def test_last_page(self):
        self.assertEqual(oig.last_page((FIX / "cmp_page_001.html").read_text()), 45)
        self.assertEqual(oig.last_page((FIX / "cia_page_001.html").read_text()), 17)


class CiaTests(OigTestCase):
    def test_cia_record(self):
        self.load()
        r = self.rec("cia:quest-diagnostics-incorporated")
        self.assertEqual(r["record_type"], "corporate_integrity_agreement")
        self.assertEqual(r["title"], "Corporate Integrity Agreement: Quest Diagnostics, Incorporated")
        self.assertEqual((r["status"], r["event_date"]), ("Effective", "2026-11-05"))
        self.assertEqual(r["official_url"],
                         "https://oig.hhs.gov/compliance/corporate-integrity-agreements/browse-cias/"
                         "quest-diagnostics-incorporated/")
        p = self.con.execute("SELECT * FROM record_party WHERE record_id='hhs_oig_enforcement:"
                             "cia:quest-diagnostics-incorporated'").fetchone()
        self.assertEqual((p["addr_city"], p["addr_state"]), ("Secaucus", "NJ"))
        self.assertEqual(self.rec("cia:negril-incorporated")["status"], "Refused")

    def test_cia_names_are_split(self):
        self.load()
        self.assertEqual(self.names("cia:riverpark-operations-llc-and-avamere-group-llc"),
                         ["Riverpark Operations, LLC", "Avamere Group, LLC"])
        self.assertEqual(self.names("cia:thyroid-specialty-laboratory-inc-dba-ten-healthcare-3890-management-llc-"
                                    "and-ten-marketing-llc"),
                         ["Thyroid Specialty Laboratory, Inc. d.b.a. Ten Healthcare", "3890 Management, LLC",
                          "Ten Marketing, LLC"])
        self.assertEqual(self.names("cia:snap-diagnostics-llc-and-gil-raviv"), ["SNAP Diagnostics, LLC"])

    def test_split_names(self):
        self.assertEqual(_health.split_names("Hot Springs Heart and Vascular, P.A. and Jeffrey G. Tauth, MD"),
                         ["Hot Springs Heart and Vascular, P.A.", "Jeffrey G. Tauth, MD"])
        self.assertEqual(_health.split_names("Aventis, Inc.; Sanofi US Services, Inc.; Sanofi-Aventis, US, LLC; "
                                             "and Genzyme Corporation"),
                         ["Aventis, Inc.", "Sanofi US Services, Inc.", "Sanofi-Aventis, US, LLC", "Genzyme Corporation"])

    def test_idempotent_and_partial_lists_withdraw_nothing(self):
        self.load()
        self.assertEqual(self.load()["records_unchanged"], 60)
        stats = self.load({"cia_page_001": PATHS["cia_page_001"]})
        self.assertIn("withdrawal_skipped", stats)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0], 60)


class FetchTests(OigTestCase):
    def test_fetch_follows_pagination(self):
        cmp1 = (FIX / "cmp_page_001.html").read_bytes()
        cia1 = (FIX / "cia_page_001.html").read_bytes()
        empty = b"<html><main></main></html>"
        calls = []

        def fake(url, **kw):
            calls.append(url)
            if url == oig.CIA_URL:
                return http.Response(oig.BASE + "/compliance/corporate-integrity-agreements/browse-cias/", 200, {}, cia1)
            if url.startswith(oig.CMP_URL):
                return http.Response(url, 200, {}, cmp1 if url == oig.CMP_URL or url.endswith("page=2") else empty)
            return http.Response(url, 200, {}, empty)
        with mock.patch.object(oig.http, "fetch", side_effect=fake):
            out = oig.fetch(self.tmp)
        self.assertEqual(calls[:3], [oig.CMP_URL, oig.CMP_URL + "&page=2", oig.CMP_URL + "&page=3"])
        self.assertIn(oig.BASE + "/compliance/corporate-integrity-agreements/browse-cias/?page=2", calls)
        self.assertIn("cmp_page_003", out)
        self.assertNotIn("cmp_page_004", out)          # an empty page ends the list
        self.assertNotIn("cia_page_003", out)

    def test_fetch_raises_on_error(self):
        with mock.patch.object(oig.http, "fetch", return_value=http.Response("u", 403, {}, b"denied")):
            with self.assertRaises(RuntimeError):
                oig.fetch(self.tmp)


if __name__ == "__main__":
    unittest.main()
