import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import ofac_enforcement as ofac  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "ofac_enforcement"
PATHS = {"index": FIX / "ofac_index.html", "year_2025": FIX / "ofac_2025.html"}


class OfacTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=None, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(ofac, "_now", return_value=now):
            return ofac.load(self.con, paths or PATHS, **kw)

    def rec(self, nid):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (nid,)).fetchone()

    def parties(self, nid):
        return [(p["role"], p["name_as_written"]) for p in self.con.execute(
            "SELECT * FROM record_party WHERE record_id = ? ORDER BY party_seq", (f"ofac_enforcement:{nid}",))]


class ParsingTests(OfacTestCase):
    def test_record_fields(self):
        stats = self.load()
        r = self.rec("media-937231")
        self.assertEqual(r["record_id"], "ofac_enforcement:media-937231")
        self.assertEqual((r["record_type"], r["agency"], r["title"]),
                         ("enforcement_action", "OFAC", "Bank of America, N.A."))
        self.assertEqual(r["event_date"], "2026-10-13")
        self.assertEqual(r["amount_usd"], 11662930.0)
        self.assertEqual(r["amount_kind"], "penalty_or_settlement")
        self.assertEqual(r["official_url"], "https://ofac.treasury.gov/media/937231/download?inline")
        self.assertIsNone(r["status"])
        self.assertEqual(r["summary"], "Listed in OFAC's 2026 Civil Penalties Information Chart: 1 penalty, "
                                       "settlement or finding of violation.")
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["document_title"], "20261013_bank_of_america.pdf")
        self.assertEqual(extra["year"], 2026)
        self.assertEqual(self.parties("media-937231"), [("respondent", "Bank of America, N.A.")])
        self.assertEqual(self.rec("media-937281")["title"], "Extreme Networks, Inc.")   # nbsp trimmed
        self.assertEqual(stats["pages"], 2)
        self.assertEqual(stats["pages_unparsed"], [])
        self.assertEqual(stats["rows_read"], 11)
        self.assertEqual(stats["total_rows"], 2)
        self.assertEqual(stats["records_loaded"], 7)
        self.assertEqual(stats["rows_skipped"], {})

    def test_year_comes_from_the_page(self):
        self.load()
        self.assertEqual(json.loads(self.rec("media-934641")["extra_json"])["year"], 2025)
        self.assertEqual(self.rec("media-934641")["event_date"], "2025-09-22")

    def test_individuals_are_never_stored(self):
        stats = self.load()
        self.assertIsNone(self.rec("media-934806"))          # "An Individual"
        self.assertIsNone(self.rec("media-936911"))
        self.assertEqual(stats["records_skipped"], {"no_organisation_named": 2})
        self.assertEqual(self.parties("media-933941"), [("respondent", "Family International Realty LLC")])
        names = [n for (n,) in self.con.execute("SELECT name_as_written FROM record_party")]
        self.assertFalse(any("ndividual" in n for n in names))
        self.assertEqual(stats["persons_skipped"], {"an_individual": 3})

    def test_mixed_names_store_no_party(self):
        stats = {"persons_skipped": {}, "rows_unsure_no_party": 0}
        self.assertEqual(ofac.org_parties("Acme Trading LLC and Zzfirst Zzlast", stats), [])
        self.assertEqual(stats["rows_unsure_no_party"], 1)
        self.assertEqual(ofac.org_parties("Acme Trading LLC; Zztest Holdings, Inc.", stats),
                         ["Acme Trading LLC", "Zztest Holdings, Inc."])
        self.assertEqual(ofac.org_parties("Two Individuals", stats), [])

    def test_amounts(self):
        self.assertEqual(ofac.amount("3,103,360"), 3103360.0)
        self.assertEqual(ofac.amount("$1,000.50"), 1000.5)
        self.assertIsNone(ofac.amount("0"))
        self.assertIsNone(ofac.amount("see release"))
        self.assertIsNone(ofac.amount("1,00,0"))

    def test_other_layout_is_not_parsed(self):
        page = self.tmp / "ofac_2010.html"
        page.write_text("<table><tr><th>Date</th><th>Name</th><th>Amount</th></tr>"
                        "<tr><td><a href='/media/1/download'>01/02/2010</a></td><td>Acme Inc.</td><td>5</td></tr></table>")
        self.load()
        stats = self.load({**PATHS, "year_2010": page}, now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["pages_unparsed"], ["ofac_2010.html"])
        self.assertIn("nothing withdrawn", stats["withdrawal_skipped"])
        self.assertIsNone(self.rec("media-1"))


class ReloadTests(OfacTestCase):
    def test_idempotent_reload_and_withdrawal(self):
        self.load()
        before = [tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")]
        stats = self.load(now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_withdrawn"]), (0, 0, 0))
        self.assertEqual([tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")], before)
        html = (FIX / "ofac_2025.html").read_text()
        start = html.index('<tr><td><a href="/media/934641')
        page = self.tmp / "ofac_2025.html"
        page.write_text(html[:start] + html[html.index("</tr>", start) + 5:])
        stats = self.load({**PATHS, "year_2025": page}, now="2027-01-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertIsNotNone(self.rec("media-934641")["withdrawn_at"])


class FetchTests(unittest.TestCase):
    def test_fetch_reads_the_year_links(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        index = PATHS["index"].read_bytes()
        links = ofac.year_urls(index.decode())
        self.assertEqual(min(links), 2003)
        self.assertEqual(links[2025], "https://ofac.treasury.gov/civil-penalties-and-enforcement-information/"
                                      "2025-enforcement-information")
        self.assertNotIn(2026, links)            # the current year is the index page itself
        with mock.patch.object(ofac.http, "fetch", return_value=http.Response(ofac.INDEX_URL, 200, {}, index)), \
                mock.patch.object(ofac, "FLOOR_YEAR", 2024), \
                mock.patch.object(ofac.http, "download", return_value={"status": 200}) as dl:
            paths = ofac.fetch(tmp)
        self.assertEqual([c[0][0] for c in dl.call_args_list], [links[2024], links[2025]])
        self.assertEqual(sorted(paths), ["index", "year_2024", "year_2025"])

    def test_fetch_raises_when_the_index_fails(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(ofac.http, "fetch", return_value=http.Response(ofac.INDEX_URL, 503, {}, b"")):
            with self.assertRaises(RuntimeError):
                ofac.fetch(tmp)


if __name__ == "__main__":
    unittest.main()
