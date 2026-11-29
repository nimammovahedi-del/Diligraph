"""rule:v10 recall fixes: substance at family level, more set-asides beside one substantial
family, same-state register namesakes, N.A. = National Association, dated former-name holders,
the EDGAR-tail SEC group in resolve; and what must stay C."""
import unittest

from entity_fixture import case, gleif, link, name, new_db, sec
from test_recall import fmcsa, grades, ident, lei, listed, rows, run, sources

from diligraph import match, resolve  # noqa: E402


def kids(con, top, n, tag):
    for i in range(n):
        link(con, gleif(con, f"5493{tag:04d}0000{i:04d}0KD", f"Kid {tag} {i} GmbH", hq_state="DE-BY"), top)


class FamilySubstanceTests(unittest.TestCase):
    def setUp(self):
        self.con = new_db()
        self.addCleanup(self.con.close)
        sources(self.con)

    def test_ticker_at_the_family_top_makes_a_subsidiary_substantial(self):
        # Union Pacific Railroad pattern: family of 2, the ticker on the parent
        con = self.con
        unp, _ = listed(con, 100885, "Union Pacific Corporation", kids=0, tick="UNP", state="NE", city="Omaha",
                        jur="US-UT")
        rr = gleif(con, lei(1), "Union Pacific Railroad Company", jurisdiction="US-DE", hq_state="NE", hq_city="Omaha")
        link(con, rr, unp)
        old = sec(con, 100889, "UNION PACIFIC RAILROAD CO", jurisdiction="US-UT", hq_state="NE", hq_city="OMAHA")
        r = case(con, 1, ["UNION PACIFIC RAILROAD CO"])
        _, mstats = run(con)
        (eid, grade, ev), = rows(con, r)
        self.assertEqual((eid, grade), (rr, "B"))
        self.assertIn("one substantial (ticker UNP in the family)", ev)
        self.assertIn(f"1 same-named single filings treated as duplicates ({old})", ev)

    def test_one_family_with_one_significant_word_and_a_listed_parent(self):
        con = self.con
        top, _ = listed(con, 277948, "Kestrel Holdings Corp", kids=0, tick="KST", state="FL", city="Jacksonville")
        rail = sec(con, 88128, "KESTREL TRANSPORTATION INC", jurisdiction="US-VA", hq_state="FL")
        link(con, gleif(con, lei(2), "Kestrel Transportation Inc", jurisdiction="US-VA", hq_state="FL"), top)
        plain = sec(con, 88129, "MARLOW TRANSPORTATION INC", jurisdiction="US-VA", hq_state="FL")   # no family
        r1 = case(con, 2, ["KESTREL TRANSPORTATION INC"])
        r2 = case(con, 3, ["MARLOW TRANSPORTATION INC"])
        run(con)
        got = rows(con, r1)
        self.assertEqual([g for _, g, _e in got], ["B"])
        self.assertIn("ticker KST in the family", got[0][2])
        self.assertEqual(grades(con, r2), [(plain, "C")])
        self.assertIsNotNone(rail)

    def test_single_word_in_a_large_family_and_the_dated_former_holder(self):
        # Monsanto pattern: Bayer family, no ticker; Pharmacia held "MONSANTO CO" 1994-2000
        con = self.con
        bayer = gleif(con, lei(3), "Bayer Aktiengesellschaft", jurisdiction="DE", hq_state="DE-NW")
        kids(con, bayer, 30, 3)
        mon = gleif(con, lei(4), "MONSANTO COMPANY", jurisdiction="US-DE", hq_state="MO", hq_city="Saint Louis")
        link(con, mon, bayer)
        pharmacia = sec(con, 67686, "PHARMACIA CORP /DE/", jurisdiction="US-DE", hq_state="NJ",
                        formers=[("MONSANTO CO", "1994-03-14", "2000-02-11")])
        small = gleif(con, lei(5), "Quorbel Company", jurisdiction="US-OH", hq_state="OH")
        kids(con, small, 9, 5)
        fmcsa(con, 2001, "QUORBEL COMPANY", hq_state="TX", hq_city="WACO")
        r_after = case(con, 4, ["MONSANTO CO"], event_date="2005-01-01")
        r_in = case(con, 5, ["MONSANTO CO"], event_date="1998-01-01")
        r_small = case(con, 6, ["QUORBEL CO"])
        run(con)
        self.assertEqual(grades(con, r_after), [(mon, "B")])
        self.assertEqual(grades(con, r_in), sorted([(mon, "C"), (pharmacia, "C")]))    # one word: never the holder rule
        self.assertEqual({g for _, g in grades(con, r_small)}, {"C"})                  # family of 10: not enough

    def test_stale_affiliate_qualifier_and_adr_are_set_aside(self):
        con = self.con
        koch, _ = listed(con, 923338, "Koch Industries, LLC", tick="KOC", state="KS", city="Wichita")
        res = gleif(con, lei(6), "KOCH RESOURCES, LLC", jurisdiction="US-DE", hq_state="KS")
        name(con, res, "Koch Industries, LLC", "former", source="gleif_lei")
        link(con, res, koch, confidence=0.3)                                  # lapsed GLEIF record
        bas, _ = listed(con, 1097259, "Tarnwell Corporation", tick="TRW", state="NJ", city="Florham Park")
        adr = sec(con, 1717557, "TARNWELL SE/ADR", hq_state="NY")
        cit, _ = listed(con, 831001, "Velbrook Bank Corp", tick="VBK", state="NY", city="New York")
        az = gleif(con, lei(7), "Velbrook Bank (Arizona)", jurisdiction="US-AZ", hq_state="AZ")
        r1 = case(con, 7, ["KOCH INDUSTRIES INC"], event_date="1999-03-01")
        r2 = case(con, 8, ["TARNWELL CORPORATION"])
        r3 = case(con, 9, ["VELBROOK BANK CORP"])
        _, mstats = run(con)
        self.assertEqual(grades(con, r1), [(koch, "B")])
        self.assertIn("lapsed GLEIF parent link into this one", rows(con, r1)[0][2])
        self.assertEqual(grades(con, r2), [(bas, "B")])
        self.assertIn(f"depositary-receipt filings set aside ({adr})", rows(con, r2)[0][2])
        self.assertEqual(grades(con, r3), [(cit, "B")])
        self.assertIn(f"qualifier the party lacks ({az})", rows(con, r3)[0][2])
        self.assertEqual(mstats["one_substantial_set_aside"], {"adr": 1, "qualifier": 1, "stale_affiliate": 1})

    def test_single_filing_in_a_state_of_the_family_is_a_duplicate(self):
        # JPMorgan Chase Bank /TA/ pattern: a second SEC registration in Dallas, the family has Texas entities
        con = self.con
        top, _ = listed(con, 19617, "Halverd Chase Bank Corp", tick="HCB", state="OH", city="Columbus",
                        jur="US-OH")
        link(con, gleif(con, lei(17), "Halverd Texas Services LLC", jurisdiction="US-TX", hq_state="TX",
                        hq_city="Dallas"), top)
        ta = sec(con, 839296, "HALVERD CHASE BANK CORP /TA/", jurisdiction="US-NV", hq_state="TX", hq_city="DALLAS")
        wa = sec(con, 839297, "HALVERD CHASE BANK CORP", jurisdiction="US-NV", hq_state="WA")
        r = case(con, 22, ["HALVERD CHASE BANK CORP"])
        run(con)
        self.assertEqual({g for _, g in grades(con, r)}, {"C"})              # WA: no family entity there
        con.execute("DELETE FROM entity_name WHERE entity_id = ?", (wa,))
        run(con)
        (eid, grade, ev), = rows(con, r)
        self.assertEqual((eid, grade), (top, "B"))
        self.assertIn(f"1 same-named single filings treated as duplicates ({ta})", ev)

    def test_a_stale_link_elsewhere_or_an_unrelated_namesake_still_blocks(self):
        con = self.con
        top, _ = listed(con, 401, "Ferrow Mills Inc", tick="FMI", state="GA", city="Macon")
        other_parent = gleif(con, lei(8), "Unrelated Holdings Inc", hq_state="NY")
        twin = gleif(con, lei(9), "FERROW MILLS INC", jurisdiction="US-WA", hq_state="WA", hq_city="Spokane")
        link(con, twin, other_parent, confidence=0.3)
        r = case(con, 10, ["FERROW MILLS INC"])
        run(con)
        self.assertEqual({g for _, g in grades(con, r)}, {"C"})
        self.assertIn((top, "C"), grades(con, r))


class SameStateAndBankTests(unittest.TestCase):
    def setUp(self):
        self.con = new_db()
        self.addCleanup(self.con.close)
        sources(self.con)

    def test_union_carbide_end_to_end(self):
        con = self.con
        uc = gleif(con, "QE84C8O80MNLK8IFRL44", "UNION CARBIDE CORPORATION", jurisdiction="US-NY", hq_state="NY",
                   hq_city="New York")
        new = sec(con, 100790, "UNION CARBIDE CORP /NEW/", jurisdiction="US-NY", hq_state="TX", hq_city="SEADRIFT")
        ny = sec(con, 845559, "UNION CARBIDE CORP /NY/", jurisdiction="US-NY", hq_state="CT", hq_city="DANBURY")
        carrier = fmcsa(con, 2002, "UNION CARBIDE CORPORATION", hq_state="TX", hq_city="HOUSTON")
        llc = fmcsa(con, 2003, "ZARVIN PUMPS LLC", hq_state="OH", hq_city="DAYTON")
        zarvin = gleif(con, lei(10), "Zarvin Pumps Corp", jurisdiction="US-OH", hq_state="OH", hq_city="Akron")
        r = case(con, 11, ["UNION CARBIDE CORPORATION"])
        r2 = case(con, 12, ["ZARVIN PUMPS"])
        rstats, mstats = run(con)
        merged = dict(con.execute("SELECT entity_id, merged_into FROM entity WHERE status = 'merged'"))
        self.assertEqual(merged, {new: uc, ny: uc})
        self.assertEqual(rstats["equal_legal_name_tiebreak"], {"same_name_sec_group": 2})
        (eid, grade, ev), = rows(con, r)
        self.assertEqual((eid, grade), (uc, "B"))
        self.assertIn(f"in the same state, same legal form, treated as duplicates ({carrier})", ev)
        self.assertEqual(mstats["party_outcomes"]["register_namesakes_folded_same_state"], 1)
        # same state, but LLC against CORP: not folded
        self.assertEqual(grades(con, r2), sorted([(zarvin, "C"), (llc, "C")]))
        self.assertEqual(resolve.run(con)["changes"], {"unmerged": 0, "merged_new_or_moved": 0})

    def test_tail_group_needs_tails_and_one_gleif_carrier(self):
        con = self.con
        gleif(con, lei(11), "Phi Chi Corp", jurisdiction="US-DE", hq_state="CA")
        a = sec(con, 50, "PHI CHI CORP", jurisdiction="US-DE", hq_state="CA")
        b = sec(con, 51, "PHI CHI CORPORATION", jurisdiction="US-DE", hq_state="CA")      # no tails
        gleif(con, lei(12), "Omega Rho Inc", jurisdiction="US-DE", hq_state="CA")
        c = sec(con, 52, "OMEGA RHO INC /DE/", jurisdiction="US-DE", hq_state="CA")
        d = sec(con, 53, "OMEGA RHO INC /NV/", jurisdiction="US-NV", hq_state="CA")       # other state
        resolve.run(con)
        for eid in (a, b):
            self.assertEqual(con.execute("SELECT status FROM entity WHERE entity_id = ?", (eid,)).fetchone()[0],
                             "active")
        self.assertEqual(con.execute("SELECT status FROM entity WHERE entity_id = ?", (d,)).fetchone()[0], "active")
        self.assertIsNotNone(c)
        self.assertEqual(resolve.without_edgar_tail("BASF SE/ADR"), "BASF SE")
        self.assertEqual(resolve.without_edgar_tail("JPMORGAN CHASE BANK      /TA/"), "JPMORGAN CHASE BANK")

    def test_national_association(self):
        con = self.con
        top, _ = listed(con, 831002, "Ardent Financial Inc", tick="ARD", state="NY", city="New York")
        bank = gleif(con, lei(13), "Ardentbank, National Association", jurisdiction="US", hq_state="SD",
                     hq_city="Sioux Falls")
        link(con, bank, top)
        bank2 = gleif(con, lei(14), "Pellow Valley Bank, N.A.", jurisdiction="US", hq_state="IA", hq_city="Ames")
        r1 = case(con, 13, ["ARDENTBANK, N.A."])
        r2 = case(con, 14, ["PELLOW VALLEY BANK NATIONAL ASSOCIATION"])
        r3 = case(con, 15, ["ARDENTBANK"])          # same key as r1: the other spelling applies per key
        r4 = case(con, 16, ["NANA CORP"])
        _, mstats = run(con)
        got = rows(con, r1)
        self.assertEqual([(e, g) for e, g, _ in got], [(bank, "B")])
        self.assertIn("via N.A. = National Association", got[0][2])
        self.assertEqual(grades(con, r2), [(bank2, "B")])
        self.assertEqual(grades(con, r3), [(bank, "B")])
        self.assertEqual(grades(con, r4), [])
        self.assertEqual(mstats["national_association_rows"], 2)
        self.assertIsNone(match.national_association_key("FIRST NATIONAL ASSOCIATION", "FIRST NATIONAL ASSOCIATION"))
        self.assertIsNone(match.national_association_key("NA HOA PROPERTIES", "NA HOA PROPERTIES"))
        self.assertIsNone(match.skip_reason("CITIBANK, N.A.", "CITIBANK"))
        self.assertEqual(match.skip_reason("JONES, N.A.", "JONES"), "person")


class FormerNameTests(unittest.TestCase):
    def test_one_family_former_names(self):
        con = new_db()
        sources(con)
        chrysler = sec(con, 791000, "DAIMLER CHRYSLER CORP", jurisdiction="US-DE", hq_state="MI",
                       formers=[("CHRYSLER CORP /DE", "1994-01-01", "1998-11-12")])
        cca = sec(con, 791001, "JEFFERSON SMURFIT CORP", jurisdiction="US-DE", hq_state="MO",
                  formers=[("HALLOWAY CONTAINER CORP", "1994-01-01", "1998-11-12")])
        eidp = gleif(con, lei(15), "EIDP, Inc", jurisdiction="US-DE", hq_state="IN")
        name(con, eidp, "E. I. du Pont de Nemours and Company", "former", source="gleif_lei")
        kids(con, eidp, 6, 15)
        lone = gleif(con, lei(16), "Newname Widgets Inc", jurisdiction="US-OH", hq_state="OH")
        name(con, lone, "Harrowgate Valve Company", "former", source="gleif_lei")
        r1 = case(con, 17, ["Chrysler (FCA US LLC)"], event_date="2017-08-31")
        r1b = case(con, 18, ["CHRYSLER CORP"], event_date="1996-08-31")
        r2 = case(con, 19, ["HALLOWAY CONTAINER CORP."], event_date="2000-09-14")
        r3 = case(con, 20, ["E.I. DU PONT DE NEMOURS & CO"], event_date="1995-01-01")
        r4 = case(con, 21, ["HARROWGATE VALVE CO"], event_date="1995-01-01")
        _, mstats = run(con)
        self.assertEqual(grades(con, r1), [(chrysler, "C")])     # one word, after the window
        self.assertEqual(grades(con, r1b), [(chrysler, "C")])    # one word, no ticker or big family
        self.assertEqual(grades(con, r2), [(cca, "B")])          # renamed: the same legal entity
        (eid, grade, ev), = rows(con, r3)
        self.assertEqual((eid, grade), (eidp, "B"))
        self.assertIn("undated former name of an established family (family of 7 entities)", ev)
        self.assertEqual(grades(con, r4), [(lone, "C")])         # undated, not established
        self.assertEqual(mstats["former_name_only"]["former_only_undated_established"], 1)
        self.assertEqual(match.DECIDED_BY, "rule:v10")


if __name__ == "__main__":
    unittest.main()
