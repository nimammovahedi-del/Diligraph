"""rule:v11 curated name pins (curated/name_pins.json), and the Postal Service / placeholder skips."""
import json
import re
import unittest
from pathlib import Path

from entity_fixture import NOW, case, gleif, new_db, sec
from test_recall import fmcsa, lei, rows, sources

from diligraph import families, match, normalize, resolve  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "name_pins" / "hidden-names_2026-11-29_trimmed.json"


def run(con, pins):
    resolve.run(con)
    own = families.prepare(con)
    stats = match.run(con, own, pins=pins)
    families.run(con, own)
    return stats


def pin(key, ident, note="test pin", **dates):
    return dict({"key": key, "id": ident, "name": "-", "note": note}, **dates)


def listed_record(con, n, party, *, source="fastdol_cross_agency", event_date="2020-01-01", city=None, state=None):
    """A one-party record of another source (the compiled employer list by default)."""
    con.execute("INSERT OR IGNORE INTO source (source_id, name, publisher, home_url, licence, access,"
                " refresh_cadence) VALUES (?,?,?,?,?,?,?)", (source, source, "p", "https://example.gov", "pd", "bulk",
                                                            "daily"))
    rid = f"{source}:{n}"
    con.execute("INSERT INTO record (record_id, source_id, native_id, record_type, title, event_date, name_as_written,"
                " official_url, first_seen_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (rid, source, str(n), "enforcement", party, event_date, party, "https://example.gov/x", NOW, NOW))
    con.execute("INSERT INTO record_party (record_id, party_seq, role, name_as_written, name_norm, addr_city,"
                " addr_state) VALUES (?,0,'respondent',?,?,?,?)", (rid, party, normalize.name_key(party), city, state))
    return rid


def method_conf(con, rid):
    return [tuple(r) for r in con.execute(
        "SELECT entity_id, grade, method, confidence, decided_by FROM record_match WHERE record_id = ?", (rid,))]


class PinTests(unittest.TestCase):
    def setUp(self):
        self.con = new_db()
        self.addCleanup(self.con.close)
        sources(self.con)

    def namesakes(self):
        """Two unrelated US filers named 'Orvell Tooling Inc': the normal rules give C for each."""
        a = gleif(self.con, lei(1), "Orvell Tooling Inc", jurisdiction="US-OH", hq_state="OH", hq_city="Akron")
        b = gleif(self.con, lei(2), "Orvell Tooling Inc", jurisdiction="US-TX", hq_state="TX", hq_city="Waco")
        return a, b

    def test_pin_picks_one_of_several_candidates(self):
        con = self.con
        a, b = self.namesakes()
        r = case(con, 1, ["ORVELL TOOLING INC"])
        r0 = case(con, 2, ["ORVELL TOOLING INC"])
        stats = run(con, [])
        self.assertEqual({g for _e, g, _v in rows(con, r0)}, {"C"})
        stats = run(con, [pin("ORVELL TOOLING", f"lei:{lei(2)}", "Orvell Tooling of Waco.")])
        (eid, grade, ev), = rows(con, r)
        self.assertEqual((eid, grade), (b, "B"))
        self.assertTrue(ev.startswith("curated name pin: Orvell Tooling of Waco."))
        self.assertIn(f"lei:{lei(2)}", ev)
        self.assertEqual(method_conf(con, r), [(b, "B", "name_only", 0.75, "rule:v12")])
        self.assertEqual(stats["pins_applied"], {"ORVELL TOOLING": 2})
        self.assertEqual(stats["party_outcomes"]["B:name_pin"], 2)
        self.assertNotIn("C:several_families", stats["party_outcomes"])
        self.assertEqual(stats["pins_unresolved"], {"count": 0, "keys": {}})
        self.assertIsNotNone(a)

    def test_pin_works_as_an_alias_for_a_name_with_no_candidate(self):
        con = self.con
        dp = sec(con, 30554, "EIDP, INC.", jurisdiction="US-DE", hq_state="DE")
        r = case(con, 3, ["QX DUPONT DE NEMOURS AND COMPANY, INC."])
        stats = run(con, [pin("QX DUPONT DE NEMOURS", "cik:0000030554")])
        self.assertEqual(stats["parties_with_no_candidate"], 0)
        self.assertEqual(method_conf(con, r), [(dp, "B", "name_only", 0.75, "rule:v12")])

    def test_pin_follows_a_merge_to_the_surviving_entity(self):
        con = self.con
        g = gleif(con, lei(4), "Pellam Rail Company", jurisdiction="US-DE", hq_state="NE", hq_city="Omaha")
        s = sec(con, 92259, "PELLAM RAIL CO/DE", lei=lei(4), jurisdiction="US-DE", hq_state="NE", hq_city="OMAHA")
        r = case(con, 5, ["Pellam Railroad Inc"])
        run(con, [pin("PELLAM RAILROAD", "cik:0000092259")])
        self.assertEqual(con.execute("SELECT canon_id FROM entity_canon WHERE entity_id = ?", (s,)).fetchone()[0], g)
        self.assertEqual([(e, gr) for e, gr, _v in rows(con, r)], [(g, "B")])

    def test_date_window(self):
        con = self.con
        a, b = self.namesakes()
        before = case(con, 6, ["ORVELL TOOLING INC"], event_date="2010-05-01")
        edge = case(con, 7, ["ORVELL TOOLING INC"], event_date="2016-10-31")
        after = case(con, 8, ["ORVELL TOOLING INC"], event_date="2018-01-01")
        undated = case(con, 9, ["ORVELL TOOLING INC"], event_date=None)
        run(con, [pin("ORVELL TOOLING", f"lei:{lei(1)}", to="2016-10-31")])
        self.assertEqual([(e, g) for e, g, _v in rows(con, before)], [(a, "B")])
        self.assertEqual([(e, g) for e, g, _v in rows(con, edge)], [(a, "B")])
        self.assertEqual({g for _e, g, _v in rows(con, after)}, {"C"})
        self.assertEqual({g for _e, g, _v in rows(con, undated)}, {"C"})      # dated pin: undated records keep the rules
        run(con, [pin("ORVELL TOOLING", f"lei:{lei(1)}", **{"from": "2011-01-01"})])
        self.assertEqual({g for _e, g, _v in rows(con, before)}, {"C"})
        self.assertEqual([(e, g) for e, g, _v in rows(con, after)], [(a, "B")])
        run(con, [pin("ORVELL TOOLING", f"lei:{lei(1)}")])                    # no dates: undated too
        self.assertEqual([(e, g) for e, g, _v in rows(con, undated)], [(a, "B")])
        self.assertIsNotNone(b)

    def test_pin_applies_helper(self):
        p = {"from": "2000-01-01", "to": "2000-12-31"}
        self.assertTrue(match.pin_applies(p, "2000-01-01"))
        self.assertTrue(match.pin_applies(p, "2000-12-31T10:00:00"))
        self.assertFalse(match.pin_applies(p, "2001-01-01"))
        self.assertFalse(match.pin_applies(p, None))
        self.assertTrue(match.pin_applies({}, None))

    def test_compiled_employer_list_stays_capped(self):
        con = self.con
        a, _b = self.namesakes()
        r = listed_record(con, 1, "ORVELL TOOLING INC")
        stats = run(con, [pin("ORVELL TOOLING", f"lei:{lei(1)}")])
        (eid, grade, ev), = rows(con, r)
        self.assertEqual((eid, grade), (a, "C"))
        self.assertTrue(ev.startswith("[compiled employer list: name-only match held as possible] curated name pin:"))
        self.assertEqual(stats["pins_applied"], {})
        self.assertEqual(stats["pins_held_by_compiled_list"], {"ORVELL TOOLING": 1})
        self.assertEqual(method_conf(con, r)[0][3], 0.5)

    def test_address_corroborating_another_entity_wins(self):
        con = self.con
        a = gleif(con, lei(1), "Orvell Tooling Inc", jurisdiction="US-OH", hq_state="OH", hq_city="Akron")
        carrier = fmcsa(con, 502, "ORVELL TOOLING INC", hq_state="TX", hq_city="WACO")
        b = gleif(con, lei(2), "Orvell Tooling Texas Inc", jurisdiction="US-TX", hq_state="TX", hq_city="Waco")
        r = case(con, 10, ["ORVELL TOOLING INC"], [("ORVELL AKRON PLANT", "AKRON", "OH", "44301")])
        plain = case(con, 11, ["ORVELL TOOLING INC"])
        stats = run(con, [pin("ORVELL TOOLING", f"lei:{lei(2)}")])
        self.assertNotIn(carrier, [e for e, _g, _v in rows(con, r) + rows(con, plain)])
        self.assertEqual([(e, g) for e, g, _v in rows(con, r)], [(a, "A")])     # the normal result stands
        self.assertEqual([(e, g) for e, g, _v in rows(con, plain)], [(b, "B")])
        self.assertEqual(stats["pins_yielded_to_corroborated"], {"ORVELL TOOLING": 1})
        self.assertEqual(stats["party_outcomes"]["A:several_families_one_corroborated"], 1)

    def test_unresolved_or_inactive_identifier_does_nothing(self):
        con = self.con
        self.namesakes()
        gone = gleif(con, lei(9), "Dormant Tooling Inc", jurisdiction="US-OH", hq_state="OH", status="inactive")
        r = case(con, 12, ["ORVELL TOOLING INC"])
        r2 = case(con, 13, ["DORMANT TOOLING INC"])
        stats = run(con, [pin("ORVELL TOOLING", "lei:5493000000000000XXXX"),
                          pin("DORMANT TOOLING", f"lei:{lei(9)}"),
                          pin("NOT IN ANY RECORD", "cik:0000000001")])
        self.assertEqual({g for _e, g, _v in rows(con, r)}, {"C"})
        (e2, g2, ev2), = rows(con, r2)
        self.assertEqual((e2, g2), (gone, "B"))                                # the normal rules, not the pin
        self.assertFalse(ev2.startswith("curated name pin"))
        self.assertEqual(stats["pins_unresolved"], {"count": 3, "keys": {
            "DORMANT TOOLING": f"lei:{lei(9)}", "NOT IN ANY RECORD": "cik:0000000001",
            "ORVELL TOOLING": "lei:5493000000000000XXXX"}})
        self.assertEqual(stats["pins_applied"], {})

    def test_bad_pins_are_refused(self):
        with self.assertRaises(ValueError):
            match.index_pins([pin("A B", "lei:1"), pin("A B", "lei:2")])
        with self.assertRaises(ValueError):
            match.index_pins([pin("A B", "de_abc123")])
        with self.assertRaises(ValueError):
            match.index_pins([pin("A B", "ein:123")])

    def test_pin_does_not_override_a_skip(self):
        con = self.con
        fm = fmcsa(con, 501, "USPS LOGISTICS LLC", hq_state="TN")
        r = case(con, 14, ["USPS"])
        stats = run(con, [pin("USPS", "lei:5493000000000000XXXX")])
        self.assertEqual(rows(con, r), [])
        self.assertEqual(stats["skipped_detail"].get("government:federal_agency"), 1)
        self.assertIsNotNone(fm)


class SkipTests(unittest.TestCase):
    def test_postal_service_spellings_are_government(self):
        for name in ("US. POSTAL SERVICE", "United States Postal service", "USPS (United States Postal Service)",
                     "U.S POSTAL SERVICE", "USPS"):
            key = match.match_key(name)
            self.assertEqual(match.skip_reason(name, key), "government", name)
        self.assertIsNone(match.government_reason("USPS LOGISTICS LLC"))

    def test_name_not_available_is_a_placeholder(self):
        for name in ("Legal Business Name Not Available", "NAME NOT AVAILABLE"):
            self.assertEqual(match.skip_reason(name, match.match_key(name)), "placeholder")


class PinFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(match.PINS_PATH, encoding="utf-8") as fh:
            cls.pins = json.load(fh)
        with open(FIXTURE, encoding="utf-8") as fh:
            cls.evidence = json.load(fh)["names"]

    def test_well_formed_with_unique_keys(self):
        self.assertIsInstance(self.pins, list)
        self.assertTrue(self.pins)
        keys = [p["key"] for p in self.pins]
        self.assertEqual(len(keys), len(set(keys)))
        allowed = {"key", "id", "name", "note", "from", "to"}
        for p in self.pins:
            self.assertLessEqual(set(p), allowed, p)
            for field in ("key", "id", "name", "note"):
                self.assertTrue(isinstance(p.get(field), str) and p[field].strip(), (p, field))
            self.assertEqual(p["key"], normalize.name_key(p["key"]), p)       # a match key, as written
            self.assertRegex(p["id"], r"^(lei:[A-Z0-9]{18}[0-9]{2}|cik:[0-9]{10})$")
            for d in ("from", "to"):
                if d in p:
                    self.assertRegex(p[d], r"^\d{4}-\d{2}-\d{2}$")
            if "from" in p and "to" in p:
                self.assertLessEqual(p["from"], p["to"])
        self.assertEqual(len(match.index_pins(self.pins)), len(self.pins))

    def test_every_id_comes_from_the_evidence(self):
        carried: dict[str, set] = {}
        for n in self.evidence:
            for line in n["entities"]:
                parts = [x.strip() for x in line.split("|")]
                for ident in parts[6].split(","):
                    carried.setdefault(ident, set()).add(parts[1])
        evidence_keys = {n["key"] for n in self.evidence}
        for p in self.pins:
            self.assertIn(p["id"], carried, p)
            self.assertIn(p["name"], carried[p["id"]], p)
            self.assertIn(p["key"], evidence_keys, p)

    def test_no_internal_ids_and_no_v10_dated_keys(self):
        text = Path(match.PINS_PATH).read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\bd[ef]_[a-z0-9]{10}\b", text))
        keys = {p["key"] for p in self.pins}
        self.assertFalse(keys & {"GENERAL MOTORS", "MONSANTO", "SUBWAY", "MCDONALDS", "COOK"})


if __name__ == "__main__":
    unittest.main()
