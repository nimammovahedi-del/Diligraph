"""rule:v9 recall fixes: register namesakes elsewhere no longer hide one substantial family,
the equal-legal-name tie-break in resolve, the spacing fallback, and what must stay C."""
import unittest

from entity_fixture import NOW, case, gleif, link, name, new_db, sec

from diligraph import db, families, match, normalize, resolve  # noqa: E402

EXTRA_SOURCES = ("dol_form5500", "irs_eo_bmf", "fdic_institutions", "fmcsa_census", "dol_whd")


def lei(n):
    return f"5493000000000000{n:04d}"


def sources(con):
    for s in EXTRA_SOURCES:
        con.execute("INSERT OR IGNORE INTO source (source_id, name, publisher, home_url, licence, access,"
                    " refresh_cadence) VALUES (?,?,?,?,?,?,?)", (s, s, "p", "https://example.gov", "pd", "bulk", "daily"))


def register(con, source, scheme, value, legal, *, ein=None, hq_state=None, hq_city=None, status="active"):
    eid = db.stable_id("de", scheme, value)
    con.execute("INSERT INTO entity (entity_id, legal_name, name_norm, entity_kind, hq_state, hq_city, status,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (eid, legal, normalize.name_key(legal), "company", hq_state, hq_city, status, NOW, NOW))
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES (?,?,?,?)",
                (scheme, value, eid, source))
    if ein:
        con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('ein',?,?,?)",
                    (ein, eid, source))
    name(con, eid, legal, source=source)
    return eid


def fmcsa(con, dot, legal, **kw):
    return register(con, "fmcsa_census", "usdot", str(dot), legal, **kw)


def fdic_bank(con, cert, legal, **kw):
    return register(con, "fdic_institutions", "fdic_cert", str(cert), legal, **kw)


def f5500(con, ein, legal, **kw):
    return register(con, "dol_form5500", "f5500_ein", ein, legal, ein=ein, **kw)


def ident(con, eid, scheme, value):
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES (?,?,?,'sec_edgar')",
                (scheme, value, eid))


def whd(con, n, party, city, state):
    rid = f"dol_whd:{n}"
    con.execute("INSERT INTO record (record_id, source_id, native_id, record_type, title, event_date, name_as_written,"
                " official_url, first_seen_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (rid, "dol_whd", str(n), "enforcement", party, "2020-01-01", party, "https://example.gov/x", NOW, NOW))
    con.execute("INSERT INTO record_party (record_id, party_seq, role, name_as_written, name_norm, addr_city,"
                " addr_state) VALUES (?,0,'respondent',?,?,?,?)", (rid, party, normalize.name_key(party), city, state))
    return rid


def run(con):
    rstats = resolve.run(con)
    own = families.prepare(con)
    mstats = match.run(con, own)
    families.run(con, own)
    return rstats, mstats


def rows(con, rid):
    return [tuple(r) for r in con.execute(
        "SELECT entity_id, grade, evidence FROM record_match WHERE record_id = ? ORDER BY entity_id", (rid,))]


def grades(con, rid):
    return [(r[0], r[1]) for r in rows(con, rid)]


def listed(con, n, legal, *, kids=4, ein=None, tick=None, state="OH", city="Evendale", jur=None):
    """A GLEIF top with ``kids`` children and the SEC filer merged into it (ticker, EIN)."""
    jur = jur or f"US-{state}"
    top = gleif(con, lei(n), legal, jurisdiction=jur, hq_state=state, hq_city=city)
    for i in range(kids):
        link(con, gleif(con, f"5493000000{n:04d}{i:04d}KD", f"Subsidiary {n} {i} GmbH", hq_state="DE-BY"), top)
    s = sec(con, n, legal.upper(), jurisdiction=jur, hq_state=state, hq_city=city)
    if tick:
        ident(con, s, "ticker", tick)
    if ein:
        ident(con, s, "ein", ein)
    return top, s


class RegisterNamesakeTests(unittest.TestCase):
    def setUp(self):
        self.con = new_db()
        self.addCleanup(self.con.close)
        sources(self.con)

    def test_general_electric_pattern_is_b_again(self):
        con = self.con
        ge, ge_sec = listed(con, 40545, "General Electric Company", tick="GE", ein="140689340", state="OH",
                            city="Evendale", jur="US-NY")
        r = case(con, 1, ["GENERAL ELECTRIC CO."])
        run(con)
        self.assertEqual(grades(con, r), [(ge, "B")])                              # before the registers
        carrier = fmcsa(con, 1001, "GENERAL ELECTRIC COMPANY", hq_state="OH", hq_city="CINCINNATI")
        bank = fdic_bank(con, 2001, "GENERAL ELECTRIC CO", hq_state="CT", hq_city="FAIRFIELD", status="inactive")
        _, mstats = run(con)
        (eid, grade, ev), = rows(con, r)
        self.assertEqual((eid, grade), (ge, "B"))
        # (rule:v10) the Ohio carrier is folded as a same-state duplicate; the Connecticut bank is set aside
        self.assertIn(f"1 same-named register entities elsewhere not taken as the party ({bank})", ev)
        self.assertIn(f"in the same state, same legal form, treated as duplicates ({carrier})", ev)
        self.assertEqual(mstats["one_substantial_set_aside"], {"register": 1})
        self.assertEqual(mstats["party_outcomes"]["B:several_families_one_substantial"], 1)
        self.assertEqual(match.DECIDED_BY, "rule:v11")

    def test_single_word_needs_a_ticker(self):
        con = self.con
        boeing, _ = listed(con, 12927, "The Boeing Company", tick="BA", state="VA", city="Arlington", jur="US-DE")
        fmcsa(con, 1002, "THE BOEING COMPANY", hq_state="WA", hq_city="SEATTLE")
        nameless, _ = listed(con, 12928, "Quarvex Company", state="TX", city="Austin")      # 5 entities, no ticker
        fmcsa(con, 1003, "QUARVEX COMPANY", hq_state="WA", hq_city="SEATTLE")
        r1 = case(con, 2, ["BOEING CO"])
        r2 = case(con, 3, ["QUARVEX CO"])
        run(con)
        self.assertEqual(grades(con, r1), [(boeing, "B")])
        self.assertEqual({g for _, g in grades(con, r2)}, {"C"})

    def test_conflicting_ein_in_another_state_stays_c(self):
        con = self.con
        top, _ = listed(con, 501, "Brennick Valve Corporation", tick="BVC", ein="111111111", state="PA",
                        city="Pittsburgh")
        other = f5500(con, "222222222", "BRENNICK VALVE CORP", hq_state="TX", hq_city="HOUSTON")
        r = case(con, 4, ["BRENNICK VALVE CORP"])
        run(con)
        self.assertEqual(grades(con, r), sorted([(top, "C"), (other, "C")]))

    def test_conflicting_ein_in_a_state_of_the_family_is_set_aside(self):
        # UPS pattern: the 5500 sponsor states its own EIN, in the state of a family member
        con = self.con
        top, _ = listed(con, 1090727, "United Parcel Service, Inc.", tick="UPS", ein="582480149", state="GA",
                        city="Atlanta", jur="US-DE")
        link(con, gleif(con, lei(77), "United Parcel Service Co.", jurisdiction="US-DE", hq_state="KY",
                        hq_city="Louisville"), top)
        f5500(con, "333333333", "UNITED PARCEL SERVICE COMPANY", hq_state="KY", hq_city="LEXINGTON")
        r = case(con, 5, ["UNITED PARCEL SERVICE INC"])
        run(con)
        self.assertEqual(grades(con, r), [(top, "B")])

    def test_two_substantial_families_stay_c(self):
        con = self.con
        a, _ = listed(con, 601, "Harlowe Mills Inc", tick="HMI", state="NC", city="Raleigh")
        b = gleif(con, lei(602), "HARLOWE MILLS INC", jurisdiction="US-GA", hq_state="GA", hq_city="Macon")
        for i in range(5):
            link(con, gleif(con, f"54930000006020{i:02d}KD", f"Harlowe Kid {i} Ltd", hq_state="GB-LND"), b)
        fmcsa(con, 1004, "HARLOWE MILLS INC", hq_state="SC", hq_city="GREENVILLE")
        r = case(con, 6, ["HARLOWE MILLS INC"])
        run(con)
        got = grades(con, r)
        self.assertTrue({(a, "C"), (b, "C")} <= set(got), got)
        self.assertEqual({g for _, g in got}, {"C"})

    def test_generic_names(self):
        con = self.con
        # all GENERIC words, substantial by family size only: no ticker, so the namesake still blocks
        fam, _ = listed(con, 701, "National Energy Services Inc", state="OK", city="Tulsa")
        fmcsa(con, 1005, "NATIONAL ENERGY SERVICES INC", hq_state="LA", hq_city="LAFAYETTE")
        # a single GENERIC word is never written
        listed(con, 702, "Continental Inc", tick="CTL", state="CO", city="Denver")
        fmcsa(con, 1006, "CONTINENTAL INC", hq_state="NM", hq_city="TAOS")
        r1 = case(con, 7, ["NATIONAL ENERGY SERVICES, INC."])
        r2 = case(con, 8, ["CONTINENTAL INC"])
        run(con)
        self.assertEqual({g for _, g in grades(con, r1)}, {"C"})
        self.assertIn((fam, "C"), grades(con, r1))
        self.assertEqual(grades(con, r2), [])

    def test_party_address_in_the_namesakes_state_stays_c(self):
        con = self.con
        top, _ = listed(con, 801, "Talbrook Foods Inc", tick="TBF", state="AR", city="Springdale")
        small = f5500(con, "444444444", "TALBROOK FOODS INC", hq_state="NE", hq_city="OMAHA")
        r_ne = whd(con, 1, "TALBROOK FOODS INC", "LINCOLN", "NE")        # NE: the small firm's state only
        r_ar = whd(con, 2, "TALBROOK FOODS INC", "ROGERS", "AR")         # AR: the listed family's state
        run(con)
        self.assertEqual({g for _, g in grades(con, r_ne)}, {"C"})
        self.assertIn((small, "C"), grades(con, r_ne))
        self.assertEqual(grades(con, r_ar), [(top, "B")])

    def test_address_corroborated_register_entity_wins_a(self):
        con = self.con
        top, _ = listed(con, 901, "Pellmore Industries Inc", tick="PMI", state="WI", city="Racine")
        small = f5500(con, "555555555", "PELLMORE INDUSTRIES INC", hq_state="IA", hq_city="AMES")
        r_own = whd(con, 3, "PELLMORE INDUSTRIES INC", "AMES", "IA")
        r_fac = case(con, 9, ["PELLMORE INDUSTRIES INC"], [("PELLMORE AMES PLANT", "AMES", "IA", None)])
        r_none = case(con, 10, ["PELLMORE INDUSTRIES INC"])
        _, mstats = run(con)
        self.assertEqual(grades(con, r_own), [(small, "A")])
        self.assertEqual(grades(con, r_fac), [(small, "A")])
        self.assertEqual(grades(con, r_none), [(top, "B")])
        self.assertEqual(mstats["party_outcomes"]["A:several_families_one_corroborated"], 2)

    def test_foreign_affiliate_family_is_set_aside(self):
        # ConocoPhillips pattern: a non-US family carries the key through a GLEIF other name
        con = self.con
        cop, _ = listed(con, 1163165, "ConocoPhillips", tick="COP", state="TX", city="Houston", jur="US-DE")
        p66 = gleif(con, lei(66), "Phillips 66 Limited", jurisdiction="GB", hq_state="GB-LND")
        name(con, p66, "ConocoPhillips Limited", "former", source="gleif_lei")
        for i in range(5):
            link(con, gleif(con, f"54930000000066{i:02d}KD", f"P66 Kid {i} Ltd", hq_state="GB-LND"), p66)
        fmcsa(con, 1007, "CONOCOPHILLIPS COMPANY", hq_state="OK", hq_city="BARTLESVILLE")
        r = case(con, 11, ["CONOCOPHILLIPS"])
        _, mstats = run(con)
        self.assertEqual(grades(con, r), [(cop, "B")])
        self.assertIn("1 non-US namesake families set aside", rows(con, r)[0][2])
        self.assertEqual(mstats["one_substantial_set_aside"], {"foreign": 1, "register": 1})

    def test_former_name_retired_before_the_case(self):
        # Monsanto pattern: the old company renamed itself; the name went to the new one
        con = self.con
        # a single-word key still needs a ticker (Monsanto itself has none since Bayer bought it)
        mon, _ = listed(con, 1110783, "Monsanto Company", tick="MON", state="MO", city="Saint Louis", jur="US-DE")
        old = sec(con, 67686, "PHARMACIA CORP /DE/", jurisdiction="US-DE", hq_state="NJ", hq_city="Peapack",
                  formers=[("MONSANTO CO", "1994-01-01", "2000-03-31")])
        undated = sec(con, 67687, "RENAMED WIDGETS CORP", jurisdiction="US-DE", hq_state="NJ",
                      formers=[("HALVERN PUMPS CO", None, None)])
        hal, _ = listed(con, 990, "Halvern Pumps Company", tick="HVP", state="NJ", city="Newark")
        r_after = case(con, 12, ["MONSANTO CO"], event_date="2005-06-01")
        r_before = case(con, 13, ["MONSANTO CO"], event_date="1998-06-01")
        r_undated = case(con, 14, ["HALVERN PUMPS CO"], event_date="2005-06-01")
        run(con)
        self.assertEqual(grades(con, r_after), [(mon, "B")])
        self.assertIn("former name retired before the case date", rows(con, r_after)[0][2])
        self.assertEqual(grades(con, r_before), sorted([(mon, "C"), (old, "C")]))
        self.assertEqual(grades(con, r_undated), sorted([(hal, "C"), (undated, "C")]))

    def test_strict_one_family_after_folding_is_unchanged(self):
        con = self.con
        top, _ = listed(con, 1001, "Ravello Plastics Inc", tick="RVP", state="OH", city="Akron")
        dup = fmcsa(con, 1008, "RAVELLO PLASTICS INC", hq_state="OH", hq_city="AKRON")
        r = case(con, 15, ["RAVELLO PLASTICS INC"])
        _, mstats = run(con)
        (eid, grade, ev), = rows(con, r)
        self.assertEqual((eid, grade), (top, "B"))
        self.assertIn(f"same HQ treated as duplicates ({dup})", ev)
        self.assertEqual(mstats["party_outcomes"]["B:strict_one_family"], 1)


class SpacingTests(unittest.TestCase):
    def test_spacing_variant_needs_one_family_and_eight_characters(self):
        con = new_db()
        sources(con)
        eidp = gleif(con, lei(1), "EIDP, Inc", jurisdiction="US-IN", hq_state="IN", hq_city="Indianapolis")
        name(con, eidp, "E. I. du Pont de Nemours and Company", "former", source="gleif_lei")
        dupont = sec(con, 30554, "E I DU PONT DE NEMOURS CO", jurisdiction="US-DE", hq_state="DE",
                     hq_city="Wilmington")                                 # jurisdiction differs: not merged
        gleif(con, lei(3), "AB CD EF", hq_state="OH")                     # squashed key under 8 characters
        r_two = case(con, 1, ["EI DUPONT DE NEMOURS"])
        r_short = case(con, 2, ["ABCDEF INC"])
        r_strict = case(con, 3, ["E I DU PONT DE NEMOURS & CO"])
        _, mstats = run(con)
        self.assertEqual(grades(con, r_two), [])                         # two families once spaces go
        self.assertEqual(grades(con, r_short), [])
        self.assertEqual(sorted(grades(con, r_strict)), sorted([(eidp, "C"), (dupont, "C")]))
        self.assertEqual(mstats["spacing_variants"]["several_families"], 1)
        ex, = mstats["spacing_variants"]["several_families_examples"]     # rule:v10: which families collide
        self.assertTrue(ex.startswith("EI DUPONT DE NEMOURS: 2 families: "), ex)
        self.assertIn(dupont, ex)
        self.assertEqual(mstats["party_outcomes"]["no_candidate"], 2)

    def test_spacing_grade_is_never_better_than_the_normal_rules(self):
        con = new_db()
        sources(con)
        exx = sec(con, 34088, "EXXON MOBIL CORP", jurisdiction="US-NJ", hq_state="TX", hq_city="Spring")
        du = sec(con, 30554, "E I DU PONT DE NEMOURS & CO", jurisdiction="US-DE", hq_state="DE",
                 hq_city="Wilmington")
        r1 = case(con, 1, ["EXXONMOBIL CORPORATION"])                    # one word, no ticker: C
        r2 = case(con, 2, ["EI DUPONT DE NEMOURS"])                       # distinctive either way: B
        r3 = case(con, 3, ["EXXONMOBIL CORP"], [("REFINERY", "SPRING", "TX", None)])
        _, mstats = run(con)
        self.assertEqual(grades(con, r1), [(exx, "C")])
        (eid, grade, ev), = rows(con, r2)
        self.assertEqual((eid, grade), (du, "B"))
        self.assertTrue(ev.startswith("matched ignoring spacing; one candidate family, distinctive name"), ev)
        self.assertIn("via spacing variant 'E I DU PONT DE NEMOURS'", ev)
        self.assertEqual(grades(con, r3), [(exx, "C")])                   # single word: never A
        self.assertEqual(mstats["party_outcomes"]["B:spacing_one_family"], 1)
        self.assertEqual(mstats["spacing_variants"], {"one_family": 2})


class EqualLegalNameTests(unittest.TestCase):
    def test_several_gleif_candidates_general_motors(self):
        con = new_db()
        gm = gleif(con, lei(10), "GENERAL MOTORS COMPANY", jurisdiction="US-DE", hq_state="MI", hq_city="Detroit")
        llc = gleif(con, lei(11), "GENERAL MOTORS LLC", jurisdiction="US-DE", hq_state="MI", hq_city="Detroit")
        s = sec(con, 1467858, "General Motors Co", hq_state="MI", hq_city="DETROIT")
        stats = resolve.run(con)
        self.assertEqual(con.execute("SELECT merged_into FROM entity WHERE entity_id = ?", (s,)).fetchone()[0], gm)
        self.assertEqual(stats["equal_legal_name_tiebreak"], {"several_gleif_candidates": 1})
        self.assertNotIn("several_gleif_candidates", {k for k, v in stats["not_merged"].items() if v})
        self.assertIsNotNone(llc)

    def test_several_sec_candidates_conocophillips(self):
        con = new_db()
        top = gleif(con, lei(20), "CONOCOPHILLIPS", jurisdiction="US-DE", hq_state="TX", hq_city="Houston")
        co = gleif(con, lei(21), "CONOCOPHILLIPS COMPANY", jurisdiction="US-DE", hq_state="TX", hq_city="Houston")
        link(con, co, top)
        s_cop = sec(con, 1163165, "CONOCOPHILLIPS", jurisdiction="US-DE", hq_state="TX", hq_city="HOUSTON")
        s_co = sec(con, 78214, "CONOCOPHILLIPS CO", jurisdiction="US-DE", hq_state="TX", hq_city="HOUSTON")
        stats = resolve.run(con)
        merged = dict(con.execute("SELECT entity_id, merged_into FROM entity WHERE status = 'merged'"))
        self.assertEqual(merged, {s_cop: top, s_co: co})
        self.assertEqual(stats["equal_legal_name_tiebreak"], {"several_sec_candidates": 2})
        self.assertEqual(resolve.run(con)["changes"], {"unmerged": 0, "merged_new_or_moved": 0})

    def test_no_tiebreak_when_both_sides_are_not_unique_or_checks_fail(self):
        con = new_db()
        # two SEC filers fold to the same legal name: refused
        gleif(con, lei(30), "Acme Widgets Corp", jurisdiction="US-DE", hq_state="OH")
        a1 = sec(con, 301, "ACME WIDGETS CORP", jurisdiction="US-DE", hq_state="OH")
        a2 = sec(con, 302, "Acme Widgets Corporation", jurisdiction="US-DE", hq_state="OH")
        # an EDGAR tail is part of the name: neither "/NEW/" nor "/NY/" equals the GLEIF name
        gleif(con, lei(31), "Union Carbide Corporation", jurisdiction="US-NY", hq_state="TX")
        u1 = sec(con, 100790, "UNION CARBIDE CORP /NEW/", jurisdiction="US-NY", hq_state="TX", hq_city="SEADRIFT")
        u2 = sec(con, 845559, "UNION CARBIDE CORP /NY/", jurisdiction="US-NY", hq_state="CT", hq_city="DANBURY")
        # equal name but an HQ-state conflict: still refused
        gleif(con, lei(32), "Brixton Tool Company", jurisdiction="US-DE", hq_state="CA")
        gleif(con, lei(33), "BRIXTON TOOL LLC", jurisdiction="US-DE", hq_state="CA")
        b = sec(con, 303, "Brixton Tool Co", jurisdiction="US-DE", hq_state="TX")
        stats = resolve.run(con)
        for eid in (a1, a2, u1, u2, b):
            self.assertEqual(con.execute("SELECT status FROM entity WHERE entity_id = ?", (eid,)).fetchone()[0],
                             "active", eid)
        self.assertEqual(stats["equal_legal_name_tiebreak"], {})
        self.assertEqual(stats["not_merged"]["hq_state_conflict"], 2)    # b, and u2 (CT vs TX)
        self.assertEqual(resolve.legal_fold("Acme Widgets, L.L.C."), "ACME WIDGETS LLC")
        self.assertEqual(resolve.legal_fold("Johnson & Johnson"), "JOHNSON AND JOHNSON")
        self.assertEqual(resolve.legal_fold("Brixton Tool Co."), resolve.legal_fold("BRIXTON TOOL COMPANY"))

    def test_general_motors_end_to_end(self):
        con = new_db()
        sources(con)
        gm = gleif(con, lei(40), "GENERAL MOTORS COMPANY", jurisdiction="US-DE", hq_state="MI", hq_city="Detroit")
        for i in range(6):
            link(con, gleif(con, f"54930000000040{i:02d}KD", f"GM Kid {i} GmbH", hq_state="DE-BY"), gm)
        gleif(con, lei(41), "GENERAL MOTORS LLC", jurisdiction="US-DE", hq_state="MI", hq_city="Detroit")
        s = sec(con, 1467858, "General Motors Co", hq_state="MI", hq_city="DETROIT")
        ident(con, s, "ticker", "GM")
        sec(con, 40730, "Motors Liquidation Co", jurisdiction="US-DE", hq_state="MI",
            formers=[("GENERAL MOTORS CORP", "1994-01-01", "2009-07-10")])
        fmcsa(con, 1009, "GENERAL MOTORS LLC", hq_state="MI", hq_city="DETROIT")
        r_new = case(con, 1, ["GENERAL MOTORS LLC"], event_date="2015-01-01")
        r_old = case(con, 2, ["GENERAL MOTORS CORPORATION"], event_date="2005-01-01")
        r_undated = case(con, 3, ["GENERAL MOTORS CORPORATION"], event_date=None)
        run(con)
        self.assertEqual(grades(con, r_new), [(gm, "B")])
        # (rule:v10) inside the former name's window its holder is the party
        old = con.execute("SELECT entity_id FROM entity WHERE legal_name = 'Motors Liquidation Co'").fetchone()[0]
        self.assertEqual(grades(con, r_old), [(old, "B")])
        self.assertEqual({g for _, g in grades(con, r_undated)}, {"C"})


class ProbeTests(unittest.TestCase):
    def test_probes_report_c_evidence_prefixes_and_new_names(self):
        from diligraph import build
        con = new_db()
        g = gleif(con, lei(50), "FMC Corporation", jurisdiction="US-DE", hq_state="PA", hq_city="Philadelphia")
        s = sec(con, 37785, "FMC CORP", jurisdiction="US-PA", hq_state="NJ")          # not merged
        for i in range(3):
            case(con, 500 + i, ["FMC CORPORATION"])
        build.run_steps(con, {})
        rep = build.match_report(con)
        for key in ("SYNGENTA CROP PROTECTION", "FMC", "BANK OF AMERICA", "JPMORGAN CHASE BANK", "PFIZER",
                    "JOHNSON AND JOHNSON", "AMAZON COM SERVICES", "META PLATFORMS", "TESLA",
                    "GOODYEAR TIRE AND RUBBER", "HERCULES", "CITIBANK"):
            self.assertIn(key, rep["probes"])
        top = rep["probes"]["FMC"]["c_evidence_top"]
        self.assertEqual([t["matches"] for t in top], [3, 3])
        self.assertTrue(all(len(t["evidence"]) <= build.PROBE_C_PREFIX_CHARS for t in top))
        self.assertTrue(any(g in t["evidence"] for t in top) and any(s in t["evidence"] for t in top))
        self.assertEqual(rep["probes"]["TESLA"]["c_evidence_top"], [])


if __name__ == "__main__":
    unittest.main()
