"""OCC enforcement actions (EASearch CSV export).

The fixture is a cut of the real export (25 rows); the names of the individuals in it were
replaced by "Zztest, PersonN" so the privacy test can look for them.
"""
import csv
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, match  # noqa: E402
from diligraph.sources import occ_enforcement as occ  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "occ_enforcement" / "occ_export.csv"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class OccTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, path=FIXTURE, now="2026-11-29T06:00:00Z", **kw):
        with mock.patch.object(occ, "_now", return_value=now):
            return occ.load(self.con, {"occ": path}, **kw)

    def recs(self, title):
        return self.con.execute("SELECT * FROM record WHERE title = ? ORDER BY event_date", (title,)).fetchall()

    def parties(self, record_id):
        return [tuple(r) for r in self.con.execute(
            "SELECT role, name_as_written, addr_city, addr_state, identifiers_json FROM record_party "
            "WHERE record_id = ? ORDER BY party_seq", (record_id,))]

    def rows(self):
        with open(FIXTURE, encoding="utf-8", newline="") as fh:
            return list(csv.reader(fh))

    def write(self, rows):
        path = self.tmp / "occ.csv"
        with open(path, "w", encoding="utf-8", newline="") as fh:
            csv.writer(fh, lineterminator="\r\n").writerows(rows)
        return path


class ParsingTests(OccTestCase):
    def test_counts(self):
        stats = self.load()
        self.assertEqual(stats["rows_read"], 25)
        self.assertEqual(stats["individual_rows_skipped"], 4)
        self.assertEqual(stats["rows_loaded"], 21)
        self.assertEqual(stats["records_inserted"], 21)
        self.assertEqual(stats["columns_missing"], [])
        self.assertEqual(stats["persons_skipped"], {})
        self.assertEqual(stats["amount_not_a_number"], {"See Order": 1})

    def test_institution_row(self):
        self.load()
        (r,) = self.recs("42 North Private Bank")
        self.assertEqual(r["record_type"], "enforcement_action")
        self.assertEqual(r["agency"], "OCC")
        self.assertEqual(r["event_date"], "2025-01-30")
        self.assertEqual(r["status"], "Active")
        self.assertIsNone(r["amount_usd"])
        self.assertEqual(r["summary"], "Cease-and-Desist Order (C&D) or Personal Cease-and-Desist Order (PC&D)")
        self.assertEqual(r["official_url"], "https://occ.gov/static/enforcement-actions/eaAA-ENF-2024-110.pdf")
        self.assertEqual((r["addr_city"], r["addr_state"]), ("Canton", "MA"))
        self.assertTrue(r["native_id"].startswith("AA-ENF-2024-110-C-D-"))
        self.assertEqual(self.parties(r["record_id"]),
                         [("respondent", "42 North Private Bank", "Canton", "MA", '{"occ_charter":"713964"}')])
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["subject_matters"][0], "Board / Management Oversight")
        self.assertEqual(extra["official_url_kind"], "document")

    def test_penalty_and_termination(self):
        self.load()
        cmp_, fa = self.recs("1st National Bank")      # CMP 2009, FA 2024
        self.assertEqual(fa["summary"], "Formal Agreement")
        self.assertIsNone(fa["amount_usd"])
        self.assertEqual(cmp_["amount_usd"], 1000.0)
        self.assertEqual(cmp_["amount_kind"], "penalty")
        self.assertIsNone(cmp_["status"])
        self.assertEqual(json.loads(cmp_["extra_json"])["termination_as_written"], "N/A")
        self.assertEqual(fa["status"], "Terminated")
        self.assertEqual(fa["resolved_date"], "2026-02-23")

    def test_restitution_see_order(self):
        self.load()
        (r,) = self.recs("American Express Bank, FSB")
        self.assertIsNone(r["amount_usd"])
        self.assertEqual(json.loads(r["extra_json"])["amount_as_written"], "See Order")

    def test_old_document_number_falls_back_to_search_page(self):
        self.load()
        (r,) = self.recs("1st National Bank of Texas")
        self.assertEqual(r["official_url"], occ.SEARCH_URL)
        self.assertEqual(r["event_date"], "1990-12-24")

    def test_shared_docket_gives_distinct_ids(self):
        self.load()
        rows = self.recs("Bank of China")
        self.assertEqual(len(rows), 5)
        self.assertEqual(len({r["record_id"] for r in rows}), 5)
        charters = sorted(self.parties(r["record_id"])[0][4] for r in rows if r["event_date"] == "2005-09-07")
        self.assertEqual(charters, ['{"occ_charter":"80028"}', '{"occ_charter":"80091"}', '{"occ_charter":"80096"}'])

    def test_company_rows(self):
        self.load()
        (r,) = self.recs("ServiceLinkHoldings, LLC")
        self.assertEqual(r["amount_usd"], 65_000_000.0)
        self.assertEqual(self.parties(r["record_id"]), [("respondent", "ServiceLinkHoldings, LLC", None, None, None)])
        (b,) = self.recs("BSERV, INC.")             # Institution "N/A"
        self.assertEqual(self.parties(b["record_id"])[0][:2], ("respondent", "BSERV, INC."))
        (c,) = self.recs("The Nolan Company")        # Company with its bank
        self.assertEqual(self.parties(c["record_id"]), [
            ("respondent", "The Nolan Company", None, None, None),
            ("institution", "First Central Bank, N.A.", "Cerritos", "CA", '{"occ_charter":"18695"}')])
        self.assertIsNone(c["addr_state"])
        self.assertEqual(c["amount_kind"], "restitution")
        (f,) = self.recs("First Data Corporation")   # the same name in both columns: one party
        self.assertEqual(len(self.parties(f["record_id"])), 1)

    def test_no_individual_stored(self):
        self.load()
        self.assertNotIn("Zztest", everything(self.con))

    def test_own_address_source(self):
        self.assertIn(occ.SOURCE_ID, match.OWN_ADDRESS_SOURCES)


class IdempotencyTests(OccTestCase):
    def test_second_load_unchanged(self):
        self.load()
        stats = self.load(now="2026-11-30T06:00:00Z")
        self.assertEqual(stats["records_unchanged"], 21)
        self.assertEqual(stats["records_inserted"], 0)

    def test_termination_updates_same_record(self):
        self.load()
        (before,) = self.recs("42 North Private Bank")
        rows = self.rows()
        for row in rows:
            if row[0] == "42 North Private Bank":
                row[10], row[11] = "06/01/2026", "AA-ENF-2026-99"
        stats = self.load(self.write(rows), now="2026-11-30T06:00:00Z")
        (after,) = self.recs("42 North Private Bank")
        self.assertEqual(before["record_id"], after["record_id"])
        self.assertEqual(after["status"], "Terminated")
        self.assertEqual(stats["records_updated"], 1)

    def test_duplicate_row_skipped_and_withdrawal(self):
        rows = self.rows()
        rows.append(list(rows[1]))
        stats = self.load(self.write(rows))
        self.assertEqual(stats["rows_skipped"], {"duplicate_row": 1})
        rows = [r for r in self.rows() if r[0] != "42 North Private Bank"]
        stats = self.load(self.write(rows), now="2026-11-30T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)

    def test_missing_column_raises(self):
        rows = [[c for i, c in enumerate(r) if i != 3] for r in self.rows()]
        with self.assertRaises(ValueError):
            self.load(self.write(rows))


class FetchTests(OccTestCase):
    def fetch_with(self, answers):
        """answers: url substring -> (status, body) for http.fetch; keep-alive always refuses."""
        calls = []

        def fake(url, **kw):
            calls.append(url)
            for key, (status, body) in answers.items():
                if key in url:
                    return occ.http.Response(url, status, {}, body)
            return occ.http.Response(url, 0, {}, b"Connection refused")

        refused = occ.http.Response("", 0, {}, b"Connection refused")
        with mock.patch.object(occ.http, "fetch", side_effect=fake), \
                mock.patch.object(occ._routes_a, "fetch_keepalive", return_value=refused):
            paths = occ.fetch(self.tmp)
        return paths, calls, json.loads(paths["fetch_log"].read_text())

    def test_fetch_tries_q_form_first(self):
        paths, calls, log = self.fetch_with({"startDteMin=01%2F01%2F1980": (200, FIXTURE.read_bytes())})
        self.assertEqual(len(calls), 1)
        self.assertIn("ExportToCsv?q=&startDteMin=01%2F01%2F1980", calls[0])
        self.assertEqual((log["form"], log["scope"], log["shape"]), ("export_q_since_1980", "full", "plain"))
        self.assertEqual(paths["occ"].read_bytes(), FIXTURE.read_bytes())
        stats = occ.load(self.con, paths)
        self.assertNotIn("withdrawal_skipped", stats)

    def test_falls_back_to_this_years_form_as_partial(self):
        year = occ.datetime.now().year
        body = FIXTURE.read_bytes()
        paths, calls, log = self.fetch_with({f"startDteMin=01%2F01%2F{year}": (200, body),
                                             "ExportToCsv?q=": (200, b"<html>error</html>")})
        self.assertEqual(log["form"], "export_q_this_year")
        self.assertEqual(log["scope"], "partial")
        self.load()
        with mock.patch.object(occ, "_now", return_value="2026-12-06T06:00:00Z"):
            stats = occ.load(self.con, paths)
        self.assertTrue(stats["withdrawal_skipped"].startswith("partial"))

    def test_full_form_with_only_recent_rows_is_partial(self):
        year = occ.datetime.now().year
        body = (",".join(occ.EXPECTED) + "\n" + f'"Test Bank, N.A.","1",,,"Austin, TX","FA","Formal Agreement",'
                f'"0.00","03/02/{year}","AA-ENF-{year}-1",,,,""\n').encode()
        _, _, log = self.fetch_with({"startDteMin=01%2F01%2F1980": (200, body)})
        self.assertEqual(log["scope"], "partial")

    def test_search_page_fallback(self):
        page = (FIXTURE.parent / "search_page.html").read_bytes()
        paths, calls, log = self.fetch_with({"EASearch/?q=": (200, page)})
        self.assertEqual(log["form"], "search_page")
        stats = occ.load(self.con, paths)
        self.assertEqual(stats["rows_read"], 3)
        row = self.con.execute("SELECT title, official_url, summary FROM record WHERE title LIKE 'Jack%'").fetchone()
        self.assertEqual(tuple(row), ("Jack Henry & Associates",
                                      "https://occ.gov/static/enforcement-actions/ea2013-181.pdf", "Formal Agreement"))

    def test_nothing_answers_raises(self):
        with self.assertRaises(RuntimeError):
            self.fetch_with({})


if __name__ == "__main__":
    unittest.main()
