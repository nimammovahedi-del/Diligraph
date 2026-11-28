import unittest

from entity_fixture import NOW, case, gleif, link, new_db, sec, snapshot

from diligraph import families, resolve  # noqa: E402


def lei(n):
    return f"5493000000000000{n:04d}"


def members(con, family_id):
    return dict(con.execute("SELECT entity_id, depth FROM family_member WHERE family_id = ?", (family_id,)))


def fid(eid):
    return "df_" + eid[3:]


def add_match(con, rid, seq, eid, grade):
    con.execute("INSERT INTO record_match (record_id, party_seq, entity_id, method, grade, confidence, decided_by,"
                " decided_at) VALUES (?,?,?,'name_only',?,0.5,'rule:v1',?)", (rid, seq, eid, grade, NOW))


class FamilyTests(unittest.TestCase):
    def test_direct_parent_chain_gives_one_family_with_depths(self):
        con = new_db()
        a, b, c = (gleif(con, lei(i), f"Chain Co {i}") for i in (1, 2, 3))
        link(con, c, b)
        link(con, b, a)
        stats = families.run(con)
        self.assertEqual(members(con, fid(a)), {a: 0, b: 1, c: 2})
        row = con.execute("SELECT top_entity_id, display_name, slug, tier FROM family").fetchone()
        self.assertEqual(tuple(row), (a, "Chain Co 1", "chain-co-1", "tail"))
        self.assertEqual(stats["families_written"], 1)

    def test_open_ultimate_parent_wins_and_ended_and_successor_links_are_ignored(self):
        con = new_db()
        child, direct, ultimate, old, succ = (gleif(con, lei(i), f"Entity {i}") for i in range(10, 15))
        link(con, child, direct, "direct_parent")
        link(con, child, ultimate, "ultimate_parent")
        link(con, ultimate, old, "direct_parent", start="2001-01-01", end="2010-01-01")   # ended
        link(con, ultimate, succ, "successor_of")                                        # not ownership
        families.run(con)
        self.assertEqual(con.execute("SELECT family_id FROM family_member WHERE entity_id = ?", (child,)).fetchone()[0],
                         fid(ultimate))
        # the direct parent has no parent of its own: a one-member family without matches, so no row
        self.assertIsNone(con.execute("SELECT 1 FROM family_member WHERE entity_id = ?", (direct,)).fetchone())
        self.assertEqual(members(con, fid(ultimate)), {ultimate: 0, child: 1})
        self.assertIsNone(con.execute("SELECT 1 FROM family_member WHERE entity_id = ?", (old,)).fetchone())

    def test_stale_lapsed_links_are_not_followed_but_stay_visible(self):
        # Union Carbide pattern: a lapsed GLEIF record names an unrelated group as direct and
        # ultimate parent; it must not attach the entity (or its records) to that group.
        con = new_db()
        uc, pru_ins, pru = (gleif(con, lei(i), f"Entity {i}") for i in (70, 71, 72))
        link(con, uc, pru, "ultimate_parent", start="2018-06-27", confidence=0.3)
        link(con, uc, pru_ins, "direct_parent", start="2019-08-01", confidence=0.3)
        link(con, pru_ins, pru, "direct_parent", start="2012-01-01")
        own = families.prepare(con)
        self.assertEqual(own.top(uc), uc)
        self.assertEqual(own.top_at(uc, "2019-01-01"), uc)
        self.assertEqual(own.chain(uc), [])
        self.assertEqual(len(own.ignored[uc]), 2)
        self.assertEqual((own.stats["stale_links_ignored"], own.stats["detached_by_stale"]), (2, 1))
        stats = families.run(con, own)
        self.assertEqual(set(members(con, fid(pru))), {pru, pru_ins})
        self.assertEqual(stats["detached_by_stale"], 1)
        # a recently lapsed link (0.7) is still followed
        con2 = new_db()
        a, b = (gleif(con2, lei(i), f"Entity {i}") for i in (73, 74))
        link(con2, a, b, "direct_parent", confidence=0.7)
        self.assertEqual(families.prepare(con2).top(a), b)

    def test_chain_owned_since_and_ultimate_direct_disagreement(self):
        con = new_db()
        child, mid, top, other = (gleif(con, lei(i), f"Entity {i}") for i in (75, 76, 77, 78))
        link(con, child, mid, "direct_parent", start="2010-01-01")
        link(con, mid, top, "direct_parent", start="2026-01-02")
        link(con, child, other, "ultimate_parent", start="2008-01-01", end="2009-12-31")   # ended
        own = families.prepare(con)
        hops = own.chain(child)
        self.assertEqual([(h["kind"], h["child"], h["parent"], h["valid_from"]) for h in hops],
                         [("direct_parent", child, mid, "2010-01-01"), ("direct_parent", mid, top, "2026-01-02")])
        self.assertEqual(own.owned_since(child), "2026-01-02")
        self.assertIsNone(own.owned_since(top))
        self.assertEqual(own.stats["ultimate_direct_disagree"], 0)
        link(con, child, other, "ultimate_parent")                                         # open, disagrees
        own = families.prepare(con)
        self.assertEqual((own.top(child), own.stats["ultimate_direct_disagree"]), (other, 1))

    def test_cycle_is_one_family_with_the_smallest_id_on_top(self):
        con = new_db()
        a, b, c = (gleif(con, lei(i), f"Loop {i}") for i in (20, 21, 22))
        link(con, a, b)
        link(con, b, c)
        link(con, c, a)
        stats = families.run(con)
        top = min(a, b, c)
        self.assertEqual(set(members(con, fid(top))), {a, b, c})
        self.assertEqual(members(con, fid(top))[top], 0)
        self.assertEqual(stats["cycles"], 1)

    def test_chain_deeper_than_twelve_is_cut(self):
        con = new_db()
        ids = [gleif(con, lei(100 + i), f"Deep {i}") for i in range(15)]
        for child, parent in zip(ids[1:], ids[:-1]):
            link(con, child, parent)
        stats = families.run(con)
        fam = members(con, fid(ids[0]))
        self.assertEqual(len(fam), 13)               # top + 12 levels
        self.assertEqual(fam[ids[12]], 12)
        self.assertNotIn(ids[13], fam)
        self.assertEqual(stats["depth_exceeded"], 2)

    def test_singletons_only_written_with_a_match_and_counts_use_a_and_b_once(self):
        con = new_db()
        lone = gleif(con, lei(30), "Lonely Widget Corp")
        gleif(con, lei(31), "Unmatched Corp")
        parent, kid = gleif(con, lei(32), "Big Parent Inc"), gleif(con, lei(33), "Big Kid LLC")
        link(con, kid, parent)
        r1 = case(con, 1, ["BIG PARENT INC", "BIG KID LLC"], amount=1000.0)
        r2 = case(con, 2, ["BIG KID LLC"], amount=50.0)
        r3 = case(con, 3, ["BIG KID LLC"], amount=7.0)
        r4 = case(con, 4, ["LONELY WIDGET"], amount=99.0)
        add_match(con, r1, 0, parent, "A")
        add_match(con, r1, 1, kid, "B")       # same record, same family: counted once
        add_match(con, r2, 0, kid, "B")
        add_match(con, r3, 0, kid, "C")       # C is not counted
        add_match(con, r4, 0, lone, "C")      # but makes the singleton a family
        families.run(con)
        rows = {r[0]: (r[1], r[2]) for r in con.execute("SELECT top_entity_id, record_count, penalty_total_usd FROM family")}
        self.assertEqual(rows, {parent: (2, 1050.0), lone: (0, 0.0)})

    def test_slug_collisions_get_deterministic_suffixes(self):
        con = new_db()
        a1, a2 = gleif(con, lei(40), "Acme Rockets Inc"), gleif(con, lei(41), "ACME ROCKETS, INC")
        b1, b2, b3 = (gleif(con, lei(i), f"Kid {i}") for i in (42, 43, 44))
        link(con, b1, a2)
        link(con, b2, a2)
        link(con, b3, a1)
        families.run(con)
        slugs = dict(con.execute("SELECT top_entity_id, slug FROM family"))
        self.assertEqual(slugs[a2], "acme-rockets-inc")   # more members keeps the base slug
        self.assertEqual(slugs[a1], "acme-rockets-inc-2")

    def test_merged_duplicate_is_not_a_member_but_its_links_count(self):
        con = new_db()
        g = gleif(con, lei(50), "Merged Parent Corp", jurisdiction="US-DE", hq_state="CA")
        s = sec(con, 50, "MERGED PARENT CORP", jurisdiction="US-DE", hq_state="CA")
        kid = gleif(con, lei(51), "Merged Kid Corp")
        link(con, kid, g)
        resolve.run(con)
        families.run(con)
        self.assertEqual(members(con, fid(g)), {g: 0, kid: 1})
        self.assertIsNone(con.execute("SELECT 1 FROM family_member WHERE entity_id = ?", (s,)).fetchone())

    def test_owner_at_event_follows_dated_links(self):
        con = new_db()
        kid, old_parent, new_parent = (gleif(con, lei(i), f"Owner {i}") for i in (60, 61, 62))
        link(con, kid, old_parent, start="2000-01-01", end="2012-12-31")
        link(con, kid, new_parent, start="2013-01-01")
        own = families.prepare(con)
        self.assertEqual(own.top(kid), new_parent)
        self.assertEqual(own.top_at(kid, "2005-05-05"), old_parent)
        self.assertEqual(own.top_at(kid, "2020-01-01"), new_parent)
        self.assertEqual(own.top_at(kid, "1990-01-01"), new_parent)   # no link covers it: current top
        self.assertEqual(own.top_at(kid, None), new_parent)

    def test_rerun_is_identical_and_rank_families(self):
        con = new_db()
        a, b, c, d = (gleif(con, lei(i), f"Rank {i}") for i in (70, 71, 72, 73))
        link(con, b, a)
        link(con, d, c)
        r = case(con, 9, ["RANK 72"], amount=5.0)
        add_match(con, r, 0, c, "A")
        families.run(con)
        before = snapshot(con)
        families.run(con)
        self.assertEqual(snapshot(con), before)
        self.assertEqual(families.rank_families(con, 1), 1)
        self.assertEqual(dict(con.execute("SELECT family_id, tier FROM family")), {fid(a): "tail", fid(c): "page"})


if __name__ == "__main__":
    unittest.main()
