"""rule:v12: an established (non-distinctive) name reaches B only through the family's own name or with a
second signal; the "Marathon Industries under Ford" pattern becomes C."""
import unittest

from entity_fixture import case, gleif, link, new_db
from test_name_pins import listed_record
from test_recall import grades, lei, listed, rows, run, sources

from diligraph import match, site  # noqa: E402


class EstablishedNameSupportTests(unittest.TestCase):
    def setUp(self):
        self.con = new_db()
        self.addCleanup(self.con.close)
        sources(self.con)

    def family(self):
        """A listed family (ticker on the top) with a small subsidiary named like a generic business."""
        con = self.con
        top, _ = listed(con, 912000, "Fordham Motor Company", tick="FMX", state="MI", city="Dearborn")
        small = gleif(con, lei(912), "Marathon Industries, Inc.", jurisdiction="US-CA", hq_state="CA",
                      hq_city="Santa Clarita")
        link(con, small, top)
        named = gleif(con, lei(913), "Fordham Industries LLC", jurisdiction="US-OH", hq_state="OH")
        link(con, named, top)
        return top, small, named

    def test_generic_member_name_is_c_without_support(self):
        top, small, named = self.family()
        r1 = listed_record(self.con, 1, "MARATHON INDUSTRIES", source="nhtsa_recalls")
        r2 = listed_record(self.con, 2, "Fordham Industries", source="nhtsa_recalls")       # named after the family
        r3 = listed_record(self.con, 3, "FORDHAM MOTOR CO", source="nhtsa_recalls")         # the top's own name
        r4 = case(self.con, 4, ["MARATHON INDUSTRIES INC"], [("PLANT", "VALENCIA", "CA", "91355")])  # same state
        _, mstats = run(self.con)
        self.assertEqual(grades(self.con, r1), [(small, "C")])
        ev = rows(self.con, r1)[0][2]
        self.assertIn("is not the family's top and does not carry the family's name", ev)
        self.assertEqual(grades(self.con, r2), [(named, "B")])
        self.assertIn("carried by a member named after the family", rows(self.con, r2)[0][2])
        self.assertEqual(grades(self.con, r3)[0][1], "B")
        self.assertEqual(grades(self.con, r4), [(small, "B")])
        self.assertIn("carried by a member in the state of a site or address in the record (CA)",
                      rows(self.con, r4)[0][2])
        self.assertEqual(mstats["v12_moved_B_to_C_by_source"], {"nhtsa_recalls": 1})
        self.assertEqual(mstats["v12_moved_B_to_C"], 1)
        self.assertEqual(mstats["v12_examples"][0]["key"], "MARATHON INDUSTRIES")
        self.assertEqual(mstats["v12_examples"][0]["family_top"], top)
        self.assertEqual(mstats["v12_support"].get("family_name"), 1)
        self.assertEqual(match.DECIDED_BY, "rule:v12")

    def test_industry_signal_supports_the_member(self):
        _top, small, _named = self.family()
        self.con.execute("UPDATE entity SET sic = '3715' WHERE entity_id = ?", (small,))     # truck trailers
        r = listed_record(self.con, 5, "MARATHON INDUSTRIES", source="nhtsa_recalls")
        run(self.con)
        self.assertEqual(grades(self.con, r), [(small, "B")])
        self.assertIn("industry (SIC 3715) fits the record", rows(self.con, r)[0][2])

    def test_member_heading_its_own_group_is_supported(self):
        _top, small, _named = self.family()
        for i in range(3):
            link(self.con, gleif(self.con, lei(920 + i), f"Marathon Unit {i} LLC", hq_state="TX"), small)
        r = listed_record(self.con, 6, "MARATHON INDUSTRIES", source="nhtsa_recalls")
        run(self.con)
        self.assertEqual(grades(self.con, r), [(small, "B")])
        self.assertIn("heads its own group of 3 companies", rows(self.con, r)[0][2])

    def test_match_why_names_the_member(self):
        ev = ("one candidate family, established name: no other family carries the key 'X', and ticker F; "
              "carried by a member named after the family (FORD MOTOR CO): legal name 'X' of [de_x]")
        self.assertEqual(site.match_why("B", "name_only", ev, member="Ford Credit LLC", is_top=False),
                         "Same name as Ford Credit LLC, a subsidiary; no address to confirm")
        self.assertEqual(site.match_why("B", "name_only", ev, member="Ford Motor Co", is_top=True),
                         "Same name as Ford Motor Co, the parent company; no other company family has it")
        self.assertEqual(site.match_why("B", "name_only", ev), "Same name; no other company family has it")


if __name__ == "__main__":
    unittest.main()
