import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, normalize  # noqa: E402
from diligraph.sources import gleif  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "gleif"
CSV_PATHS = {"lei2": FIX / "lei2.csv", "rr": FIX / "rr.csv"}

LIBERTYVILLE = "01ERPZV3DOLNXY2MLB90"
SYN_BANCORP = "Q774KI4AW80FHFW33O61"
RGA_IE = "01TRDHWDCL69YP41S025"
SYN_ULTIMATE = "LORM1GNEU1DKEW527V90"
SYN_IRISH_HOLDCO = "NZKGWYDO5O20EZTLPF09"
FIDELITY_FUND = "001GPB6A9XPE8XJICC14"
SYN_MANAGER = "5493001Z012YSB2A0K51"
DESJARDINS = "010PWNH4K3BLIC3I7R03"
SYN_CA_PARENT = "549300COKYB5EGSU1838"
GOLD_COAST_KY = "01370W6ZIY66KQ4J3570"   # Cayman jurisdiction, US headquarters
HUTCHIN = "004L5FPTUREIWK9T2N63"
WF_PLAZA = "254900B92SI7Z0T6L467"
WF_CANADA = "254900VW3826B4ISLF95"
STANBIC_DUP = "029200098C3K8BI2D551"
SYN_STANBIC = "549300NIVXF92ZIOVW61"
SYN_NAMES = "SYNTHFIXTURE00000008"
SYN_SPARSE = "SYNTHFIXTURE00000009"
SYN_TRUNCATED = "SYNTHFIXTURE00000010"
SYN_ANNULLED = "SYNTHFIXTURE00000011"
SYN_BRANCH = "SYNTHFIXTURE00000012"
SYN_GOV = "SYNTHFIXTURE00000013"


def eid(lei):
    return db.stable_id("de", "lei", lei)


def zipped(tmp):
    out = {}
    for key, path in CSV_PATHS.items():
        zpath = Path(tmp) / f"gleif_{key}.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(path, f"20261128-0000-gleif-goldencopy-{key}-golden-copy.csv")
        out[key] = zpath
    return out


def counts(con):
    return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("entity", "entity_name", "entity_identifier", "ownership_link", "source")}


class GleifUsRelatedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.paths = zipped(cls.tmp.name)
        cls.con = db.create()
        cls.stats = gleif.load(cls.con, cls.paths)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        cls.tmp.cleanup()

    def loaded(self, lei):
        return self.con.execute("SELECT 1 FROM entity WHERE entity_id=?", (eid(lei),)).fetchone() is not None

    def entity(self, lei):
        return self.con.execute("SELECT * FROM entity WHERE entity_id=?", (eid(lei),)).fetchone()

    def links(self, child, parent):
        return self.con.execute(
            "SELECT * FROM ownership_link WHERE child_id=? AND parent_id=? ORDER BY link_kind",
            (eid(child), eid(parent))).fetchall()

    def test_scope_keeps_us_entities_by_address_or_jurisdiction(self):
        for lei in (LIBERTYVILLE, HUTCHIN, SYN_BANCORP, SYN_GOV, GOLD_COAST_KY):
            self.assertTrue(self.loaded(lei), lei)
        self.assertEqual(self.stats["lei_us_direct"], 15)

    def test_scope_expands_through_relationships_both_directions_and_transitively(self):
        self.assertTrue(self.loaded(RGA_IE))            # foreign child of a US ultimate parent
        self.assertTrue(self.loaded(SYN_IRISH_HOLDCO))  # foreign parent of that child: second hop
        self.assertFalse(self.loaded(SYN_MANAGER))      # foreign manager of a US fund: fund links are not followed
        self.assertTrue(self.loaded(SYN_BRANCH))
        self.assertEqual(self.stats["lei_kept_by_relationship"], 4)

    def test_scope_drops_foreign_entities_without_a_us_link(self):
        for lei in (DESJARDINS, SYN_CA_PARENT, WF_CANADA, STANBIC_DUP, SYN_STANBIC):
            self.assertFalse(self.loaded(lei), lei)
        self.assertEqual(self.stats["entities"], 19)
        self.assertEqual(self.stats["skipped"]["lei_out_of_scope"], 10)

    def test_annulled_records_are_skipped(self):
        self.assertFalse(self.loaded(SYN_ANNULLED))
        self.assertEqual(self.stats["skipped"]["lei_annulled"], 1)
        self.assertEqual(self.stats["skipped"]["rr_annulled"], 1)

    def test_entity_columns(self):
        lib = self.entity(LIBERTYVILLE)
        self.assertEqual(lib["legal_name"], "Libertyville Bank & Trust Company, National Association")
        self.assertEqual(lib["name_norm"], normalize.name_key(lib["legal_name"]))
        self.assertEqual((lib["jurisdiction"], lib["hq_state"], lib["status"], lib["entity_kind"]),
                         ("US", "IL", "active", "company"))
        rga = self.entity(RGA_IE)
        self.assertEqual(rga["hq_state"], "IE-D")    # non-US region kept whole, never a bare code
        self.assertEqual(self.entity(FIDELITY_FUND)["entity_kind"], "fund")
        self.assertEqual(self.entity(SYN_GOV)["entity_kind"], "government")
        self.assertEqual(self.entity(SYN_BRANCH)["entity_kind"], "company")
        self.assertEqual(self.entity("01KWVG908KE7RKPTNP46")["status"], "inactive")  # HomeStreet Bank
        ident = self.con.execute("SELECT * FROM entity_identifier WHERE entity_id=?", (eid(LIBERTYVILLE),)).fetchall()
        self.assertEqual([(r["scheme"], r["value"], r["source_id"]) for r in ident],
                         [("lei", LIBERTYVILLE, "gleif_lei")])

    def test_parent_child_direction(self):
        # Real row: Libertyville Bank IS_DIRECTLY_CONSOLIDATED_BY Q774...: start node is the child.
        kinds = [r["link_kind"] for r in self.links(LIBERTYVILLE, SYN_BANCORP)]
        self.assertEqual(kinds, ["direct_parent", "ultimate_parent"])
        self.assertEqual(self.links(SYN_BANCORP, LIBERTYVILLE), [])
        ult = self.links(RGA_IE, SYN_ULTIMATE)[0]
        self.assertEqual((ult["link_kind"], ult["start_date"], ult["end_date"]), ("ultimate_parent", "2018-04-16", None))
        self.assertEqual((ult["source_id"], ult["confidence"], ult["date_precision"]), ("gleif_rr", 0.95, "day"))
        self.assertEqual(ult["evidence_url"], f"https://search.gleif.org/#/record/{RGA_IE}")
        branch = self.links(SYN_BRANCH, SYN_ULTIMATE)
        self.assertEqual([r["link_kind"] for r in branch], ["branch_of"])

    def test_relationship_period_not_accounting_period(self):
        # Desjardins-style rows list ACCOUNTING_PERIOD first; RGA's direct link starts 2023-04-04
        # (relationship period), not 2025-01-01 (accounting period).
        direct = self.links(RGA_IE, SYN_IRISH_HOLDCO)[0]
        self.assertEqual((direct["start_date"], direct["end_date"]), ("2023-04-04", None))

    def test_inactive_relationship_gets_end_date(self):
        with_period_end = self.links(HUTCHIN, SYN_ULTIMATE)[0]
        self.assertEqual((with_period_end["start_date"], with_period_end["end_date"]), ("2015-03-01", "2020-06-30"))
        from_last_update = self.links(WF_PLAZA, SYN_BANCORP)[0]
        self.assertEqual((from_last_update["start_date"], from_last_update["end_date"]), ("2018-05-01", "2025-02-03"))
        self.assertEqual(self.stats["fallbacks"], {"inactive_link_end_from_last_update": 1})

    def test_links_and_skips(self):
        self.assertEqual(self.stats["links"], {"branch_of": 1, "direct_parent": 6, "ultimate_parent": 3})
        sk = self.stats["skipped"]
        self.assertEqual(sk["rr_node_not_lei"], 1)
        self.assertEqual(sk["rr_end_not_loaded"], 3)
        self.assertEqual(sk["rr_type_not_mapped:IS_FUND-MANAGED_BY"], 2)
        self.assertEqual(sk["successor_not_loaded"], 1)

    def test_name_kinds(self):
        rows = self.con.execute("SELECT name, name_norm, name_kind, source_id FROM entity_name WHERE entity_id=?"
                                " ORDER BY name_kind, name", (eid(SYN_NAMES),)).fetchall()
        got = {(r["name"], r["name_kind"]) for r in rows}
        self.assertEqual(got, {("SYNTHETIC FIXTURE NAMES CORP", "legal"),
                               ("Societe Synthetique de Noms", "legal"),
                               ("Synthetic Old Names Inc.", "former"),
                               ("Synthetic Trading Brand", "trading")})   # "( )" has an empty key: skipped
        for r in rows:
            self.assertEqual(r["name_norm"], normalize.name_key(r["name"]))
            self.assertEqual(r["source_id"], "gleif_lei")
        natixis = self.con.execute("SELECT name_kind, count(*) FROM entity_name WHERE entity_id=? GROUP BY name_kind",
                                   (eid("01YA4M3ZQ45K0V190G80"),)).fetchall()
        self.assertEqual(dict(map(tuple, natixis)), {"legal": 1, "former": 5})   # real PREVIOUS_LEGAL_NAME x5

    def test_sparse_and_truncated_rows_do_not_crash(self):
        sparse = self.entity(SYN_SPARSE)
        self.assertEqual((sparse["jurisdiction"], sparse["hq_state"], sparse["hq_city"], sparse["entity_kind"],
                          sparse["status"]), ("US-TX", None, None, "unknown", "inactive"))
        trunc = self.entity(SYN_TRUNCATED)    # kept through its link to the sparse US entity
        self.assertEqual((trunc["legal_name"], trunc["jurisdiction"]), ("SYNTHETIC FIXTURE TRUNCATED GMBH", None))
        link = self.links(SYN_TRUNCATED, SYN_SPARSE)[0]
        self.assertEqual((link["start_date"], link["end_date"], link["date_precision"]), (None, None, "unknown"))

    def test_source_cards_written(self):
        rows = self.con.execute("SELECT source_id, licence, last_fetched_at FROM source ORDER BY source_id").fetchall()
        self.assertEqual([r["source_id"] for r in rows], ["gleif_lei", "gleif_rr"])
        self.assertTrue(all(r["licence"].startswith("CC0") and r["last_fetched_at"] for r in rows))


class GleifOtherTests(unittest.TestCase):
    def test_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = zipped(tmp)
            con = db.create()
            first = gleif.load(con, paths)
            before = counts(con)
            second = gleif.load(con, paths)
            self.assertEqual(counts(con), before)
            self.assertEqual(first["links"], second["links"])
            self.assertEqual(before["ownership_link"], 10)
            # and a scope change followed by the original scope converges on the same links
            gleif.load(con, paths, scope="all")
            gleif.load(con, paths)
            self.assertEqual(counts(con)["ownership_link"], 10)
            con.close()

    def test_scope_all_and_successor(self):
        con = db.create()
        stats = gleif.load(con, CSV_PATHS, scope="all")   # bare CSV paths work too
        self.assertEqual(stats["entities"], 29)
        dup = con.execute("SELECT status, merged_into FROM entity WHERE entity_id=?", (eid(STANBIC_DUP),)).fetchone()
        self.assertEqual((dup["status"], dup["merged_into"]), ("inactive", eid(SYN_STANBIC)))
        link = con.execute("SELECT * FROM ownership_link WHERE link_kind='successor_of'").fetchall()
        self.assertEqual([(r["child_id"], r["parent_id"], r["source_id"]) for r in link],
                         [(eid(STANBIC_DUP), eid(SYN_STANBIC), "gleif_lei")])
        # successor named but absent from the file: no merged_into, no link
        names = con.execute("SELECT merged_into FROM entity WHERE entity_id=?", (eid(SYN_NAMES),)).fetchone()
        self.assertIsNone(names["merged_into"])
        # real transliterated legal name of the Wells Fargo Canada record has the same key as the
        # legal name, so it collapses into one legal row; the previous legal name is kept as former
        wf = con.execute("SELECT name_kind FROM entity_name WHERE entity_id=? ORDER BY name_kind",
                         (eid(WF_CANADA),)).fetchall()
        self.assertEqual([r[0] for r in wf], ["former", "legal"])
        con.close()

    def test_lapsed_retired_and_duplicate_relationship_records(self):
        # Union Carbide pattern: an rr record whose registration LAPSED years ago still says
        # ACTIVE. It is stored open-ended but graded stale; RETIRED/DUPLICATE records end.
        import csv as _csv
        with open(CSV_PATHS["rr"], encoding="utf-8", newline="") as f:
            rows = list(_csv.reader(f))
        header = rows[0]
        col = {c: i for i, c in enumerate(header)}

        def row(child, parent, rtype, reg, renewal, start):
            r = [""] * len(header)
            r[col["Relationship.StartNode.NodeID"]], r[col["Relationship.StartNode.NodeIDType"]] = child, "LEI"
            r[col["Relationship.EndNode.NodeID"]], r[col["Relationship.EndNode.NodeIDType"]] = parent, "LEI"
            r[col["Relationship.RelationshipType"]], r[col["Relationship.RelationshipStatus"]] = rtype, "ACTIVE"
            r[col["Relationship.Period.1.startDate"]] = start
            r[col["Relationship.Period.1.periodType"]] = "RELATIONSHIP_PERIOD"
            r[col["Registration.RegistrationStatus"]] = reg
            r[col["Registration.NextRenewalDate"]] = renewal
            r[col["Registration.LastUpdateDate"]] = "2025-11-20T09:40:02Z"
            return r

        extra = [row(HUTCHIN, DESJARDINS, "IS_ULTIMATELY_CONSOLIDATED_BY", "LAPSED", "2020-08-01T14:33:00Z", "2018-06-27"),
                 row(HUTCHIN, SYN_CA_PARENT, "IS_DIRECTLY_CONSOLIDATED_BY", "LAPSED", "2026-06-01T00:00:00Z", "2019-08-01"),
                 row(GOLD_COAST_KY, DESJARDINS, "IS_DIRECTLY_CONSOLIDATED_BY", "RETIRED", "2026-06-01T00:00:00Z", "2019-01-01"),
                 row(GOLD_COAST_KY, SYN_CA_PARENT, "IS_DIRECTLY_CONSOLIDATED_BY", "DUPLICATE", "", "2019-01-01")]
        with tempfile.TemporaryDirectory() as tmp:
            rr = Path(tmp) / "rr.csv"
            with open(rr, "w", encoding="utf-8", newline="") as f:
                _csv.writer(f).writerows(rows + extra)
            con = db.create()
            stats = gleif.load(con, {"lei2": CSV_PATHS["lei2"], "rr": rr}, scope="all", as_of="2026-11-28")

            def one(child, parent):
                return con.execute("SELECT end_date, confidence FROM ownership_link WHERE child_id=? AND parent_id=?",
                                   (eid(child), eid(parent))).fetchone()
            self.assertEqual(tuple(one(HUTCHIN, DESJARDINS)), (None, gleif.STALE_CONFIDENCE))
            self.assertEqual(tuple(one(HUTCHIN, SYN_CA_PARENT)), (None, gleif.LAPSED_CONFIDENCE))
            self.assertEqual(tuple(one(GOLD_COAST_KY, DESJARDINS)), ("2025-11-20", gleif.LINK_CONFIDENCE))
            self.assertEqual(one(GOLD_COAST_KY, SYN_CA_PARENT)["end_date"], "2025-11-20")
            fb = stats["fallbacks"]
            self.assertEqual((fb["rr_retired_written_ended"], fb["rr_duplicate_written_ended"]), (1, 1))
            # 2 stale: ours plus the real Desjardins direct link (renewal due 2024-10-07)
            self.assertEqual((fb["rr_lapsed_stale_open"], fb["rr_lapsed_open"]), (2, 1))
            self.assertEqual(one(DESJARDINS, SYN_CA_PARENT)["confidence"], gleif.STALE_CONFIDENCE)
            con.close()
        self.assertEqual(gleif.link_confidence("PUBLISHED", None, "2026-11-28"), gleif.LINK_CONFIDENCE)
        self.assertEqual(gleif.link_confidence("LAPSED", None, "2026-11-28"), gleif.STALE_CONFIDENCE)

    def test_limit(self):
        con = db.create()
        stats = gleif.load(con, CSV_PATHS, limit=5, scope="all")
        self.assertEqual(stats["lei2_rows_read"], 5)
        self.assertEqual(stats["entities"], 5)
        con.close()

    def test_bad_scope(self):
        con = db.create()
        with self.assertRaises(ValueError):
            gleif.load(con, CSV_PATHS, scope="world")
        con.close()

    def test_fixtures_keep_real_headers_and_stay_small(self):
        import csv
        with open(CSV_PATHS["lei2"], encoding="utf-8", newline="") as f:
            header = next(csv.reader(f))
        self.assertEqual(len(header), 338)
        self.assertEqual(header[:2], ["LEI", "Entity.LegalName"])
        with open(CSV_PATHS["rr"], encoding="utf-8", newline="") as f:
            self.assertEqual(len(next(csv.reader(f))), 54)
        self.assertLess(sum(p.stat().st_size for p in FIX.iterdir()), 200_000)


if __name__ == "__main__":
    unittest.main()
