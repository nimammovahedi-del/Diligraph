import json
import shutil
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from entity_fixture import NOW, case, gleif, new_db, sec

from diligraph import audit_export, families, match  # noqa: E402

EVIDENCE = {
    "A": "one candidate family, corroborated: legal name 'X'; facility in HOUSTON, TX matches HQ",
    "B:distinctive_name": "one candidate family, distinctive name (FOO BAR): legal name 'X'",
    "B:established_name": "one candidate family, established name: no other family carries the key 'X', and ticker X",
    "B:established_single": "one candidate family, established single-word name: no other family carries the key 'X'",
    "B:former_name": "one candidate family, matched through a former name in use or retired by the case date",
    "B:one_substantial": "3 candidate families, one substantial (ticker X); 2 same-named single filings",
}


def lei(n):
    return f"5493000000000000{n:04d}"


def add_match(con, rid, seq, eid, grade, evidence):
    con.execute("INSERT INTO record_match (record_id, party_seq, entity_id, method, grade, confidence, decided_by,"
                " decided_at, evidence) VALUES (?,?,?,'name_only',?,0.8,'rule:v4',?,?)",
                (rid, seq, eid, grade, NOW, evidence))


def fixture(n_fams=40, per_fam=6, tail_fams=5):
    """n_fams page families with per_fam A/B matches each, cycling through every stratum;
    tail_fams more families with one match each, ranked below (fewer records)."""
    con = new_db()
    strata = list(EVIDENCE)
    aid = 0
    page_ids, tail_ids = [], []
    for f in range(n_fams + tail_fams):
        tail = f >= n_fams
        eid = sec(con, 1000 + f, f"Company {f} Holdings Inc", hq_city="Houston", hq_state="TX",
                  formers=[(f"Old Company {f} Inc", "1990-01-01", "2000-01-01")])
        con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES "
                    "('ein', ?, ?, 'sec_edgar')", (f"99-{f:07d}", eid))
        (tail_ids if tail else page_ids).append(eid)
        for k in range(1 if tail else per_fam):
            aid += 1
            co = [f"CO DEFENDANT {i}" for i in range(10)] if k == 0 else []
            rid = case(con, aid, [f"COMPANY {f} HOLDINGS INC", *co],
                       [(f"PLANT {aid}", "Houston", "TX", "77001"), ("SECOND PLANT", "Austin", "TX", "73301")],
                       amount=100.0 * k)
            con.execute("UPDATE record SET extra_json = ? WHERE record_id = ?",
                        (json.dumps({"statutes": ["CAA"], "programs": ["Clean Air Act"]}), rid))
            s = strata[(f + k) % len(strata)]
            ev = EVIDENCE[s]
            if k == 1:
                ev = f"{match.PREDATES_TAG} 2016-01-01] {ev}"
            add_match(con, rid, 0, eid, "A" if s == "A" else "B", ev)
    gleif(con, lei(1), "Foreign Thing Ltd")
    families.run(con)
    families.rank_families(con, n_fams, where="record_count > 0")
    return con, page_ids, tail_ids


class AuditExportTests(unittest.TestCase):
    def test_sample_is_deterministic_capped_and_page_only(self):
        con, page_ids, tail_ids = fixture()
        self.addCleanup(con.close)
        rows = audit_export.run(con, n=60, seed="s1")
        self.assertEqual(rows, audit_export.run(con, n=60, seed="s1"))
        self.assertNotEqual([r["record_id"] for r in rows],
                            [r["record_id"] for r in audit_export.run(con, n=60, seed="s2")])
        self.assertEqual(len(rows), 60)
        per_family = Counter(r["family"]["family_id"] for r in rows)
        self.assertLessEqual(max(per_family.values()), audit_export.PER_FAMILY)
        self.assertTrue(all(r["entity"]["entity_id"] in page_ids for r in rows))
        self.assertFalse({r["entity"]["entity_id"] for r in rows} & set(tail_ids))
        by = Counter(r["stratum"] for r in rows)
        self.assertEqual(by["A"], 20)
        self.assertEqual({k: v for k, v in by.items() if k != "A"},
                         {s: 8 for s in audit_export.B_STRATA})

    def test_row_has_what_a_reviewer_needs(self):
        con, page_ids, _ = fixture(n_fams=4, per_fam=6, tail_fams=0)
        self.addCleanup(con.close)
        rows = audit_export.run(con, n=300)
        self.assertEqual(len(rows), 12)                       # 4 families x 3
        row = next(r for r in rows if r["co_defendants_total"])
        self.assertEqual(row["co_defendants_total"], 10)
        self.assertEqual(len(row["co_defendants"]), 8)
        self.assertEqual(row["facilities_total"], 2)
        self.assertEqual(row["facilities"][1], {"name": "SECOND PLANT", "city": "Austin", "state": "TX"})
        self.assertEqual(row["case"]["statutes"], ["CAA"])
        self.assertEqual(row["case"]["programs"], ["Clean Air Act"])
        self.assertTrue(row["case"]["official_url"].startswith("https://"))
        ent = row["entity"]
        self.assertEqual(set(ent["identifiers"]), {"cik"})
        self.assertNotIn("99-", json.dumps(rows))                 # ein never written
        self.assertIn("former", {n["kind"] for n in ent["other_names"]})
        self.assertEqual((ent["hq_city"], ent["hq_state"]), ("Houston", "TX"))
        self.assertEqual(row["family"]["size"], 1)
        self.assertIn(row["match"]["grade"], ("A", "B"))
        self.assertTrue(any(r["match"]["predates_recorded_ownership"] for r in rows))
        self.assertEqual(rows[0]["party_name"].split()[0], "COMPANY")

    def test_shortfall_is_filled_and_strata_from_evidence(self):
        self.assertEqual(audit_export.stratum("B", f"{match.PREDATES_TAG} 2020-01-01] {EVIDENCE['B:former_name']}"),
                         "B:former_name")
        self.assertEqual(audit_export.stratum("B", "manual"), "B:other")
        for s, ev in EVIDENCE.items():
            self.assertEqual(audit_export.stratum("A" if s == "A" else "B", ev), s)
        cands = [{"stratum": "B:distinctive_name", "family_id": f"f{i}", "hash": f"{i:04d}"} for i in range(50)]
        cands += [{"stratum": "A", "family_id": "same", "hash": f"a{i}"} for i in range(10)]
        got = audit_export.select(cands, 30)
        self.assertEqual(len(got), 30)
        self.assertEqual(Counter(c["stratum"] for c in got), {"A": 3, "B:distinctive_name": 27})

    def test_write(self):
        con, _, _ = fixture(n_fams=3, per_fam=2, tail_fams=0)
        self.addCleanup(con.close)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        stats = audit_export.write(audit_export.run(con), tmp / "audit" / "sample.json")
        self.assertEqual(stats["rows"], 6)
        self.assertEqual(len(json.loads((tmp / "audit" / "sample.json").read_text())), 6)


if __name__ == "__main__":
    unittest.main()
