"""End to end over the company registers: SEC/GLEIF entities, Form 5500 / IRS / FDIC entities
written the way their collectors write them, record parties with addresses; resolve, match,
families; merges, grades, and nothing contradicted at A or B."""
import unittest

from entity_fixture import NOW, case, gleif, new_db, sec

from diligraph import db, families, match, normalize, resolve  # noqa: E402
from diligraph.sources import fdic  # noqa: E402

REG_SOURCES = ("dol_form5500", "irs_eo_bmf", "fdic_institutions", "dol_whd")


def lei(n):
    return f"5493000000000000{n:04d}"


def sources(con):
    for s in REG_SOURCES:
        con.execute("INSERT OR IGNORE INTO source (source_id, name, publisher, home_url, licence, access,"
                    " refresh_cadence) VALUES (?,?,?,?,?,?,?)", (s, s, "p", "https://example.gov", "pd", "bulk", "daily"))


def _register(con, source, id_scheme, id_value, legal, idents, *, kind="company", hq_state=None, hq_city=None,
              hq_postal=None, status="active", names=(), key=normalize.name_key):
    eid = db.stable_id("de", id_scheme, id_value)
    con.execute("INSERT INTO entity (entity_id, legal_name, name_norm, entity_kind, hq_state, hq_city, hq_postal,"
                " status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (eid, legal, key(legal), kind, hq_state, hq_city, hq_postal, status, NOW, NOW))
    for scheme, value, valid_to in idents:
        con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id, valid_to) VALUES (?,?,?,?,?)",
                    (scheme, value, eid, source, valid_to))
    for text, kind_ in ((legal, "legal"), *names):
        con.execute("INSERT INTO entity_name (entity_id, name, name_norm, name_kind, source_id) VALUES (?,?,?,?,?)",
                    (eid, text, key(text), kind_, source))
    return eid


def f5500(con, ein, legal, **kw):
    return _register(con, "dol_form5500", "f5500_ein", ein, legal, [("ein", ein, None)], **kw)


def irs(con, ein, legal, **kw):
    return _register(con, "irs_eo_bmf", "irs_eo_ein", ein, legal, [("ein", ein, None)], kind="nonprofit", **kw)


def bank(con, cert, legal, *, lei_value=None, end=None, **kw):
    idents = [("fdic_cert", str(cert), end)] + ([("lei", lei_value, end)] if lei_value else [])
    return _register(con, "fdic_institutions", "fdic_cert", str(cert), legal, idents,
                     status="inactive" if end else "active", **kw)


def holding(con, rssd, legal, **kw):
    return _register(con, "fdic_institutions", "rssd", str(rssd), legal, [("rssd", str(rssd), None)],
                     key=fdic.hc_key, **kw)


def fdic_link(con, child, parent, end=None):
    con.execute("INSERT INTO ownership_link (child_id, parent_id, link_kind, start_date, end_date, date_precision,"
                " source_id, confidence) VALUES (?,?,'direct_parent',NULL,?,'unknown','fdic_institutions',0.9)",
                (child, parent, end))


def sec_ein(con, eid, ein):
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('ein',?,?,'sec_edgar')",
                (ein, eid))


def whd(con, n, name, city, state, postal=None):
    """A DOL WHD style record: one respondent party that states its own address."""
    rid = f"dol_whd:{n}"
    con.execute("INSERT INTO record (record_id, source_id, native_id, record_type, title, event_date, name_as_written,"
                " official_url, first_seen_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (rid, "dol_whd", str(n), "enforcement", name, "2020-01-01", name, "https://example.gov/x", NOW, NOW))
    con.execute("INSERT INTO record_party (record_id, party_seq, role, name_as_written, name_norm, addr_city, addr_state,"
                " addr_postal) VALUES (?,0,'respondent',?,?,?,?,?)", (rid, name, normalize.name_key(name), city, state,
                                                                       postal))
    return rid


def run(con):
    rstats = resolve.run(con)
    own = families.prepare(con)
    mstats = match.run(con, own)
    families.run(con, own)
    return rstats, mstats


def grades(con, rid):
    return sorted((r[0], r[1]) for r in con.execute(
        "SELECT entity_id, grade FROM record_match WHERE record_id = ?", (rid,)))


def status(con, eid):
    return tuple(con.execute("SELECT status, merged_into FROM entity WHERE entity_id = ?", (eid,)).fetchone())


class RegisterEndToEndTests(unittest.TestCase):
    def setUp(self):
        con = self.con = new_db()
        sources(con)
        # --- SEC/GLEIF side
        self.hilmar_sec = sec(con, 101, "Hilmar Cheese Company, Inc.", jurisdiction="US-CA", hq_state="CA",
                              hq_city="Hilmar")
        sec_ein(con, self.hilmar_sec, "770026482")
        self.koch = sec(con, 102, "Koch Industries, Inc.", jurisdiction="US-KS", hq_state="KS", hq_city="Wichita")
        sec_ein(con, self.koch, "480000001")
        self.zentrix = gleif(con, lei(1), "Zentrix Plastics Inc", jurisdiction="US-OH", hq_state="OH", hq_city="Akron",
                             hq_postal="44301")
        self.quorvex = gleif(con, lei(2), "Quorvex Analytics LLC", jurisdiction="US-CO", hq_state="CO",
                             hq_city="Denver")
        self.talvenor = sec(con, 103, "Talvenor Foods Inc", jurisdiction="US-CA", hq_state="CA", hq_city="Fresno")
        sec_ein(con, self.talvenor, "940000001")
        self.pemb_bank_gl = gleif(con, lei(3), "Pemberton Savings Bank", jurisdiction="US-NJ", hq_state="NJ",
                                  hq_city="Pemberton")
        self.pemb_sec = sec(con, 104, "Pemberton Bancorp, Inc.", jurisdiction="US-NJ", hq_state="NJ",
                            hq_city="Pemberton")
        self.ridge_sec = sec(con, 105, "Ridgeline Bank Corp", jurisdiction="US-TX", hq_state="TX", hq_city="Austin")
        # --- registers
        self.hilmar_5500 = f5500(con, "770026482", "HILMAR CHEESE COMPANY, INC", hq_state="CA", hq_city="HILMAR",
                                 hq_postal="95324")
        self.koch_sub = f5500(con, "480000001", "KOCH MODULAR PROCESS SYSTEMS, LLC", hq_state="NJ", hq_city="PARAMUS")
        self.zentrix_az = f5500(con, "860000001", "ZENTRIX PLASTICS INC", hq_state="AZ", hq_city="PHOENIX",
                                hq_postal="85037")
        self.quorvex_5500 = f5500(con, "840000001", "QUORVEX ANALYTICS, LLC", hq_state="CO", hq_city="DENVER")
        self.talvenor_irs = irs(con, "940000002", "TALVENOR FOODS INC", hq_state="CA", hq_city="FRESNO")
        self.mercy_irs = irs(con, "010000001", "MERCY VALLEY HOSPITAL", hq_state="ME", hq_city="BATH")
        self.mercy_5500 = f5500(con, "010000001", "MERCY VALLEY HOSPITAL", hq_state="ME", hq_city="BATH")
        self.pemb_bank = bank(con, 9001, "Pemberton Savings Bank", lei_value=lei(3), hq_state="NJ", hq_city="Pemberton")
        self.pemb_hc = holding(con, 7001, "PEMBERTON BCORP INC", hq_state="NJ", hq_city="PEMBERTON")
        fdic_link(con, self.pemb_bank, self.pemb_hc)
        self.ridge_hc = holding(con, 7002, "RIDGELINE BANK CORP", hq_state="TX", hq_city="DALLAS")
        self.old_bank = bank(con, 9002, "Orchard Valley National Bank", end="2001-05-01", hq_state="IA",
                             hq_city="Ames")

    def test_merges(self):
        rstats, _ = run(self.con)
        con = self.con
        self.assertEqual(status(con, self.hilmar_5500), ("merged", self.hilmar_sec))            # shared EIN
        self.assertEqual(status(con, self.koch_sub), ("active", None))                          # name differs
        self.assertEqual(status(con, self.mercy_5500), ("merged", self.mercy_irs))              # 5500 -> IRS
        self.assertEqual(status(con, self.talvenor_irs), ("active", None))                      # no shared EIN
        self.assertEqual(status(con, self.zentrix_az), ("active", None))
        self.assertEqual(status(con, self.pemb_bank), ("merged", self.pemb_bank_gl))            # LEI
        self.assertEqual(status(con, self.pemb_hc), ("merged", self.pemb_sec))                  # name + HQ city
        self.assertEqual(status(con, self.ridge_hc), ("active", None))                          # other city
        self.assertEqual(rstats["merges_by_rule"].get("ein"), 1)
        self.assertEqual(rstats["merges_by_rule"].get("ein_register"), 1)
        self.assertEqual(rstats["merges_by_rule"].get("fdic_lei"), 1)
        self.assertEqual(rstats["merges_by_rule"].get("fdic_name_place"), 1)
        self.assertEqual(rstats["register_not_merged"]["ein_name_differs"], 1)
        self.assertEqual(rstats["register_not_merged"]["fdic_namesakes_elsewhere"], 1)
        self.assertNotIn("480000001", str(rstats))                                              # no EIN in stats
        # the FDIC holding-company link, resolved, puts the GLEIF bank under the SEC bancorp
        own = families.prepare(con)
        self.assertEqual(own.top(self.pemb_bank_gl), self.pemb_sec)
        # a re-run changes nothing
        again = resolve.run(con)
        self.assertEqual(again["changes"], {"unmerged": 0, "merged_new_or_moved": 0})

    def test_grades(self):
        con = self.con
        r_hilmar = whd(con, 1, "HILMAR CHEESE CO", "HILMAR", "CA", "95324")
        r_z_akron = whd(con, 2, "ZENTRIX PLASTICS INC", "AKRON", "OH", "44301")
        r_z_none = case(con, 3, ["ZENTRIX PLASTICS INC"])
        r_z_tx = whd(con, 4, "ZENTRIX PLASTICS INC", "HOUSTON", "TX")
        r_quorvex = case(con, 5, ["QUORVEX ANALYTICS LLC"])
        r_talvenor = case(con, 6, ["TALVENOR FOODS INC"])
        r_koch_sub = whd(con, 7, "KOCH MODULAR PROCESS SYSTEMS LLC", "DALLAS", "TX")
        r_mercy = whd(con, 8, "MERCY VALLEY HOSPITAL", "BATH", "ME")
        r_orchard = whd(con, 9, "ORCHARD VALLEY NATIONAL BANK", "AMES", "IA")
        _, mstats = run(con)
        self.assertEqual(grades(con, r_hilmar), [(self.hilmar_sec, "A")])          # merged duplicate: one family
        # same name in another register and state, not merged:
        self.assertEqual(grades(con, r_z_akron), [(self.zentrix, "A")])             # the corroborated one wins
        self.assertEqual(grades(con, r_z_none), sorted([(self.zentrix, "C"), (self.zentrix_az, "C")]))
        self.assertEqual({g for _, g in grades(con, r_z_tx)}, {"C"})                 # no silent B for either
        # same-place register namesake folded into the GLEIF entity: B as before the registers
        rows = con.execute("SELECT entity_id, grade, evidence FROM record_match WHERE record_id = ?",
                           (r_quorvex,)).fetchall()
        self.assertEqual([(r[0], r[1]) for r in rows], [(self.quorvex, "B")])
        self.assertIn(f"treated as duplicates ({self.quorvex_5500})", rows[0][2])
        # same place but different EINs: two legal entities, C for each
        self.assertEqual(grades(con, r_talvenor), sorted([(self.talvenor, "C"), (self.talvenor_irs, "C")]))
        # register-only entity in another state than the party's own address: held at C
        rows = con.execute("SELECT grade, evidence FROM record_match WHERE record_id = ?", (r_koch_sub,)).fetchall()
        self.assertEqual([r[0] for r in rows], ["C"])
        self.assertIn("party's own address in TX", rows[0][1])
        self.assertEqual(grades(con, r_mercy), [(self.mercy_irs, "A")])
        self.assertEqual(grades(con, r_orchard), [(self.old_bank, "A")])
        self.assertEqual(mstats["party_outcomes"]["A:several_families_one_corroborated"], 1)
        self.assertEqual(mstats["contradictions"]["capped_C:register_hq_state_differs"], 1)
        self.assertEqual(match.DECIDED_BY, "rule:v11")
        self.assert_nothing_contradicted_is_published()

    def assert_nothing_contradicted_is_published(self):
        con = self.con
        markers = ("party's own address in", "qualifier", "non-US affiliate", "GLEIF other")
        for rid, eid, grade, evidence in con.execute(
                "SELECT record_id, entity_id, grade, evidence FROM record_match WHERE grade IN ('A', 'B')"):
            self.assertFalse(any(m in evidence for m in markers), (rid, evidence))
        # every A/B row for a party with its own address: the entity's group has an HQ in the party's
        # state, or it carries an SEC/GLEIF entity
        for rid, eid, pstate in con.execute("""
                SELECT m.record_id, m.entity_id, p.addr_state FROM record_match m
                JOIN record_party p USING (record_id, party_seq)
                WHERE m.grade IN ('A', 'B') AND p.addr_state IS NOT NULL"""):
            group = [eid] + [r[0] for r in con.execute("SELECT entity_id FROM entity WHERE merged_into = ? "
                                                       "AND status = 'merged'", (eid,))]
            states = {r[0] for r in con.execute(
                f"SELECT hq_state FROM entity WHERE entity_id IN ({','.join('?' * len(group))})", group)}
            srcs = {r[0] for r in con.execute(
                f"SELECT source_id FROM entity_identifier WHERE entity_id IN ({','.join('?' * len(group))})", group)}
            self.assertTrue(pstate in states or srcs - set(match.REGISTER_SOURCES), (rid, eid))

    def test_registers_do_not_downgrade_existing_a_and_b(self):
        """Grades with only the SEC/GLEIF entities, then with the registers added."""
        con = new_db()
        sources(con)
        z = gleif(con, lei(11), "Zentrix Plastics Inc", jurisdiction="US-OH", hq_state="OH", hq_city="Akron")
        q = gleif(con, lei(12), "Quorvex Analytics LLC", jurisdiction="US-CO", hq_state="CO", hq_city="Denver")
        h = sec(con, 201, "Hilmar Cheese Company, Inc.", jurisdiction="US-CA", hq_state="CA", hq_city="Hilmar")
        sec_ein(con, h, "770026482")
        r1 = case(con, 11, ["ZENTRIX PLASTICS INC"], [("ZENTRIX AKRON PLANT", "AKRON", "OH", None)])
        r2 = case(con, 12, ["QUORVEX ANALYTICS LLC"])
        r3 = case(con, 13, ["HILMAR CHEESE CO"])
        run(con)
        before = {r: grades(con, r) for r in (r1, r2, r3)}
        self.assertEqual(before, {r1: [(z, "A")], r2: [(q, "B")], r3: [(h, "B")]})
        f5500(con, "860000001", "ZENTRIX PLASTICS INC", hq_state="AZ", hq_city="PHOENIX")
        f5500(con, "840000001", "QUORVEX ANALYTICS, LLC", hq_state="CO", hq_city="DENVER")
        f5500(con, "770026482", "HILMAR CHEESE COMPANY, INC", hq_state="CA", hq_city="HILMAR")
        irs(con, "770026499", "QUORVEX ANALYTICS LLC", hq_state="CO", hq_city="DENVER")   # same place, folded too
        run(con)
        self.assertEqual({r: grades(con, r) for r in (r1, r2, r3)}, before)


class BuildRegistrationTests(unittest.TestCase):
    def test_registers_are_optional_and_run_after_edgar(self):
        from diligraph import build
        order = list(build.COLLECTORS)
        self.assertEqual(order[order.index("edgar") + 1: order.index("edgar") + 4], ["form5500", "irs_eo", "fdic"])
        self.assertLess(order.index("fdic"), order.index("msha_assessed"))
        self.assertLessEqual({"form5500", "irs_eo", "fdic"}, build.OPTIONAL_COLLECTORS)


if __name__ == "__main__":
    unittest.main()
