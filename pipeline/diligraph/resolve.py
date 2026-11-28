"""Entity resolution: find the same legal entity loaded from two sources and merge it.

    stats = resolve.run(con)

Sources and sides
-----------------
A GLEIF entity is one that carries an ``lei`` identifier from source ``gleif_lei``; an SEC
entity one that carries a ``cik`` identifier from ``sec_edgar``. Only SEC -> GLEIF merges are
made. The GLEIF entity always survives (it carries the ownership links); the SEC entity is
the loser. Two GLEIF entities are never merged here (GLEIF's own successor/duplicate
information stays in ``merged_into`` with status active/inactive and is NOT followed by
``entity_canon``; see below).

Rules, in order (the first that fires names the merge)
------------------------------------------------------
``lei``   The SEC filer states an LEI that a GLEIF entity holds. Refused when the LEI is
          stated by more than one SEC entity (``lei_claimed_by_several_sec``) or the SEC
          entity states several LEIs that resolve to different GLEIF entities
          (``sec_states_several_leis``). An LEI GLEIF does not hold is counted
          (``lei_not_in_gleif``) and blocks the name rule for that SEC entity.
``name``  Same legal-name key (``entity.name_norm``, non-empty) AND the same US state
          jurisdiction (``jurisdiction`` of the form ``US-XX`` on both sides, equal) AND a
          compatible headquarters state (equal, or NULL on at least one side). The pairing
          must be one-to-one on both sides, counted on name + jurisdiction BEFORE the HQ
          test, so a second same-named, same-state company anywhere blocks the merge.
          Not tried for an SEC entity that states any LEI (it either merged by LEI or its
          LEI contradicts the GLEIF candidate), nor into a GLEIF entity that already
          absorbed an SEC entity by LEI.

Non-merges are counted by reason in ``stats["not_merged"]``: one reason per SEC entity
whose name key equals the legal-name key of at least one GLEIF entity (first reason in
the order listed in ``NAME_REASONS``), plus the LEI refusals above.

Merge, re-runs, and the canonical view
--------------------------------------
Merge = loser.status 'merged', loser.merged_into = survivor. No row is deleted or moved
and ``updated_at`` is not touched. The desired set of merges is recomputed from scratch
on every run (merged SEC entities take part again as candidates) and then applied as a
difference: new merges are set, merges that no longer hold are undone (status back to
'active', which is the only status EDGAR ever writes), unchanged ones are left alone. A
survivor is always a GLEIF entity and a loser always an SEC entity, so merges never chain
and a survivor never flips. ``run`` asserts that no survivor is itself merged.

``entity_canon(entity_id, canon_id)`` (a view in db/schema.sql, created here too for
older databases) maps every entity to its survivor: ``merged_into`` when status is
'merged', else itself. Later steps call ``canon_table(con)``, which materialises the
non-identity rows of that view into ``temp.canon`` (indexed) so joins stay fast; use
``coalesce(canon.canon_id, x)`` to resolve an id.
"""
from __future__ import annotations

from collections import Counter

CANON_VIEW_SQL = """
CREATE VIEW IF NOT EXISTS entity_canon AS
SELECT entity_id,
       CASE WHEN status = 'merged' AND merged_into IS NOT NULL THEN merged_into ELSE entity_id END AS canon_id
FROM entity
"""

NAME_REASONS = (
    "sec_states_lei",            # SEC entity states an LEI (merged by LEI, or LEI conflicts)
    "no_us_state_jurisdiction",  # SEC jurisdiction is not US-XX
    "jurisdiction_differs",      # no same-name GLEIF entity with the same jurisdiction
    "several_gleif_candidates",  # >1 GLEIF entity with the same name + jurisdiction
    "several_sec_candidates",    # the GLEIF candidate has >1 SEC entity with the same name + jurisdiction
    "gleif_has_lei_duplicate",   # the GLEIF candidate already absorbed an SEC entity by LEI
    "hq_state_conflict",         # HQ states both known and different
)


def ensure_canon_view(con) -> None:
    con.execute(CANON_VIEW_SQL)


def canon_table(con) -> int:
    """(Re)build temp.canon(entity_id PRIMARY KEY, canon_id) from entity_canon, holding only
    merged entities. Returns its row count."""
    ensure_canon_view(con)
    con.execute("DROP TABLE IF EXISTS temp.canon")
    con.execute("CREATE TEMP TABLE canon (entity_id TEXT PRIMARY KEY, canon_id TEXT NOT NULL)")
    con.execute("INSERT INTO temp.canon SELECT entity_id, canon_id FROM entity_canon WHERE canon_id <> entity_id")
    return con.execute("SELECT count(*) FROM temp.canon").fetchone()[0]


_SETUP = """
DROP TABLE IF EXISTS temp.rs_sec;
DROP TABLE IF EXISTS temp.rs_gl;
DROP TABLE IF EXISTS temp.rs_lei;
DROP TABLE IF EXISTS temp.rs_want;
DROP TABLE IF EXISTS temp.rs_pair;
CREATE TEMP TABLE rs_sec (entity_id TEXT PRIMARY KEY, name_norm TEXT, jurisdiction TEXT, hq_state TEXT,
                          states_lei INTEGER NOT NULL DEFAULT 0);
CREATE TEMP TABLE rs_gl (entity_id TEXT PRIMARY KEY, name_norm TEXT, jurisdiction TEXT, hq_state TEXT);
CREATE TEMP TABLE rs_lei (sec_id TEXT, gl_id TEXT, value TEXT);
CREATE TEMP TABLE rs_want (loser TEXT PRIMARY KEY, survivor TEXT NOT NULL, rule TEXT NOT NULL);
CREATE TEMP TABLE rs_pair (sec_id TEXT, gl_id TEXT, hq_ok INTEGER);
INSERT INTO rs_sec (entity_id, name_norm, jurisdiction, hq_state)
  SELECT e.entity_id, e.name_norm, e.jurisdiction, e.hq_state FROM entity e
  WHERE EXISTS (SELECT 1 FROM entity_identifier i WHERE i.entity_id = e.entity_id
                AND i.scheme = 'cik' AND i.source_id = 'sec_edgar');
INSERT INTO rs_gl (entity_id, name_norm, jurisdiction, hq_state)
  SELECT e.entity_id, e.name_norm, e.jurisdiction, e.hq_state FROM entity e
  WHERE EXISTS (SELECT 1 FROM entity_identifier i WHERE i.entity_id = e.entity_id
                AND i.scheme = 'lei' AND i.source_id = 'gleif_lei')
    AND e.entity_id NOT IN (SELECT entity_id FROM temp.rs_sec);
CREATE INDEX temp.rs_sec_name ON rs_sec(name_norm, jurisdiction);
CREATE INDEX temp.rs_gl_name ON rs_gl(name_norm, jurisdiction);
UPDATE temp.rs_sec SET states_lei = 1 WHERE entity_id IN
  (SELECT entity_id FROM entity_identifier WHERE scheme = 'lei' AND source_id = 'sec_edgar');
INSERT INTO temp.rs_lei (sec_id, gl_id, value)
  SELECT s.entity_id, g.entity_id, s.value
  FROM entity_identifier s
  JOIN temp.rs_sec x ON x.entity_id = s.entity_id
  LEFT JOIN entity_identifier g ON g.scheme = 'lei' AND g.value = s.value AND g.source_id = 'gleif_lei'
  WHERE s.scheme = 'lei' AND s.source_id = 'sec_edgar';
"""


def _desired(con, stats: dict) -> None:
    """Fill temp.rs_want with the merges the rules ask for."""
    refused = stats["not_merged"]
    # ---- rule 1: shared LEI
    refused["lei_not_in_gleif"] = con.execute(
        "SELECT count(DISTINCT sec_id) FROM temp.rs_lei WHERE gl_id IS NULL").fetchone()[0]
    refused["lei_claimed_by_several_sec"] = con.execute("""
        SELECT count(DISTINCT sec_id) FROM temp.rs_lei WHERE gl_id IN
          (SELECT gl_id FROM temp.rs_lei WHERE gl_id IS NOT NULL GROUP BY gl_id HAVING count(DISTINCT sec_id) > 1)
    """).fetchone()[0]
    refused["sec_states_several_leis"] = con.execute("""
        SELECT count(*) FROM (SELECT sec_id FROM temp.rs_lei WHERE gl_id IS NOT NULL
                              GROUP BY sec_id HAVING count(DISTINCT gl_id) > 1)
    """).fetchone()[0]
    con.execute("""
        INSERT INTO temp.rs_want (loser, survivor, rule)
        SELECT sec_id, min(gl_id), 'lei' FROM temp.rs_lei WHERE gl_id IS NOT NULL
        GROUP BY sec_id HAVING count(DISTINCT gl_id) = 1
           AND min(gl_id) NOT IN (SELECT gl_id FROM temp.rs_lei WHERE gl_id IS NOT NULL
                                  GROUP BY gl_id HAVING count(DISTINCT sec_id) > 1)
    """)

    # ---- rule 2: name + US state jurisdiction + compatible HQ, one-to-one
    # Every SEC entity with at least one same-name GLEIF entity gets exactly one outcome.
    con.execute("""
        INSERT INTO temp.rs_pair (sec_id, gl_id, hq_ok)
        SELECT s.entity_id, g.entity_id,
               (s.hq_state IS NULL OR g.hq_state IS NULL OR s.hq_state = g.hq_state)
        FROM temp.rs_sec s JOIN temp.rs_gl g ON g.name_norm = s.name_norm AND g.jurisdiction = s.jurisdiction
        WHERE s.name_norm <> '' AND s.jurisdiction GLOB 'US-[A-Z][A-Z]'
    """)
    con.execute("CREATE INDEX temp.rs_pair_sec ON rs_pair(sec_id)")
    con.execute("CREATE INDEX temp.rs_pair_gl ON rs_pair(gl_id)")
    rows = con.execute("""
        WITH named AS (
          SELECT s.entity_id, s.states_lei, s.jurisdiction FROM temp.rs_sec s
          WHERE s.name_norm <> '' AND EXISTS (SELECT 1 FROM temp.rs_gl g WHERE g.name_norm = s.name_norm)
        ),
        sec_n AS (SELECT sec_id, count(*) n, min(gl_id) gl_id, min(hq_ok) hq_ok FROM temp.rs_pair GROUP BY sec_id),
        gl_n AS (SELECT gl_id, count(*) n FROM temp.rs_pair GROUP BY gl_id),
        lei_gl AS (SELECT DISTINCT survivor FROM temp.rs_want WHERE rule = 'lei')
        SELECT n.entity_id, sn.gl_id,
          CASE
            WHEN n.states_lei THEN 'sec_states_lei'
            WHEN n.jurisdiction IS NULL OR n.jurisdiction NOT GLOB 'US-[A-Z][A-Z]' THEN 'no_us_state_jurisdiction'
            WHEN sn.sec_id IS NULL THEN 'jurisdiction_differs'
            WHEN sn.n > 1 THEN 'several_gleif_candidates'
            WHEN gn.n > 1 THEN 'several_sec_candidates'
            WHEN sn.gl_id IN (SELECT survivor FROM lei_gl) THEN 'gleif_has_lei_duplicate'
            WHEN NOT sn.hq_ok THEN 'hq_state_conflict'
            ELSE 'merge'
          END AS outcome
        FROM named n
        LEFT JOIN sec_n sn ON sn.sec_id = n.entity_id
        LEFT JOIN gl_n gn ON gn.gl_id = sn.gl_id
    """)
    merges = []
    for entity_id, gl_id, outcome in rows:
        if outcome == "merge":
            merges.append((entity_id, gl_id))
        else:
            refused[outcome] += 1
    con.executemany("INSERT INTO temp.rs_want (loser, survivor, rule) VALUES (?,?,'name')", merges)


def run(con) -> dict:
    stats: dict = {"merges_by_rule": {}, "not_merged": Counter(), "changes": {}}
    ensure_canon_view(con)
    with con:
        for statement in _SETUP.split(";"):
            if statement.strip():
                con.execute(statement)
        stats["sec_entities"] = con.execute("SELECT count(*) FROM temp.rs_sec").fetchone()[0]
        stats["gleif_entities"] = con.execute("SELECT count(*) FROM temp.rs_gl").fetchone()[0]
        _desired(con, stats)

        bad = con.execute("SELECT count(*) FROM temp.rs_want WHERE survivor IN (SELECT loser FROM temp.rs_want)"
                          ).fetchone()[0]
        if bad:
            raise AssertionError(f"{bad} merge survivors are themselves losers")

        # ---- apply as a difference
        changes = stats["changes"]
        changes["unmerged"] = con.execute("""
            UPDATE entity SET status = 'active', merged_into = NULL
            WHERE status = 'merged' AND entity_id NOT IN (SELECT loser FROM temp.rs_want)
        """).rowcount
        changes["merged_new_or_moved"] = con.execute("""
            UPDATE entity SET status = 'merged',
                   merged_into = (SELECT survivor FROM temp.rs_want w WHERE w.loser = entity.entity_id)
            WHERE entity_id IN (SELECT loser FROM temp.rs_want)
              AND (status IS NOT 'merged' OR merged_into IS NOT
                   (SELECT survivor FROM temp.rs_want w WHERE w.loser = entity.entity_id))
        """).rowcount
        chained = con.execute("""
            SELECT count(*) FROM entity a JOIN entity b ON b.entity_id = a.merged_into
            WHERE a.status = 'merged' AND b.status = 'merged'""").fetchone()[0]
        if chained:
            raise AssertionError(f"{chained} merges point at a merged entity")
        stats["merges_by_rule"] = {r: n for r, n in con.execute(
            "SELECT rule, count(*) FROM temp.rs_want GROUP BY rule ORDER BY rule")}
        stats["merged_total"] = con.execute("SELECT count(*) FROM entity WHERE status = 'merged'").fetchone()[0]
        stats["survivors"] = con.execute("SELECT count(DISTINCT survivor) FROM temp.rs_want").fetchone()[0]
        for t in ("rs_sec", "rs_gl", "rs_lei", "rs_want", "rs_pair"):
            con.execute(f"DROP TABLE IF EXISTS temp.{t}")
    stats["not_merged"] = dict(sorted(stats["not_merged"].items()))
    return stats
