import unittest

from entity_fixture import NOW, case, gleif, link, name, new_db, sec, snapshot

from diligraph import families, match, resolve  # noqa: E402


def lei(n):
    return f"5493000000000000{n:04d}"


def matches(con, rid=None):
    sql = "SELECT record_id, party_seq, entity_id, grade, method, owner_at_event, evidence FROM record_match"
    rows = con.execute(sql + (" WHERE record_id = ?" if rid else "") + " ORDER BY 1, 2, 3", (rid,) if rid else ())
    return [tuple(r) for r in rows]


def run(con):
    resolve.run(con)
    own = families.prepare(con)
    stats = match.run(con, own)
    families.run(con, own)
    return stats


class NameTestTests(unittest.TestCase):
    def test_person_test(self):
        for text in ("SMITH, JOHN", "Linda K. Hill", "MR. JOHN SMITH", "JOHN SMITH DBA SMITH OIL", "TONY KUEBLER",
                     "THE ESTATE OF ALBINA BREBBIA", "JAMES R. JONES JR", "DOE, JANE A."):
            self.assertIsNotNone(match.person_reason(text), text)
        for text in ("SMITH OIL CO", "JOHN DEERE COMPANY", "DOW CHEMICAL", "TEXTRON, INC.", "BETHLEHEM STEEL"):
            self.assertIsNone(match.person_reason(text), text)

    def test_government_test(self):
        for text in ("NEW YORK, CITY OF", "AYER, TOWN OF", "PUERTO RICO AQUEDUCT AND SEWER AUTHORITY",
                     "DISTRICT OF COLUMBIA", "U.S. DEPARTMENT OF ENERGY", "U.S. ARMY", "ORANGE COUNTY",
                     "MIAMI-DADE WATER AND SEWER DEPARTMENT OF", "NAVAJO NATION", "UNITED STATES",
                     "METROPOLITAN WATER DISTRICT", "BOARD OF EDUCATION OF THE CITY OF CHICAGO",
                     "National Aeronautics and Space Administration"):
            self.assertIsNotNone(match.government_reason(text), text)
        for text in ("UNITED STATES STEEL CORP", "GENERAL ELECTRIC", "KANSAS CITY SOUTHERN", "FEDERAL-MOGUL CORP",
                     "PUBLIC SERVICE CO OF COLORADO", "UNION CARBIDE"):
            self.assertIsNone(match.government_reason(text), text)

    def test_distinctive_names(self):
        self.assertEqual(match.name_profile("UNION CARBIDE")[1], ["UNION", "CARBIDE"])
        self.assertEqual(match.name_profile("GENERAL ELECTRIC")[1], [])
        self.assertEqual(match.name_profile("AMERICAN INDUSTRIES")[1], [])
        self.assertEqual(match.name_profile("ACME OIL")[1], ["ACME"])


class MatchTests(unittest.TestCase):
    def test_grade_a_by_facility_city_and_by_zip(self):
        con = new_db()
        g = gleif(con, lei(1), "Zorbatron Plastics Corp", hq_state="OH", hq_city="Akron", hq_postal="44301")
        r1 = case(con, 1, ["ZORBATRON PLASTICS CORPORATION"], [("ZORBATRON AKRON PLANT", "AKRON", "OH", "44399")])
        r2 = case(con, 2, ["Zorbatron Plastics Corp."], [("ZP WAREHOUSE", "BARBERTON", "OH", "44301-1234")])
        stats = run(con)
        (m1,), (m2,) = matches(con, r1), matches(con, r2)
        self.assertEqual(m1[2:5], (g, "A", "name_address"))
        self.assertIn("facility 'ZORBATRON AKRON PLANT' at AKRON, OH", m1[6])
        self.assertEqual(m2[3], "A")
        self.assertEqual(stats["matches_by_grade"], {"A": 2})

    def test_corroboration_by_another_entity_of_the_family(self):
        con = new_db()
        top = gleif(con, lei(2), "Quuxly Holdings Inc", hq_state="DE", hq_city="Wilmington")
        kid = gleif(con, lei(3), "Quuxly Chemical Works Inc", hq_state="TX", hq_city="Houston")
        name(con, top, "Quuxly Chemical Works", "trading", source="gleif_lei")
        link(con, kid, top)
        r = case(con, 3, ["QUUXLY CHEMICAL WORKS, INC."], [("PLANT", "Houston", "TX", None)])
        run(con)
        (m,) = matches(con, r)
        # two candidates in one family: the corroborated one wins, one row only
        self.assertEqual((m[2], m[3], m[5]), (kid, "A", top))

    def test_grade_b_distinctive_without_corroboration(self):
        con = new_db()
        g = gleif(con, lei(4), "Union Carbide Corporation", hq_state="TX", hq_city="Houston")
        r = case(con, 4, ["UNION CARBIDE CORP"], [("SEADRIFT PLANT", "SEADRIFT", "TX", "77983")])
        run(con)
        (m,) = matches(con, r)
        self.assertEqual(m[2:5], (g, "B", "name_only"))

    def test_generic_and_single_token_names_are_c_or_not_written(self):
        con = new_db()
        gleif(con, lei(5), "American Industries Inc")
        gleif(con, lei(6), "Zorbco Inc")
        gleif(con, lei(7), "Chemical Corp")
        r1 = case(con, 5, ["AMERICAN INDUSTRIES INC"])
        r2 = case(con, 6, ["ZORBCO, INC."])
        r3 = case(con, 7, ["CHEMICAL CORPORATION"])
        stats = run(con)
        self.assertEqual(matches(con, r1)[0][3], "C")
        self.assertEqual(matches(con, r2)[0][3], "C")
        self.assertEqual(matches(con, r3), [])
        self.assertEqual(stats["party_outcomes"]["D:generic_single_word"], 1)

    def test_ambiguous_name_gives_c_for_each_family_and_too_many_gives_none(self):
        con = new_db()
        a = gleif(con, lei(8), "Bixby Tool Works Inc", hq_state="OH", hq_city="Dayton")
        b = sec(con, 8, "BIXBY TOOL WORKS INC", hq_state="CA", hq_city="Fresno", jurisdiction="US-CA")
        for i in range(6):
            gleif(con, lei(20 + i), "Common Name Example LLC")
        r1 = case(con, 8, ["BIXBY TOOL WORKS"], [("BIXBY", "DAYTON", "OH", None)])
        r2 = case(con, 9, ["COMMON NAME EXAMPLE, LLC"])
        stats = run(con)
        rows = matches(con, r1)
        self.assertEqual({(m[2], m[3]) for m in rows}, {(a, "C"), (b, "C")})
        self.assertEqual(matches(con, r2), [])
        self.assertEqual(stats["party_outcomes"]["D:too_many_candidates"], 1)

    def test_persons_and_governments_are_skipped_and_counted(self):
        con = new_db()
        gleif(con, lei(9), "John Smith LLC")
        gleif(con, lei(10), "Springfield City Of", kind="company")
        case(con, 10, ["SMITH, JOHN", "JOHN A. SMITH", "SPRINGFIELD, CITY OF", "SPRINGFIELD WATER DISTRICT"])
        stats = run(con)
        self.assertEqual(matches(con), [])
        self.assertEqual(stats["skipped"], {"government": 2, "person": 2})
        self.assertEqual(stats["parties_considered"], 4)

    def test_government_kind_entities_are_not_candidates(self):
        con = new_db()
        gleif(con, lei(11), "Commonwealth Utilities Corporation", kind="government")
        case(con, 11, ["COMMONWEALTH UTILITIES CORP"])
        stats = run(con)
        self.assertEqual(matches(con), [])
        self.assertEqual(stats["skipped"]["government_entity"], 1)

    def test_former_name_date_logic(self):
        con = new_db()
        s = sec(con, 12, "NEWCO INDUSTRIES INC", hq_state="NJ", hq_city="Newark",
                formers=[("Old Quillfeather Dyes Inc", "2001-01-01", "2010-06-30")])
        within = case(con, 12, ["OLD QUILLFEATHER DYES INC"], [("DYE PLANT", "NEWARK", "NJ", None)],
                      event_date="2005-03-01")
        after = case(con, 13, ["OLD QUILLFEATHER DYES INC"], event_date="2012-01-01")
        before = case(con, 14, ["OLD QUILLFEATHER DYES INC"], event_date="1995-01-01")
        undated = case(con, 15, ["OLD QUILLFEATHER DYES INC"], event_date=None)
        run(con)
        self.assertEqual(matches(con, within)[0][2:4], (s, "B"))   # corroborated, but former name: at most B
        self.assertEqual(matches(con, after)[0][3], "B")
        self.assertEqual(matches(con, before)[0][3], "C")
        self.assertEqual(matches(con, undated)[0][3], "C")
        self.assertIn("former name", matches(con, before)[0][6])

    def test_merged_duplicate_gives_one_match(self):
        con = new_db()
        g = gleif(con, lei(13), "Wexford Brewing Company", jurisdiction="US-WI", hq_state="WI", hq_city="Madison")
        s = sec(con, 13, "WEXFORD BREWING CO", jurisdiction="US-WI", hq_state="WI", hq_city="Madison")
        r = case(con, 16, ["WEXFORD BREWING CO."], [("BREWERY", "MADISON", "WI", "53703")])
        run(con)
        self.assertEqual([m[2:4] for m in matches(con, r)], [(g, "A")])
        self.assertEqual(con.execute("SELECT status FROM entity WHERE entity_id = ?", (s,)).fetchone()[0], "merged")

    def test_unmerged_duplicate_stays_ambiguous(self):
        con = new_db()
        gleif(con, lei(14), "Wexford Brewing Company", jurisdiction="US-WI", hq_state="WI")
        sec(con, 14, "WEXFORD BREWING CO", jurisdiction="US-DE", hq_state="WI")   # jurisdiction differs
        r = case(con, 17, ["WEXFORD BREWING CO."])
        run(con)
        self.assertEqual({m[3] for m in matches(con, r)}, {"C"})
        self.assertEqual(len(matches(con, r)), 2)

    def test_weak_pass_loose_key_and_trading_name_give_c(self):
        con = new_db()
        a = gleif(con, lei(15), "Quorvex Logistics")
        b = gleif(con, lei(16), "Blue Lagoon Marina Corp")
        r1 = case(con, 18, ["QUORVEX LOGISTICS GROUP"])
        r2 = case(con, 19, ["ZEPHYRA PARTNERS LLC D/B/A BLUE LAGOON MARINA"])
        run(con)
        self.assertEqual(matches(con, r1)[0][2:5], (a, "C", "name_only"))
        self.assertIn("loose key", matches(con, r1)[0][6])
        self.assertEqual(matches(con, r2)[0][2:4], (b, "C"))
        self.assertIn("trading name", matches(con, r2)[0][6])

    def test_best_entity_in_family_prefers_active_then_top(self):
        con = new_db()
        top = gleif(con, lei(17), "Norvane Aerospace Inc")
        kid = gleif(con, lei(18), "Norvane Aerospace Inc", status="inactive")
        link(con, kid, top)
        r = case(con, 20, ["NORVANE AEROSPACE INC"])
        run(con)
        self.assertEqual([m[2] for m in matches(con, r)], [top])

    def test_owner_at_event_uses_dated_links(self):
        con = new_db()
        kid = gleif(con, lei(19), "Pellucid Coatings Inc")
        old = gleif(con, lei(40), "Old Owner Corp")
        new = gleif(con, lei(41), "New Owner Corp")
        link(con, kid, old, start="1999-01-01", end="2011-12-31")
        link(con, kid, new, start="2012-01-01")
        r_old = case(con, 21, ["PELLUCID COATINGS INC"], event_date="2005-01-01")
        r_new = case(con, 22, ["PELLUCID COATINGS INC"], event_date="2015-01-01")
        run(con)
        self.assertEqual(matches(con, r_old)[0][5], old)
        self.assertEqual(matches(con, r_new)[0][5], new)

    def test_event_before_recorded_ownership_is_flagged_but_stays_on_current_family(self):
        # OxyChem pattern: the chain to today's top (Berkshire) is recorded from 2026-01-02.
        con = new_db()
        kid = gleif(con, lei(45), "Quarrendon Chemical Corp", hq_state="TX", hq_city="Dallas")
        top = gleif(con, lei(46), "Quarrendon Holdings Inc")
        link(con, kid, top, "ultimate_parent", start="2026-01-02")
        r_old = case(con, 27, ["QUARRENDON CHEMICAL CORP"], [("PLANT", "DALLAS", "TX", None)], event_date="2015-06-01")
        r_new = case(con, 28, ["QUARRENDON CHEMICAL CORP"], [("PLANT", "DALLAS", "TX", None)], event_date="2026-03-01")
        stats = run(con)
        old, new = matches(con, r_old)[0], matches(con, r_new)[0]
        self.assertIn(old[3], ("A", "B"))
        evid = dict(con.execute("SELECT record_id, evidence FROM record_match"))
        self.assertTrue(evid[r_old].startswith(match.PREDATES_TAG + " 2026-01-02]"))
        self.assertFalse(evid[r_new].startswith("[event predates"))
        self.assertEqual(sum(stats["ab_event_predates_recorded_ownership"].values()), 1)
        self.assertEqual(old[5], top)        # owner_at_event falls back to the current top

    def test_facilities_withdrawn_records_and_et_al(self):
        con = new_db()
        g = gleif(con, lei(42), "Ostrander Foundry Corp")
        r1 = case(con, 23, ["SOMEONE ELSE INC"], [("OSTRANDER FOUNDRY CORP", "X", "OH", None)])
        r2 = case(con, 24, ["OSTRANDER FOUNDRY CORP"], withdrawn=NOW)
        r3 = case(con, 25, ["OSTRANDER FOUNDRY CORP., ET AL."], respondent=True)
        stats = run(con)
        self.assertEqual(matches(con, r1), [])
        self.assertEqual(matches(con, r2), [])
        self.assertEqual([m[2] for m in matches(con, r3)], [g])
        self.assertEqual(stats["skipped"]["record_withdrawn"], 1)

    def test_rerun_is_identical_and_manual_rows_are_kept(self):
        con = new_db()
        g = gleif(con, lei(43), "Halberd Mining Corp", hq_state="NV", hq_city="Elko")
        other = gleif(con, lei(44), "Somebody Else Corp")
        case(con, 26, ["HALBERD MINING CORP"], [("MINE", "ELKO", "NV", None)])
        manual_rid = case(con, 27, ["HALBERD MINING CORP"])
        con.execute("INSERT INTO record_match (record_id, party_seq, entity_id, method, grade, confidence,"
                    " decided_by, decided_at) VALUES (?,0,?,'manual','A',1,'manual','2026-01-01')", (manual_rid, other))
        stats = run(con)
        self.assertEqual(stats["skipped"]["manual_decision"], 1)
        before = snapshot(con)
        stats = run(con)
        self.assertEqual(snapshot(con), before)
        self.assertEqual(stats["changes"], {"deleted": 0, "inserted": 0})
        self.assertEqual(matches(con, manual_rid)[0][2:4], (other, "A"))
        self.assertEqual(con.execute("SELECT count(*) FROM record_match WHERE entity_id = ?", (g,)).fetchone()[0], 1)


class RuleV2Tests(unittest.TestCase):
    def test_form_and_parenthetical_helpers(self):
        self.assertEqual(match.legal_form("Akzo Nobel Coatings, Inc."), ("us", "inc"))
        self.assertEqual(match.legal_form("AKZO NOBEL COATINGS LTD."), ("foreign", "ltd"))
        self.assertEqual(match.legal_form("Foo Holdings Limited"), ("foreign", "ltd"))
        self.assertEqual(match.legal_form("Kranzler Werkzeug GmbH & Co. KG"), ("foreign", "kg"))
        self.assertEqual(match.legal_form("常州奇华顿香料有限公司"), ("foreign", "script"))
        self.assertIsNone(match.legal_form("SOLVAY INTEROX"))
        self.assertEqual(match.parentheticals("BP EXPLORATION (CASPIAN SEA) LIMITED"), {"CASPIAN SEA"})
        self.assertEqual(match.parentheticals("ACME (THE) (INC.)"), set())

    def test_row_key_is_none_safe(self):
        rows = [(False, 1, "former", "OLD NAME INC", None, None, "strict", "de_b"),
                (False, 1, "former", "OLD NAME INC", "2001-01-01", "2005-01-01", "strict", "de_a")]
        self.assertEqual(min(rows, key=match._row_key)[4], None)

    def test_same_name_rows_with_and_without_dates_do_not_crash(self):
        con = new_db()
        g = gleif(con, lei(60), "Brightwater Pumps Inc", jurisdiction="US-OH", hq_state="OH")
        s = sec(con, 60, "BRIGHTWATER PUMPS INC", jurisdiction="US-OH", hq_state="OH",
                formers=[("Old Kettleby Pumps Inc", "2001-01-01", "2005-01-01")])
        name(con, g, "Old Kettleby Pumps Inc", "former", source="gleif_lei")   # same text, no dates
        r = case(con, 60, ["OLD KETTLEBY PUMPS INC"], event_date="2003-01-01")
        run(con)
        self.assertEqual(con.execute("SELECT status FROM entity WHERE entity_id = ?", (s,)).fetchone()[0], "merged")
        self.assertEqual(matches(con, r)[0][2:4], (g, "B"))      # the dated SEC former name qualifies

    def test_parenthetical_qualifier_caps_at_c(self):
        con = new_db()
        bp = gleif(con, lei(61), "BP EXPLORATION (CASPIAN SEA) LIMITED", hq_state="AZ-BA")
        r = case(con, 61, ["BP EXPLORATION (ALASKA) INC."])
        ok = gleif(con, lei(62), "Tundra Drilling (Alaska) Inc", hq_state="AK")
        r2 = case(con, 62, ["TUNDRA DRILLING (ALASKA) INC"])
        stats = run(con)
        self.assertEqual(matches(con, r)[0][2:4], (bp, "C"))
        self.assertIn("qualifier '(CASPIAN SEA)'", matches(con, r)[0][6])
        self.assertEqual(matches(con, r2)[0][2:4], (ok, "B"))
        self.assertEqual(stats["contradictions"]["capped_C:parenthetical"], 1)

    def test_us_member_of_the_family_is_preferred_over_a_non_us_affiliate(self):
        con = new_db()
        top = gleif(con, lei(63), "Dartex Coatings Limited", hq_state="GB-NTT", jurisdiction="GB")
        us = gleif(con, lei(64), "Dartex Coatings, Inc.", hq_state="RI", jurisdiction="US-RI")
        link(con, us, top)
        r = case(con, 63, ["Dartex Coatings, Inc."])
        stats = run(con)
        (m,) = matches(con, r)
        self.assertEqual((m[2], m[3], m[5]), (us, "B", top))
        self.assertEqual(stats["contradictions"]["uncontradicted_member_preferred"], 1)

    def test_non_us_affiliate_alone_is_c_unless_the_forms_agree(self):
        con = new_db()
        solvay = gleif(con, lei(65), "Solvay Interox Limited", hq_state="GB-CHS", jurisdiction="GB")
        r1 = case(con, 65, ["SOLVAY INTEROX"])
        herman = gleif(con, lei(66), "Herman Miller Limited", hq_state="GB-BKM", jurisdiction="GB")
        r2 = case(con, 66, ["HERMAN MILLER INC."])
        kranz = gleif(con, lei(67), "Kranzler Werkzeug GmbH", hq_state="DE-BY", jurisdiction="DE")
        r3 = case(con, 67, ["KRANZLER WERKZEUG GMBH"])
        toyo = sec(con, 67, "TOYOKAWA SEIKI CORP")                        # foreign SEC filer: no US state at all
        r4 = case(con, 68, ["Toyokawa Seiki Corporation"])
        run(con)
        self.assertEqual(matches(con, r1)[0][2:4], (solvay, "C"))
        self.assertIn("non-US affiliate", matches(con, r1)[0][6])
        self.assertEqual(matches(con, r2)[0][2:4], (herman, "C"))
        self.assertIn("entity form ltd, party form inc", matches(con, r2)[0][6])
        self.assertEqual(matches(con, r3)[0][2:4], (kranz, "B"))
        self.assertEqual(matches(con, r4)[0][2:4], (toyo, "C"))

    def test_gleif_other_name_of_a_non_us_entity_caps_at_c(self):
        con = new_db()
        g = gleif(con, lei(68), "常州奇华顿香料有限公司", hq_state="CN-JS", jurisdiction="CN")
        name(con, g, "Givaudan Fragrances Corp", "as_written", source="gleif_lei")
        r = case(con, 69, ["Givaudan Fragrances Corp."])
        stats = run(con)
        self.assertEqual(matches(con, r)[0][2:4], (g, "C"))
        self.assertEqual(stats["contradictions"]["capped_C:gleif_other_name_non_us"], 1)

    def test_established_generic_name_reaches_b(self):
        con = new_db()
        ge = gleif(con, lei(69), "General Electric Company", jurisdiction="US-NY", hq_state="MA", hq_city="Boston")
        s = sec(con, 69, "GENERAL ELECTRIC CO", jurisdiction="US-NY", hq_state="MA")
        con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('ticker','GE',?,"
                    "'sec_edgar')", (s,))
        r1 = case(con, 70, ["GENERAL ELECTRIC CO."], [("PLANT", "SCHENECTADY", "NY", "12345")])
        pseg = gleif(con, lei(70), "Public Service Electric and Gas Company", hq_state="NJ")
        for i in range(4):
            link(con, gleif(con, lei(80 + i), f"PSEG Kid {i} LLC"), pseg)
        r2 = case(con, 71, ["PUBLIC SERVICE ELECTRIC AND GAS"])
        gleif(con, lei(71), "Birmingham Steel Corp", hq_state="AL")              # no ticker, no family
        r3 = case(con, 72, ["BIRMINGHAM STEEL CORP"])
        basf = gleif(con, lei(72), "BASF Corporation", hq_state="NJ")
        con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('ticker','BASFY',?,"
                    "'gleif_lei')", (basf,))
        r4 = case(con, 73, ["BASF CORPORATION"])
        stats = run(con)
        self.assertEqual(matches(con, r1)[0][2:4], (ge, "B"))
        self.assertIn("ticker GE", matches(con, r1)[0][6])
        self.assertEqual(matches(con, r2)[0][2:4], (pseg, "B"))
        self.assertIn("family of 5 entities", matches(con, r2)[0][6])
        self.assertEqual(matches(con, r3)[0][3], "C")
        self.assertEqual(matches(con, r4)[0][3], "B")             # v3: single token with a ticker
        self.assertIn("established single-word name", matches(con, r4)[0][6])
        self.assertEqual(stats["contradictions"]["B:established_name"], 2)
        self.assertEqual(stats["contradictions"]["B:established_single_word"], 1)

    def test_older_rule_rows_are_replaced_by_the_current_rule(self):
        con = new_db()
        g = gleif(con, lei(73), "Quillon Rotary Works Inc", hq_state="OH")
        r = case(con, 74, ["QUILLON ROTARY WORKS INC"])
        con.execute("INSERT INTO record_match (record_id, party_seq, entity_id, method, grade, confidence,"
                    " decided_by, decided_at) VALUES (?,0,?,'name_only','B',0.8,'rule:v1','2026-01-01')", (r, g))
        run(con)
        self.assertEqual([tuple(x) for x in con.execute("SELECT decided_by, grade FROM record_match")],
                         [(match.DECIDED_BY, "B")])
        self.assertEqual(match.DECIDED_BY, "rule:v11")


class RuleV3Tests(unittest.TestCase):
    def ticker(self, con, eid, value):
        con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('ticker',?,?,"
                    "'sec_edgar')", (value, eid))

    def test_single_token_without_ticker_stays_c(self):
        con = new_db()
        gleif(con, lei(90), "Glaxorin Inc", hq_state="NJ")
        r = case(con, 90, ["GLAXORIN INC"])
        run(con)
        self.assertEqual(matches(con, r)[0][3], "C")

    def test_one_substantial_family_and_single_filings_gives_b(self):
        con = new_db()
        top = gleif(con, lei(91), "Koch Industries, Inc.", jurisdiction="US-KS", hq_state="KS", hq_city="Wichita")
        for i in range(4):
            link(con, gleif(con, lei(92 + i), f"Koch Kid {i} LLC"), top)
        s1 = sec(con, 91, "KOCH INDUSTRIES INC", jurisdiction="US-DE", hq_state="KS")   # not merged: jurisdiction
        s2 = sec(con, 92, "KOCH INDUSTRIES INC", jurisdiction="US-KS", hq_state="DE")   # registered agent HQ
        r = case(con, 91, ["KOCH INDUSTRIES, INC."])
        stats = run(con)
        rows = matches(con, r)
        self.assertEqual([(m[2], m[3]) for m in rows], [(top, "B")])
        self.assertIn(f"1 same-named single filings treated as duplicates ({s1})", rows[0][6])
        # s2 merged into the GLEIF top: same jurisdiction, GLEIF HQ in the state of incorporation
        self.assertEqual(con.execute("SELECT merged_into FROM entity WHERE entity_id = ?", (s2,)).fetchone()[0], top)
        self.assertEqual(stats["party_outcomes"]["B:several_families_one_substantial"], 1)

    def test_single_filing_with_hq_conflict_keeps_c(self):
        con = new_db()
        top = gleif(con, lei(96), "Ostrava Pump Works Inc", jurisdiction="US-DE", hq_state="OH")
        for i in range(4):
            link(con, gleif(con, lei(97 + i), f"Ostrava Kid {i} LLC"), top)
        sec(con, 96, "OSTRAVA PUMP WORKS INC", jurisdiction="US-NV", hq_state="TX")
        r = case(con, 96, ["OSTRAVA PUMP WORKS INC"])
        run(con)
        self.assertEqual({m[3] for m in matches(con, r)}, {"C"})

    def test_general_motors_stays_c(self):
        con = new_db()
        gm = gleif(con, lei(101), "General Motors Company", jurisdiction="US-DE", hq_state="MI", hq_city="Detroit")
        for i in range(143):
            link(con, gleif(con, f"5493000000000{i:03d}GM00", f"GM Subsidiary {i} LLC"), gm)
        link(con, gleif(con, lei(102), "GENERAL MOTORS LLC", jurisdiction="US-DE", hq_state="MI"), gm)
        sec_gm = sec(con, 1467858, "General Motors Co", jurisdiction="US-NV", hq_state="MI")   # stays apart
        self.ticker(con, sec_gm, "GM")
        old = sec(con, 40730, "Motors Liquidation Co", jurisdiction="US-DE", hq_state="MI",
                  formers=[("GENERAL MOTORS CORP", "1994-01-01", "2009-07-10")])
        r = case(con, 102, ["GENERAL MOTORS CORPORATION"], event_date=None)
        r_2005 = case(con, 103, ["GENERAL MOTORS CORPORATION"], event_date="2005-01-01")
        stats = run(con)
        rows = matches(con, r)
        self.assertEqual({m[3] for m in rows}, {"C"})       # undated: two substantial families
        self.assertEqual(len(rows), 3)
        self.assertNotIn("B:several_families_one_substantial", stats["party_outcomes"])
        # (rule:v10) dated: the former-name holder at the case date; the others share its state
        # of incorporation (US-DE) or differ in legal form (CO vs the party's CORP)
        self.assertEqual([(m[2], m[3]) for m in matches(con, r_2005)], [(old, "B")])
        self.assertEqual(stats["party_outcomes"]["B:several_families_former_holder"], 1)


if __name__ == "__main__":
    unittest.main()
