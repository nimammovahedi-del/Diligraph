import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import sec_enforcement as sec  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "sec_enforcement"
PATHS = {"litigation_release_0000": FIX / "litigation_releases_p0.html",
         "litigation_release_0001": FIX / "litigation_releases_p1.html",
         "administrative_proceeding_0000": FIX / "admin_proceedings_p0.html"}
# Individuals named in the fixture rows (respondent text and See Also file titles/names).
PERSONS = ("Smith", "Dalton", "Hanlon", "Williams", "Devin", "Anderson", "Brannon", "Roydon", "Patel", "Musk",
           "Ivel", "Turner", "Zandlo", "Lent", "Boyd", "Vogt", "Carlton", "judg26696", "Venters")


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class NamesTest(unittest.TestCase):
    def test_split(self):
        cases = {
            "Cantella & Co., Inc.": [("Cantella & Co., Inc.", None)],
            "Douglas and Joshua Dalton": [("Douglas and Joshua Dalton", None)],
            "Michael P. Hanlon and J. Streicher Financial, LLC": [("Michael P. Hanlon", None),
                                                                  ("J. Streicher Financial, LLC", None)],
            "First Bank and Trust Company": [("First Bank and Trust Company", None)],
            "SEC v. Acme Holdings Corp., et al.": [("Acme Holdings Corp.", None)],
            "Matthew J. Werthe, dba HSR Wealth Management": [("Matthew J. Werthe, dba HSR Wealth Management", None)],
            "Miller Energy Resources, Inc. Boyd, Paul W., CPA Hall": [
                ("Miller Energy Resources, Inc.", None), ("Boyd", None), ("Paul W., CPA", None), ("Hall", None)],
            "Gavin Wolfe; Jason Satsky, Defendants; and Evergreen Capital L.P., SA 1055 LLC, Relief Defendants": [
                ("Gavin Wolfe", None), ("Jason Satsky", "defendant"), ("Evergreen Capital L.P.", "relief_defendant"),
                ("SA 1055 LLC", "relief_defendant")],
            "Raymond Lent (Dba the Putney Group and Registered Advisors)": [
                ("Raymond Lent (Dba the Putney Group and Registered Advisors)", None)],
        }
        for text, want in cases.items():
            self.assertEqual(sec.split_names(text), want, text)

    def test_dates(self):
        self.assertEqual(sec.parse_date("Nov. 24, 2026"), "2026-11-24")
        self.assertEqual(sec.parse_date("Sept. 1, 2026"), "2026-09-01")
        self.assertEqual(sec.parse_date("April 30, 2026"), "2026-04-30")
        self.assertIsNone(sec.parse_date("soon"))

    def test_rows(self):
        rows = sec.parse_rows((FIX / "admin_proceedings_p0.html").read_text())
        self.assertEqual(len(rows), 7)
        first = rows[0]
        self.assertEqual(first["release_numbers"], ["34-106997"])
        self.assertEqual(first["file_numbers"], ["3-20497"])
        self.assertEqual(first["names"], "Cantella & Co., Inc.")
        multi = [r for r in rows if len(r["release_numbers"]) > 1][0]
        self.assertEqual(multi["release_numbers"], ["33-11456", "34-106959"])


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=PATHS, **kw):
        with mock.patch.object(sec, "_now", return_value="2026-11-28T06:00:00Z"):
            return sec.load(self.con, paths, **kw)

    def rec(self, nid):
        return self.con.execute("SELECT * FROM record WHERE record_id = ?", (f"sec_enforcement:{nid}",)).fetchone()

    def parties(self, nid):
        return [(r["name_as_written"], r["role"]) for r in self.con.execute(
            "SELECT * FROM record_party WHERE record_id = ? ORDER BY party_seq", (f"sec_enforcement:{nid}",))]

    def test_load(self):
        st = self.load()
        self.assertEqual(st["rows_read"], 14)
        self.assertEqual(st["by_type"], {"litigation_release": 4, "administrative_proceeding": 4})
        self.assertEqual(st["rows_without_org"], 6)
        for nid in ("LR-26696", "LR-26676", "LR-26548", "IA-7040", "33-11456", "34-106673"):
            self.assertIsNone(self.rec(nid), nid)

        r = self.rec("LR-26695")
        self.assertEqual(r["record_type"], "litigation_release")
        self.assertEqual(r["agency"], "SEC")
        self.assertEqual(r["title"], "J. Streicher Financial, LLC and others")
        self.assertEqual(r["event_date"], "2026-11-25")
        self.assertEqual(r["official_url"], "https://www.sec.gov/enforcement-litigation/litigation-releases/lr-26695")
        self.assertEqual(self.parties("LR-26695"), [("J. Streicher Financial, LLC", "defendant")])
        self.assertEqual(self.parties("LR-26694"), [("Backward Hat Capital Management LLC", "defendant"),
                                                     ("TPC MC, LLC d/b/a Traders Point Capital", "defendant")])
        self.assertIn(("Business Funding Solutions, LLC", "relief_defendant"), self.parties("LR-26678"))
        self.assertEqual(json.loads(self.rec("LR-26657")["extra_json"])["release_numbers"],
                         ["LR-26657", "AAER-4603"])

        a = self.rec("34-106997")
        self.assertEqual(a["record_type"], "administrative_proceeding")
        self.assertEqual(a["title"], "Cantella & Co., Inc.")
        self.assertEqual(a["official_url"], "https://www.sec.gov/files/litigation/admin/2026/34-106997.pdf")
        self.assertEqual(json.loads(a["extra_json"])["file_numbers"], ["3-20497"])
        self.assertEqual(self.rec("34-106978")["event_date"], "2026-11-24")      # shown date, not the UTC one
        self.assertEqual([p[0] for p in self.parties("34-106972")],
                         ["GTV Media Group, Inc.", "Saraca Media Group, Inc.", "Voice of Guo Media, Inc."])
        self.assertEqual(self.parties("34-106514"), [("Miller Energy Resources, Inc.", "respondent")])

        text = everything(self.con)
        for person in PERSONS:
            self.assertNotIn(person, text)
        self.assertGreater(st["persons_skipped"], 10)

    def test_idempotent_and_never_withdraws(self):
        self.load()
        st = self.load({"administrative_proceeding_0000": PATHS["administrative_proceeding_0000"]})
        self.assertEqual(st["records_withdrawn"], 0)
        self.assertEqual(st["records_unchanged"], 4)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0], 8)

    def test_limit(self):
        st = self.load(limit=3)
        self.assertEqual(st["rows_read"], 3)


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_pages_and_pause(self):
        bodies = {sec.page_url("litigation_release", 0): PATHS["litigation_release_0000"].read_bytes(),
                  sec.page_url("litigation_release", 1): PATHS["litigation_release_0001"].read_bytes(),
                  sec.page_url("administrative_proceeding", 0): PATHS["administrative_proceeding_0000"].read_bytes()}
        calls = []

        def fake(url, **kw):
            calls.append(url)
            return http.Response(url, 200, {}, bodies[url])

        with mock.patch.object(http, "fetch", side_effect=fake), mock.patch.object(sec, "_sleep") as sleep:
            paths = sec.fetch(self.tmp)
        self.assertEqual(calls, [
            "https://www.sec.gov/enforcement-litigation/litigation-releases",
            "https://www.sec.gov/enforcement-litigation/litigation-releases?page=1",
            "https://www.sec.gov/enforcement-litigation/administrative-proceedings"])
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(sorted(k for k in paths if k != "fetch_log"), sorted(PATHS))
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["lists"]["litigation_release"]["stop_reason"], "last_page")

    def test_page_cap_and_failures(self):
        body = PATHS["litigation_release_0000"].read_bytes()     # always links to ?page=1
        with mock.patch.object(sec, "MAX_PAGES", {"litigation_release": 1, "administrative_proceeding": 1}), \
                mock.patch.object(sec, "_sleep"), \
                mock.patch.object(http, "fetch", side_effect=lambda url, **kw: http.Response(url, 200, {}, body)):
            paths = sec.fetch(self.tmp)
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["lists"]["litigation_release"]["stop_reason"],
                         "page_cap")
        with mock.patch.object(sec, "_sleep"), \
                mock.patch.object(http, "fetch", side_effect=lambda url, **kw: http.Response(url, 403, {}, b"")):
            with self.assertRaises(RuntimeError):
                sec.fetch(self.tmp)


if __name__ == "__main__":
    unittest.main()
