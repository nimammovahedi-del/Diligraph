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

GLEIF addresses: gleif.py takes hq_state/hq_city from Entity.HeadquartersAddress (never
the legal address). Many US registrants report their Delaware registered agent there
(WILMINGTON, DE), hence the registered-agent tolerance below.

Rule 1, ``lei``
---------------
The SEC filer states an LEI that a GLEIF entity holds. Refused when the LEI is stated by
more than one SEC entity (``lei_claimed_by_several_sec``) or the SEC entity states several
LEIs that resolve to different GLEIF entities (``sec_states_several_leis``). An LEI GLEIF
does not hold is counted (``lei_not_in_gleif``) and blocks the name rules for that SEC
entity (``sec_states_lei``).

Name rules (rule:v4)
--------------------
For every SEC entity whose legal-name key (``entity.name_norm``) is carried by a GLEIF
entity in any name row, one GLEIF candidate is selected (``_select``), in order:
  1. if the SEC entity is US (US HQ state or US jurisdiction), non-US GLEIF carriers are
     dropped (refusal if none is left: ``only_non_us_namesakes``);
  2. if any carrier has the key as its primary legal name, carriers that have it only
     through another name (former, trading, transliterated) are dropped;
  3. an inactive carrier whose GLEIF successor (merged_into) is another carrier is dropped;
  4. carriers contradicted by ``match.contradiction`` (parenthetical qualifier the SEC
     name lacks; for a non-US carrier a GLEIF other name, or legal-form groups that differ)
     are dropped (``namesakes_contradicted``);
  5. one left: selected. Several, all in one ownership family (GLEIF links; families'
     top-parent walk, computed before any merge because GLEIF links never touch SEC
     entities): the one whose legal-form group equals the SEC entity's if exactly one,
     else the family top if it is among them, else refused. Several families:
     ``several_gleif_candidates``.
Then, against the selected GLEIF entity g:
  * ``gleif_has_lei_duplicate``: g already absorbed an SEC entity by LEI (see rule 4);
  * jurisdiction: equal ``US-XX`` -> rule ``name``; otherwise compatible (NULL or bare
    'US' on either side, ``jurisdictions_compatible``) -> rule ``unique_name``; otherwise
    ``jurisdiction_differs``;
  * HQ state: ``hq_compatible``: equal, NULL on either side, or (registered-agent
    tolerance) both jurisdictions the same US state XX and one side's HQ state is XX
    (Walmart: SEC US-DE Bentonville AR vs GLEIF US-DE Wilmington DE). Else
    ``hq_state_conflict``;
  * SEC side unique: rule ``name`` needs exactly one SEC entity with the key and the same
    jurisdiction (``several_sec_candidates``); rule ``unique_name`` exactly one SEC entity
    with the key nationwide (``key_on_several_sec``);
  * one-to-one: g selected and passing for exactly one SEC entity; when several pass, one
    is kept if it alone carries g's current legal-name key (the others reach g through a
    GLEIF former/other name), else if it alone (among those tied) has a ticker; otherwise
    all are refused (``gleif_paired_twice``). 10-K presence is not stored, so it is not a
    tier. ``stats["paired_twice_tiebreak"]`` counts contested GLEIF entities by outcome.
Rule 4, ``same_filer_duplicate``: for a key K and a GLEIF entity g, the SEC carriers of K
that selected g are a group. Anchors are the group members merged into g by rules 1-3 or
that passed every check above except the SEC-side uniqueness / one-to-one tests. When all
anchors have an HQ state+city and it is the same place L, every other group member at L
(not stating an LEI, jurisdiction compatible with g and with each anchor) is merged into
g too, and so are the anchors. Members at another HQ stay unmerged. When no anchor was
merged by rules 1-3 (only qualifying ones) and any member has a known HQ elsewhere, the
whole group stays unmerged (Union Carbide /NEW/ Seadrift TX and /NY/ Danbury CT). Anchors
in two places merge nothing, and neither does a group with fewer than two members at L
(the uniqueness refusal then stands). Counted apart in ``merges_by_rule``.

Stats: ``not_merged`` has one reason per SEC entity with a GLEIF namesake that was not
merged, plus the LEI refusals. ``refusal_breakdown`` gives patterns and examples for
hq_state_conflict, jurisdiction_differs and several_gleif_candidates.
``temp.resolve_outcome(entity_id, outcome, gleif_id)`` is left on the connection for the
build report's probes.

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
CREATE TEMP TABLE rs_sec (entity_id TEXT PRIMARY KEY, name_norm TEXT, jurisdiction TEXT, hq_state TEXT,
                          states_lei INTEGER NOT NULL DEFAULT 0);
CREATE TEMP TABLE rs_gl (entity_id TEXT PRIMARY KEY, name_norm TEXT, jurisdiction TEXT, hq_state TEXT);
CREATE TEMP TABLE rs_lei (sec_id TEXT, gl_id TEXT, value TEXT);
CREATE TEMP TABLE rs_want (loser TEXT PRIMARY KEY, survivor TEXT NOT NULL, rule TEXT NOT NULL);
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

    _name_rules(con, stats)


def jurisdictions_compatible(a: str | None, b: str | None) -> bool:
    """Equal, or NULL or bare 'US' on either side."""
    return not a or not b or a == "US" or b == "US" or a == b


def _us_state_jur(j: str | None) -> bool:
    return bool(j) and len(j) == 5 and j.startswith("US-")


def hq_compatible(a_hq, b_hq, a_jur, b_jur) -> bool:
    """Equal, NULL on either side, or the registered-agent pattern: both incorporated in the
    same US state XX and one side's HQ state is XX."""
    if not a_hq or not b_hq or a_hq == b_hq:
        return True
    if _us_state_jur(a_jur) and a_jur == b_jur:
        st = a_jur[3:]
        return a_hq == st or b_hq == st
    return False


def _select(sec: dict, carriers: dict, own, m) -> tuple[str | None, str]:
    """Pick one GLEIF carrier of the SEC entity's key (see module doc). (gleif_id, reason)."""
    cands = dict(carriers)
    if m.is_us(sec["hq"], sec["jur"]):
        cands = {g: c for g, c in cands.items() if m.is_us(c["hq"], c["jur"])}
        if not cands:
            return None, "only_non_us_namesakes"
    if any(c["primary"] for c in cands.values()):
        cands = {g: c for g, c in cands.items() if c["primary"]}
    cands = {g: c for g, c in cands.items() if not (c["status"] == "inactive" and c["successor"] in cands)}
    parens, form = m.parentheticals(sec["legal"]), m.legal_form(sec["legal"])
    cands = {g: c for g, c in cands.items()
             if m.contradiction(parens, form, c["row"], c["kind"], "gleif_lei", c["primary"],
                                m.is_us(c["hq"], c["jur"])) is None}
    if not cands:
        return None, "namesakes_contradicted"
    if len(cands) == 1:
        return next(iter(cands)), "selected"
    tops = {own.top(g) for g in cands}
    if len(tops) > 1:
        return None, "several_gleif_candidates"
    same_form = [g for g, c in cands.items() if form and m.legal_form(c["legal"]) and
                 m.legal_form(c["legal"])[1] == form[1]]
    if len(same_form) == 1:
        return same_form[0], "selected_same_form_in_family"
    top = tops.pop()
    if top in cands:
        return top, "selected_family_top"
    return None, "several_gleif_candidates_one_family"


def _break_pair_ties(con, result: dict, secs: dict, carriers: dict, stats: dict) -> None:
    """One-to-one: when several SEC entities passed for the same GLEIF entity g, keep one
    if it is better on the first tier that separates them, else refuse all
    (``gleif_paired_twice``): 1. its key is g's current legal name (the others reach g
    through a former/other GLEIF name); 2. it has a ticker. A loser is refused
    (``gleif_paired_twice``) and may still be taken by rule 4."""
    by_g: dict[str, list[str]] = {}
    for sid, r in result.items():
        if r["reason"] == "merge":
            by_g.setdefault(r["g"], []).append(sid)
    contested = {g: sids for g, sids in by_g.items() if len(sids) > 1}
    tie = Counter()
    if contested:
        ids = sorted({s for sids in contested.values() for s in sids})
        ticker = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ticker.update(r[0] for r in con.execute(
                f"SELECT DISTINCT entity_id FROM entity_identifier WHERE scheme = 'ticker' "
                f"AND entity_id IN ({','.join('?' * len(chunk))})", chunk))
        tiers = (("legal_name", lambda s, g: carriers[secs[s]["k"]][g]["primary"]),
                 ("ticker", lambda s, g: s in ticker))
        for g, sids in contested.items():
            left, won = sids, None
            for label, test in tiers:
                best = [s for s in left if test(s, g)]
                if len(best) == 1:
                    won = (best[0], label)
                    break
                if best:
                    left = best
            for s in sids:
                if won and s == won[0]:
                    result[s]["tiebreak"] = won[1]
                else:
                    result[s]["reason"] = "gleif_paired_twice"
            tie[f"won_by_{won[1]}" if won else "refused"] += 1
    stats["paired_twice_tiebreak"] = dict(sorted(tie.items()))


def _name_rules(con, stats: dict) -> None:
    from . import families, match as m   # match/families import resolve; import here

    refused = stats["not_merged"]
    canon_table(con)
    own = families.Ownership(con)        # GLEIF links only; independent of SEC merges

    # GLEIF carriers of every SEC key, any name row, best row per entity
    con.execute("DROP TABLE IF EXISTS temp.rs_k")
    con.execute("CREATE TEMP TABLE rs_k (k TEXT PRIMARY KEY)")
    con.execute("INSERT OR IGNORE INTO temp.rs_k SELECT name_norm FROM temp.rs_sec WHERE name_norm <> ''")
    carriers: dict[str, dict] = {}
    for k, gid, row, kind, primary, legal, jur, hq, city, status, succ in con.execute("""
            SELECT n.name_norm, n.entity_id, n.name, n.name_kind, n.name_kind = 'legal' AND n.name_norm = e.name_norm,
                   e.legal_name, e.jurisdiction, e.hq_state, e.hq_city, e.status, e.merged_into
            FROM temp.rs_k k JOIN entity_name n ON n.name_norm = k.k JOIN temp.rs_gl g ON g.entity_id = n.entity_id
            JOIN entity e ON e.entity_id = n.entity_id ORDER BY n.name_norm, n.entity_id"""):
        rank = 0 if primary else 1 if kind == "legal" else 2 if kind in ("trading", "as_written") else 3
        cur = carriers.setdefault(k, {}).get(gid)
        if cur is None or rank < cur["rank"]:
            carriers[k][gid] = {"row": row, "kind": kind, "primary": bool(primary), "rank": rank, "legal": legal,
                                "jur": jur, "hq": hq, "city": city, "status": status, "successor": succ}
    con.execute("DELETE FROM temp.rs_k")
    con.executemany("INSERT INTO temp.rs_k VALUES (?)", ((k,) for k in carriers))
    secs: dict[str, dict] = {}
    by_key: dict[str, list[str]] = {}
    for sid, k, legal, jur, hq, city, states_lei in con.execute("""
            SELECT s.entity_id, s.name_norm, e.legal_name, e.jurisdiction, e.hq_state, e.hq_city, s.states_lei
            FROM temp.rs_sec s JOIN temp.rs_k k ON k.k = s.name_norm JOIN entity e ON e.entity_id = s.entity_id
            ORDER BY s.entity_id"""):
        secs[sid] = {"k": k, "legal": legal, "jur": jur, "hq": hq, "city": m._city(city), "lei": bool(states_lei)}
        by_key.setdefault(k, []).append(sid)
    want = dict(con.execute("SELECT loser, survivor FROM temp.rs_want"))   # rule 1 so far
    lei_survivors = set(want.values())

    result: dict[str, dict] = {}
    for sid, sec in secs.items():
        r = result[sid] = {"g": None, "reason": None, "passed": False, "rule": None}
        if sid in want:
            r.update(g=want[sid], reason="merged:lei")
            continue
        if sec["lei"]:
            r["reason"] = "sec_states_lei"
            continue
        g, why = _select(sec, carriers[sec["k"]], own, m)
        r["select"] = why
        if g is None:
            r["reason"] = why
            continue
        r["g"] = g
        c = carriers[sec["k"]][g]
        if g in lei_survivors:
            r["reason"] = "gleif_has_lei_duplicate"
            continue
        if _us_state_jur(sec["jur"]) and sec["jur"] == c["jur"]:
            rule = "name"
        elif jurisdictions_compatible(sec["jur"], c["jur"]):
            rule = "unique_name"
        else:
            r["reason"] = "jurisdiction_differs"
            continue
        if not hq_compatible(sec["hq"], c["hq"], sec["jur"], c["jur"]):
            r["reason"] = "hq_state_conflict"
            continue
        r["passed"], r["rule"] = True, rule
        peers = by_key[sec["k"]]
        if rule == "name" and sum(1 for x in peers if secs[x]["jur"] == sec["jur"]) > 1:
            r["reason"] = "several_sec_candidates"
        elif rule == "unique_name" and len(peers) > 1:
            r["reason"] = "key_on_several_sec"
        else:
            r["reason"] = "merge"
    _break_pair_ties(con, result, secs, carriers, stats)
    merges = [(sid, r["g"], r["rule"]) for sid, r in result.items() if r["reason"] == "merge"]
    for sid, g, rule in merges:
        result[sid]["reason"] = f"merged:{rule}"

    # ---- rule 4: same-filer duplicates
    groups: dict[tuple, list[str]] = {}
    for sid, r in result.items():
        if r["g"] and r["g"] in carriers[secs[sid]["k"]]:   # an LEI survivor may not carry this key
            groups.setdefault((secs[sid]["k"], r["g"]), []).append(sid)
    multiplicity = ("several_sec_candidates", "key_on_several_sec", "gleif_paired_twice")
    dup = []
    for (k, g), members in sorted(groups.items()):
        anchors = [s for s in members if result[s]["reason"].startswith("merged:") or
                   (result[s]["passed"] and result[s]["reason"] in multiplicity)]
        if not anchors:
            continue
        places = {(secs[s]["hq"], secs[s]["city"]) for s in anchors}
        if len(places) != 1 or not all(secs[a]["hq"] and secs[a]["city"] for a in anchors):
            continue
        place = places.pop()
        merged_anchor = any(result[a]["reason"].startswith("merged:") for a in anchors)
        if not merged_anchor and any(secs[s]["hq"] and (secs[s]["hq"], secs[s]["city"]) != place for s in members):
            continue    # only qualifying anchors, and a same-named filer elsewhere: leave all apart
        if sum(1 for s in members if (secs[s]["hq"], secs[s]["city"]) == place) < 2:
            continue    # no duplicate at the anchor's place: the uniqueness refusal stands
        gj = carriers[k][g]["jur"]
        for s in members:
            r = result[s]
            if r["reason"].startswith("merged:") or secs[s]["lei"]:
                continue
            if (secs[s]["hq"], secs[s]["city"]) != place:
                continue
            if not jurisdictions_compatible(secs[s]["jur"], gj) or \
                    not all(jurisdictions_compatible(secs[s]["jur"], secs[a]["jur"]) for a in anchors):
                continue
            dup.append((s, g))
            r["reason"] = "merged:same_filer_duplicate"
    con.executemany("INSERT INTO temp.rs_want (loser, survivor, rule) VALUES (?,?,?)",
                    [(s, g, rule) for s, g, rule in merges] + [(s, g, "same_filer_duplicate") for s, g in dup])

    # ---- outcomes, refusal counts and breakdown
    con.execute("DROP TABLE IF EXISTS temp.resolve_outcome")
    con.execute("CREATE TEMP TABLE resolve_outcome (entity_id TEXT PRIMARY KEY, outcome TEXT, gleif_id TEXT)")
    rows = []
    for sid, r in sorted(result.items()):
        reason = r["reason"]
        if not reason.startswith("merged:"):
            refused[reason] += 1
            reason = "refused:" + reason
        rows.append((sid, reason, r["g"]))
    for sid in sorted(set(want) - set(result)):
        rows.append((sid, "merged:lei", want[sid]))
    con.executemany("INSERT INTO temp.resolve_outcome VALUES (?,?,?)", rows)
    stats["refusal_breakdown"] = _breakdown(secs, result, carriers, m)


def _breakdown(secs, result, carriers, m) -> dict:
    out: dict = {}
    for reason in ("hq_state_conflict", "jurisdiction_differs", "several_gleif_candidates"):
        pattern, examples = Counter(), []
        for sid, r in result.items():
            if r["reason"] != reason:
                continue
            sec = secs[sid]
            if r["g"]:
                c = carriers[sec["k"]][r["g"]]
                if reason == "hq_state_conflict":
                    kind = "us_vs_us_hq" if (c["hq"] or "") in m.US_STATES else "us_vs_non_us_hq"
                else:
                    kind = (f"sec_{'us_state' if _us_state_jur(sec['jur']) else sec['jur'] or 'null'}"
                            f"_vs_gleif_{'us_state' if _us_state_jur(c['jur']) else 'non_us' if c['jur'] else 'null'}")
                pattern[kind] += 1
                if len(examples) < 8:
                    examples.append(f"SEC {sec['legal']} [{sid}] {sec['jur'] or '-'} {sec['city'] or '-'}, {sec['hq'] or '-'}"
                                    f" | GLEIF {c['legal']} [{r['g']}] {c['jur'] or '-'} {c['city'] or '-'}, {c['hq'] or '-'}")
            else:
                pattern["several_families"] += 1
                if len(examples) < 6:
                    names = "; ".join(f"{c['legal']} {c['jur'] or '-'}"
                                      for c in list(carriers[sec["k"]].values())[:4])
                    examples.append(f"SEC {sec['legal']} [{sid}] {sec['jur'] or '-'} | GLEIF: {names}")
        out[reason] = {"pattern": dict(pattern), "examples": examples}
    return out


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
        for t in ("rs_sec", "rs_gl", "rs_lei", "rs_want", "rs_k"):
            con.execute(f"DROP TABLE IF EXISTS temp.{t}")
    stats["not_merged"] = dict(sorted(stats["not_merged"].items()))
    return stats
