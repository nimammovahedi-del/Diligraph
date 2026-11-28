import csv
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import echo  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "echo" / "case_downloads.zip"


def rid(aid):
    return f"epa_echo_cases:{aid}"


def read_members(path=FIXTURE):
    """{member: (header, rows)} from a zip."""
    out = {}
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            rows = list(csv.reader(io.StringIO(z.read(name).decode("utf-8"), newline="")))
            out[name] = (rows[0], rows[1:])
    return out


def write_zip(path, members, raw=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, (header, rows) in members.items():
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(header)
            writer.writerows(rows)
            z.writestr(name, buf.getvalue().encode("utf-8"))
        for name, data in (raw or {}).items():
            z.writestr(name, data)
    return path


def set_cell(members, member, aid, column, value):
    header, rows = members[member]
    i = header.index(column)
    for row in rows:
        if row[0] == aid:
            row[i] = value


def dump(con):
    rec = [tuple(r) for r in con.execute("select * from record order by record_id")]
    par = [tuple(r) for r in con.execute("select * from record_party order by record_id, party_seq")]
    return rec, par


class EchoTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.con = db.create()

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def load(self, path=FIXTURE, con=None, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(echo, "_now", return_value=now):
            return echo.load(con or self.con, {"cases": path}, **kw)

    def record(self, aid):
        return self.con.execute("select * from record where record_id=?", (rid(aid),)).fetchone()

    def extra(self, aid):
        return json.loads(self.record(aid)["extra_json"])

    def parties(self, aid, con=None):
        return (con or self.con).execute(
            "select * from record_party where record_id=? order by party_seq", (rid(aid),)).fetchall()


class RecordFieldTests(EchoTestCase):
    def test_known_case_fields(self):
        stats = self.load()
        self.assertEqual(stats["records_inserted"], 19)
        r = self.record("3871")
        self.assertEqual(r["native_id"], "3871")
        self.assertEqual(r["source_id"], "epa_echo_cases")
        self.assertEqual(r["record_type"], "enforcement")
        self.assertEqual(r["agency"], "EPA")
        self.assertEqual(r["title"], "CRAWFORD FURNITURE MANUFACTURING CORP")
        self.assertEqual(r["status"], "Closed")
        self.assertEqual(r["event_date"], "1990-09-28")
        self.assertEqual(r["resolved_date"], "1991-03-21")
        self.assertEqual(r["amount_usd"], 51000.0)
        self.assertEqual(r["amount_kind"], "penalty")
        self.assertEqual(r["name_as_written"], "CRAWFORD FURNITURE MANUFACTURING CORP")
        self.assertEqual((r["addr_state"], r["addr_city"], r["addr_postal"]), ("NY", "JAMESTOWN", "14701"))
        self.assertEqual(r["official_url"], "https://echo.epa.gov/enforcement-case-report?id=02-1990-0138")
        self.assertEqual(r["first_seen_at"], "2026-11-28T06:00:00Z")
        self.assertIsNone(r["withdrawn_at"])
        self.assertIsNotNone(r["capture_id"])
        # summary is the source text with padding collapsed, nothing added
        self.assertTrue(r["summary"].startswith("********************* FACILITY ADDRESS: 1061 ALLEN STREET"))
        self.assertNotIn("  ", r["summary"])
        e = self.extra("3871")
        self.assertEqual(e["case_number"], "02-1990-0138")
        self.assertEqual(e["fiscal_year"], "1990")
        self.assertEqual(e["lead"], "EPA")
        self.assertTrue(e["epa_led"])
        self.assertEqual(e["statutes"], ["TSCA"])
        self.assertEqual(e["law_sections"], ["TSCA 15: Prohibited Acts"])
        self.assertEqual(e["violation_types"], ["Violations Of Reporting Requirements"])
        self.assertEqual(e["enforcement_types"], ["TSCA 16A Action For Penalty"])
        self.assertEqual(e["programs"], ["TSCA - PCBs"])
        self.assertEqual(e["outcome"], "Final Order With Penalty")
        self.assertEqual(e["voluntary_disclosure"], "N")
        self.assertEqual(e["conclusions"][0]["lodged"], "1990-09-28")
        self.assertEqual(e["conclusions"][0]["entered"], "1991-03-21")
        self.assertEqual(e["dollars"]["fed_penalty"], 51000)
        self.assertEqual(e["dollars"]["summary_total_penalty_assessed"], 51000)
        self.assertEqual(e["summary_ownership"], "PRIVATE")
        # compact JSON
        self.assertNotIn(", ", self.record("3871")["extra_json"])

    def test_multiline_summary_keeps_line_breaks_and_literal_null_name(self):
        self.load()
        summary = self.record("600030304")["summary"]
        self.assertIn("\na) FAILURE TO DO RELEASE DETECTION INCLUDING\n", summary)
        self.assertNotIn("\r", summary)
        self.assertEqual(self.record("18494")["name_as_written"], "NULL LAND, INC.")
        self.assertIsNone(self.record("122092")["summary"])  # blank in source stays blank

    def test_source_row_and_stats(self):
        stats = self.load()
        src = self.con.execute("select * from source where source_id='epa_echo_cases'").fetchone()
        self.assertEqual(src["refresh_cadence"], "weekly")
        self.assertIn("Public domain", src["licence"])
        self.assertEqual(src["last_fetched_at"], "2026-11-28T06:00:00Z")
        self.assertEqual(src["last_changed_at"], "2026-11-28T06:00:00Z")
        self.assertEqual(stats["parties_by_role"], {"defendant": 27, "facility": 10, "respondent": 2})
        self.assertEqual(stats["cases_without_defendants"], 2)
        self.assertEqual(stats["rows_skipped"], {})
        self.assertEqual(stats["members_missing"], [])

    def test_party_kind_signals(self):
        self.load()
        e = self.extra("3972")
        self.assertEqual(e["party_kind"], "government")
        self.assertIn("facility_naics_92", e["party_kind_signals"])
        self.assertEqual(self.extra("16013")["party_kind"], "federal_facility")
        self.assertNotIn("party_kind", self.extra("600029494"))  # an individual: the data does not say
        self.assertNotIn("party_kind", self.extra("600029516"))  # NASA, but no FFE division code


class PartyTests(EchoTestCase):
    def test_primary_defendant_rule_and_order(self):
        self.load()
        names = [p["name_as_written"] for p in self.parties("52866")]
        # case name "TEXTRON, INC., ET AL" names the primary; then settlement Y, complaint Y, name_norm
        self.assertEqual(names, ["TEXTRON, INC.", "THE ESTATE OF ALBINA BREBBIA", "TERRY S. KNEZEVICH",
                                 "TONY KUEBLER", "THE UHLMANN OFC, CAL CORP.", "UNIFACTOR, INC., WALTON R. EMMICK",
                                 "VALLEY ENAMELING CORP.", "TWISS HEAT TREATING CO., INC."])
        self.assertEqual(self.record("52866")["name_as_written"], "TEXTRON, INC.")
        ps = self.parties("122092")
        self.assertEqual([(p["role"], p["name_as_written"]) for p in ps], [
            ("defendant", "ExxonMobil Oil Corporation"), ("defendant", "3M Company"),
            ("defendant", "Exxon Mobil Corporation"), ("facility", "EXXONMOBIL BAYWAY REFINERY")])
        self.assertEqual(ps[0]["name_norm"], "EXXONMOBIL OIL")
        self.assertEqual(json.loads(ps[0]["identifiers_json"]),
                         {"named_in_complaint": "Y", "named_in_settlement": "Y"})
        self.assertEqual(self.parties("600030304")[0]["name_as_written"], "EE Wine Inc.")

    def test_party_seq_does_not_depend_on_file_order(self):
        self.load()
        members = read_members()
        for name in ("CASE_DEFENDANTS.csv", "CASE_FACILITIES.csv", "CASE_ENFORCEMENTS.csv"):
            members[name][1].reverse()
        shuffled = write_zip(self.dir / "shuffled.zip", members)
        other = db.create()
        self.load(shuffled, con=other)
        self.assertEqual(dump(self.con)[1], dump(other)[1])
        other.close()

    def test_fallback_to_case_name_when_no_defendants(self):
        self.load()
        ps = self.parties("1495")
        self.assertEqual(len(ps), 1)
        self.assertEqual((ps[0]["role"], ps[0]["name_as_written"]), ("respondent", "DEXTER CORPORATION"))
        self.assertTrue(self.extra("1495")["primary_from_case_name"])

    def test_facility_identifiers_and_dedup(self):
        self.load()
        ps = self.parties("58107")
        self.assertEqual([p["role"] for p in ps], ["defendant", "facility"])  # 4 source rows -> 1 facility
        f = ps[1]
        self.assertEqual(json.loads(f["identifiers_json"]), {"frs": "110000423667"})
        self.assertEqual((f["addr_street"], f["addr_city"], f["addr_state"], f["addr_postal"]),
                         ("PO BOX 33131", "SAINT PAUL", "MN", "551333131"))
        self.assertEqual((f["sic"], f["naics"]), ("2297", "322220"))
        self.assertEqual(f["name_norm"], "3M COTTAGE GROVE CENTER")
        codes = self.extra("58107")["facility_codes"]["110000423667"]
        self.assertEqual(codes["sic"], ["2297", "2751", "3089"])
        self.assertEqual(self.record("58107")["addr_state"], "MN")
        # two facilities: no address copied onto the record
        self.assertEqual(len([p for p in self.parties("600030304") if p["role"] == "facility"]), 2)
        self.assertIsNone(self.record("600030304")["addr_state"])
        # facility without REGISTRY_ID has no identifiers
        nps = self.parties("16013")
        self.assertIsNone(nps[1]["identifiers_json"])


class DateAndPenaltyTests(EchoTestCase):
    def test_parse_date(self):
        self.assertEqual(echo.parse_date("05/14/1990"), "1990-05-14")
        self.assertEqual(echo.parse_date(" 02/29/1988 "), "1988-02-29")
        self.assertEqual(echo.parse_date("2001-08-08"), "2001-08-08")
        self.assertEqual(echo.parse_date("03/24/1977 00:00:00"), "1977-03-24")
        self.assertIsNone(echo.parse_date(""))
        self.assertIsNone(echo.parse_date("02/30/1990"))
        self.assertIsNone(echo.parse_date("unknown"))

    def test_date_rules(self):
        self.load()
        r = self.record("23")  # real milestones: RHQ 01/01/1977 first, FOE/CONCJ 07/21/1977
        self.assertEqual((r["event_date"], r["resolved_date"]), ("1977-01-01", "1977-07-21"))
        r = self.record("9638")  # decree entered 1985 per conclusions, status date says 1989
        self.assertEqual((r["event_date"], r["resolved_date"]), ("1983-11-15", "1985-01-31"))
        self.assertEqual(self.extra("9638")["status_date"], "1989-01-31")
        r = self.record("16013")  # still open (AOI): no resolved date
        self.assertEqual((r["event_date"], r["resolved_date"]), ("1992-09-30", None))
        r = self.record("53903")  # no milestones or conclusions: status date for both
        self.assertEqual((r["event_date"], r["resolved_date"]), ("1975-11-14", "1975-11-14"))
        self.assertEqual(self.extra("53903")["event_date_basis"], "resolved_date")

    def test_penalty_amount_choice(self):
        stats = self.load()
        self.assertEqual(self.extra("3871")["penalty_basis"], "case_penalties.fed_penalty")
        self.assertEqual(self.record("1877")["amount_usd"], 50000.0)
        self.assertEqual(self.extra("1877")["penalty_basis"], "conclusions.fed_penalty_assessed_amt")
        self.assertEqual(self.record("1498")["amount_usd"], 42120.0)
        self.assertEqual(self.extra("1498")["penalty_basis"], "case_enforcements.total_penalty_assessed_amt")
        self.assertEqual(self.extra("1498")["dollars"]["summary_total_compliance_action"], 7539)
        r = self.record("58107")  # CASE_PENALTIES row of zeros -> no amount
        self.assertIsNone(r["amount_usd"])
        self.assertIsNone(r["amount_kind"])
        self.assertEqual(stats["penalty_summary_disagrees"], 0)
        # when the summary column disagrees, CASE_PENALTIES.FED_PENALTY wins and both are kept
        members = read_members()
        set_cell(members, "CASE_ENFORCEMENTS.csv", "3871", "TOTAL_PENALTY_ASSESSED_AMT", "61000")
        set_cell(members, "CASE_PENALTIES.csv", "3871", "ST_LCL_PENALTY", "10000")
        other = db.create()
        stats = self.load(write_zip(self.dir / "v.zip", members), con=other)
        row = other.execute("select amount_usd, extra_json from record where record_id=?", (rid("3871"),)).fetchone()
        self.assertEqual(row[0], 51000.0)
        e = json.loads(row[1])
        self.assertEqual(e["dollars"]["summary_total_penalty_assessed"], 61000)
        self.assertEqual(e["dollars"]["state_local_penalty"], 10000)
        self.assertTrue(e["penalty_summary_disagrees"])
        self.assertEqual(stats["penalty_summary_disagrees"], 1)
        other.close()


class RerunTests(EchoTestCase):
    def test_second_run_changes_nothing(self):
        self.load()
        before = dump(self.con)
        stats = self.load(now="2026-12-05T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_withdrawn"]), (0, 0, 0))
        self.assertEqual(stats["records_unchanged"], 19)
        self.assertEqual(dump(self.con), before)  # identical rows, updated_at not bumped
        self.assertEqual(self.con.execute("select count(*) from capture").fetchone()[0], 1)
        src = self.con.execute("select last_fetched_at, last_changed_at from source").fetchone()
        self.assertEqual(tuple(src), ("2026-12-05T06:00:00Z", "2026-11-28T06:00:00Z"))

    def test_changed_case_bumps_updated_at_only(self):
        self.load()
        members = read_members()
        set_cell(members, "CASE_ENFORCEMENTS.csv", "3871", "ACTIVITY_STATUS_DESC", "Closed (amended)")
        stats = self.load(write_zip(self.dir / "v.zip", members), now="2026-12-05T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"]), (0, 1))
        r = self.record("3871")
        self.assertEqual(r["status"], "Closed (amended)")
        self.assertEqual((r["first_seen_at"], r["updated_at"]), ("2026-11-28T06:00:00Z", "2026-12-05T06:00:00Z"))
        self.assertEqual(self.record("1498")["updated_at"], "2026-11-28T06:00:00Z")

    def test_withdrawn_then_restored(self):
        self.load()
        members = read_members()
        header, rows = members["CASE_ENFORCEMENTS.csv"]
        members["CASE_ENFORCEMENTS.csv"] = (header, [r for r in rows if r[0] != "1495"])
        stats = self.load(write_zip(self.dir / "v.zip", members), now="2026-12-05T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertEqual(self.record("1495")["withdrawn_at"], "2026-12-05T06:00:00Z")
        self.assertEqual(self.con.execute("select count(*) from record").fetchone()[0], 19)  # kept, flagged
        self.assertEqual(len(self.parties("1495")), 1)
        self.assertEqual(self.con.execute("select count(*) from record where withdrawn_at is not null").fetchone()[0], 1)
        stats = self.load(write_zip(self.dir / "v.zip", members), now="2026-12-12T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 0)  # already flagged: untouched
        self.assertEqual(self.record("1495")["withdrawn_at"], "2026-12-05T06:00:00Z")
        stats = self.load(now="2026-12-19T06:00:00Z")
        self.assertEqual((stats["records_restored"], stats["records_updated"]), (1, 1))
        r = self.record("1495")
        self.assertIsNone(r["withdrawn_at"])
        self.assertEqual(r["first_seen_at"], "2026-11-28T06:00:00Z")

    def test_limit_never_withdraws(self):
        stats = self.load(limit=3)
        self.assertEqual(stats["records_inserted"], 3)
        stats = self.load(limit=2)
        self.assertEqual((stats["records_unchanged"], stats["records_withdrawn"]), (2, 0))
        self.assertEqual(self.con.execute("select count(*) from record where withdrawn_at is null").fetchone()[0], 3)

    def test_changed_parties_replace_rows_and_clear_matches(self):
        self.load()
        self.con.execute("insert into entity(entity_id,legal_name,name_norm,created_at,updated_at) "
                         "values('de_x','Exxon','EXXON','t','t')")
        self.con.execute("insert into record_match(record_id,party_seq,entity_id,method,grade,confidence,decided_by,decided_at) "
                         "values(?,0,'de_x','name_only','C',0.5,'rule:test','t')", (rid("53903"),))
        self.con.commit()
        members = read_members()
        members["CASE_DEFENDANTS.csv"][1].append(["53903", "10-1975-0003", "EXXON PIPELINE CO", "Y", "Y"])
        stats = self.load(write_zip(self.dir / "v.zip", members), now="2026-12-05T06:00:00Z")
        self.assertEqual(stats["matches_cleared"], 1)
        self.assertEqual([p["name_as_written"] for p in self.parties("53903")],
                         ["EXXON CORP", "EXXON PIPELINE CO", "EXXON CORP PRUDHOE BAY"])


class MemberTests(EchoTestCase):
    def test_missing_optional_members(self):
        members = read_members()
        del members["CASE_FACILITIES.csv"]
        del members["CASE_MILESTONES.csv"]
        stats = self.load(write_zip(self.dir / "v.zip", members))
        self.assertEqual(stats["records_inserted"], 19)
        self.assertEqual(sorted(stats["members_missing"]), ["CASE_FACILITIES", "CASE_MILESTONES"])
        self.assertNotIn("facility", stats["parties_by_role"])
        r = self.record("3871")  # event date falls back to the conclusion's lodged date
        self.assertEqual((r["event_date"], r["addr_state"]), ("1990-09-28", None))

    def test_missing_required_member_fails_clearly(self):
        for required in ("CASE_DEFENDANTS.csv", "CASE_ENFORCEMENTS.csv"):
            members = read_members()
            del members[required]
            with self.assertRaises(ValueError) as ctx:
                self.load(write_zip(self.dir / "v.zip", members))
            self.assertIn(required, str(ctx.exception))

    def test_members_in_a_subfolder_and_bad_bytes(self):
        members = read_members()
        nested = {f"case_downloads/{k}": v for k, v in members.items() if k != "CASE_DEFENDANTS.csv"}
        header, rows = members["CASE_DEFENDANTS.csv"]
        body = "\r\n".join(",".join(f'"{c}"' if "," in c else c for c in r) for r in [header] + rows).encode()
        body += b"\r\n1495,01-2001-0037,Soci\xe9t\xe9 Dexter,Y,Y\r\n"   # a cp1252 byte, not UTF-8
        stats = self.load(write_zip(self.dir / "v.zip", nested, raw={"case_downloads/CASE_DEFENDANTS.csv": body}))
        self.assertEqual(stats["records_inserted"], 19)
        self.assertEqual(stats["rows_with_replacement_chars"], {"CASE_DEFENDANTS": 1})
        self.assertEqual(self.parties("1495")[0]["name_as_written"], "Soci�t� Dexter")


if __name__ == "__main__":
    unittest.main()
