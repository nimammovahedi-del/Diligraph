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


if __name__ == "__main__":
    unittest.main()
