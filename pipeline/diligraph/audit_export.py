"""Audit sample: a fixed, stratified sample of published A/B matches for human review.

    rows = audit_export.run(con, n=300, seed="audit-v1")   # after export (needs family.tier)

Population: record_match rows of grade A or B whose entity (resolved to its survivor) is a
member of a family with tier 'page', on records that are not withdrawn and have an http(s)
official_url, i.e. matches shown on a company page.

Strata (``stratum``, from the match evidence written by ``match``; a leading
``match.PREDATES_TAG`` is ignored):
  A                      every A row
  B:distinctive_name     "distinctive name ("
  B:established_name     "established name:"
  B:established_single   "established single-word name"
  B:former_name          "former name in use"
  B:one_substantial      "one substantial"
  B:other                any other B row (manual decisions; drawn only to fill)
Targets: n // 3 A rows (100 of 300), the rest split evenly over the five named B strata.
Rows are drawn in order of sha256(seed|record_id|party_seq|entity_id), round-robin over
the strata, never more than ``PER_FAMILY`` (3) rows from one family. When a stratum runs
short its slots are filled from the other B strata (B:other included), then from A.
The same database and seed always give the same rows in the same order.

Each row carries what a reviewer needs to judge whether the named party is the matched
entity: the party as written, the case (title, date, agency, statutes, programs, law
sections, penalty, official_url), every facility of the case (name, city, state; at most
``FACILITY_CAP``, with the total), co-defendants (at most 8, with the total), the entity
(legal name, other names with kinds and dates, lei/cik/ticker, HQ, jurisdiction, SIC),
its family (top, size, slug) and the decision (grade, method, confidence, evidence,
owner at the event, predates flag). No ein: the sample is published on the reports branch.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict

from . import match, resolve

PER_FAMILY = 3
FACILITY_CAP = 25
CODEFENDANT_CAP = 8
NAME_CAP = 20
B_STRATA = ("B:distinctive_name", "B:established_name", "B:established_single", "B:former_name",
            "B:one_substantial")
_MARKERS = (("established single-word name", "B:established_single"),
            ("established name:", "B:established_name"),
            ("distinctive name (", "B:distinctive_name"),
            ("former name in use", "B:former_name"),
            ("one substantial", "B:one_substantial"))
PUBLIC_SCHEMES = ("cik", "lei", "ticker")


def stratum(grade: str, evidence: str | None) -> str:
    if grade == "A":
        return "A"
    text = evidence or ""
    if text.startswith(match.PREDATES_TAG):
        text = text.split("]", 1)[-1]
    for marker, name in _MARKERS:
        if marker in text:
            return name
    return "B:other"


def _ok_url(url) -> bool:
    return bool(url) and str(url).strip().lower().startswith(("https://", "http://"))


def select(cands: list[dict], n: int) -> list[dict]:
    """cands: dicts with 'stratum', 'family_id', 'hash'. Deterministic stratified draw."""
    buckets: dict[str, list[dict]] = defaultdict(list)
    for c in sorted(cands, key=lambda c: c["hash"]):
        buckets[c["stratum"]].append(c)
    targets = {"A": n // 3}
    rest = n - targets["A"]
    for i, s in enumerate(B_STRATA):
        targets[s] = rest // len(B_STRATA) + (1 if i < rest % len(B_STRATA) else 0)
    taken: list[dict] = []
    per_family: Counter = Counter()
    pos: Counter = Counter()
    got: Counter = Counter()

    def take_one(s: str) -> bool:
        items = buckets.get(s, [])
        while pos[s] < len(items):
            c = items[pos[s]]
            pos[s] += 1
            if per_family[c["family_id"]] < PER_FAMILY:
                per_family[c["family_id"]] += 1
                got[s] += 1
                taken.append(c)
                return True
        return False

    def rounds(strata, limit):
        progress = True
        while progress and len(taken) < n:
            progress = False
            for s in strata:
                if len(taken) >= n:
                    break
                if limit(s) and take_one(s):
                    progress = True

    rounds(("A",) + B_STRATA, lambda s: got[s] < targets[s])
    rounds(B_STRATA + ("B:other",), lambda s: True)
    rounds(("A",), lambda s: True)
    order = {s: i for i, s in enumerate(("A",) + B_STRATA + ("B:other",))}
    return sorted(taken, key=lambda c: (order[c["stratum"]], c["hash"]))


def run(con, n: int = 300, seed: str = "audit-v1") -> list[dict]:
    resolve.canon_table(con)
    cands = []
    for r in con.execute("""
            SELECT m.record_id, m.party_seq, coalesce(c.canon_id, m.entity_id) AS eid, m.grade, m.evidence,
                   fm.family_id, r.official_url
            FROM record_match m
            JOIN record r ON r.record_id = m.record_id
            LEFT JOIN temp.canon c ON c.entity_id = m.entity_id
            JOIN family_member fm ON fm.entity_id = coalesce(c.canon_id, m.entity_id)
            JOIN family f ON f.family_id = fm.family_id
            WHERE m.grade IN ('A', 'B') AND f.tier = 'page' AND r.withdrawn_at IS NULL"""):
        if not _ok_url(r["official_url"]):
            continue
        key = f"{seed}|{r['record_id']}|{r['party_seq']}|{r['eid']}"
        cands.append({"record_id": r["record_id"], "party_seq": r["party_seq"], "entity_id": r["eid"],
                      "family_id": r["family_id"], "stratum": stratum(r["grade"], r["evidence"]),
                      "hash": hashlib.sha256(key.encode("utf-8")).hexdigest()})
    return [_row(con, c) for c in select(cands, n)]


def _group(con, eid: str) -> list[str]:
    return [eid] + [r[0] for r in con.execute(
        "SELECT entity_id FROM temp.canon WHERE canon_id = ? ORDER BY entity_id", (eid,))]


def _row(con, c: dict) -> dict:
    rid, seq, eid = c["record_id"], c["party_seq"], c["entity_id"]
    m = con.execute("""
        SELECT m.grade, m.method, m.confidence, m.evidence, m.owner_at_event, m.decided_by, p.name_as_written,
               p.role, r.title, r.event_date, r.resolved_date, r.agency, r.source_id, r.status, r.amount_usd,
               r.amount_kind, r.official_url, r.extra_json
        FROM record_match m JOIN record_party p ON p.record_id = m.record_id AND p.party_seq = m.party_seq
        JOIN record r ON r.record_id = m.record_id
        WHERE m.record_id = ? AND m.party_seq = ? AND m.entity_id IN (SELECT ? UNION
              SELECT entity_id FROM temp.canon WHERE canon_id = ?)
        ORDER BY m.grade, m.entity_id LIMIT 1""", (rid, seq, eid, eid)).fetchone()
    extra = json.loads(m["extra_json"]) if m["extra_json"] else {}
    case = {k: extra[k] for k in ("statutes", "programs", "law_sections", "law_sections_total", "violation_types",
                                  "enforcement_types", "case_number") if extra.get(k)}
    parties = con.execute("SELECT party_seq, role, name_as_written, addr_city, addr_state FROM record_party "
                          "WHERE record_id = ? ORDER BY party_seq", (rid,)).fetchall()
    facilities = [{"name": p["name_as_written"], "city": p["addr_city"], "state": p["addr_state"]}
                  for p in parties if p["role"] == "facility"]
    codef = [p["name_as_written"] for p in parties
             if p["role"] in ("defendant", "respondent") and p["party_seq"] != seq]
    group = _group(con, eid)
    marks = ",".join("?" * len(group))
    e = con.execute("SELECT legal_name, entity_kind, status, jurisdiction, hq_city, hq_state, sic FROM entity "
                    "WHERE entity_id = ?", (eid,)).fetchone()
    names = [{"name": r[0], "kind": r[1], "valid_from": r[2], "valid_to": r[3]} for r in con.execute(
        f"SELECT DISTINCT name, name_kind, valid_from, valid_to FROM entity_name WHERE entity_id IN ({marks}) "
        "AND name_kind IN ('legal', 'former', 'trading') ORDER BY name_kind, name, valid_from", group)]
    idents: dict[str, list[str]] = {}
    for scheme, value in con.execute(
            f"SELECT DISTINCT scheme, value FROM entity_identifier WHERE entity_id IN ({marks}) "
            f"AND scheme IN ({','.join('?' * len(PUBLIC_SCHEMES))}) ORDER BY scheme, value",
            group + list(PUBLIC_SCHEMES)):
        idents.setdefault(scheme, []).append(value)
    sic = e["sic"] or next((r[0] for r in con.execute(
        f"SELECT sic FROM entity WHERE entity_id IN ({marks}) AND sic IS NOT NULL ORDER BY entity_id", group)), None)
    fam = con.execute("""SELECT f.family_id, f.slug, f.display_name, f.top_entity_id,
                         (SELECT count(*) FROM family_member x WHERE x.family_id = f.family_id) AS size
                         FROM family f WHERE f.family_id = ?""", (c["family_id"],)).fetchone()
    owner = None
    if m["owner_at_event"]:
        o = con.execute("SELECT legal_name FROM entity WHERE entity_id = ?", (m["owner_at_event"],)).fetchone()
        owner = {"entity_id": m["owner_at_event"], "name": o[0] if o else None}
    return {
        "stratum": c["stratum"], "record_id": rid, "party_seq": seq,
        "party_name": m["name_as_written"], "party_role": m["role"],
        "case": {"title": m["title"], "event_date": m["event_date"], "resolved_date": m["resolved_date"],
                 "agency": m["agency"], "source": m["source_id"], "status": m["status"],
                 "penalty_usd": m["amount_usd"], "amount_kind": m["amount_kind"], "official_url": m["official_url"],
                 **case},
        "facilities": facilities[:FACILITY_CAP], "facilities_total": len(facilities),
        "co_defendants": codef[:CODEFENDANT_CAP], "co_defendants_total": len(codef),
        "entity": {"entity_id": eid, "legal_name": e["legal_name"], "entity_kind": e["entity_kind"],
                   "status": e["status"], "other_names": names[:NAME_CAP], "other_names_total": len(names),
                   "identifiers": idents, "hq_city": e["hq_city"], "hq_state": e["hq_state"],
                   "jurisdiction": e["jurisdiction"], "sic": sic},
        "family": {"family_id": fam["family_id"], "slug": fam["slug"], "top": fam["display_name"],
                   "top_entity_id": fam["top_entity_id"], "size": fam["size"]},
        "match": {"grade": m["grade"], "method": m["method"], "confidence": m["confidence"],
                  "evidence": m["evidence"], "decided_by": m["decided_by"], "owner_at_event": owner,
                  "predates_recorded_ownership": (m["evidence"] or "").startswith(match.PREDATES_TAG)},
    }


def write(rows: list[dict], path) -> dict:
    from pathlib import Path
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"rows": len(rows), "by_stratum": dict(sorted(Counter(r["stratum"] for r in rows).items())),
            "families": len({r["family"]["family_id"] for r in rows}), "bytes": path.stat().st_size}
