"""DOJ FCPA related enforcement actions (year pages).

``year_2024.html`` is a cut of the real 2024 page (11 of its 25 cases); the names of the
individuals in it were replaced by "Zztest ..." names so the privacy test can look for them.
``index.html`` holds six links cut from the real index page.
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
from diligraph.sources import doj_fcpa_actions as doj  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "doj_fcpa_actions"
YEAR = FIXTURES / "year_2024.html"
INDEX = FIXTURES / "index.html"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class DojFcpaTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=None, now="2026-11-29T06:00:00Z"):
        with mock.patch.object(doj, "_now", return_value=now):
            return doj.load(self.con, paths or {"year_2024": YEAR})

    def party_names(self):
        return [r[0] for r in self.con.execute("SELECT name_as_written FROM record_party ORDER BY record_id")]


class ParsingTests(DojFcpaTestCase):
    def test_year_links(self):
        links = doj.year_links(INDEX.read_text(encoding="utf-8"))
        self.assertEqual([y for y, _ in links], [2026, 2025, 2024, 2014, 1977])
        self.assertEqual(links[2][1], "https://www.justice.gov/criminal/criminal-fraud/case/related-enforcement-actions/2024")
        self.assertEqual(links[-1][1],
                         "https://www.justice.gov/criminal-fraud/related-enforcement-actions-chronological-list-1977")

    def test_parse_page(self):
        cases = doj.parse_page(YEAR.read_text(encoding="utf-8"))
        self.assertEqual(len(cases), 11)
        raytheon = next(c for c in cases if "Raytheon" in c["title"])
        self.assertEqual(raytheon["details"], [("Case No", "24-CR-399 (RER)"),
                                               ("District", "Eastern District of New York"),
                                               ("Filed", "October 16, 2024")])

    def test_companies_only(self):
        stats = self.load()
        self.assertEqual(stats["records_read"], 11)
        self.assertEqual(stats["records_loaded"], 9)
        self.assertEqual(stats["records_skipped"], {"no_organisation_named": 2})
        self.assertEqual(sorted(self.party_names()), sorted([
            "AAR Corp.", "McKinsey and Company Africa (PTY) Ltd.", "BIT Mining, Ltd.", "Telefónica Venezolana, C.A.",
            "Raytheon Company", "SGO Corporation Limited", "Trafigura Beheer B.V.", "Gunvor S.A.", "SAP SE"]))
        self.assertNotIn("Zztest", everything(self.con))

    def test_record_fields(self):
        self.load()
        r = self.con.execute("SELECT * FROM record WHERE title LIKE '%Raytheon%'").fetchone()
        self.assertEqual(r["record_type"], "fcpa_case")
        self.assertEqual(r["agency"], "DOJ")
        self.assertEqual(r["event_date"], "2024-10-16")
        self.assertEqual(r["official_url"],
                         "https://www.justice.gov/criminal/case/united-states-v-raytheon-company-docket-no-24-cr-399-rer")
        self.assertEqual(r["native_id"], "criminal/case/united-states-v-raytheon-company-docket-no-24-cr-399-rer/24-CR-399-RER")
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["case_number"], "24-CR-399 (RER)")
        self.assertEqual(extra["district"], "Eastern District of New York")
        self.assertEqual(extra["year"], 2024)
        role = self.con.execute("SELECT role FROM record_party WHERE record_id = ?", (r["record_id"],)).fetchone()[0]
        self.assertEqual(role, "defendant")

    def test_mixed_caption_rebuilt(self):
        self.load()
        r = self.con.execute("SELECT * FROM record WHERE title LIKE '%SGO%'").fetchone()
        self.assertEqual(r["title"], "United States v. SGO Corporation Limited and other defendants")
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["defendants_not_listed"], 4)
        self.assertEqual(extra["event_date_label"], "Indictment Filed")
        self.assertEqual(r["event_date"], "2024-08-08")

    def test_declination_dated_by_announcement(self):
        self.load()
        r = self.con.execute("SELECT * FROM record WHERE title = 'In re AAR Corp.'").fetchone()
        self.assertEqual(r["event_date"], "2024-12-19")

    def test_case_on_two_year_pages_stored_once(self):
        other = self.tmp / "year_2023.html"
        shutil.copy(YEAR, other)
        stats = self.load({"year_2024": YEAR, "year_2023": other})
        self.assertEqual(stats["records_loaded"], 9)
        self.assertEqual(stats["records_skipped"]["duplicate"], 9)
        years = {json.loads(r[0])["year"] for r in self.con.execute("SELECT extra_json FROM record")}
        self.assertEqual(years, {2024})


class FetchTests(DojFcpaTestCase):
    def fake(self, status_for):
        def fetch(url, **kw):
            if url == doj.INDEX_URL:
                return Response(url, 200, {}, INDEX.read_bytes())
            status = status_for(url)
            return Response(url, status, {}, YEAR.read_bytes() if status == 200 else b"")
        return fetch

    def test_failed_year_recorded_and_skipped(self):
        with mock.patch.object(doj.http, "fetch", side_effect=self.fake(lambda u: 404 if u.endswith("2025") else 200)), \
                mock.patch.object(doj.time, "sleep") as sleep:
            paths = doj.fetch(self.tmp)
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["failed"], {"2025": 404})
        self.assertFalse(log["complete"])
        self.assertEqual(sorted(k for k in paths if k.startswith("year_")), ["year_1977", "year_2014", "year_2024",
                                                                           "year_2026"])
        self.assertEqual(sleep.call_count, 4)
        stats = self.load(paths)
        self.assertEqual(stats["withdrawal_skipped"], "not every year page was read")

    def test_every_year_failing_raises(self):
        with mock.patch.object(doj.http, "fetch", side_effect=self.fake(lambda u: 403)), \
                mock.patch.object(doj.time, "sleep"):
            with self.assertRaises(doj.FetchError):
                doj.fetch(self.tmp)

    def test_index_refused_raises(self):
        with mock.patch.object(doj.http, "fetch", return_value=Response(doj.INDEX_URL, 403, {}, b"")):
            with self.assertRaises(doj.FetchError):
                doj.fetch(self.tmp)


if __name__ == "__main__":
    unittest.main()
