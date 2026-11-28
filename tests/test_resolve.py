import unittest

from entity_fixture import gleif, name, new_db, sec, snapshot

from diligraph import resolve  # noqa: E402

LEI_A = "5493000000000000AA01"
LEI_B = "5493000000000000BB02"
LEI_C = "5493000000000000CC03"


def status(con, eid):
    return tuple(con.execute("SELECT status, merged_into FROM entity WHERE entity_id = ?", (eid,)).fetchone())


def canon(con, eid):
    return con.execute("SELECT canon_id FROM entity_canon WHERE entity_id = ?", (eid,)).fetchone()[0]


class ResolveTests(unittest.TestCase):
    def test_shared_lei_merges_sec_into_gleif(self):
        con = new_db()
        g = gleif(con, LEI_A, "Acme Widgets Inc.", jurisdiction="US-DE", hq_state="OH")
        s = sec(con, 1, "ACME WIDGETS INC /DE/", lei=LEI_A, jurisdiction="US-NV", hq_state="TX")
        stats = resolve.run(con)
        self.assertEqual(stats["merges_by_rule"], {"lei": 1})
        self.assertEqual(status(con, s), ("merged", g))
        self.assertEqual(status(con, g), ("active", None))
        self.assertEqual(canon(con, s), g)
        self.assertEqual(canon(con, g), g)
        self.assertEqual(resolve.canon_table(con), 1)

    def test_name_jurisdiction_and_hq_merge(self):
        con = new_db()
        g = gleif(con, LEI_A, "Zorbatron Plastics Corporation", jurisdiction="US-DE", hq_state="PA")
        s = sec(con, 2, "ZORBATRON PLASTICS CORP", jurisdiction="US-DE", hq_state="PA")
        s_null_hq = sec(con, 3, "QUUXLY MOTORS INC", jurisdiction="US-MI")
        g2 = gleif(con, LEI_B, "Quuxly Motors, Inc.", jurisdiction="US-MI", hq_state="MI")
        stats = resolve.run(con)
        self.assertEqual(stats["merges_by_rule"], {"name": 2})
        self.assertEqual(status(con, s), ("merged", g))
        self.assertEqual(status(con, s_null_hq), ("merged", g2))   # a NULL HQ state is compatible

    def test_refusals_are_counted_by_reason(self):
        con = new_db()
        # jurisdiction differs
        gleif(con, LEI_A, "Alpha Beta Corp", jurisdiction="US-DE", hq_state="NY")
        a = sec(con, 10, "ALPHA BETA CORP", jurisdiction="US-NY", hq_state="NY")
        # HQ conflict
        gleif(con, LEI_B, "Gamma Delta Inc", jurisdiction="US-DE", hq_state="CA")
        b = sec(con, 11, "GAMMA DELTA INC", jurisdiction="US-DE", hq_state="TX")
        # two SEC entities for one GLEIF entity
        gleif(con, LEI_C, "Epsilon Zeta LLC", jurisdiction="US-DE", hq_state="CA")
        c1 = sec(con, 12, "EPSILON ZETA LLC", jurisdiction="US-DE", hq_state="CA")
        c2 = sec(con, 13, "EPSILON ZETA L.L.C.", jurisdiction="US-DE", hq_state="NV")
        # two GLEIF entities for one SEC entity
        gleif(con, "5493000000000000DD04", "Eta Theta Corp", jurisdiction="US-DE", hq_state="CA")
        gleif(con, "5493000000000000EE05", "ETA THETA CORPORATION", jurisdiction="US-DE", hq_state="CA")
        d = sec(con, 14, "ETA THETA CORP", jurisdiction="US-DE", hq_state="CA")
        # SEC states an LEI GLEIF does not have: name rule not tried
        gleif(con, "5493000000000000FF06", "Iota Kappa Inc", jurisdiction="US-DE", hq_state="CA")
        e = sec(con, 15, "IOTA KAPPA INC", lei="5493000000000000ZZ99", jurisdiction="US-DE", hq_state="CA")
        # non-US-state jurisdiction
        gleif(con, "5493000000000000GG07", "Lambda Mu Ltd", jurisdiction="KY", hq_state="NY")
        f = sec(con, 16, "LAMBDA MU LTD", hq_state="NY")
        stats = resolve.run(con)
        # the last pair merges: the key is unique on both sides and a NULL jurisdiction is compatible
        self.assertEqual(stats["merges_by_rule"], {"unique_name": 1})
        self.assertEqual(status(con, f)[0], "merged")
        for eid in (a, b, c1, c2, d, e):
            self.assertEqual(status(con, eid), ("active", None))
        self.assertEqual(stats["not_merged"], {
            "jurisdiction_differs": 1, "hq_state_conflict": 2,            # b, and c2 (NV vs CA)
            "several_sec_candidates": 1, "several_gleif_candidates": 1, "sec_states_lei": 1,
            "lei_not_in_gleif": 1, "lei_claimed_by_several_sec": 0, "sec_states_several_leis": 0})

    def test_lei_claimed_by_two_sec_filers_is_refused(self):
        con = new_db()
        gleif(con, LEI_A, "Omicron Pi Inc", jurisdiction="US-DE")
        s1 = sec(con, 20, "OMICRON PI INC", lei=LEI_A)
        s2 = sec(con, 21, "OMICRON PI FUND", lei=LEI_A)
        stats = resolve.run(con)
        self.assertEqual(stats["not_merged"]["lei_claimed_by_several_sec"], 2)
        self.assertEqual(status(con, s1), ("active", None))
        self.assertEqual(status(con, s2), ("active", None))

    def test_gleif_entity_that_absorbed_an_lei_twin_takes_no_name_merge(self):
        con = new_db()
        g = gleif(con, LEI_A, "Rho Sigma Corp", jurisdiction="US-DE", hq_state="CA")
        # the LEI twin files under another name; a same-named twin would make it several_sec_candidates
        s1 = sec(con, 30, "RHO SIGMA HOLDING CO", lei=LEI_A, jurisdiction="US-DE", hq_state="CA")
        s2 = sec(con, 31, "RHO SIGMA CORP", jurisdiction="US-DE", hq_state="CA")
        stats = resolve.run(con)
        self.assertEqual(status(con, s1), ("merged", g))
        self.assertEqual(status(con, s2), ("active", None))
        self.assertEqual(stats["not_merged"]["gleif_has_lei_duplicate"], 1)

    def test_rerun_is_identical_and_never_chains_or_flips(self):
        con = new_db()
        g = gleif(con, LEI_A, "Tau Upsilon Corp", jurisdiction="US-DE", hq_state="CA")
        s = sec(con, 40, "TAU UPSILON CORP", jurisdiction="US-DE", hq_state="CA")
        resolve.run(con)
        before = snapshot(con, ("entity",))
        stats = resolve.run(con)
        self.assertEqual(snapshot(con, ("entity",)), before)
        self.assertEqual(stats["changes"], {"unmerged": 0, "merged_new_or_moved": 0})
        self.assertEqual(status(con, s), ("merged", g))
        self.assertEqual(status(con, g), ("active", None))
        n = con.execute("SELECT count(*) FROM entity a JOIN entity b ON b.entity_id = a.merged_into "
                        "WHERE a.status = 'merged' AND b.status = 'merged'").fetchone()[0]
        self.assertEqual(n, 0)

    def test_merge_is_undone_when_the_evidence_goes(self):
        con = new_db()
        gleif(con, LEI_A, "Phi Chi Corp", jurisdiction="US-DE", hq_state="CA")
        s = sec(con, 50, "PHI CHI CORP", jurisdiction="US-DE", hq_state="CA")
        resolve.run(con)
        self.assertEqual(status(con, s)[0], "merged")
        sec(con, 51, "PHI CHI CORPORATION", jurisdiction="US-DE", hq_state="CA")   # now ambiguous
        stats = resolve.run(con)
        self.assertEqual(status(con, s), ("active", None))
        self.assertEqual(stats["changes"]["unmerged"], 1)

    def test_rule3_unique_name_with_bare_us_or_null_jurisdiction(self):
        con = new_db()
        g = gleif(con, LEI_A, "Walmart Inc.", jurisdiction="US", hq_state="AR")        # bare US: rule 2 cannot
        s = sec(con, 60, "Walmart Inc.", jurisdiction="US-DE", hq_state="AR")
        g2 = gleif(con, LEI_B, "Honeywell International Inc.", jurisdiction="US-DE", hq_state="NC")
        s2 = sec(con, 61, "HONEYWELL INTERNATIONAL INC")                                  # no jurisdiction, no HQ
        stats = resolve.run(con)
        self.assertEqual(stats["merges_by_rule"], {"unique_name": 2})
        self.assertEqual(status(con, s), ("merged", g))
        self.assertEqual(status(con, s2), ("merged", g2))
        outcome = dict(con.execute("SELECT entity_id, outcome FROM temp.resolve_outcome"))
        self.assertEqual(outcome[s], "merged:unique_name")
        self.assertEqual(resolve.run(con)["changes"], {"unmerged": 0, "merged_new_or_moved": 0})

    def test_rule3_refuses_when_a_second_entity_carries_the_key(self):
        con = new_db()
        gleif(con, LEI_A, "Ford Motor Company", jurisdiction="US", hq_state="MI")
        s1 = sec(con, 70, "FORD MOTOR CO", jurisdiction="US-DE", hq_state="MI")
        s2 = sec(con, 71, "FORD MOTOR CO /OLD/", jurisdiction="US-DE", hq_state="MI")
        g2 = gleif(con, LEI_B, "Dearborn Widgets Inc", jurisdiction="US", hq_state="MI")
        sec(con, 72, "DEARBORN WIDGETS INC", jurisdiction="US-DE", hq_state="OH")      # HQ conflict
        stats = resolve.run(con)
        self.assertEqual(stats["merges_by_rule"], {})
        self.assertEqual(status(con, s1), ("active", None))
        self.assertEqual(status(con, s2), ("active", None))
        self.assertEqual(stats["not_merged"]["key_on_several_sec"], 2)
        self.assertEqual(stats["not_merged"]["hq_state_conflict"], 1)
        self.assertTrue(resolve.jurisdictions_compatible("US", "US-DE"))
        self.assertTrue(resolve.jurisdictions_compatible(None, "GB"))
        self.assertFalse(resolve.jurisdictions_compatible("US-DE", "US-NY"))
        self.assertIsNotNone(g2)

    def test_refusal_breakdown(self):
        con = new_db()
        gleif(con, LEI_A, "Gamma Delta Inc", jurisdiction="US-DE", hq_state="GB-LND")
        sec(con, 80, "GAMMA DELTA INC", jurisdiction="US-DE", hq_state="TX")
        gleif(con, LEI_B, "Alpha Beta Corp", jurisdiction="CA-ON", hq_state="NY")
        sec(con, 81, "ALPHA BETA CORP", jurisdiction="US-NY", hq_state="NY")
        sec(con, 82, "ALPHA BETA CORP.", jurisdiction="US-NY", hq_state="NY")
        b = resolve.run(con)["refusal_breakdown"]
        self.assertEqual(b["hq_state_conflict"]["pattern"], {"us_vs_non_us_hq": 1})
        self.assertEqual(b["jurisdiction_differs"]["pattern"], {"sec_us_state_vs_gleif_non_us": 2})
        self.assertEqual(len(b["hq_state_conflict"]["examples"]), 1)


    def test_registered_agent_hq_is_tolerated(self):
        con = new_db()
        g = gleif(con, LEI_A, "WALMART INC.", jurisdiction="US-DE", hq_state="DE", hq_city="Wilmington")
        s = sec(con, 104169, "Walmart Inc.", jurisdiction="US-DE", hq_state="AR", hq_city="Bentonville")
        gleif(con, LEI_B, "Boeing Widgets Inc", jurisdiction="US-NV", hq_state="DE")
        s2 = sec(con, 90, "BOEING WIDGETS INC", jurisdiction="US-NV", hq_state="VA")    # DE is not NV
        stats = resolve.run(con)
        self.assertEqual(status(con, s), ("merged", g))
        self.assertEqual(status(con, s2), ("active", None))
        self.assertEqual(stats["not_merged"]["hq_state_conflict"], 1)
        self.assertTrue(resolve.hq_compatible("AR", "DE", "US-DE", "US-DE"))
        self.assertFalse(resolve.hq_compatible("AR", "DE", "US-DE", "US"))

    def test_gleif_candidates_are_filtered_before_counting(self):
        from entity_fixture import link, name
        con = new_db()
        # Honeywell: the Swiss SARL is dropped for a US SEC filer
        hon = gleif(con, LEI_A, "HONEYWELL INTERNATIONAL INC.", jurisdiction="US-DE", hq_state="DE")
        sarl = gleif(con, "5493000000000000HW02", "HONEYWELL INTERNATIONAL SÀRL", jurisdiction="CH", hq_state="CH-VD")
        link(con, sarl, hon)
        s_hon = sec(con, 773840, "HONEYWELL INTERNATIONAL INC", jurisdiction="US-DE", hq_state="NC")
        # UPS: two US carriers in one family; the one with the SEC filer's legal form wins
        ups = gleif(con, "5493000000000000UP01", "UNITED PARCEL SERVICE, INC.", jurisdiction="US-DE", hq_state="DE")
        ups_co = gleif(con, "5493000000000000UP02", "UNITED PARCEL SERVICE CO.", jurisdiction="US-DE", hq_state="GA")
        link(con, ups_co, ups)
        s_ups = sec(con, 1090727, "UNITED PARCEL SERVICE INC", jurisdiction="US-DE", hq_state="GA")
        # Wells Fargo: an inactive duplicate whose successor is the active carrier
        wf = gleif(con, "5493000000000000WF01", "WELLS FARGO & COMPANY", jurisdiction="US-DE", hq_state="CA")
        dup = gleif(con, "5493000000000000WF02", "Wells Fargo & Co", jurisdiction="US-DE", hq_state="CA",
                    status="inactive")
        con.execute("UPDATE entity SET merged_into = ? WHERE entity_id = ?", (wf, dup))
        s_wf = sec(con, 72971, "WELLS FARGO & COMPANY/MN", jurisdiction="US-DE", hq_state="CA")
        # a carrier through a former name only is dropped when another has it as legal name
        acme = gleif(con, "5493000000000000AC01", "Acme Rotary Inc", jurisdiction="US-OH", hq_state="OH")
        other = gleif(con, "5493000000000000AC02", "Newname Corp", jurisdiction="US-OH", hq_state="OH")
        name(con, other, "Acme Rotary Inc", "former", source="gleif_lei")
        s_acme = sec(con, 91, "ACME ROTARY INC", jurisdiction="US-OH", hq_state="OH")
        # two US carriers in two families: refused
        gleif(con, "5493000000000000ZZ01", "Twin Peaks Corp", jurisdiction="US-DE", hq_state="WA")
        gleif(con, "5493000000000000ZZ02", "Twin Peaks Corporation", jurisdiction="US-DE", hq_state="WA")
        s_twin = sec(con, 92, "TWIN PEAKS CORP", jurisdiction="US-DE", hq_state="WA")
        stats = resolve.run(con)
        self.assertEqual(status(con, s_hon), ("merged", hon))
        self.assertEqual(status(con, s_ups), ("merged", ups))
        self.assertEqual(status(con, s_wf), ("merged", wf))
        self.assertEqual(status(con, s_acme), ("merged", acme))
        self.assertEqual(status(con, s_twin), ("active", None))
        self.assertEqual(stats["not_merged"]["several_gleif_candidates"], 1)
        self.assertIsNotNone(other)

    def test_same_filer_duplicates(self):
        con = new_db()
        dow = gleif(con, LEI_A, "The Dow Chemical Company", jurisdiction="US-DE", hq_state="MI", hq_city="Midland")
        d1 = sec(con, 29915, "DOW CHEMICAL CO /DE/", jurisdiction="US-DE", hq_state="MI", hq_city="MIDLAND")
        d2 = sec(con, 29916, "DOW CHEMICAL CO", hq_state="MI", hq_city="Midland")
        d3 = sec(con, 29917, "DOW CHEMICAL CO", jurisdiction="US-MI", hq_state="TX", hq_city="Freeport")
        uc = gleif(con, LEI_B, "Union Carbide Corporation", jurisdiction="US-NY", hq_state="TX", hq_city="Seadrift")
        u1 = sec(con, 100790, "UNION CARBIDE CORP /NEW/", jurisdiction="US-NY", hq_state="TX", hq_city="SEADRIFT")
        u2 = sec(con, 100791, "UNION CARBIDE CORP /NY/", jurisdiction="US-NY", hq_state="CT", hq_city="DANBURY")
        stats = resolve.run(con)
        self.assertEqual(status(con, d1), ("merged", dow))       # rule name
        self.assertEqual(status(con, d2), ("merged", dow))       # same place, no jurisdiction
        self.assertEqual(status(con, d3), ("active", None))      # another HQ
        self.assertEqual(status(con, u1), ("active", None))
        self.assertEqual(status(con, u2), ("active", None))
        self.assertEqual(stats["merges_by_rule"], {"name": 1, "same_filer_duplicate": 1})
        self.assertIsNotNone(uc)
        self.assertEqual(resolve.run(con)["changes"], {"unmerged": 0, "merged_new_or_moved": 0})


    def test_lei_merge_whose_name_key_points_elsewhere(self):
        con = new_db()
        g = gleif(con, LEI_A, "Parent Legal Name Inc", jurisdiction="US-DE", hq_state="OH")
        other = gleif(con, LEI_B, "Brand Name Corp", jurisdiction="US-DE", hq_state="OH", hq_city="Akron")
        s = sec(con, 95, "BRAND NAME CORP", lei=LEI_A, jurisdiction="US-DE", hq_state="OH", hq_city="AKRON")
        s2 = sec(con, 96, "BRAND NAME CORP", jurisdiction="US-DE", hq_state="OH", hq_city="AKRON")
        stats = resolve.run(con)
        self.assertEqual(status(con, s), ("merged", g))
        self.assertEqual(status(con, s2), ("active", None))    # no duplicate of s2 selected `other`
        self.assertEqual(stats["merges_by_rule"], {"lei": 1})
        self.assertEqual(stats["not_merged"]["several_sec_candidates"], 1)
        self.assertIsNotNone(other)


if __name__ == "__main__":
    unittest.main()


def ticker(con, eid, value):
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('ticker',?,?,'sec_edgar')",
                (value, eid))


class PairedTwiceTests(unittest.TestCase):
    def _gleif(self, con, lei, legal, *others):
        g = gleif(con, lei, legal, jurisdiction="US-DE", hq_state="MN", hq_city="Saint Paul")
        for text in others:
            name(con, g, text, "former", source="gleif_lei")
        return g

    def _sec(self, con, cik, legal, tick=None):
        s = sec(con, cik, legal, jurisdiction="US-DE", hq_state="MN", hq_city="Saint Paul")
        if tick:
            ticker(con, s, tick)
        return s

    def test_current_legal_name_beats_a_gleif_former_name(self):
        # 3M COMPANY: SEC "3M CO" (legal key) vs an old SEC filer under GLEIF's former name
        con = new_db()
        g = self._gleif(con, LEI_A, "3M Company", "Minnesota Mining and Manufacturing Company")
        cur = self._sec(con, 66740, "3M CO", "MMM")
        old = self._sec(con, 66741, "MINNESOTA MINING & MANUFACTURING CO")
        stats = resolve.run(con)
        self.assertEqual(status(con, cur), ("merged", g))
        self.assertEqual(status(con, old), ("active", None))
        self.assertEqual(stats["not_merged"]["gleif_paired_twice"], 1)
        self.assertEqual(stats["paired_twice_tiebreak"], {"won_by_legal_name": 1})

    def test_ticker_breaks_a_tie_and_a_full_tie_is_refused(self):
        con = new_db()
        g = self._gleif(con, LEI_B, "Quillfeather Holdings Inc", "Quillfeather Corp", "Quillfeather Industries Inc")
        with_ticker = self._sec(con, 501, "QUILLFEATHER CORP", "QFH")
        without = self._sec(con, 502, "QUILLFEATHER INDUSTRIES INC")
        h = self._gleif(con, LEI_C, "Marrowind Group Inc", "Marrowind Corp", "Marrowind Industries Inc")
        a = self._sec(con, 503, "MARROWIND CORP")
        b = self._sec(con, 504, "MARROWIND INDUSTRIES INC")
        stats = resolve.run(con)
        self.assertEqual(status(con, with_ticker), ("merged", g))
        self.assertEqual(status(con, without), ("active", None))
        self.assertEqual((status(con, a), status(con, b)), (("active", None), ("active", None)))
        self.assertEqual(stats["paired_twice_tiebreak"], {"refused": 1, "won_by_ticker": 1})
        self.assertEqual(stats["not_merged"]["gleif_paired_twice"], 3)
        before = snapshot(con)
        resolve.run(con)
        self.assertEqual(snapshot(con), before)
