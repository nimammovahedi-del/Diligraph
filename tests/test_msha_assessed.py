import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import msha_assessed as msha  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "msha_assessed"
PERSON = "Zztest Q Persona"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


def dump(con):
    rec = [tuple(r) for r in con.execute("SELECT * FROM record ORDER BY record_id")]
    par = [tuple(r) for r in con.execute("SELECT * FROM record_party ORDER BY record_id, party_seq")]
    return rec, par


class MshaTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)
        self.assessed = self.zip("AssessedViolations", (FIXTURES / "AssessedViolations.txt").read_bytes())
        self.mines = self.zip("Mines", (FIXTURES / "Mines.txt").read_bytes())

    def zip(self, name, data: bytes, member=None):
        path = self.tmp / f"{name}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(member or f"{name}.txt", data)
        return path

    def load(self, con=None, assessed=None, mines=None, now="2026-11-28T06:00:00Z", min_violations=2, **kw):
        with mock.patch.object(msha, "_now", return_value=now), \
                mock.patch.object(msha, "MIN_VIOLATIONS", min_violations):
            return msha.load(con or self.con, {"assessed": assessed or self.assessed,
                                               "mines": mines or self.mines}, **kw)

    def record(self, nid):
        return self.con.execute("SELECT * FROM record WHERE native_id = ?", (nid,)).fetchone()

    def parties(self, nid):
        return self.con.execute("SELECT * FROM record_party WHERE record_id = ? ORDER BY party_seq",
                                (f"msha_assessed:{nid}",)).fetchall()

    def lines(self, name):
        return (FIXTURES / f"{name}.txt").read_bytes().decode().split("\r\n")


class ParsingTests(MshaTestCase):
    def test_summary_record(self):
        stats = self.load()
        r = self.record("0800760-L15681")
        self.assertEqual(r["record_id"], "msha_assessed:0800760-L15681")
        self.assertEqual((r["record_type"], r["agency"], r["status"]), ("assessed_violation_summary", "MSHA", None))
        self.assertEqual(r["title"], "Grubbs Construction Company, assessed violations at Zztest Pit No 1 (mine 0800760)")
        self.assertEqual(r["event_date"], "2000-12-20")
        self.assertEqual((r["amount_usd"], r["amount_kind"]), (854.0, "proposed_penalty_total"))
        self.assertEqual((r["addr_state"], r["addr_city"]), ("FL", "Ocala"))
        self.assertEqual(r["official_url"], msha.SEARCH_URL)
        self.assertTrue(r["summary"].startswith("Summary of MSHA's assessed violations data for one mine and "
                                                "violator, not a single enforcement action"))
        self.assertIn("11 assessed violations issued 2000-12-20 to Grubbs Construction Company (operator)", r["summary"])
        self.assertIn("1 violation has no usable issue date.", r["summary"])
        self.assertIn("Significant and substantial: 2 of 11.", r["summary"])
        self.assertIn("Proposed penalties $854; current assessments $909; penalties paid $909", r["summary"])
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["official_url_kind"], "search_landing_page")
        self.assertEqual(extra["violator_names"], ["Grubbs Construction Co", "Grubbs Construction Company"])
        self.assertEqual((extra["assessed_violations"], extra["significant_substantial"]), (11, 2))
        self.assertEqual(stats["bad_dates"], 1)
        self.assertEqual(stats["bad_amounts"], {"PROPOSED_PENALTY_AMT": 1})
        self.assertEqual(stats["assessed_rows_read"], 91)
        self.assertEqual(stats["assessed_header_columns"], 58)
        self.assertEqual(stats["mines_header_columns"], 59)
        self.assertEqual(stats["assessed_rows_wrong_width"], 0)

    def test_party_and_controller(self):
        self.load()
        (p, c) = self.parties("0800760-L15681")
        self.assertEqual((p["role"], p["name_as_written"], p["addr_state"], p["addr_city"]),
                         ("respondent", "Grubbs Construction Company", "FL", "Ocala"))
        self.assertEqual(json.loads(p["identifiers_json"]), {"msha_violator_id": "L15681"})
        self.assertEqual((c["role"], c["name_as_written"]), ("controller", "Zztest Holdings Inc"))
        # former operator of the mine: no controller
        self.assertEqual([x["role"] for x in self.parties("0100003-L13586")], ["respondent"])
        # current operator whose controller has the same name key: no second party
        self.assertEqual([x["role"] for x in self.parties("0100003-L16197")], ["respondent"])

    def test_controller_not_used_when_it_came_later(self):
        lines = self.lines("Mines")
        lines[-2] = lines[-2].replace('"01/01/1990"', '"01/01/2010"')
        self.load(mines=self.zip("Mines2", "\r\n".join(lines).encode()))
        self.assertEqual([x["role"] for x in self.parties("0800760-L15681")], ["respondent"])

    def test_contractor_stored_mine_missing_titled_by_id(self):
        stats = self.load()
        r = self.record("0100003-ZHC")
        self.assertIn("(contractor)", r["summary"])
        r = self.record("0800006-L12166")
        self.assertEqual(r["title"], "Vulcan/Ica Distribution Company, assessed violations at mine 0800006")
        self.assertIsNone(r["addr_state"])
        self.assertGreater(stats["mines_not_found"], 0)

    def test_persons_and_agents_never_stored(self):
        stats = self.load()
        text = everything(self.con)
        for needle in (PERSON, "P99999", "Zztest Agent Coal Co", "A99999"):
            self.assertNotIn(needle, text)
        self.assertEqual(stats["persons_skipped"]["violator_type"], 1)
        self.assertEqual(stats["violator_types_skipped"], {"Agent": 1})
        self.assertGreaterEqual(stats["persons_skipped"]["no_organisation_word"], 1)

    def test_default_floor(self):
        with mock.patch.object(msha, "_now", return_value="2026-11-28T06:00:00Z"):
            stats = msha.load(self.con, {"assessed": self.assessed, "mines": self.mines})
        ids = [r[0] for r in self.con.execute("SELECT native_id FROM record")]
        self.assertEqual(ids, ["0100003-L16197"])        # $26,500 proposed, 3 violations
        self.assertEqual(stats["pairs_above_floor"], 1)
        self.assertEqual(stats["pairs"], stats["pairs_above_floor"] + stats["pairs_below_floor"])

    def test_helpers(self):
        self.assertEqual(msha.parse_date("02/27/2001"), "2001-02-27")
        self.assertIsNone(msha.parse_date("07/06/1776"))
        self.assertIsNone(msha.parse_date("13/45/2001"))
        self.assertIsNone(msha.parse_date(""))
        self.assertEqual(msha.cents("55.00"), 5500)
        self.assertEqual(msha.cents("1,234.5"), 123450)
        self.assertIsNone(msha.cents(""))
        self.assertIsNone(msha.person_reason("Martin Marietta Materials, Inc."))
        self.assertIsNone(msha.person_reason("Marquez & Sons"))
        self.assertEqual(msha.person_reason("Albert F. Stiffler"), "no_organisation_word")
        self.assertEqual(msha.person_reason("Norman Nail DBA MudHaulers"), "no_organisation_word")
        self.assertEqual(msha.person_reason("Brian  Edmonds et al"), "et_al")
        self.assertEqual(msha.person_reason("John Smith individually and as an officer of Smith Coal Co"),
                         "personal_capacity")

    def test_cp1252_line_and_limit(self):
        lines = self.lines("AssessedViolations")
        data = "\r\n".join(lines).encode().replace(b'"Holnam Inc"', b'"Holn\xe9m Inc"')
        stats = self.load(assessed=self.zip("A2", data))
        self.assertEqual(stats["lines_cp1252"], 2)      # Holnam has two rows
        self.assertIsNotNone(self.con.execute("SELECT 1 FROM record WHERE title LIKE 'Holném Inc,%'").fetchone())
        con = db.create()
        self.addCleanup(con.close)
        stats = self.load(con=con, limit=5)
        self.assertEqual(stats["assessed_rows_read"], 5)
        self.assertEqual(stats["records_withdrawn"], 0)

    def test_missing_column_raises(self):
        lines = self.lines("AssessedViolations")
        lines[0] = lines[0].replace("VIOLATOR_ID", "VIOLATOR_IDX")
        with self.assertRaises(ValueError):
            self.load(assessed=self.zip("A3", "\r\n".join(lines).encode()))

    def test_zip_must_hold_one_txt(self):
        path = self.tmp / "two.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("a.txt", "x")
            zf.writestr("b.txt", "y")
        with self.assertRaises(ValueError):
            self.load(assessed=path)


class LifecycleTests(MshaTestCase):
    def test_idempotent_reload(self):
        self.load()
        first = dump(self.con)
        stats = self.load(now="2026-12-05T06:00:00Z")
        self.assertEqual(dump(self.con), first)
        self.assertEqual(stats["records_inserted"] + stats["records_updated"], 0)

    def test_pair_gone_is_withdrawn_then_restored(self):
        self.load()
        lines = [x for x in self.lines("AssessedViolations") if '"L18166"' not in x]
        stats = self.load(assessed=self.zip("A4", "\r\n".join(lines).encode()), now="2026-12-05T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertIsNotNone(self.record("0801035-L18166")["withdrawn_at"])
        stats = self.load(now="2026-12-12T06:00:00Z")
        self.assertEqual(stats["records_restored"], 1)
        self.assertIsNone(self.record("0801035-L18166")["withdrawn_at"])


class FetchTests(unittest.TestCase):
    def test_fetch_downloads_two_zips(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        calls = []
        with mock.patch.object(msha.http, "download", side_effect=lambda url, dest, **kw: calls.append(url)):
            paths = msha.fetch(tmp)
        self.assertEqual(calls, [msha.MINES_URL, msha.ASSESSED_URL])
        self.assertEqual(set(paths), {"mines", "assessed"})


if __name__ == "__main__":
    unittest.main()
