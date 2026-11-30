import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from entity_fixture import NOW, case, gleif, link, new_db, sec

from diligraph import export, families, match  # noqa: E402

HOSTILE = "<script>alert(\"x\")</script> & 'Quote' / Ünïcode Co"


def lei(n):
    return f"5493000000000000{n:04d}"


def add_match(con, rid, seq, eid, grade, evidence="one candidate family, distinctive name (X Y)", method="name_only"):
    con.execute("INSERT INTO record_match (record_id, party_seq, entity_id, method, grade, confidence, decided_by,"
                " decided_at, evidence) VALUES (?,?,?,?,?,?,'rule:v4',?,?)",
                (rid, seq, eid, method, grade, {"A": 0.9, "B": 0.8, "C": 0.4}[grade], NOW, evidence))


def fixture():
    """Three families with A/B records (big, hostile, mid), one with only a C match, and
    an unmatched pair (a family without matches, never exported)."""
    con = new_db()
    big = sec(con, 1, "Big Parent Inc", hq_city="Houston", hq_state="TX",
              formers=[("Old Big Oil Corp", "1990-01-01", "2005-01-01")])
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES "
                "('ein', '12-3456789', ?, 'sec_edgar'), ('ticker', 'BIGP', ?, 'sec_edgar')", (big, big))
    kid = gleif(con, lei(1), "Big Kid Chemicals LLC", hq_city="Baton Rouge", hq_state="LA")
    link(con, kid, big, start="2016-01-01")
    hostile = gleif(con, lei(2), HOSTILE, hq_state="NY")
    mid = gleif(con, lei(3), "Middling Widgets Corp", hq_state="OH")
    conly = gleif(con, lei(4), "Possibly Maybe Corp", hq_state="CA")
    lone_p, lone_k = gleif(con, lei(5), "Quiet Parent"), gleif(con, lei(6), "Quiet Kid")
    link(con, lone_k, lone_p)

    r = case(con, 1, ["BIG PARENT INC"], [("PLANT", "Houston", "TX", "77001")], event_date="2020-01-01", amount=1000.0)
    add_match(con, r, 0, big, "A", "one candidate family, corroborated: legal name", "name_address")
    r = case(con, 2, ["BIG PARENT INC"], event_date="2019-05-01", amount=50.5)
    add_match(con, r, 0, big, "B")
    # kid record from before the 2016 link: predates recorded ownership
    r = case(con, 3, ["BIG KID CHEMICALS LLC"], event_date="2010-03-03", amount=7.0)
    add_match(con, r, 0, kid, "B", f"{match.PREDATES_TAG} 2016-01-01] one candidate family, distinctive name (BIG KID)")
    # a possible match on the big family
    r = case(con, 4, ["BIG PARENT"], event_date="2018-01-01")
    add_match(con, r, 0, big, "C", "one candidate family, name not distinctive")
    # missing official_url: skipped and counted
    r = case(con, 5, ["BIG PARENT INC"], event_date="2021-01-01", amount=999999.0)
    add_match(con, r, 0, big, "A")
    con.execute("UPDATE record SET official_url = '' WHERE record_id = ?", (r,))
    # javascript: url counts as missing too
    r = case(con, 6, ["BIG PARENT INC"], event_date="2021-02-01")
    add_match(con, r, 0, big, "B")
    con.execute("UPDATE record SET official_url = 'javascript:alert(1)' WHERE record_id = ?", (r,))
    # hostile family, hostile case title
    r = case(con, 7, ["<b>HOSTILE</b> \"PARTY\""], event_date="2017-01-01", amount=3.0)
    con.execute("UPDATE record SET title = '<img src=x onerror=alert(1)>' WHERE record_id = ?", (r,))
    add_match(con, r, 0, hostile, "B")
    r = case(con, 8, ["MIDDLING WIDGETS CORP"], event_date="2015-01-01")
    add_match(con, r, 0, mid, "B")
    r = case(con, 9, ["POSSIBLY MAYBE"], event_date="2014-01-01")
    add_match(con, r, 0, conly, "C")
    families.run(con)
    return con, {"big": big, "kid": kid, "hostile": hostile, "mid": mid, "conly": conly, "lone": lone_p}


def fid(eid):
    return "df_" + eid[3:]


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con, self.e = fixture()
        self.addCleanup(self.con.close)

    def export(self, name="site", **kw):
        kw.setdefault("page_families", 2)
        kw.setdefault("built_at", "2026-12-01T06:00:00Z")
        stats = export.run(self.con, self.tmp / name, **kw)
        return self.tmp / name, stats

    def slug(self, key):
        return self.con.execute("SELECT slug FROM family WHERE top_entity_id = ?", (self.e[key],)).fetchone()[0]

    def test_tiering_page_and_tail(self):
        out, stats = self.export()
        tiers = dict(self.con.execute("SELECT top_entity_id, tier FROM family"))
        self.assertEqual(tiers[self.e["big"]], "page")       # 3 A/B records
        # hostile and mid tie at 1 record; hostile has the larger penalty
        self.assertEqual(tiers[self.e["hostile"]], "page")
        self.assertEqual(tiers[self.e["mid"]], "tail")
        self.assertEqual(tiers[self.e["conly"]], "tail")
        self.assertEqual((stats["page_families"], stats["tail_families"]), (2, 2))   # quiet family not exported
        big = self.slug("big")
        self.assertTrue((out / "c" / big / "index.html").is_file())
        self.assertTrue((out / "api" / "v1" / "company" / f"{big}.json").is_file())
        self.assertFalse((out / "c" / self.slug("mid")).exists())
        bundle = json.loads((out / "api/v1/tail" / f"{export.tail_shard(self.slug('mid'))}.json").read_text())
        self.assertEqual(bundle[self.slug("mid")]["totals"]["record_count"], 1)
        self.assertEqual(len(list((out / "api/v1/tail").iterdir())), 256)
        quiet = self.slug("lone")          # a family row without matches: not exported anywhere
        self.assertEqual(quiet, "quiet-parent")
        self.assertFalse(any(quiet in p.read_text() for p in out.rglob("*") if p.is_file() and p.suffix != ".woff2"))
        listing = json.loads((out / "api/v1/companies.json").read_text())
        self.assertEqual([c["slug"] for c in listing], [big, self.slug("hostile")])
        index = json.loads((out / "api/v1/index.json").read_text())
        self.assertEqual(index["built_at"], "2026-12-01T06:00:00Z")
        self.assertEqual(index["counts"]["page_families"], 2)

    def test_company_json_content(self):
        out, stats = self.export()
        c = json.loads((out / "api/v1/company" / f"{self.slug('big')}.json").read_text())
        self.assertEqual(c["display_name"], "Big Parent Inc")
        self.assertEqual(c["top_entity"]["identifiers"], {"cik": ["0000000001"], "ticker": ["BIGP"]})
        self.assertNotIn("12-3456789", json.dumps(c))       # ein never published
        self.assertEqual([r["record_id"] for r in c["records"]],
                         ["epa_echo_cases:1", "epa_echo_cases:2", "epa_echo_cases:3"])
        self.assertEqual(c["totals"]["record_count"], 3)
        self.assertEqual(c["totals"]["penalty_total_usd"], 1057.5)
        self.assertEqual(c["totals"]["by_decade"]["2010s"], {"records": 2, "records_confirmed": 2, "summaries": 0,
                                                           "penalty_usd": 57.5})
        self.assertEqual(c["totals"]["by_agency"], {"unknown": {"records": 3, "records_confirmed": 3, "summaries": 0,
                                                                   "penalty_usd": 1057.5}})
        kid = next(m for m in c["members"] if m["entity_id"] == self.e["kid"])
        self.assertEqual(kid["owned_since"], "2016-01-01")
        self.assertEqual(kid["chain_to_top"][0]["parent_name"], "Big Parent Inc")
        rec = {r["record_id"]: r for r in c["records"]}
        self.assertTrue(rec["epa_echo_cases:3"]["predates_recorded_ownership"])
        self.assertFalse(rec["epa_echo_cases:1"]["predates_recorded_ownership"])
        self.assertEqual(rec["epa_echo_cases:1"]["party_name"], "BIG PARENT INC")
        self.assertEqual(rec["epa_echo_cases:1"]["method"], "name_address")

    def test_record_type_summary_label_and_sources(self):
        r = case(self.con, 20, ["BIG PARENT INC"], event_date=None)
        self.con.execute("UPDATE record SET record_type = 'violation_summary', summary = 'OSHA: 3 violations.' "
                         "WHERE record_id = ?", (r,))
        add_match(self.con, r, 0, self.e["big"], "B")
        families.run(self.con)
        out, _ = self.export()
        c = json.loads((out / "api/v1/company" / f"{self.slug('big')}.json").read_text())
        rec = {x["record_id"]: x for x in c["records"]}
        self.assertEqual(rec["epa_echo_cases:1"]["record_type"], "enforcement")
        self.assertNotIn("summary_label", rec["epa_echo_cases:1"])      # actions carry no summary label
        self.assertNotIn("summary", rec["epa_echo_cases:1"])
        self.assertEqual(rec[r]["summary_label"], export.SUMMARY_TYPES["violation_summary"])
        self.assertEqual(rec[r]["summary"], "OSHA: 3 violations.")
        self.assertEqual([s["source_id"] for s in c["sources"]], ["epa_echo_cases"])
        page = (out / "c" / self.slug("big") / "index.html").read_text()
        row = next(x for x in page.split("<tbody>", 1)[1].split("<tr ") if "id=20\"" in x)
        self.assertIn(">summary, undated</td>", row)
        self.assertIn("not a single enforcement action</strong><br><span class=\"small\">OSHA: 3 violations.", row)
        self.assertNotIn("not a single enforcement action", next(x for x in page.split("<tbody>", 1)[1].split("<tr ") if "id=1\"" in x))
        self.assertIn(">Sources</h2>", page)

    def test_c_records_only_under_possible_matches(self):
        out, _ = self.export()
        c = json.loads((out / "api/v1/company" / f"{self.slug('big')}.json").read_text())
        self.assertNotIn("C", {r["grade"] for r in c["records"]})
        self.assertEqual([r["record_id"] for r in c["possible_matches"]], ["epa_echo_cases:4"])
        self.assertEqual(c["totals"]["possible_match_count"], 1)
        page = (out / "c" / self.slug("big") / "index.html").read_text()
        records_part, possible_part = page.split(">Possible matches (not confirmed)</h2>")
        self.assertNotIn("enforcement-case-report?id=4", records_part)
        self.assertIn("enforcement-case-report?id=4", possible_part.split("How this page was made")[0])
        tail = json.loads((out / "api/v1/tail" / f"{export.tail_shard(self.slug('conly'))}.json").read_text())
        t = tail[self.slug("conly")]
        self.assertEqual((t["records"], len(t["possible_matches"])), ([], 1))

    def test_missing_official_url_is_skipped_and_counted(self):
        out, stats = self.export()
        self.assertEqual(stats["skipped_missing_official_url"], 2)
        text = "".join(p.read_text() for p in out.rglob("*") if p.is_file() and p.suffix != ".woff2")
        self.assertNotIn("epa_echo_cases:5", text)
        self.assertNotIn("javascript:", text)

    def test_predates_ownership_label_in_row(self):
        out, _ = self.export()
        page = (out / "c" / self.slug("big") / "index.html").read_text()
        row = next(r for r in page.split("<tbody>", 1)[1].split("<tr ") if "id=3\"" in r)
        self.assertIn("before recorded ownership by Big Parent Inc", row)
        other = next(r for r in page.split("<tbody>", 1)[1].split("<tr ") if "id=1\"" in r)
        self.assertNotIn("before recorded ownership", other)

    def test_hostile_names_are_escaped_and_slugs_are_safe(self):
        self.con.execute("UPDATE family SET slug = '../../etc/<x>' WHERE top_entity_id = ?", (self.e["mid"],))
        out, stats = self.export(page_families=3)
        self.assertEqual(stats["slugs_made_safe"], 1)
        for p in out.rglob("*"):
            rel = p.relative_to(out).as_posix()
            self.assertRegex(rel, r"^[a-z0-9_./-]+$")
            self.assertNotIn("..", rel)
        for p in out.rglob("*.html"):
            text = p.read_text()
            self.assertNotIn("<img", text)
            self.assertNotIn("<b>", text)
            self.assertNotIn("<script>alert", text)
            self.assertNotIn("<x>", text)
            self.assertNotRegex(text, r"<style|\sstyle=")       # strict CSP: nothing inline
        page = (out / "c" / self.slug("hostile") / "index.html").read_text()
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &#x27;Quote&#x27; / Ünïcode Co", page)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", page)
        self.assertIn("&lt;b&gt;HOSTILE&lt;/b&gt; &quot;PARTY&quot;", page)
        for p in out.rglob("*.html"):
            self.assertEqual(re.sub(r"\?v=[0-9a-f]{10}", "", "".join(re.findall(r"<script[^>]*>", p.read_text()))),
                             '<script src="/assets/site.js" defer>')
        data = json.loads((out / "api/v1/company" / f"{self.slug('hostile')}.json").read_text())
        self.assertEqual(data["display_name"], HOSTILE)

    def test_file_budget_error(self):
        with self.assertRaises(export.ExportError) as ctx:
            self.export(max_files=100)
        self.assertIn("over the limit of 100", str(ctx.exception))
        self.assertFalse((self.tmp / "site").exists())
        self.assertFalse((self.tmp / "site.partial").exists())
        out, stats = self.export()
        self.assertEqual(stats["files_written"], sum(1 for p in out.rglob("*") if p.is_file()))
        self.assertEqual(stats["files_written"], stats["files_planned"])
        orig = export.MAX_FILE_BYTES
        export.MAX_FILE_BYTES = 500
        try:
            with self.assertRaises(export.ExportError) as ctx:
                self.export(name="small")
            self.assertIn("per-file limit", str(ctx.exception))
        finally:
            export.MAX_FILE_BYTES = orig

    def test_refuses_to_clear_a_foreign_directory(self):
        d = self.tmp / "site"
        d.mkdir()
        (d / "keep.txt").write_text("x")
        with self.assertRaises(export.ExportError):
            self.export()
        self.assertTrue((d / "keep.txt").exists())

    def test_deterministic_output(self):
        a, _ = self.export("a")
        b, _ = self.export("b")
        files_a = sorted(p.relative_to(a).as_posix() for p in a.rglob("*") if p.is_file())
        files_b = sorted(p.relative_to(b).as_posix() for p in b.rglob("*") if p.is_file())
        self.assertEqual(files_a, files_b)
        for rel in files_a:
            self.assertEqual((a / rel).read_bytes(), (b / rel).read_bytes(), rel)
        c, _ = self.export("c", built_at="2027-01-01T00:00:00Z")
        diff = [rel for rel in files_a if (a / rel).read_bytes() != (c / rel).read_bytes()]
        self.assertEqual(diff, ["api/v1/index.json", "index.html"])   # the two files that carry built_at
        self.export("a")   # re-export over a previous export
        self.assertEqual((a / files_a[0]).read_bytes(), (b / files_a[0]).read_bytes())

    def lookup(self, out, query):
        """What the index page script does."""
        q = export.search_key(query)
        man = json.loads((out / "search/manifest.json").read_text())
        for n in range(min(len(q), man["max_prefix"]), 0, -1):
            if q[:n] in man["shards"]:
                rows = json.loads((out / "search" / f"{q[:n]}.json").read_text())
                return [e for e in rows if export.search_key(e[0]).startswith(q)]
        return []

    def test_search_finds_a_company_by_former_name(self):
        out, _ = self.export()
        hits = self.lookup(out, "Old Big Oil")
        self.assertEqual(hits, [["Old Big Oil Corp", self.slug("big"), "page", 3, 3]])
        self.assertEqual(self.lookup(out, "big kid")[0][1], self.slug("big"))     # member with records
        self.assertEqual(self.lookup(out, "middling")[0][1:3], [self.slug("mid"), "tail"])
        self.assertEqual(self.lookup(out, "<script>")[0][1], self.slug("hostile"))
        self.assertEqual(self.lookup(out, "quiet"), [])

    def test_search_shards_split_when_large(self):
        entries = [(f"ab{chr(97 + i % 26)}{i:05d}", f"Ab name {i}", f"s{i}", "tail", 0) for i in range(3000)]
        entries.append(("ab", "AB", "ab", "tail", 0))
        orig = export.SEARCH_SHARD_BYTES
        export.SEARCH_SHARD_BYTES = 20_000
        try:
            shards, max_prefix = export.build_search(entries)
        finally:
            export.SEARCH_SHARD_BYTES = orig
        self.assertIn("ab", shards)
        self.assertEqual(json.loads(shards["ab"]), [["AB", "ab", "tail", 0]])
        self.assertIn("abc", shards)
        self.assertGreaterEqual(max_prefix, 3)
        self.assertTrue(all(len(v) <= 20_000 for v in shards.values()))
        self.assertEqual(sum(len(json.loads(v)) for v in shards.values()), 3001)

    def test_safe_slug(self):
        self.assertEqual(export.safe_slug("acme-inc", "df_x"), "acme-inc")
        for bad in ("../x", "a/b", "", None, ".hidden", "A B", "x" * 200, "<script>"):
            s = export.safe_slug(bad, "df_x")
            self.assertRegex(s, r"^[a-z0-9][a-z0-9_-]*$")


if __name__ == "__main__":
    unittest.main()
