import unittest

from entity_fixture import gleif, new_db, sec, snapshot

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
        self.assertEqual(stats["merges_by_rule"], {})
        for eid in (a, b, c1, c2, d, e, f):
            self.assertEqual(status(con, eid), ("active", None))
        nm = stats["not_merged"]
        self.assertEqual(nm["jurisdiction_differs"], 1)
        self.assertEqual(nm["hq_state_conflict"], 1)
        self.assertEqual(nm["several_sec_candidates"], 2)
        self.assertEqual(nm["several_gleif_candidates"], 1)
        self.assertEqual(nm["sec_states_lei"], 1)
        self.assertEqual(nm["lei_not_in_gleif"], 1)
        self.assertEqual(nm["no_us_state_jurisdiction"], 1)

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


if __name__ == "__main__":
    unittest.main()
