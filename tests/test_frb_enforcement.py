"""Federal Reserve Board enforcement actions CSV.

The fixture is a cut of the real file (28 rows); the names of the individuals in it were
replaced by "Zztest ..." names so the privacy tests can look for them.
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

from diligraph import db  # noqa: E402
from diligraph.sources import frb_enforcement as frb  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "frb_enforcement" / "enforcementactions.csv"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class FrbTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, path=FIXTURE, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(frb, "_now", return_value=now):
            return frb.load(self.con, {"frb": path}, **kw)

    def rec(self, title_start, action=None):
        rows = self.con.execute("SELECT * FROM record WHERE title LIKE ? ORDER BY native_id",
                                (title_start + "%",)).fetchall()
        if action:
            rows = [r for r in rows if json.loads(r["extra_json"])["action"].startswith(action)]
        return rows

    def parties(self, record_id):
        return [tuple(r) for r in self.con.execute(
            "SELECT name_as_written, addr_city, addr_state FROM record_party WHERE record_id = ? ORDER BY party_seq",
            (record_id,))]

    def rows(self):
        with open(FIXTURE, encoding="utf-8-sig", newline="") as fh:
            return list(csv.reader(fh))

    def write(self, rows, name="frb.csv"):
        path = self.tmp / name
        with open(path, "w", encoding="utf-8", newline="") as fh:
            csv.writer(fh, lineterminator="\r\n").writerows(rows)
        return path


class ParsingTests(FrbTestCase):
    def test_counts(self):
        stats = self.load()
        self.assertEqual(stats["rows_read"], 28)
        self.assertEqual(stats["individual_rows_skipped"], 6)
        self.assertEqual(stats["rows_skipped"], {"duplicate_row": 1})
        self.assertEqual(stats["rows_loaded"], 21)
        self.assertEqual(stats["records_inserted"], 21)
        self.assertEqual(stats["columns_missing"], [])
        self.assertEqual(stats["action_names_removed"], 3)
        self.assertEqual(stats["persons_skipped"], {"last_comma_first": 1})     # "ShoreBank, Cleveland"
        self.assertEqual(stats["records_without_party"], 1)

    def test_record_fields(self):
        self.load()
        (r,) = self.rec("Iuka Bancshares")
        self.assertEqual(r["record_id"], f"frb_enforcement:{r['native_id']}")
        self.assertRegex(r["native_id"], r"^[0-9a-f]{20}$")
        self.assertEqual((r["record_type"], r["agency"]), ("enforcement_action", "FRB"))
        self.assertEqual(r["event_date"], "2026-07-15")
        self.assertIsNone(r["status"])
        self.assertIsNone(r["resolved_date"])
        self.assertIsNone(r["amount_usd"])
        self.assertEqual(r["summary"], "Written Agreement")
        self.assertEqual(r["official_url"],
                         "https://www.federalreserve.gov/newsevents/pressreleases/enforcement20260730b.htm")
        self.assertEqual(r["title"], "Iuka Bancshares, Inc., Salem, Illinois and The Iuka State Bank, Salem, Illinois")
        self.assertEqual(self.parties(r["record_id"]),
                         [("Iuka Bancshares, Inc.", "Salem", "IL"), ("The Iuka State Bank", "Salem", "IL")])
        extra = json.loads(r["extra_json"])
        self.assertEqual((extra["document_kind"], extra["official_url_kind"]), ("Press Release", "document"))
        src = self.con.execute("SELECT * FROM source WHERE source_id = 'frb_enforcement'").fetchone()
        self.assertEqual(src["last_fetched_at"], "2026-11-28T06:00:00Z")

    def test_termination_is_the_status(self):
        self.load()
        (r,) = self.rec("UniCredit", "Cease")
        self.assertEqual((r["status"], r["resolved_date"]), ("Terminated 2025-06-05", "2025-06-05"))

    def test_absolute_url_kept_and_dne_links_to_search_page(self):
        self.load()
        self.assertEqual(self.rec("American Express")[0]["official_url"],
                         "https://www.federalreserve.gov/newsevents/pressreleases/enforcement20261008a.htm")
        (r,) = self.rec("Banco Santander")
        self.assertEqual(r["official_url"], frb.SEARCH_URL)
        extra = json.loads(r["extra_json"])
        self.assertEqual((extra["official_url_kind"], extra["url_as_written"]), ("search_page", "DNE"))

    def test_note_link_made_absolute(self):
        self.load()
        (r,) = self.rec("Wells Fargo", "Cease")
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["note"], "Modification issued on 4/08/2020")
        self.assertEqual(extra["note_links"],
                         ["https://www.federalreserve.gov/newsevents/pressreleases/enforcement20200408a.htm"])

    def test_penalty_amounts(self):
        self.load()
        self.assertEqual(self.rec("The Goldman Sachs")[0]["amount_usd"], 54_750_000)
        self.assertEqual(self.rec("Bank of New York Mellon")[0]["amount_usd"], 3_000_000)
        self.assertEqual(self.rec("First Baird")[0]["amount_usd"], 87_500)
        self.assertEqual(self.rec("First Baird")[0]["amount_kind"], "penalty")
        self.assertIsNone(self.rec("PlainsCapital")[0]["amount_usd"])          # "$30,780 & $73,175"
        self.assertIsNone(self.rec("American Express")[0]["amount_usd"])
        r = self.rec("Marshall County")[0]
        self.assertEqual(r["amount_usd"], 2000)
        self.assertTrue(json.loads(r["extra_json"])["amount_collective"])
        self.assertEqual(frb.penalty_amount("Civil Money Penalty,  $5000"), (5000.0, "ok"))
        self.assertEqual(frb.penalty_amount("Written Agreement")[1], "no_penalty")

    def test_same_order_twice_and_duplicate_row(self):
        self.load()
        jpm = self.rec("JPMorgan Chase")
        self.assertEqual(len(jpm), 2)
        self.assertEqual(jpm[1]["native_id"], jpm[0]["native_id"] + "-2")
        self.assertEqual(sorted(r["status"] for r in jpm), ["Terminated 2019-06-06", "Terminated 2019-12-05"])
        self.assertEqual(len(self.rec("BNP Paribas S.A.")), 1)      # the repeated row is skipped

    def test_missing_required_column_raises(self):
        rows = self.rows()
        i = rows[0].index("Banking Organization")
        with self.assertRaises(ValueError):
            self.load(self.write([[c for j, c in enumerate(r) if j != i] for r in rows]))


class SplitTests(FrbTestCase):
    def names(self, cell):
        return [(o["name"], o["city"], o["state"]) for o in frb.split_orgs(cell)]

    def test_splits_seen_in_the_file(self):
        self.assertEqual(self.names("UniCredit, S.p.A, UniCredit Bank AG, and UniCredit Bank Austria AG"),
                         [("UniCredit, S.p.A", None, None), ("UniCredit Bank AG", None, None),
                          ("UniCredit Bank Austria AG", None, None)])
        self.assertEqual(self.names("Chicago Shore Corporation and Security Chicago Corporation, Chicago, Illinois"),
                         [("Chicago Shore Corporation", None, None), ("Security Chicago Corporation", "Chicago", "IL")])
        self.assertEqual(self.names("Pitcairn Private Bank and Pitcairn Bancorp, Inc., Jenkintown, PA"),
                         [("Pitcairn Private Bank", None, None), ("Pitcairn Bancorp, Inc.", "Jenkintown", "PA")])
        self.assertEqual(self.names("Toronto-Dominion Bank, Toronto, Canada; TD Group U.S. Holdings, LLC, Cherry Hill, "
                                    "New Jersey; and TD Bank U.S. Holding Company, Cherry Hill, New Jersey"),
                         [("Toronto-Dominion Bank", None, None), ("TD Group U.S. Holdings, LLC", "Cherry Hill", "NJ"),
                          ("TD Bank U.S. Holding Company", "Cherry Hill", "NJ")])
        self.assertEqual(self.names("Citigroup Inc., New York, New York and CitiFinancial Credit Company, "
                                    "Baltimore, Maryland"),
                         [("Citigroup Inc.", "New York", "NY"), ("CitiFinancial Credit Company", "Baltimore", "MD")])
        self.assertEqual(self.names("FirstFed Bancorp, Inc., both of Bessemer, Alabama"),
                         [("FirstFed Bancorp, Inc.", "Bessemer", "AL")])

    def test_and_inside_a_name_is_kept(self):
        self.assertEqual(self.names("Wayne Bank and Trust Company"), [("Wayne Bank and Trust Company", None, None)])
        self.assertEqual(self.names("Industrial and Commercial Bank of China Ltd., Beijing, People's Republic of China"),
                         [("Industrial and Commercial Bank of China Ltd.", None, None)])

    def test_same_name_twice_is_one_party(self):
        self.load()
        (r,) = self.rec("Bank of Seoul")
        self.assertEqual(self.parties(r["record_id"]), [("Bank of Seoul", None, None)])

    def test_dotted_forms_are_not_read_as_initials(self):
        self.load()
        (r,) = self.rec("UniCredit", "Cease")
        self.assertEqual(len(self.parties(r["record_id"])), 3)


class PrivacyTests(FrbTestCase):
    def test_individuals_are_never_stored(self):
        self.load()
        text = everything(self.con)
        self.assertNotIn("Zztest", text)
        self.assertNotIn("zztest", text)                       # the letter URL of an individual row
        self.assertNotIn("Section 19 Letters", text)
        self.assertIn("Civil Money Penalty $17,500 (collectively)", text)

    def test_a_row_with_individual_and_organisation_is_skipped(self):
        rows = self.rows()
        ind, org = rows[0].index("Individual"), rows[0].index("Banking Organization")
        row = list(rows[3])                                    # an organisation row
        row[ind] = "Zztest Both"
        stats = self.load(self.write([rows[0], row]))
        self.assertEqual((stats["individual_rows_skipped"], stats["rows_loaded"]), (1, 0))
        self.assertTrue(row[org])
        self.assertNotIn("Zztest", everything(self.con))


class ReloadTests(FrbTestCase):
    def dump(self):
        return ([tuple(r) for r in self.con.execute("SELECT * FROM record ORDER BY record_id")],
                [tuple(r) for r in self.con.execute("SELECT * FROM record_party ORDER BY record_id, party_seq")])

    def test_idempotent_reload(self):
        self.load()
        before = self.dump()
        stats = self.load(now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_withdrawn"]), (0, 0, 0))
        self.assertEqual(stats["records_unchanged"], 21)
        self.assertEqual(self.dump(), before)

    def test_termination_updates_the_same_record(self):
        self.load()
        rows = self.rows()
        term = rows[0].index("Termination Date")
        for row in rows:
            if row and row[4].startswith("Iuka Bancshares"):
                row[term] = "2027-01-05"
        stats = self.load(self.write(rows), now="2027-01-10T06:00:00Z")
        self.assertEqual((stats["records_updated"], stats["records_inserted"]), (1, 0))
        self.assertEqual(self.rec("Iuka Bancshares")[0]["status"], "Terminated 2027-01-05")

    def test_row_gone_is_withdrawn_and_truncated_file_withdraws_nothing(self):
        self.load()
        rows = [r for r in self.rows() if not (len(r) > 4 and r[4].startswith("Iuka"))]
        stats = self.load(self.write(rows), now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertEqual(self.rec("Iuka")[0]["withdrawn_at"], "2026-12-28T06:00:00Z")
        stats = self.load(self.write(self.rows()[:4], "short.csv"), now="2026-12-29T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 0)
        self.assertIn("not withdrawn", stats["withdrawal_skipped"])

    def test_limit_never_withdraws(self):
        self.load()
        stats = self.load(limit=3, now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["rows_read"], stats["records_withdrawn"]), (3, 0))


class FetchTests(unittest.TestCase):
    def test_fetch_downloads_the_csv(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(frb.http, "download", return_value={"status": 200}) as dl:
            paths = frb.fetch(tmp)
        dl.assert_called_once()
        self.assertEqual(dl.call_args[0][0], frb.URL)
        self.assertEqual(paths, {"frb": tmp / "enforcementactions.csv"})


if __name__ == "__main__":
    unittest.main()
