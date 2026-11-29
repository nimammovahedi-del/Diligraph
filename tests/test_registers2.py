"""CMS providers, FMCSA carriers and Wikidata brand aliases: collectors on fixtures cut from the
samples, the CMS merge rule, and how the matcher treats brand aliases (rule:v8)."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from entity_fixture import case, gleif, new_db, sec

from diligraph import db, http, match, normalize, resolve  # noqa: E402
from diligraph.sources import cms_providers, fmcsa_census, wikidata_brands  # noqa: E402
from test_registers import f5500, grades, irs, run, sources, status, whd  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"
CMS = {"hospitals": FIX / "cms_providers" / "hospitals.csv",
       "nursing_homes_0000": FIX / "cms_providers" / "nursing_homes_0000.json"}
FMCSA = {"page_0000": FIX / "fmcsa_census" / "page_0000.json"}
WIKI = {"a": FIX / "wikidata_brands" / "cik_rows.json", "b": FIX / "wikidata_brands" / "cik_grouped.json"}


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


def ticker(con, eid, value):
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('ticker',?,?,'sec_edgar')",
                (value, eid))


class CmsProvidersTests(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def test_slug_matches_datastore_names(self):
        self.assertEqual(cms_providers.slug("City/Town"), "citytown")
        self.assertEqual(cms_providers.slug("CMS Certification Number (CCN)"), "cms_certification_number_ccn")
        self.assertEqual(cms_providers.slug("ZIP Code"), "zip_code")
        self.assertEqual(cms_providers.slug("Legal Business Name"), "legal_business_name")

    def test_csv_urls_from_index(self):
        index = json.loads((FIX / "cms_providers" / "index.json").read_text())
        urls = cms_providers.csv_urls(index)
        self.assertTrue(urls["xubh-q36u"].endswith("Hospital_General_Information_2.csv"))
        self.assertTrue(urls["4pq5-n9py"].endswith("NH_ProviderInfo_Oct2026.csv"))

    def test_mapping(self):
        stats = cms_providers.load(self.con, CMS)
        self.assertEqual(stats["rows_read"], 17)
        self.assertEqual(stats["entities"], 12)
        self.assertEqual(stats["skipped"]["ccn_malformed"], 1)
        self.assertEqual(stats["skipped"]["duplicate_ccn"], 1)
        e = self.con.execute("SELECT * FROM entity WHERE legal_name = 'ARRINGTON VALLEY HEALTHCARE, INC.'").fetchone()
        self.assertEqual(e["entity_id"], db.stable_id("de", "ccn", "015014"))
        self.assertEqual((e["hq_city"], e["hq_state"], e["hq_postal"], e["entity_kind"], e["status"]),
                         ("BIRMINGHAM", "AL", "35206", "company", "active"))
        names = {(r[0], r[1]) for r in self.con.execute(
            "SELECT name, name_kind FROM entity_name WHERE entity_id = ?", (e["entity_id"],))}
        self.assertEqual(names, {("ARRINGTON VALLEY HEALTHCARE, INC.", "legal"),
                                 ("THE HEALTHCARE CENTER OF EASTVIEW", "trading")})
        ident = self.con.execute("SELECT scheme, value, source_id FROM entity_identifier WHERE entity_id = ?",
                                 (e["entity_id"],)).fetchone()
        self.assertEqual(tuple(ident), ("ccn", "015014", "cms_providers"))
        kinds = dict(self.con.execute("SELECT legal_name, entity_kind FROM entity"))
        self.assertEqual(kinds["MIZELL MEMORIAL HOSPITAL"], "nonprofit")
        self.assertEqual(kinds["NORTH ALABAMA MEDICAL CENTER"], "company")
        self.assertEqual(kinds["ZZTEST VA MEDICAL CENTER"], "government")
        self.assertEqual(kinds["ZZTEST COUNTY NURSING HOME"], "government")

    def test_persons_are_never_stored(self):
        stats = cms_providers.load(self.con, CMS)
        self.assertEqual(stats["skipped"]["operator_not_an_organisation"], 1)    # legal name MARY JONES
        self.assertEqual(stats["skipped"]["trading_name_not_an_organisation"], 1)  # provider name JOHN SMITH
        text = everything(self.con)
        for person in ("MARY JONES", "JOHN SMITH", "JAMES WILSON", "ZZTEST MEADOWS", "DEARMAN"):
            self.assertNotIn(person, text)
        self.assertNotIn("ROSS CLARK", text)                                     # streets are not stored

    def test_rerun_changes_nothing(self):
        cms_providers.load(self.con, CMS)
        again = cms_providers.load(self.con, CMS)
        self.assertEqual(set(again["changes"].values()), {0})
        self.assertEqual(again["entities_not_in_this_file"], 0)

    def test_missing_columns_raise(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        bad = tmp / "hospitals.csv"
        bad.write_text("Facility ID,Facility Name\n010001,X HOSPITAL\n")
        with self.assertRaises(ValueError):
            cms_providers.load(self.con, {"hospitals": bad})

    def test_fetch_uses_index_csv_urls(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        index = (FIX / "cms_providers" / "index.json").read_bytes()
        got = []
        with mock.patch.object(http, "fetch", return_value=http.Response("u", 200, {}, index)), \
                mock.patch.object(http, "download", side_effect=lambda url, dest, **kw: got.append(url)):
            paths = cms_providers.fetch(tmp)
        self.assertEqual(sorted(paths), ["hospitals", "nursing_homes"])
        self.assertTrue(all(u.endswith(".csv") for u in got))
        self.assertFalse(any("Ownership" in u for u in got))                    # owners are never fetched


class FmcsaCensusTests(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def test_floor_and_mapping(self):
        stats = fmcsa_census.load(self.con, FMCSA)
        self.assertEqual(stats["rows_read"], 30)
        names = dict(self.con.execute("SELECT legal_name, entity_id FROM entity"))
        self.assertEqual(set(names), {"BROOKS TRACTOR INC", "WEL COMPANIES INC", "ZZTEST FREIGHT LINES LLC",
                                      "ZZTEST EXPRESS INC"})
        self.assertEqual(names["WEL COMPANIES INC"], db.stable_id("de", "usdot", "166046"))
        self.assertEqual(stats["skipped"]["duplicate_dot_number"], 1)
        self.assertGreater(stats["skipped"]["below_fleet_floor"] + stats["skipped"]["not_active"], 15)
        e = self.con.execute("SELECT * FROM entity WHERE legal_name = 'WEL COMPANIES INC'").fetchone()
        self.assertEqual((e["hq_city"], e["hq_state"], e["hq_postal"]), ("DE PERE", "WI", "54115"))
        trading = [r[0] for r in self.con.execute("SELECT name FROM entity_name WHERE name_kind = 'trading'")]
        self.assertEqual(trading, ["ZZTEST LOGISTICS"])

    def test_persons_are_never_stored(self):
        stats = fmcsa_census.load(self.con, FMCSA)
        self.assertEqual(stats["skipped"]["first_name_without_legal_form"], 1)   # JOHN SMITH TRUCKING
        self.assertEqual(stats["skipped"]["person_business_type"], 1)
        self.assertEqual(stats["skipped"]["dba_not_an_organisation"], 1)        # DBA MARY JONES
        text = everything(self.con)
        for person in ("JOHN SMITH", "MARY JONES", "ZZTEST HAULING"):
            self.assertNotIn(person, text)

    def test_query_casts_power_units_and_selects_no_personal_columns(self):
        url = fmcsa_census.page_url(0)
        self.assertIn("power_units%3A%3Anumber", url)
        for col in ("company_officer", "phone", "email", "fax", "dun_bradstreet"):
            self.assertNotIn(col, fmcsa_census.SELECT)

    def test_incomplete_fetch_counts_nothing_as_gone(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        meta = tmp / "meta.json"
        meta.write_text(json.dumps({"complete": False}))
        stats = fmcsa_census.load(self.con, {**FMCSA, "meta": meta})
        self.assertFalse(stats["complete"])
        self.assertNotIn("entities_not_in_this_file", stats)
        again = fmcsa_census.load(self.con, FMCSA)
        self.assertEqual(set(again["changes"].values()), {0})


class WikidataBrandsTests(unittest.TestCase):
    def setUp(self):
        con = self.con = new_db()
        self.addCleanup(con.close)
        self.walmart = sec(con, 104169, "Walmart Inc.", formers=(("WAL MART STORES INC", "1990-01-01", "2018-02-01"),))
        ticker(con, self.walmart, "WMT")
        self.lowes = sec(con, 60667, "LOWES COMPANIES INC")
        ticker(con, self.lowes, "LOW")
        self.target = sec(con, 27419, "TARGET CORP")
        ticker(con, self.target, "TGT")
        self.delta = sec(con, 27904, "DELTA AIR LINES, INC.")
        ticker(con, self.delta, "DAL")
        self.dupont = sec(con, 1666700, "DuPont de Nemours, Inc.")
        ticker(con, self.dupont, "DD")
        self.eid = sec(con, 30554, "E. I. du Pont de Nemours and Company", hq_state="DE", hq_city="Wilmington")
        self.emerson = sec(con, 32604, "EMERSON ELECTRIC CO")
        ticker(con, self.emerson, "EMR")
        self.prud = sec(con, 1116578, "PRUDENTIAL PLC")
        self.citi = sec(con, 831001, "CITIGROUP INC")
        ticker(con, self.citi, "C")
        self.alibaba = sec(con, 1577552, "Alibaba Group Holding Ltd")
        ticker(con, self.alibaba, "BABA")

    def names(self, eid):
        return {r[0] for r in self.con.execute(
            "SELECT name FROM entity_name WHERE entity_id = ? AND source_id = 'wikidata_brands'", (eid,))}

    def test_strict_screening(self):
        stats = wikidata_brands.load(self.con, WIKI)
        self.assertEqual(self.names(self.lowes), {"Lowe's", "Lowe's Home Improvement"})
        self.assertEqual(self.names(self.target), {"Target Store"})        # "Target" generic, "Tar-zhay" unrelated
        self.assertEqual(self.names(self.delta), set())                    # "DAL" ticker, "Delta" generic
        self.assertEqual(self.names(self.emerson), {"Emerson"})            # EMR/EMRSN tickers, legal forms dropped
        self.assertNotIn("E.I. DuPont de Nemours Company", self.names(self.dupont))   # legal name of another filer
        self.assertNotIn("DowDuPont", self.names(self.dupont))
        self.assertEqual(self.names(self.prud), set())                     # item with two CIKs
        self.assertEqual(self.names(self.walmart), {"Wall-Mart"})          # "Wal-Mart Stores, Inc." legal form
        self.assertEqual(self.names(self.alibaba), {"Alibaba"})            # ".com" and "(Cayman Islands)" dropped
        sk = stats["skipped"]
        for reason in ("ticker_symbol", "ends_in_legal_form", "generic_single_word", "unrelated_to_own_names",
                       "shared_by_several_ciks", "qualifier_in_parentheses", "web_address", "label_is_an_item_id",
                       "already_a_name"):
            self.assertGreater(sk.get(reason, 0), 0, reason)
        self.assertGreater(stats["counts"]["cik_not_in_edgar"], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM entity").fetchone()[0], 10)   # no entity created
        rows = self.con.execute("SELECT DISTINCT name_kind FROM entity_name WHERE source_id = 'wikidata_brands'")
        self.assertEqual([r[0] for r in rows], ["trading"])

    def test_rerun_and_removal(self):
        wikidata_brands.load(self.con, WIKI)
        again = wikidata_brands.load(self.con, WIKI)
        self.assertEqual(again["changes"], {"names_removed": 0, "names_written": 0})
        only = wikidata_brands.load(self.con, {"b": WIKI["b"]})            # Citigroup row no longer given
        self.assertGreater(only["changes"]["names_removed"], 0)
        self.assertEqual(self.names(self.citi), set())

    def test_no_sec_entities_changes_nothing(self):
        wikidata_brands.load(self.con, WIKI)
        before = self.con.execute("SELECT count(*) FROM entity_name WHERE source_id = 'wikidata_brands'").fetchone()[0]
        empty = db.create()
        self.addCleanup(empty.close)
        with self.assertRaises(RuntimeError):
            wikidata_brands.load(empty, WIKI)
        self.assertGreater(before, 0)

    def test_fetch_pages_by_cik_range_with_generic_user_agent(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        body = WIKI["b"].read_bytes()
        calls = []

        def fake(url, **kw):
            calls.append((url, kw["headers"]["User-Agent"]))
            if len(calls) == 1:
                return http.Response(url, 500, {}, b"timeout")              # first range times out: split
            return http.Response(url, 200, {}, body)

        with mock.patch.object(http, "fetch", side_effect=fake), mock.patch.object(wikidata_brands.time, "sleep"), \
                mock.patch.object(wikidata_brands, "MIN_ROWS", 1):
            paths = wikidata_brands.fetch(tmp)
        self.assertEqual(len(calls), len(wikidata_brands.CIK_RANGES) + 2)
        self.assertEqual(len(paths), len(wikidata_brands.CIK_RANGES) + 1)
        self.assertLessEqual(len(calls), wikidata_brands.MAX_REQUESTS)
        self.assertTrue(all("@" not in ua and ua.startswith("Diligentic") for _u, ua in calls))

    def test_request_cap(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(http, "fetch", return_value=http.Response("u", 500, {}, b"")), \
                mock.patch.object(wikidata_brands.time, "sleep"), self.assertRaises(RuntimeError):
            wikidata_brands.fetch(tmp)


def alias(con, eid, text):
    con.execute("INSERT INTO entity_name (entity_id, name, name_norm, name_kind, source_id) VALUES (?,?,?,?,?)",
                (eid, text, normalize.name_key(text), "trading", "wikidata_brands"))


class BrandAliasMatchTests(unittest.TestCase):
    def setUp(self):
        con = self.con = new_db()
        self.addCleanup(con.close)
        sources(con)
        for s in ("wikidata_brands", "cms_providers"):
            con.execute("INSERT INTO source (source_id, name, publisher, home_url, licence, access, refresh_cadence)"
                        " VALUES (?,?,?,?,?,?,?)", (s, s, "p", "https://example.org", "cc0", "api", "weekly"))
        self.lowes = sec(con, 60667, "LOWES COMPANIES INC", hq_state="NC", hq_city="Mooresville")
        ticker(con, self.lowes, "LOW")
        alias(con, self.lowes, "Lowe's Home Improvement")
        alias(con, self.lowes, "Lowe's")
        self.unlisted = sec(con, 7001, "Quorvane Holdings Inc")
        alias(con, self.unlisted, "Quorvane Brands")
        self.dupont = sec(con, 1666700, "DuPont de Nemours, Inc.")
        ticker(con, self.dupont, "DD")
        alias(con, self.dupont, "E I DuPont de Nemours")            # another filer's name, spelled together
        self.eid = sec(con, 30554, "E. I. du Pont de Nemours and Company", hq_state="DE", hq_city="Wilmington")
        self.acme_sec = sec(con, 7002, "Brightwell Outfitters Corp", hq_state="OH", hq_city="Akron")
        ticker(con, self.acme_sec, "BWO")
        alias(con, self.acme_sec, "Brightwell Outdoor Gear")
        self.acme_small = gleif(con, "549300000000000099" + "01", "Brightwell Outdoor Gear LLC", hq_state="OR",
                                hq_city="Bend", jurisdiction="US-OR")

    def test_alias_grades(self):
        con = self.con
        r_full = case(con, 1, ["LOWE'S HOME IMPROVEMENT"])
        r_short = case(con, 2, ["LOWES"])
        r_unlisted = case(con, 3, ["QUORVANE BRANDS"])
        r_eid = case(con, 4, ["E. I. DU PONT DE NEMOURS & CO"])
        r_eid2 = case(con, 5, ["E I DUPONT DE NEMOURS"])
        r_shared = case(con, 6, ["BRIGHTWELL OUTDOOR GEAR LLC"])
        _, mstats = run(con)
        self.assertEqual(grades(con, r_full), [(self.lowes, "B")])          # 2+ significant words, unique, ticker
        self.assertEqual(grades(con, r_short), [(self.lowes, "C")])         # single word: never better than C
        self.assertEqual(grades(con, r_unlisted), [])                       # no ticker: alias ignored
        self.assertEqual(grades(con, r_eid), [(self.eid, "B")])             # the other filer keeps its match
        # the alias collides once spaces go and is dropped; (rule:v9) the spacing fallback then finds
        # the one family whose name is the party's once spaces are removed
        self.assertEqual(grades(con, r_eid2), [(self.eid, "B")])
        ev = con.execute("SELECT evidence FROM record_match WHERE record_id = ?", (r_eid2,)).fetchone()[0]
        self.assertTrue(ev.startswith("matched ignoring spacing; "), ev)
        self.assertNotIn("Wikidata", ev)
        # the alias key equals another entity's legal key: the alias is dropped, the other
        # entity's match is as it would be without the alias
        self.assertEqual(grades(con, r_shared), [(self.acme_small, "B")])
        ev = con.execute("SELECT evidence FROM record_match WHERE record_id = ?", (r_full,)).fetchone()[0]
        self.assertIn("via Wikidata brand alias", ev)
        ba = mstats["brand_aliases"]
        self.assertEqual(ba["kept"], 2)
        self.assertEqual(ba["dropped:no_ticker"], 1)
        self.assertEqual(ba["dropped:key_on_another_entity"], 2)
        self.assertEqual(match.DECIDED_BY, "rule:v11")

    def test_alias_never_in_weak_pass(self):
        con = self.con
        r = case(con, 7, ["LOWES HOME IMPROVEMENT HOLDINGS"])               # loose key = the alias key
        run(con)
        self.assertEqual(grades(con, r), [])


def cms(con, ccn, legal, *, kind="company", hq_state=None, hq_city=None, names=()):
    from test_registers import _register
    return _register(con, "cms_providers", "ccn", ccn, legal, [("ccn", ccn, None)], kind=kind, hq_state=hq_state,
                     hq_city=hq_city, names=names)


class CmsResolveTests(unittest.TestCase):
    def setUp(self):
        con = self.con = new_db()
        self.addCleanup(con.close)
        sources(con)
        con.execute("INSERT INTO source (source_id, name, publisher, home_url, licence, access, refresh_cadence)"
                    " VALUES ('cms_providers','c','p','https://example.gov','pd','bulk','monthly')")
        self.mercy_irs = irs(con, "010000001", "MERCY VALLEY HOSPITAL", hq_state="ME", hq_city="BATH")
        self.mercy_cms = cms(con, "200001", "MERCY VALLEY HOSPITAL", kind="nonprofit", hq_state="ME", hq_city="BATH")
        self.pine_cms = cms(con, "200002", "PINE RIDGE CARE CENTER LLC", hq_state="ME", hq_city="AUGUSTA")
        self.pine_5500 = f5500(con, "010000002", "PINE RIDGE CARE CENTER LLC", hq_state="ME", hq_city="PORTLAND")
        # a hospital and its nursing unit under one legal name: both pick the same target
        self.oak_irs = irs(con, "010000003", "OAK HARBOR MEDICAL CENTER", hq_state="WA", hq_city="OAK HARBOR")
        self.oak_h = cms(con, "500001", "OAK HARBOR MEDICAL CENTER", hq_state="WA", hq_city="OAK HARBOR")
        self.oak_snf = cms(con, "505001", "OAK HARBOR MEDICAL CENTER", hq_state="WA", hq_city="OAK HARBOR")
        # same name and place on two unrelated register entities: several targets
        self.elm_irs = irs(con, "010000004", "ELM STREET HEALTH SERVICES INC", hq_state="OH", hq_city="DAYTON")
        self.elm_5500 = f5500(con, "010000005", "ELM STREET HEALTH SERVICES INC", hq_state="OH", hq_city="DAYTON")
        self.elm_cms = cms(con, "360001", "ELM STREET HEALTH SERVICES INC", hq_state="OH", hq_city="DAYTON")
        self.form_cms = cms(con, "360002", "BIRCHWOOD NURSING CENTER INC", hq_state="OH", hq_city="TOLEDO")
        self.form_sec = sec(con, 901, "Birchwood Nursing Center LLC", hq_state="OH", hq_city="Toledo")

    def test_cms_merges(self):
        rstats = resolve.run(self.con)
        con = self.con
        self.assertEqual(status(con, self.mercy_cms), ("merged", self.mercy_irs))
        self.assertEqual(status(con, self.pine_cms), ("active", None))           # same name, other city
        self.assertEqual(status(con, self.oak_h), ("active", None))
        self.assertEqual(status(con, self.oak_snf), ("active", None))
        self.assertEqual(status(con, self.elm_cms), ("active", None))
        self.assertEqual(status(con, self.form_cms), ("active", None))           # INC vs LLC
        self.assertEqual(rstats["merges_by_rule"].get("cms_name_place"), 1)
        nm = rstats["register_not_merged"]
        self.assertEqual(nm["cms_namesakes_elsewhere"], 1)
        self.assertEqual(nm["cms_target_paired_twice"], 2)
        self.assertEqual(nm["cms_several_targets"], 1)
        self.assertEqual(nm["cms_namesake_contradicted"], 1)
        again = resolve.run(con)
        self.assertEqual(again["changes"], {"unmerged": 0, "merged_new_or_moved": 0})

    def test_cms_register_namesake_is_held_by_v7_rules(self):
        con = self.con
        r_pine = whd(con, 50, "PINE RIDGE CARE CENTER LLC", "AUGUSTA", "ME")
        r_oak = whd(con, 51, "OAK HARBOR MEDICAL CENTER", "SEATTLE", "WA")
        run(con)
        self.assertEqual(grades(con, r_pine), [(self.pine_cms, "A")])            # corroborated one, other elsewhere
        # the same-place CMS units are folded into the exempt organisation (rule:v7), which is then
        # the one candidate family: B, as for the registers before
        rows = con.execute("SELECT entity_id, grade, evidence FROM record_match WHERE record_id = ?",
                           (r_oak,)).fetchall()
        self.assertEqual([(r[0], r[1]) for r in rows], [(self.oak_irs, "B")])
        self.assertIn("2 same-named register entries at the same HQ treated as duplicates", rows[0][2])


class BuildRegistrationTests2(unittest.TestCase):
    def test_new_collectors_are_optional_registers_after_edgar(self):
        from diligraph import build
        order = list(build.COLLECTORS)
        for name in ("cms_providers", "fmcsa_census", "wikidata_brands"):
            self.assertIn(name, build.REGISTER_COLLECTORS)
            self.assertIn(name, build.OPTIONAL_COLLECTORS)
            self.assertGreater(order.index(name), order.index("edgar"))
        self.assertGreater(order.index("wikidata_brands"), order.index("fdic"))
        self.assertLessEqual({"cms_providers", "fmcsa_census"}, match.REGISTER_SOURCES)
        self.assertLessEqual({"cms_providers", "fmcsa_census"}, set(resolve.REGISTER_SOURCES))


if __name__ == "__main__":
    unittest.main()
