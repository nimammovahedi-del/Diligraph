import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

from diligraph import build, db, normalize  # noqa: E402
from diligraph.sources import echo, edgar, gleif  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "edgar"
ZIP = FIX / "submissions.zip"
PATHS = {"submissions": ZIP}

BOEING, WELLS, TYSON = "0000012927", "0000072971", "0000100493"
PERSON, FAMILY_LLC, CAPITAL_LP, INVESTOR = "0009990001", "0009990002", "0009990003", "0009990004"
ADVISOR, FOREIGN, FUND, OFFERING = "0009990005", "0009990006", "0009990007", "0009990008"
BAD_JSON, NO_NAME, WIDGETS = "0009990009", "0009990010", "0009990011"


def eid(cik):
    return db.stable_id("de", "cik", cik)


def counts(con):
    return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("entity", "entity_name", "entity_identifier", "source", "capture")}


def snapshot(con):
    return {
        "entity": [tuple(r) for r in con.execute("SELECT * FROM entity ORDER BY entity_id")],
        "names": [tuple(r) for r in con.execute("SELECT * FROM entity_name ORDER BY 1,2,3,4")],
        "idents": [tuple(r) for r in con.execute("SELECT * FROM entity_identifier ORDER BY 1,2,3")],
    }


def rewritten(tmp, changes: dict) -> dict:
    """Copy the fixture zip, replacing the JSON of members named in ``changes``
    (member name -> function taking and returning the parsed document)."""
    out = Path(tmp) / "submissions.zip"
    with zipfile.ZipFile(ZIP) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename in changes:
                data = json.dumps(changes[info.filename](json.loads(data))).encode()
            dst.writestr(info.filename, data)
    return {"submissions": out}


class EdgarLoadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = db.create()
        cls.stats = edgar.load(cls.con, PATHS)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def loaded(self, cik):
        return self.con.execute("SELECT 1 FROM entity WHERE entity_id=?", (eid(cik),)).fetchone() is not None

    def entity(self, cik):
        return self.con.execute("SELECT * FROM entity WHERE entity_id=?", (eid(cik),)).fetchone()

    def idents(self, cik):
        return [(r["scheme"], r["value"]) for r in self.con.execute(
            "SELECT scheme, value, source_id FROM entity_identifier WHERE entity_id=? ORDER BY scheme, value",
            (eid(cik),))]

    def names(self, cik):
        return [(r["name"], r["name_kind"], r["valid_from"], r["valid_to"]) for r in self.con.execute(
            "SELECT * FROM entity_name WHERE entity_id=? ORDER BY name_kind DESC, name", (eid(cik),))]

    def test_people_and_owner_only_filers_are_skipped(self):
        for cik in (PERSON, FAMILY_LLC, INVESTOR, ADVISOR):
            self.assertFalse(self.loaded(cik), cik)
        sk = self.stats["skipped"]
        self.assertEqual(sk["person_insider_owner"], 2)               # Form 4 person; 13F-filing person
        self.assertEqual(sk["weak_org_evidence_owner_forms_only"], 1)  # LLC that only files Form 4
        self.assertEqual(sk["no_org_evidence"], 1)                     # MA-I individual
        people = self.con.execute("SELECT count(*) FROM entity_name WHERE name LIKE '%JANE%' OR name LIKE '%JOHN%'"
                                  " OR name LIKE '%MARY%' OR name LIKE '%FAMILY%'").fetchone()[0]
        self.assertEqual(people, 0)

    def test_operating_company_with_all_identifiers(self):
        wf = self.entity(WELLS)
        self.assertEqual((wf["legal_name"], wf["name_norm"], wf["entity_kind"], wf["status"]),
                         ("WELLS FARGO & COMPANY/MN", "WELLS FARGO", "company", "active"))
        self.assertEqual((wf["jurisdiction"], wf["hq_state"], wf["hq_city"], wf["hq_postal"], wf["sic"]),
                         ("US-DE", "CA", "SAN FRANCISCO", "94105", "6021"))
        self.assertEqual(self.idents(WELLS), [("cik", WELLS), ("ein", "410449260")] + sorted(
            ("ticker", t) for t in ("WFC", "WFC-PY", "WFC-PL", "WFC-PC", "WFCNP", "WFC-PA", "WFC-PD", "WFC-PZ")))
        rows = self.con.execute("SELECT DISTINCT source_id FROM entity_identifier").fetchall()
        self.assertEqual([r[0] for r in rows], ["sec_edgar"])
        boeing = self.entity(BOEING)
        self.assertEqual((boeing["hq_state"], boeing["hq_postal"]), ("VA", None))
        self.assertEqual(self.idents(BOEING), [("cik", BOEING), ("ein", "910425694"), ("ticker", "BA"),
                                               ("ticker", "BA-PA")])

    def test_lei_and_identifier_cleaning(self):
        self.assertEqual(self.idents(FOREIGN), [("cik", FOREIGN), ("lei", "SYNTHFIXTURE00000008")])  # ein all zeros
        self.assertEqual(self.idents(OFFERING), [("cik", OFFERING), ("ein", "123456789")])          # bad LEI dropped
        self.assertEqual(self.stats["skipped"]["ein_all_zeros"], 1)
        self.assertEqual(self.stats["skipped"]["lei_malformed"], 1)

    def test_former_names_with_dates(self):
        self.assertEqual(self.names(WELLS), [
            ("WELLS FARGO & COMPANY/MN", "legal", None, None),
            ("NORWEST CORP", "former", "1994-09-12", "1998-10-21"),
            ("WELLS FARGO & CO/MN", "former", "1998-11-30", "2012-04-10")])
        self.assertEqual(self.names(FOREIGN), [
            ("SYNTHETIC FIXTURE HOLDINGS LTD", "legal", None, None),
            ("SYNTHETIC FIXTURE ASIA LTD", "former", "2001-02-03", "2010-01-31"),   # two spellings, one key
            ("SYNTHETIC FIXTURE PREDECESSOR CORP", "former", None, "2001-02-02")])
        for r in self.con.execute("SELECT name, name_norm, source_id FROM entity_name"):
            self.assertEqual(r["name_norm"], normalize.name_key(r["name"]))
            self.assertEqual(r["source_id"], "sec_edgar")

    def test_scope_rules_and_kinds(self):
        self.assertEqual(self.entity(FUND)["entity_kind"], "fund")
        self.assertEqual(self.entity(CAPITAL_LP)["entity_kind"], "unknown")   # org name + 13F filer
        self.assertTrue(self.loaded(OFFERING))                                 # Form D issuer
        self.assertTrue(self.loaded(WIDGETS))                                  # issuer insider flag
        self.assertEqual(self.stats["kept_by_rule"], {
            "entity_type_investment": 1, "entity_type_operating": 4, "issuer_form": 1,
            "issuer_insider_flag": 1, "org_name": 1})
        self.assertEqual(self.stats["entity_types_all"], {"investment": 1, "operating": 5, "other": 7})
        self.assertEqual(self.stats["entity_types_kept"], {"investment": 1, "operating": 4, "other": 3})

    def test_foreign_codes_are_not_written_as_states(self):
        f = self.entity(FOREIGN)
        self.assertEqual((f["jurisdiction"], f["hq_state"], f["hq_city"]), (None, None, "HONG KONG"))
        self.assertEqual(self.stats["foreign_incorporation_codes"], {"E9": 1})

    def test_members_and_bad_rows(self):
        self.assertEqual(self.stats["members"], {"filer": 14, "overflow_skipped": 1, "unexpected_skipped": 1})
        self.assertEqual(self.stats["filers_read"], 14)
        self.assertEqual(self.stats["skipped"]["bad_json"], 1)
        self.assertEqual(self.stats["skipped"]["no_name"], 1)
        self.assertFalse(self.loaded(BAD_JSON) or self.loaded(NO_NAME))
        self.assertEqual(self.stats["entities"], 8)

    def test_overflow_member_skipped(self):
        # The overflow member lists a 10-K for Boeing; it must not be read, so Boeing's
        # annual-report count (from its own recent filings, which hold none) stays out.
        self.assertEqual(self.stats["annual_report_forms"], {"20-F": 1})
        self.assertEqual(self.con.execute("SELECT count(*) FROM entity_identifier WHERE value=?",
                                          (BOEING,)).fetchone()[0], 1)

    def test_stats_counts(self):
        c = self.stats["counts"]
        self.assertEqual((c["with_ein"], c["with_lei"], c["with_ticker"], c["with_former_names"]), (4, 1, 3, 3))
        self.assertEqual(self.stats["identifiers_by_scheme"], {"cik": 8, "ein": 4, "lei": 1, "ticker": 11})
        self.assertEqual(self.stats["names_by_kind"], {"former": 5, "legal": 8})
        self.assertEqual(self.stats["latest_filing_year"], {"2026": 7})
        self.assertEqual(self.stats["categories_kept"]["Large accelerated filer"], 3)

    def test_source_and_capture(self):
        src = self.con.execute("SELECT * FROM source WHERE source_id='sec_edgar'").fetchone()
        self.assertTrue(src["licence"].startswith("Public domain") and src["last_fetched_at"])
        cap = self.con.execute("SELECT * FROM capture").fetchone()
        self.assertEqual((cap["source_id"], cap["url"], cap["bytes"]), ("sec_edgar", edgar.URL, ZIP.stat().st_size))


class EdgarReloadTests(unittest.TestCase):
    def test_idempotent_reload(self):
        con = db.create()
        edgar.load(con, PATHS)
        before, snap = counts(con), snapshot(con)
        second = edgar.load(con, PATHS)
        self.assertEqual(counts(con), before)
        self.assertEqual(snapshot(con), snap)   # updated_at included: nothing was rewritten
        self.assertEqual(set(second["changes"].values()), {0})
        self.assertEqual(second["entities_not_in_this_file"], 0)
        con.close()

    def test_name_change_and_ticker_removal(self):
        def rename(doc):
            doc["formerNames"].insert(0, {"name": doc["name"], "from": "2019-02-08T00:00:00.000Z",
                                          "to": "2026-11-01T00:00:00.000Z"})
            doc["name"] = "TYSON PROTEIN GROUP INC"
            doc["sic"] = "2011"
            return doc

        def drop_ticker(doc):
            doc["tickers"] = doc["tickers"][:1]
            return doc

        with tempfile.TemporaryDirectory() as tmp:
            con = db.create()
            edgar.load(con, PATHS)
            stats = edgar.load(con, rewritten(tmp, {"CIK0000100493.json": rename, "CIK0000072971.json": drop_ticker}))
            tyson = con.execute("SELECT * FROM entity WHERE entity_id=?", (eid(TYSON),)).fetchone()
            self.assertEqual((tyson["legal_name"], tyson["name_norm"], tyson["sic"]),
                             ("TYSON PROTEIN GROUP INC", "TYSON PROTEIN GROUP", "2011"))
            names = {(r["name"], r["name_kind"], r["valid_from"], r["valid_to"]) for r in con.execute(
                "SELECT * FROM entity_name WHERE entity_id=?", (eid(TYSON),))}
            # the old legal name is now a dated former name; its old legal row is gone
            self.assertEqual(names, {("TYSON PROTEIN GROUP INC", "legal", None, None),
                                     ("TYSON FOODS, INC.", "former", "1994-04-15", "2026-11-01")})
            self.assertEqual(stats["fallbacks"]["former_names_merged"], 2)
            tickers = [r[0] for r in con.execute("SELECT value FROM entity_identifier WHERE entity_id=? AND "
                                                 "scheme='ticker'", (eid(WELLS),))]
            self.assertEqual(tickers, ["WFC"])
            ch = stats["changes"]
            self.assertEqual((ch["entities_written"], ch["identifiers_removed"], ch["identifiers_written"]), (1, 7, 0))
            self.assertEqual((ch["names_removed"], ch["names_written"]), (1, 2))
            con.close()

    def test_filer_gone_from_file_is_counted(self):
        def person(doc):
            return {"cik": doc["cik"], "entityType": "other", "name": "SYNTHETIC FIXTURE NOW A PERSON",
                    "insiderTransactionForOwnerExists": 1, "filings": {"recent": {"form": ["4"]}}}

        with tempfile.TemporaryDirectory() as tmp:
            con = db.create()
            edgar.load(con, PATHS)
            stats = edgar.load(con, rewritten(tmp, {"CIK0009990011.json": person}))
            self.assertEqual(stats["entities_not_in_this_file"], 1)
            con.close()

    def test_limit(self):
        con = db.create()
        stats = edgar.load(con, PATHS, limit=3)
        self.assertEqual(stats["filers_read"], 3)               # overflow member (2nd in the zip) not counted
        self.assertEqual(stats["members"]["overflow_skipped"], 1)
        self.assertEqual(stats["entities"], 3)
        self.assertNotIn("entities_not_in_this_file", stats)
        self.assertEqual(counts(con)["entity"], 3)
        con.close()

    def test_fixture_is_small_and_holds_real_samples(self):
        with zipfile.ZipFile(ZIP) as z:
            boeing = json.loads(z.read("CIK0000012927.json"))
        self.assertEqual((boeing["cik"], boeing["name"], boeing["entityType"]), (BOEING, "BOEING CO", "operating"))
        self.assertLess(sum(p.stat().st_size for p in FIX.iterdir()), 50_000)


class EdgarRuleTests(unittest.TestCase):
    def rule(self, forms=(), **doc):
        return edgar.classify(doc, [edgar._base_form(f) for f in forms])[2]

    def test_owner_flag_alone_never_keeps(self):
        self.assertEqual(self.rule(insiderTransactionForOwnerExists=1, name="DOE JANE"), "person_insider_owner")
        self.assertEqual(self.rule(["4", "SCHEDULE 13G/A"], name="DOE JANE"), "person_insider_owner")
        self.assertEqual(self.rule(["13F-HR", "4"], insiderTransactionForOwnerExists=1, name="DOE JANE"),
                         "person_insider_owner")
        self.assertEqual(self.rule(insiderTransactionForOwnerExists=1, name="DOE FAMILY TRUST"),
                         "weak_org_evidence_owner_forms_only")
        self.assertEqual(self.rule(["4"], stateOfIncorporation="DE", name="DOE JANE"),
                         "weak_org_evidence_owner_forms_only")

    def test_strong_evidence_keeps(self):
        for doc in ({"sic": "1000"}, {"ein": "123456789"}, {"tickers": ["X"]}, {"category": "Non-accelerated filer"},
                    {"lei": "SYNTHFIXTURE00000099"}, {"insiderTransactionForIssuerExists": 1},
                    {"entityType": "operating"}):
            self.assertIsNone(self.rule(["4"], insiderTransactionForOwnerExists=1, name="X", **doc), doc)
        self.assertIsNone(self.rule(["10-K/A"], name="DOE JANE"))
        self.assertEqual(self.rule(["4"], ein="000000000", name="DOE JANE"), "person_insider_owner")

    def test_org_name(self):
        self.assertTrue(edgar._org_name("ACME HOLDINGS CO /DE/"))
        self.assertTrue(edgar._org_name("SYNTHETIC FIXTURE CAPITAL PARTNERS L.P."))
        self.assertFalse(edgar._org_name("SMITH JOHN CO-TRUSTEE X"))
        self.assertFalse(edgar._org_name("DOE JANE"))


class EdgarZipReaderTests(unittest.TestCase):
    def test_reader_matches_zipfile(self):
        archive = edgar._Zip(ZIP)
        try:
            got = {name: archive.read(entry) for name, entry in archive}
        finally:
            archive.close()
        with zipfile.ZipFile(ZIP) as z:
            self.assertEqual(got, {i.filename: z.read(i) for i in z.infolist()})

    def test_zip64_archive_with_more_than_65535_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "big.zip"
            with zipfile.ZipFile(path, "w") as z:      # stored members; zipfile switches to ZIP64
                for i in range(65600):
                    z.writestr(f"CIK{i + 1:010d}-submissions-001.json", b"{}")
                with zipfile.ZipFile(ZIP) as src:
                    z.writestr("CIK0000012927.json", src.read("CIK0000012927.json"))
            con = db.create()
            stats = edgar.load(con, {"submissions": path})
            self.assertEqual((stats["members"]["overflow_skipped"], stats["entities"]), (65600, 1))
            con.close()

    def test_corrupt_member_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(ZIP) as src, zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
                z.writestr("CIK0000012927.json", src.read("CIK0000012927.json"))
                z.writestr("CIK0000072971.json", src.read("CIK0000072971.json"))
            data = bytearray(path.read_bytes())
            at = data.index(b'"BOEING CO"')
            data[at + 1:at + 7] = b"BOEINX"            # same length, CRC no longer matches
            path.write_bytes(bytes(data))
            con = db.create()
            stats = edgar.load(con, {"submissions": path})
            self.assertEqual((stats["skipped"]["member_crc_mismatch"], stats["entities"]), (1, 1))
            con.close()

    def test_not_a_zip(self):
        con = db.create()
        with self.assertRaisesRegex(ValueError, "not a zip"):
            edgar.load(con, {"submissions": FIX / "README.md"})
        con.close()


class EdgarFetchTests(unittest.TestCase):
    def test_fetch_requires_contact(self):
        env = {k: v for k, v in os.environ.items() if k != "SEC_CONTACT_EMAIL"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(edgar.http, "download") as dl:
            with self.assertRaisesRegex(RuntimeError, "SEC_CONTACT_EMAIL"):
                edgar.fetch("unused")
            dl.assert_not_called()

    def test_fetch_downloads_the_zip(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"SEC_CONTACT_EMAIL": "contact-from-environment"}), \
                mock.patch.object(edgar.http, "download") as dl:
            paths = edgar.fetch(tmp)
            self.assertEqual(paths, {"submissions": Path(tmp) / "submissions.zip"})
            self.assertEqual(dl.call_args[0], (edgar.URL, Path(tmp) / "submissions.zip"))


class EdgarSummaryTests(unittest.TestCase):
    def test_summary_overlap_counts(self):
        con = db.create()
        gleif.load(con, {"lei2": ROOT / "tests/fixtures/gleif/lei2.csv", "rr": ROOT / "tests/fixtures/gleif/rr.csv"})
        echo.load(con, {"cases": ROOT / "tests/fixtures/echo/case_downloads.zip"})
        edgar.load(con, PATHS)
        summary = build.summarise(con)
        self.assertEqual(summary["sec_lei_in_gleif"], [{"sec_lei_values": 1, "also_in_gleif": 1}])
        overlap = summary["echo_sec_name_overlap"][0]
        self.assertGreater(overlap["party_names"], 0)
        self.assertLessEqual(overlap["names_unique_in_sec"], overlap["names_in_sec"])
        self.assertIn("edgar", build.COLLECTORS)
        con.close()


if __name__ == "__main__":
    unittest.main()
