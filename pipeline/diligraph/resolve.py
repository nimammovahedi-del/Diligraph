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
     else the family top if it is among them, else refused. Several families: the
     equal-legal-name tie-break below, else ``several_gleif_candidates``.
Equal-legal-name tie-break (``legal_fold``): two full legal names are equal when they are
the same after folding case and accents, deleting dots ("L.L.C." = "LLC"), reading any other
punctuation as a space, "&" as AND, and CO = COMPANY, CORP = CORPORATION, INC = INCORPORATED,
LTD = LIMITED. Nothing else is dropped: an EDGAR tail such as "/NEW/" or "/OLD/" stays part of
the name. It is used for two refusals only, and only when exactly one candidate on each side
is equal: ``several_gleif_candidates`` (the remaining GLEIF carriers span several families;
the one carrier whose legal name is equal to the SEC entity's is selected, provided exactly
one SEC entity with the key has a legal name equal to that carrier's: SEC "General Motors Co"
-> GLEIF "GENERAL MOTORS COMPANY", not "GENERAL MOTORS LLC") and ``several_sec_candidates``
(the SEC entity merges when it is the only SEC entity with the key whose legal name equals
the selected carrier's, and that carrier is the only GLEIF carrier of the key whose legal name
equals the SEC entity's: SEC "CONOCOPHILLIPS" -> GLEIF "CONOCOPHILLIPS" while SEC
"CONOCOPHILLIPS CO" goes to GLEIF "CONOCOPHILLIPS COMPANY"). The jurisdiction, HQ-state, LEI
and one-to-one checks apply unchanged. ``key_on_several_sec`` (rule ``unique_name``, no equal
US-state jurisdiction) is not tie-broken. ``stats["equal_legal_name_tiebreak"]`` counts the
merges made through it, by the refusal they replaced.
Same-name SEC group (``same_name_sec_group``, also counted there): for a
``several_sec_candidates`` refusal the tie-break above cannot settle, when every SEC entity
with the key whose legal name equals the selected carrier g's once an EDGAR registration tail
is dropped (``without_edgar_tail``: "/NEW/", "/NY/", "/DE/", "/TA/", "/ADR"; then ``legal_fold``)
has g's US-state jurisdiction, states no LEI and has an HQ compatible with g's
(``hq_compatible``), there are two or more of them, all but at most one carry an EDGAR tail
(the tails explain why there are several; "PHI CHI CORP" and "PHI CHI CORPORATION" without
tails stay refused), and g is the only GLEIF carrier of the key
equal to that name, all of them merge into g (rule ``name``) and are exempt from the
one-to-one test: one state's registry does not hold two companies of one name, so the filers
are one legal entity (UNION CARBIDE CORP /NEW/ and /NY/, both US-NY, into GLEIF UNION CARBIDE
CORPORATION, US-NY). An HQ that conflicts keeps the whole group apart.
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

Register rules
--------------
Register entities are those with identifiers from ``dol_form5500`` (Form 5500 sponsors),
``irs_eo_bmf`` (exempt organisations), ``fdic_institutions`` (banks and holding companies),
``cms_providers`` (Medicare-certified hospitals and nursing homes) or ``fmcsa_census`` (motor
carriers).
They are always losers; the survivor is the canonical entity of the target (a GLEIF survivor
when the SEC target was merged by the rules above, so merges never chain). Applied after the
SEC/GLEIF rules, in this order:
  * ``ein``: a 5500 sponsor or exempt organisation whose EIN an SEC filer states. Refused when
    the EIN is stated by SEC entities of more than one canonical group
    (``ein_on_several_sec``); when no name of the register entity (legal or DBA) agrees with a
    name of the target's group (``names_agree``: equal strict or loose key, or one key's two or
    more significant words all in the other; ``ein_name_differs``: a subsidiary or plan
    administrator filing under someone else's EIN is left apart); or when the register HQ state
    differs from every known HQ state of the group (``ein_hq_state_conflict``).
  * ``ein_register``: a 5500 sponsor not merged above into the exempt organisation with the same
    EIN (its canonical entity), with the same name and HQ checks (``ein_register_*``).
  * ``fdic_lei``: an FDIC institution whose LEI GLEIF holds. Refused when two FDIC entities
    state the LEI (``lei_claimed_by_several_fdic``); an LEI GLEIF lacks is counted
    (``fdic_lei_not_in_gleif``) and blocks the name rule for that institution.
  * ``fdic_name_place`` (no shared identifier): the FDIC entity's name key, of two or more words,
    is the key of a legal-name row of SEC or GLEIF entities, and among those carriers the ones
    with the same HQ state AND city (``match._city``), whose parenthetical qualifiers equal the
    FDIC name's and whose legal form does not differ (``match.form_differs``), belong to exactly
    one canonical group. Refused: ``fdic_several_targets``, ``target_has_fdic_lei_duplicate``
    (the group already absorbed an FDIC institution by LEI), ``fdic_target_paired_twice`` (two
    FDIC entities pick the same group: all refused). Namesakes only elsewhere:
    ``fdic_namesakes_elsewhere``. Holding companies (FDIC abbreviations expanded by fdic.py)
    reach their SEC filer this way; a GLEIF HQ at a registered agent's address does not match.
  * ``cms_name_place`` (CMS hospitals and nursing homes, no shared identifier): the CMS entity's
    legal-name key (the nursing home's legal business name, or the hospital's facility name), of
    two or more words with at least one significant word (``match.name_profile``), is the key of
    a legal-name row of SEC, GLEIF, IRS EO or Form 5500 entities, and among those the ones with
    the same HQ state AND city, equal parenthetical qualifiers and no differing legal form belong
    to exactly one canonical group. Refused: ``cms_several_targets``, ``cms_target_paired_twice``
    (two CMS facilities pick the same group, e.g. a hospital and the nursing unit it runs under
    the same legal name: all refused), ``cms_namesakes_elsewhere`` (same name only in other
    places), ``cms_name_not_distinctive``, ``cms_no_hq``. Facility trade names (provider_name)
    take no part. FMCSA carriers (``fmcsa_census``) have no merge rule: same-place namesakes are
    folded by the matcher only.
Not done: 5500/IRS entities against SEC/GLEIF by name, and FDIC against 5500/IRS by name (a
wrong merge is worse than a missed one; the matcher treats same-place register namesakes as
duplicates instead, see match.py). Counters: ``merges_by_rule`` (rules above),
``register_entities`` by source, ``register_not_merged`` by reason and
``register_refusal_examples`` (names and ids, never an EIN). An undone merge restores status
'inactive' for an FDIC entity whose identifiers carry an end date, else 'active'.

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

import re
import unicodedata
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
    _register_rules(con, stats)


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


_FOLD_FORMS = {"CO": "COMPANY", "CORP": "CORPORATION", "INC": "INCORPORATED", "LTD": "LIMITED"}


_EDGAR_TAIL = re.compile(r"\s*/[A-Z]{2,3}/?\s*$")


def without_edgar_tail(name: str | None) -> str:
    """The name without an EDGAR registration tail ("/NEW/", "/NY/", "/DE/", "/TA/", "/ADR")."""
    return _EDGAR_TAIL.sub("", (name or "").upper().rstrip())


def legal_fold(name: str | None) -> str:
    """A full legal name with only case, accents, punctuation and the standard legal-form
    abbreviations folded (CO = COMPANY, CORP = CORPORATION, INC = INCORPORATED, LTD = LIMITED).
    Dots are deleted ("L.L.C." = "LLC"), other punctuation is a space, "&" is AND."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).upper()
    text = text.replace(".", "").replace("'", "").replace("&", " AND ")
    return " ".join(_FOLD_FORMS.get(w, w) for w in re.findall(r"[A-Z0-9]+", text))


def _select(sec: dict, carriers: dict, own, m, sec_unique=None) -> tuple[str | None, str]:
    """Pick one GLEIF carrier of the SEC entity's key (see module doc). (gleif_id, reason).
    ``sec_unique(g)``: True when the SEC entity is the only SEC entity with the key whose legal
    name is equal (``legal_fold``) to g's; enables the equal-legal-name tie-break."""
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
        if sec_unique is not None:
            mine = legal_fold(sec["legal"])
            equal = [g for g, c in cands.items() if legal_fold(c["legal"]) == mine]
            if len(equal) == 1 and sec_unique(equal[0]):
                return equal[0], "selected_equal_legal_name"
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
    # a same-name SEC group (all filers one legal entity, see _name_rules) is not a contest
    contested = {g: sids for g, sids in by_g.items()
                 if len(sids) > 1 and not all(result[x].get("same_name_group") for x in sids)}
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
        k = sec["k"]
        g, why = _select(sec, carriers[k], own, m,
                         sec_unique=lambda g, k=k: sum(1 for x in by_key[k] if legal_fold(secs[x]["legal"]) ==
                                                       legal_fold(carriers[k][g]["legal"])) == 1)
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
        if why == "selected_equal_legal_name":
            r["equal_name"] = "several_gleif_candidates"
        peers = by_key[sec["k"]]
        if rule == "name" and sum(1 for x in peers if secs[x]["jur"] == sec["jur"]) > 1:
            r["reason"] = "several_sec_candidates"
            # equal-legal-name tie-break: exactly one SEC peer and exactly one GLEIF carrier agree
            gl, mine = legal_fold(c["legal"]), legal_fold(sec["legal"])
            sec_side = [x for x in peers if legal_fold(secs[x]["legal"]) == gl]
            gl_side = [x for x, cx in carriers[sec["k"]].items() if legal_fold(cx["legal"]) == mine]
            if sec_side == [sid] and gl_side == [g]:
                r["reason"] = "merge"
                r["equal_name"] = "several_sec_candidates"
            else:
                # (v2) same-name SEC group: every SEC peer whose legal name, EDGAR tail dropped,
                # equals g's is in g's state of incorporation, states no LEI and has a compatible
                # HQ; g is the only GLEIF carrier equal to that name. One state registry does not
                # hold two companies of one name: the filers are one legal entity.
                gl_t = legal_fold(without_edgar_tail(c["legal"]))
                group = [x for x in peers if legal_fold(without_edgar_tail(secs[x]["legal"])) == gl_t]
                gl_eq = [x for x, cx in carriers[sec["k"]].items()
                         if legal_fold(without_edgar_tail(cx["legal"])) == gl_t]
                tailed = sum(1 for x in group if _EDGAR_TAIL.search((secs[x]["legal"] or "").upper().rstrip()))
                if (len(group) >= 2 and tailed >= len(group) - 1 and sid in group and gl_eq == [g]
                        and _us_state_jur(c["jur"]) and all(
                        secs[x]["jur"] == c["jur"] and not secs[x]["lei"] and
                        hq_compatible(secs[x]["hq"], c["hq"], secs[x]["jur"], c["jur"]) for x in group)):
                    r["reason"] = "merge"
                    r["equal_name"] = "same_name_sec_group"
                    r["same_name_group"] = True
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
    stats["equal_legal_name_tiebreak"] = dict(sorted(Counter(
        r["equal_name"] for r in result.values() if r.get("equal_name") and r["reason"].startswith("merged:")).items()))



# ---------------------------------------------------------------- register rules (rule:v5)

REGISTER_SOURCES = ("dol_form5500", "irs_eo_bmf", "fdic_institutions", "cms_providers", "fmcsa_census")
# Sources whose entities a CMS facility may join by name and place (rule cms_name_place).
CMS_TARGET_SOURCES = ("sec_edgar", "gleif_lei", "irs_eo_bmf", "dol_form5500")
EIN_SOURCES = ("dol_form5500", "irs_eo_bmf")


def names_agree(a_keys, b_keys) -> bool:
    """True when a name key of one side equals one of the other side (strict or loose key), or
    the significant words of one key are all in a key of the other and are at least two
    ("HILMAR CHEESE" / "HILMAR CHEESE CO INC"). One shared word alone ("KOCH" against "KOCH
    MODULAR PROCESS SYSTEMS") is not enough."""
    from . import match as m
    from .normalize import loose_key
    for a in a_keys:
        for b in b_keys:
            if not a or not b:
                continue
            if a == b or loose_key(a) == loose_key(b):
                return True
            sa, sb = set(m.name_profile(a)[1]), set(m.name_profile(b)[1])
            small, big = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
            if len(small) >= 2 and small <= big:
                return True
    return False


def _register_rules(con, stats: dict) -> None:
    """Merges of register entities (Form 5500 sponsors, exempt organisations, FDIC institutions
    and holding companies) into SEC/GLEIF entities, and of a Form 5500 sponsor into the exempt
    organisation with its EIN. See the module doc, "Register rules"."""
    from . import match as m

    refused = stats["register_not_merged"] = Counter()
    examples: dict[str, list[str]] = {}
    want = dict(con.execute("SELECT loser, survivor FROM temp.rs_want"))

    def canon(x):
        return want.get(x, x)

    stats["register_entities"] = {src: n for src, n in con.execute(f"""
        SELECT source_id, count(DISTINCT entity_id) FROM entity_identifier
        WHERE source_id IN ({",".join("?" * len(REGISTER_SOURCES))}) GROUP BY 1 ORDER BY 1""", REGISTER_SOURCES)}

    class _Reg(dict):
        """Register entity facts, read on first use (the registers hold many entities that
        no rule ever looks at, so they are not all held in memory)."""

        def __missing__(self, eid):
            r = con.execute(f"""
                SELECT min(i.source_id), e.legal_name, e.name_norm, e.hq_state, e.hq_city
                FROM entity e JOIN entity_identifier i ON i.entity_id = e.entity_id
                WHERE e.entity_id = ? AND i.source_id IN ({",".join("?" * len(REGISTER_SOURCES))})""",
                (eid, *REGISTER_SOURCES)).fetchone()
            if r is None or r[0] is None:
                raise KeyError(eid)
            value = {"source": r[0], "legal": r[1], "key": r[2], "hq": r[3], "city": m._city(r[4])}
            self[eid] = value
            return value

        def __contains__(self, eid):
            try:
                self[eid]
            except KeyError:
                return False
            return True

    reg = _Reg()
    keys_cache: dict[str, set] = {}

    def own_keys(eid):
        if eid not in keys_cache:
            keys_cache[eid] = {r[0] for r in con.execute(
                "SELECT name_norm FROM entity_name WHERE entity_id = ? AND name_kind IN ('legal','trading','as_written')"
                " AND source_id <> 'wikidata_brands'", (eid,))}   # brand aliases never support a merge
        return keys_cache[eid]

    members_of: dict[str, list[str]] = {}
    for lo, su in want.items():
        members_of.setdefault(su, []).append(lo)

    def group(t):
        """The target and every entity merged into it so far."""
        return [t] + members_of.get(t, [])

    def place(eid):
        r = con.execute("SELECT hq_state, jurisdiction FROM entity WHERE entity_id = ?", (eid,)).fetchone()
        return r[0], r[1]

    def note(reason, rid, target=None):
        refused[reason] += 1
        ex = examples.setdefault(reason, [])
        if len(ex) < 8:
            r = reg[rid]
            text = f"{r['source']} {r['legal']} [{rid}] {r['city'] or '-'}, {r['hq'] or '-'}"
            if target:
                t = con.execute("SELECT legal_name, hq_city, hq_state FROM entity WHERE entity_id = ?",
                                (target,)).fetchone()
                text += f" | {t[0]} [{target}] {t[1] or '-'}, {t[2] or '-'}"
            ex.append(text)

    new: list[tuple] = []
    outcome: dict[str, tuple] = {}

    def merge(rid, target, rule):
        want[rid] = target
        members_of.setdefault(target, []).append(rid)
        new.append((rid, target, rule))
        outcome[rid] = (f"merged:{rule}", target)

    def checks(rid, target) -> str | None:
        """None when the register entity may join target's group, else the refusal reason."""
        members = group(target)
        r = reg[rid]
        if not names_agree(own_keys(rid), set().union(*(own_keys(x) for x in members))):
            return "name_differs"
        hqs = [place(x) for x in members]
        if r["hq"] and not any(not hq or hq == r["hq"] for hq, _jur in hqs):
            return "hq_state_conflict"
        return None

    # ---- rule ein: a Form 5500 sponsor or exempt organisation whose EIN an SEC filer states
    pairs: dict[str, set] = {}
    for rid, sid in con.execute("""
            SELECT r.entity_id, s.entity_id FROM entity_identifier r
            JOIN entity_identifier s ON s.scheme = 'ein' AND s.value = r.value AND s.source_id = 'sec_edgar'
            WHERE r.scheme = 'ein' AND r.source_id IN (?,?)""", EIN_SOURCES):
        pairs.setdefault(rid, set()).add(sid)
    for rid in sorted(pairs):
        if rid not in reg:
            continue
        targets = {canon(x) for x in pairs[rid]}
        if len(targets) > 1:
            note("ein_on_several_sec", rid)
            outcome[rid] = ("refused:ein_on_several_sec", None)
            continue
        target = targets.pop()
        why = checks(rid, target)
        if why:
            note(f"ein_{why}", rid, target)
            outcome[rid] = (f"refused:ein_{why}", target)
            continue
        merge(rid, target, "ein")

    # ---- rule ein_register: a Form 5500 sponsor into the exempt organisation with its EIN
    for fid, iid in con.execute("""
            SELECT f.entity_id, i.entity_id FROM entity_identifier f
            JOIN entity_identifier i ON i.scheme = 'ein' AND i.value = f.value AND i.source_id = 'irs_eo_bmf'
            WHERE f.scheme = 'ein' AND f.source_id = 'dol_form5500' ORDER BY f.entity_id""").fetchall():
        if fid in want or fid not in reg or iid not in reg:
            continue
        target = canon(iid)
        why = checks(fid, target)
        if why:
            note(f"ein_register_{why}", fid, target)
            outcome.setdefault(fid, (f"refused:ein_register_{why}", target))
            continue
        merge(fid, target, "ein_register")

    # ---- rule fdic_lei: an FDIC institution whose LEI GLEIF holds
    fdic_lei: dict[str, set] = {}
    lei_owners: dict[str, set] = {}
    for fid, value, gid in con.execute("""
            SELECT f.entity_id, f.value, g.entity_id FROM entity_identifier f
            LEFT JOIN entity_identifier g ON g.scheme = 'lei' AND g.value = f.value AND g.source_id = 'gleif_lei'
            WHERE f.scheme = 'lei' AND f.source_id = 'fdic_institutions'"""):
        fdic_lei.setdefault(fid, set())
        lei_owners.setdefault(value, set()).add(fid)
        if gid:
            fdic_lei[fid].add(gid)
    states_lei = set(fdic_lei)
    lei_survivors = set()
    for fid in sorted(fdic_lei):
        gids = fdic_lei[fid]
        if not gids:
            note("fdic_lei_not_in_gleif", fid)
            outcome[fid] = ("refused:fdic_lei_not_in_gleif", None)
            continue
        shared = any(len(owners) > 1 for v, owners in lei_owners.items() if fid in owners)
        if shared or len({canon(g) for g in gids}) > 1:
            note("lei_claimed_by_several_fdic" if shared else "fdic_states_several_leis", fid)
            outcome[fid] = ("refused:lei_shared", None)
            continue
        target = canon(gids.pop())
        merge(fid, target, "fdic_lei")
        lei_survivors.add(target)

    # ---- rule fdic_name_place: same name key (legal names), same HQ state and city, one target
    fdic = [r[0] for r in con.execute("SELECT DISTINCT entity_id FROM entity_identifier WHERE source_id = "
                                      "'fdic_institutions' ORDER BY 1")
            if r[0] not in want and r[0] not in states_lei]
    chosen: dict[str, list[str]] = {}
    for fid in fdic:
        r = reg[fid]
        if len(r["key"].split()) < 2:
            refused["fdic_single_word_name"] += 1
            continue
        if not (r["hq"] and r["city"]):
            refused["fdic_no_hq"] += 1
            continue
        targets, elsewhere = set(), 0
        parens, legal = m.parentheticals(r["legal"]), r["legal"]
        for cid, cname, chq, ccity in con.execute("""
                SELECT n.entity_id, n.name, e.hq_state, e.hq_city FROM entity_name n
                JOIN entity e ON e.entity_id = n.entity_id
                WHERE n.name_norm = ? AND n.name_kind = 'legal'
                  AND (n.entity_id IN (SELECT entity_id FROM temp.rs_sec)
                       OR n.entity_id IN (SELECT entity_id FROM temp.rs_gl))""", (r["key"],)):
            if chq != r["hq"] or m._city(ccity) != r["city"]:
                elsewhere += 1
                continue
            if m.parentheticals(cname) != parens or m.form_differs(legal, cname):
                refused["fdic_namesake_contradicted"] += 1
                continue
            targets.add(canon(cid))
        if not targets:
            if elsewhere:
                note("fdic_namesakes_elsewhere", fid)
            continue
        if len(targets) > 1:
            note("fdic_several_targets", fid)
            outcome[fid] = ("refused:fdic_several_targets", None)
            continue
        t = targets.pop()
        if t in lei_survivors:
            note("target_has_fdic_lei_duplicate", fid, t)
            outcome[fid] = ("refused:target_has_fdic_lei_duplicate", t)
            continue
        chosen.setdefault(t, []).append(fid)
    for t, fids in sorted(chosen.items()):
        if len(fids) > 1:
            for fid in fids:
                note("fdic_target_paired_twice", fid, t)
                outcome[fid] = ("refused:fdic_target_paired_twice", t)
            continue
        merge(fids[0], t, "fdic_name_place")

    # ---- rule cms_name_place: a CMS facility into the one SEC/GLEIF/IRS/5500 group with its legal
    # name key at the same HQ state and city
    cms = [r[0] for r in con.execute("SELECT DISTINCT entity_id FROM entity_identifier WHERE source_id = "
                                     "'cms_providers' ORDER BY 1") if r[0] not in want]
    marks = ",".join("?" * len(CMS_TARGET_SOURCES))
    chosen = {}
    for cid in cms:
        r = reg[cid]
        if len(r["key"].split()) < 2 or not m.name_profile(r["key"])[1]:
            refused["cms_name_not_distinctive"] += 1
            continue
        if not (r["hq"] and r["city"]):
            refused["cms_no_hq"] += 1
            continue
        targets, elsewhere = set(), 0
        parens, legal = m.parentheticals(r["legal"]), r["legal"]
        for tid, tname, thq, tcity in con.execute(f"""
                SELECT n.entity_id, n.name, e.hq_state, e.hq_city FROM entity_name n
                JOIN entity e ON e.entity_id = n.entity_id
                WHERE n.name_norm = ? AND n.name_kind = 'legal' AND n.entity_id <> ?
                  AND EXISTS (SELECT 1 FROM entity_identifier i WHERE i.entity_id = n.entity_id
                              AND i.source_id IN ({marks}))""", (r["key"], cid, *CMS_TARGET_SOURCES)):
            if thq != r["hq"] or m._city(tcity) != r["city"]:
                elsewhere += 1
                continue
            if m.parentheticals(tname) != parens or m.form_differs(legal, tname):
                refused["cms_namesake_contradicted"] += 1
                continue
            targets.add(canon(tid))
        if not targets:
            if elsewhere:
                note("cms_namesakes_elsewhere", cid)
            continue
        if len(targets) > 1:
            note("cms_several_targets", cid)
            outcome[cid] = ("refused:cms_several_targets", None)
            continue
        chosen.setdefault(targets.pop(), []).append(cid)
    for t, cids in sorted(chosen.items()):
        if len(cids) > 1:
            for cid in cids:
                note("cms_target_paired_twice", cid, t)
                outcome[cid] = ("refused:cms_target_paired_twice", t)
            continue
        merge(cids[0], t, "cms_name_place")

    con.executemany("INSERT INTO temp.rs_want (loser, survivor, rule) VALUES (?,?,?)", new)
    con.executemany("INSERT OR REPLACE INTO temp.resolve_outcome VALUES (?,?,?)",
                    [(e, o, t) for e, (o, t) in sorted(outcome.items())])
    stats["register_not_merged"] = dict(sorted(refused.items()))
    stats["register_refusal_examples"] = examples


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
        # an undone merge restores 'active' (the only status EDGAR, Form 5500 and the IRS file
        # write), or 'inactive' for an FDIC entity whose identifiers carry an end date
        changes["unmerged"] = con.execute("""
            UPDATE entity SET merged_into = NULL,
                   status = CASE WHEN EXISTS (SELECT 1 FROM entity_identifier i WHERE i.entity_id = entity.entity_id
                                              AND i.source_id = 'fdic_institutions' AND i.valid_to IS NOT NULL)
                                 THEN 'inactive' ELSE 'active' END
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
