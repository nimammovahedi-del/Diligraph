"""Static export: the public company records as plain files for static hosting.

    stats = export.run(con, "build/site", page_families=500, built_at="2026-12-01T06:00:00Z")

Runs after families. Nothing here is read at request time: the host serves these files
as they are (Cloudflare Workers static assets, free plan: 20,000 files per deploy, 25 MiB
per file; this module stops at ``config.MAX_STATIC_FILES`` and ``MAX_FILE_BYTES``).

Tiers
-----
``families.rank_families(con, page_families, where='record_count > 0')``: the first
``page_families`` families by A+B record_count, then penalty total (both descending), then
family_id get tier 'page'. Every other family with at least one A/B/C match is exported as
'tail'. Families with no A/B/C match are not exported at all.

Files
-----
``out_dir`` must be absent, empty or a previous export (it is removed first). Files are
written to ``<out_dir>.partial`` and renamed to ``out_dir`` only when everything was
written within the limits; on any error the partial directory is removed and ``out_dir``
does not exist, so a failed export can never be uploaded.

  index.html                        product name, one sentence, search box, top 100 families
  c/<slug>/index.html               one per page-tier family
  t/index.html                      tail families, rendered in the browser from the bundle
  api/v1/index.json                 build time, counts, schema version, endpoints
  api/v1/companies.json             every page-tier family: slug, name, record_count, penalty_total_usd
  api/v1/company/<slug>.json        one per page-tier family
  api/v1/tail/<hh>.json             256 bundles, hh = first 2 hex chars of sha256(slug):
                                    {slug: company object, records and possible matches
                                    capped at TAIL_RECORD_CAP}
  search/manifest.json              shard list
  search/<prefix>.json              [[name, slug, tier, record_count], ...]

Company object
--------------
family_id, slug, display_name, tier, top_entity (name, identifiers, hq, jurisdiction),
members (member entities named in a published record: identifiers, hq, ownership chain to
the top, owned_since, counts), totals (A/B only: records_confirmed, summaries, record_count,
same_matter_folded, penalty_total_usd, penalty_folded_usd, by_decade, by_agency, by_source;
possible_match_count), records (grade A/B; each with match_why, the reason
it is attached in plain words, from ``site.match_why``), possible_matches
(grade C, ``POSSIBLE_CAP`` on a page, labelled unconfirmed), records_not_shown,
possible_matches_not_shown, sources (name, publisher, licence, home_url of each source with a
row shown; a CC BY source's attribution is its licence text). Identifiers are lei, cik and
ticker only (never ein); record_party identifiers are never exported.

Each record carries record_type. Records of a type in ``SUMMARY_TYPES`` (FastDOL
'violation_summary': one row per employer aggregating many agency records) also carry
summary_label and summary, and the page shows the label and the summary text under the
title, with "summary, undated" in the date column, so they never read as a single action.

Per family each record appears once: in ``records`` when any of its matches to the family
is A or B (the best match is shown: A over B, then confidence, party_seq, entity_id),
otherwise in ``possible_matches`` (best C). Skipped and counted: records withdrawn by the
source and records without an http(s) official_url. Totals are computed from what is
published, so they can be lower than family.record_count. ``predates_recorded_ownership``
is true when match tagged the row (``match.PREDATES_TAG``) or the event date is before
``Ownership.owned_since`` of the matched entity; such rows carry the label "before recorded
ownership by <family display name>".

Records: one number (``records_confirmed``)
-------------------------------------------
Every "records" count shown for a family (company page header, chart caption and At a glance,
directory, landing lists, state and agency pages, compare, search rows, companies.json, CSV) is
``totals.records_confirmed``: confirmed (A/B) records without summary rows (``SUMMARY_TYPES``) and
without the later case numbers of one matter (below). Summary rows are ``totals.summaries``, always
shown apart ("+ 53 summaries"), never added in. ``record_count`` keeps its old meaning (every A/B row)
in the JSON; search rows carry both ([name, slug, tier, record_count, records_confirmed]); the CSV
column ``counted_in_records`` says which rows make the number. Families are ranked by it.

Same matter (``same_matter``)
-----------------------------
EPA ECHO often files one settlement under several case numbers (per statute or region, a judicial
case and its administrative twin), each case carrying the full federal penalty. Within a family,
confirmed records of the same source and agency (not summaries) with the same amount of at least
``SAME_MATTER_MIN_USD`` are one matter when they share an ECHO enforcement conclusion id (primary,
from the collector's ``conclusions[].id``), else a DOJ docket number, else the exact event date
(fallback, any source). Every record stays in ``records``; the later ones carry ``same_matter_as``
(the first record's id) and ``same_matter_label`` (``SAME_MATTER_LABEL``), the first one
``same_matter_records`` and ``same_matter_basis``. The amount counts once in every total (family
totals, buckets, largest amounts, directory, agency and state totals, the landing penalties figure);
the company page shows the matter as one row with the other case numbers listed under it. Stats:
``same_matter_groups``, ``same_matter_records_folded``, ``amount_removed_from_totals`` (per family),
``same_matter_by_basis`` and ``same_matter_largest`` (``SAME_MATTER_REPORT`` groups).

Search
------
Names: family display name, legal names of member entities named in a published record,
and former names of the top and of those members. Key = NFKD, lower case, only [a-z0-9]
kept (``search_key``; the inline script does the same). Each name goes to the shard named by
the first 2 key characters; a shard over ``SEARCH_SHARD_BYTES`` is split on one more
character (repeatedly), names whose key is exactly the parent prefix staying in the parent.
The browser loads the longest listed shard that prefixes the query. Names with an empty key
(no Latin letters or digits) are not searchable and counted.

Output is byte-identical for the same database and ``built_at`` (which appears only in
api/v1/index.json): keys sorted, every list in a fixed order.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import time
import unicodedata
from collections import defaultdict
from pathlib import Path

from . import config, families, match, resolve, site
from .sources import violations
from .site import GRADE_TEXT, HOW_MADE, company_html, search_key, tail_html  # noqa: F401

SCHEMA_VERSION = 1
POSSIBLE_CAP = 200
TAIL_RECORD_CAP = 50
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
ASSET_FILES = ("site.css", "site.js", "sg-latin.woff2", "sg-latin-ext.woff2")
# index, companies, method, docs, 404, t, favicon, _headers, companies.json, index.json, manifest + assets
FIXED_FILES = 15 + len(site.STATES) + len(ASSET_FILES)     # + states index, agencies, employer summaries, compare, one per state
MAX_FILE_BYTES = 20 * 1024 * 1024
SEARCH_SHARD_BYTES = 1024 * 1024
SEARCH_MAX_PREFIX = 8
PUBLIC_SCHEMES = ("cik", "lei", "ticker")
SAFE_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,119}$")

# Record types that summarise many records (one row per employer, not one action): shown with
# this label and the record's summary text, never as a single enforcement action.
TRACKED_SOURCE = "aftermath_ftc_orders"
TRACKED_LABEL = "FTC order. Its obligations are tracked by Decretal."
# The employer summary rows of the FastDOL compilation: their per-agency figures are exported as
# ``summary_parts`` (one group per agency with a non-zero figure) and counted per agency apart from the
# agency's own records, never added into them and never summed across agencies.
EMPLOYER_SUMMARY_SOURCE = violations.SOURCE_ID
_SHORT_LABELS = {"epa_noncompliance_quarters": "non-compliant quarters", "nlrb_ulp_cases": "unfair labor practice cases",
                 "nlrb_representation_cases": "representation cases"}
SUMMARY_COLUMNS = {agency: [(canon, _SHORT_LABELS.get(canon, many).capitalize(), violations.COLUMNS[canon][0] == "money")
                            for canon, _one, many in figs] for agency, figs in violations.AGENCY_FIGURES}
SUMMARY_TYPES = {"violation_summary": "Summary across agencies, not a single enforcement action",
                 "assessed_violation_summary": "Summary of MSHA assessed violations at one mine, not a single enforcement action",
                 "noncompliance_summary": "Summary of BSEE incidents of noncompliance for one operator in one year, not a single action"}


# Same matter (one settlement filed under several case numbers): see ``same_matter``.
SAME_MATTER_MIN_USD = 10_000
SAME_MATTER_LABEL = "Filed under more than one case number; counted once"
SAME_MATTER_REPORT = 15
MATTER_BASES = ("conclusion", "doj_docket", "date_amount")    # strongest tie first


class ExportError(RuntimeError):
    pass


# ---------------------------------------------------------------- helpers

def _json(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tail_shard(slug: str) -> str:
    return _sha(slug)[:2]


def safe_slug(slug: str | None, family_id: str) -> str:
    """The slug if it is a safe path segment, else a slugified one with a hash of the id."""
    if slug and SAFE_SLUG.match(slug):
        return slug
    base = families.slugify(slug or "") or "family"
    return f"{base[:80]}-{_sha(family_id)[:8]}"


def _ok_url(url: str | None) -> bool:
    return bool(url) and re.match(r"^https?://[^\s<>\"']+$", url.strip()) is not None


def _e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _money(value) -> str:
    if value is None:
        return ""
    return f"${value:,.0f}" if float(value).is_integer() else f"${value:,.2f}"


def _date_desc(rows: list[dict]) -> list[dict]:
    rows = sorted(rows, key=lambda r: r["record_id"])
    return sorted(rows, key=lambda r: r["event_date"] or "", reverse=True)


def summary_parts(extra_json: str | None) -> list[dict]:
    """[{agency, items: [{key, label, value, money}]}] from an employer summary's stored figures: only agencies
    with a non-zero figure, items in the collector's order, zero and missing items left out."""
    try:
        figures = (json.loads(extra_json or "{}") or {}).get("figures") or {}
    except ValueError:
        return []
    out = []
    for agency, cols in SUMMARY_COLUMNS.items():
        items = [{"key": canon, "label": label, "value": figures[canon], "money": money}
                 for canon, label, money in cols
                 if isinstance(figures.get(canon), (int, float)) and not isinstance(figures.get(canon), bool)
                 and figures[canon]]
        if items:
            out.append({"agency": agency, "items": items})
    if figures.get("debarred") is True:
        out.append({"agency": "SAM.gov", "items": [{"key": "debarred", "label": "Debarment flag", "value": "yes",
                                                    "money": False}]})
    return out


def _employer_summaries(companies: dict, order: list[str], con) -> dict:
    """Confirmed employer summary rows (each once, under its best-ranked family), the counts per agency and by
    number of agencies, and the same counts over every loaded row for the landing page."""
    seen: dict[str, dict] = {}
    for fid in order:
        c = companies[fid]
        for r in c["records"]:
            if r["source"] != EMPLOYER_SUMMARY_SOURCE or r["record_id"] in seen:
                continue
            parts = {p["agency"]: {i["key"]: i["value"] for i in p["items"]} for p in r.get("summary_parts") or []}
            seen[r["record_id"]] = {"employer": r["title"] or r["party_name"], "location": r.get("location") or "",
                                    "slug": c["slug"], "tier": c["tier"], "family": c["display_name"],
                                    "figures": parts}
    rows = [seen[k] for k in sorted(seen)]
    per_agency = {a: sum(1 for r in rows if a in r["figures"]) for a in SUMMARY_COLUMNS}
    by_n: dict[int, int] = {}
    for r in rows:
        n = sum(1 for a in r["figures"] if a in SUMMARY_COLUMNS)
        by_n[n] = by_n.get(n, 0) + 1
    loaded = {a: 0 for a in SUMMARY_COLUMNS}
    groups: dict[str, int] = {}
    for (extra,) in con.execute("SELECT extra_json FROM record WHERE source_id = ? AND withdrawn_at IS NULL",
                                (EMPLOYER_SUMMARY_SOURCE,)):
        agencies = {p["agency"] for p in summary_parts(extra)} & set(loaded)
        for a in agencies:
            loaded[a] += 1
        for g in {site.SUMMARY_AGENCY_GROUP[a] for a in agencies}:
            groups[g] = groups.get(g, 0) + 1
    return {"rows": rows, "per_agency": per_agency, "by_agencies": by_n, "loaded_per_agency": loaded,
            "loaded_per_group": groups, "columns": SUMMARY_COLUMNS}


# ---------------------------------------------------------------- gathering

def matter_keys(source: str | None, extra_json: str | None) -> dict:
    """Identifiers that tie several records of one source to one matter: for EPA ECHO cases the
    enforcement conclusion ids (ENF_CONCLUSION_ID, kept by the collector since this was added) and the
    DOJ docket number. Empty for every other source (the date + amount rule applies alone)."""
    if source != "epa_echo_cases" or not extra_json:
        return {}
    try:
        extra = json.loads(extra_json) or {}
    except ValueError:
        return {}
    out = {}
    ids = sorted({str(c["id"]) for c in extra.get("conclusions") or [] if isinstance(c, dict) and c.get("id")})
    if ids:
        out["conclusion"] = ids
    docket = (extra.get("doj_docket") or "").strip()
    if docket:
        out["doj_docket"] = docket
    return out


def _load(con, own, stats, keys: dict | None = None) -> tuple[dict, dict]:
    """family_id -> {'records': [...], 'possible': [...]} and entity ids named. ``keys`` (when given) is
    filled with record_id -> ``matter_keys`` for the confirmed records that have any."""
    rows = con.execute(f"""
        SELECT fm.family_id, m.record_id, m.party_seq, coalesce(c.canon_id, m.entity_id) AS eid, m.grade,
               m.method, m.confidence, m.evidence, p.name_as_written AS party, r.source_id, r.agency, r.title,
               r.event_date, r.status, r.amount_usd, r.amount_kind, r.official_url, r.withdrawn_at,
               r.record_type, r.summary, r.extra_json, r.addr_city, r.addr_state
        FROM record_match m
        JOIN record r ON r.record_id = m.record_id
        JOIN record_party p ON p.record_id = m.record_id AND p.party_seq = m.party_seq
        LEFT JOIN temp.canon c ON c.entity_id = m.entity_id
        JOIN family_member fm ON fm.entity_id = coalesce(c.canon_id, m.entity_id)
        WHERE m.grade IN ('A', 'B', 'C')""").fetchall()
    best: dict[tuple, tuple] = {}
    skipped_url, skipped_withdrawn = set(), set()
    for r in rows:
        if r["withdrawn_at"]:
            skipped_withdrawn.add(r["record_id"])
            continue
        if not _ok_url(r["official_url"]):
            skipped_url.add(r["record_id"])
            continue
        k = (r["family_id"], r["record_id"])
        rank = (r["grade"], -(r["confidence"] or 0), r["party_seq"], r["eid"])
        if k not in best or rank < best[k][0]:
            best[k] = (rank, r)
    stats["skipped_missing_official_url"] = len(skipped_url)
    stats["skipped_withdrawn"] = len(skipped_withdrawn)
    since_cache: dict[str, str | None] = {}
    out: dict = defaultdict(lambda: {"records": [], "possible": []})
    for (fid, rid), (_rank, r) in sorted(best.items()):
        eid = r["eid"]
        if eid not in since_cache:
            since_cache[eid] = own.owned_since(eid)
        since = since_cache[eid]
        predates = (r["evidence"] or "").startswith(match.PREDATES_TAG) or \
            bool(r["event_date"] and since and r["event_date"] < since)
        item = {"record_id": rid, "source": r["source_id"], "agency": r["agency"], "title": r["title"],
                "event_date": r["event_date"], "status": r["status"], "penalty_usd": r["amount_usd"],
                "amount_kind": r["amount_kind"], "official_url": r["official_url"].strip(),
                "party_name": r["party"], "matched_entity_id": eid, "grade": r["grade"], "method": r["method"],
                "evidence": r["evidence"], "predates_recorded_ownership": predates,
                "record_type": r["record_type"],
                "match_why": site.match_why(r["grade"], r["method"], r["evidence"])}
        if r["record_type"] in SUMMARY_TYPES:
            item["summary_label"] = SUMMARY_TYPES[r["record_type"]]
            item["summary"] = r["summary"]
        if r["source_id"] == EMPLOYER_SUMMARY_SOURCE:
            parts = summary_parts(r["extra_json"])
            if parts:
                item["summary_parts"] = parts
            if r["addr_city"] or r["addr_state"]:
                item["location"] = ", ".join(x for x in (r["addr_city"], r["addr_state"]) if x)
        if r["source_id"] == TRACKED_SOURCE:
            item["note_label"] = TRACKED_LABEL
            item["summary"] = r["summary"]
            try:
                more = (json.loads(r["extra_json"] or "{}") or {}).get("aftermath_page_url")
            except ValueError:
                more = None
            if _ok_url(more):
                item["more_url"] = more.strip()
        if keys is not None and r["grade"] in config.PAGE_GRADES and rid not in keys:
            mk = matter_keys(r["source_id"], r["extra_json"])
            if mk:
                keys[rid] = mk
        out[fid]["records" if r["grade"] in config.PAGE_GRADES else "possible"].append(item)
    return dict(out), since_cache


class _Entities:
    """Entity facts for the ids needed, merged duplicates' identifiers and names included."""

    def __init__(self, con, ids: set[str]):
        con.execute("DROP TABLE IF EXISTS temp.exp_ent")
        con.execute("CREATE TEMP TABLE exp_ent (entity_id TEXT PRIMARY KEY)")
        con.executemany("INSERT INTO temp.exp_ent VALUES (?)", ((i,) for i in sorted(ids)))
        con.execute("DROP TABLE IF EXISTS temp.exp_grp")
        con.execute("""CREATE TEMP TABLE exp_grp AS
            SELECT entity_id AS member, entity_id AS canon FROM temp.exp_ent
            UNION SELECT c.entity_id, c.canon_id FROM temp.canon c JOIN temp.exp_ent x ON x.entity_id = c.canon_id""")
        self.info = {r["entity_id"]: dict(r) for r in con.execute("""
            SELECT e.entity_id, e.legal_name, e.jurisdiction, e.hq_city, e.hq_state, e.sic, e.status
            FROM entity e JOIN temp.exp_ent x USING (entity_id)""")}
        self.idents: dict[str, dict] = defaultdict(dict)
        for canon, scheme, value in con.execute(f"""
                SELECT DISTINCT g.canon, i.scheme, i.value FROM temp.exp_grp g
                JOIN entity_identifier i ON i.entity_id = g.member
                WHERE i.scheme IN ({','.join('?' * len(PUBLIC_SCHEMES))})
                ORDER BY 1, 2, 3""", PUBLIC_SCHEMES):
            self.idents[canon].setdefault(scheme, []).append(value)
        self.names: dict[str, list[dict]] = defaultdict(list)
        for canon, name, kind, vf, vt in con.execute("""
                SELECT DISTINCT g.canon, n.name, n.name_kind, n.valid_from, n.valid_to FROM temp.exp_grp g
                JOIN entity_name n ON n.entity_id = g.member
                WHERE n.name_kind IN ('legal', 'former', 'trading')
                ORDER BY 1, 3, 2, 4, 5"""):
            self.names[canon].append({"name": name, "kind": kind, "valid_from": vf, "valid_to": vt})
        con.execute("DROP TABLE IF EXISTS temp.exp_grp")
        con.execute("DROP TABLE IF EXISTS temp.exp_ent")
        self.con = con
        self._name_cache: dict[str, str] = {}

    def name(self, eid: str) -> str:
        if eid in self.info:
            return self.info[eid]["legal_name"]
        if eid not in self._name_cache:
            r = self.con.execute("SELECT legal_name FROM entity WHERE entity_id = ?", (eid,)).fetchone()
            self._name_cache[eid] = r[0] if r else eid
        return self._name_cache[eid]

    def public(self, eid: str) -> dict:
        e = self.info.get(eid, {})
        return {"entity_id": eid, "name": e.get("legal_name") or self.name(eid),
                "identifiers": {k: list(v) for k, v in sorted(self.idents.get(eid, {}).items())},
                "hq_city": e.get("hq_city"), "hq_state": e.get("hq_state"),
                "jurisdiction": e.get("jurisdiction")}


def is_summary(r: dict) -> bool:
    return r.get("record_type") in SUMMARY_TYPES


def counted(r: dict) -> bool:
    """True when a confirmed record counts in ``records_confirmed``: not a summary row and not a later
    case number of a matter already counted (``same_matter_as``). The one definition of "records"."""
    return not is_summary(r) and not r.get("same_matter_as")


def same_matter(records: list[dict], keys: dict) -> list[dict]:
    """Group a family's confirmed records that are one matter filed under several case numbers, and mark
    every record after the first of a group: ``same_matter_as`` (the first record's id) and
    ``same_matter_label``; the first gets ``same_matter_records`` (the others: id, title, url) and
    ``same_matter_basis``. Only records of the same source and agency, not summaries, with the same
    amount of at least SAME_MATTER_MIN_USD are grouped, and then only when they share an EPA ECHO
    enforcement conclusion id ('conclusion'), else a DOJ docket number ('doj_docket'), else the exact
    event date ('date_amount', the fallback for every source). First = earliest date, then record id.
    Returns the groups: [{basis, records (first first), amount}]."""
    buckets: dict[tuple, list[dict]] = defaultdict(list)
    for r in records:
        amt = r.get("penalty_usd")
        if is_summary(r) or not amt or amt < SAME_MATTER_MIN_USD:
            continue
        buckets[(r["source"], r.get("agency") or "", round(float(amt), 2))].append(r)
    groups = []
    for (_src, _ag, amount), rows in sorted(buckets.items()):
        if len(rows) < 2:
            continue
        parent = {r["record_id"]: r["record_id"] for r in rows}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def values(r, kind):
            if kind == "date_amount":
                return [r["event_date"]] if r.get("event_date") else []
            v = keys.get(r["record_id"], {}).get(kind)
            return v if isinstance(v, list) else [v] if v else []

        for kind in MATTER_BASES:
            seen: dict[str, str] = {}
            for r in sorted(rows, key=lambda r: r["record_id"]):
                for v in values(r, kind):
                    a, b = find(seen.setdefault(v, r["record_id"])), find(r["record_id"])
                    if a != b:
                        parent[max(a, b)] = min(a, b)
        members: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            members[find(r["record_id"])].append(r)
        for group in members.values():
            if len(group) < 2:
                continue
            # the strongest tie found inside the group names its basis
            how = next(k for k in MATTER_BASES
                       if k == "date_amount" or len({v for r in group for v in values(r, k)})
                       < sum(len(values(r, k)) for r in group))
            group.sort(key=lambda r: (r["event_date"] or "9999", r["record_id"]))
            first = group[0]
            first["same_matter_basis"] = how
            first["same_matter_records"] = [{"record_id": r["record_id"], "title": r["title"],
                                             "official_url": r["official_url"], "event_date": r["event_date"]}
                                            for r in group[1:]]
            for r in group[1:]:
                r["same_matter_as"] = first["record_id"]
                r["same_matter_label"] = SAME_MATTER_LABEL
            groups.append({"basis": how, "records": group, "amount": amount})
    return groups


def _totals(records: list[dict]) -> dict:
    """Totals of a family's confirmed (A/B) records. ``records_confirmed`` is the one "records" number the
    site shows: no summary rows, no later case numbers of a matter counted once (``counted``);
    ``summaries`` is the number of summary rows, shown apart and never added in. ``record_count`` keeps its
    old meaning (every A/B row, summaries and same-matter rows included). Amounts of a same-matter
    group count once in every penalty figure (``penalty_folded_usd`` is what was left out). Each bucket of
    by_decade / by_agency / by_source has ``records`` (old meaning), ``records_confirmed``, ``summaries``
    and ``penalty_usd``."""
    def bump(d, key, r):
        x = d.setdefault(key, {"records": 0, "records_confirmed": 0, "summaries": 0, "penalty_usd": 0.0})
        x["records"] += 1
        x["records_confirmed"] += 1 if counted(r) else 0
        x["summaries"] += 1 if is_summary(r) else 0
        if not r.get("same_matter_as"):
            x["penalty_usd"] = round(x["penalty_usd"] + (r["penalty_usd"] or 0.0), 2)
    dec, agency, source = {}, {}, {}
    total = folded = 0.0
    for r in sorted(records, key=lambda r: r["record_id"]):
        if r.get("same_matter_as"):
            folded += r["penalty_usd"] or 0.0
        else:
            total += r["penalty_usd"] or 0.0
        bump(dec, (r["event_date"][:3] + "0s") if r["event_date"] else "undated", r)
        bump(agency, r["agency"] or "unknown", r)
        bump(source, r["source"], r)
    return {"record_count": len(records), "records_confirmed": sum(1 for r in records if counted(r)),
            "summaries": sum(1 for r in records if is_summary(r)),
            "same_matter_folded": sum(1 for r in records if r.get("same_matter_as")),
            "penalty_total_usd": round(total, 2), "penalty_folded_usd": round(folded, 2),
            "by_decade": dec, "by_agency": agency, "by_source": source}


def _company(fam: dict, data: dict, ents: _Entities, own, since: dict, *, record_cap: int | None,
             possible_cap: int, sources: dict | None = None, family_size: int | None = None,
             keys: dict | None = None, groups: list | None = None) -> dict:
    records = _date_desc(data["records"])
    possible = _date_desc(data["possible"])
    found = same_matter(records, keys or {})
    if groups is not None:
        groups.extend({"family_id": fam["family_id"], **g} for g in found)
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for r in records:
        counts[r["matched_entity_id"]][0] += 1
        counts[r["matched_entity_id"]][2] += 1 if counted(r) else 0
        counts[r["matched_entity_id"]][3] += 1 if is_summary(r) else 0
    for r in possible:
        counts[r["matched_entity_id"]][1] += 1
    members = []
    for eid in sorted(counts):
        m = ents.public(eid)
        m["chain_to_top"] = [{"kind": h["kind"], "parent_entity_id": h["parent"], "parent_name": ents.name(h["parent"]),
                              "valid_from": h["valid_from"], "source": h["source"]} for h in own.chain(eid)]
        m["owned_since"] = since.get(eid)
        m["is_top"] = eid == fam["top_entity_id"]
        m["record_count"], m["possible_match_count"], m["records_confirmed"], m["summaries"] = counts[eid]
        members.append(m)
    for r in records + possible:
        r["matched_entity"] = ents.name(r["matched_entity_id"])
        # the reason in words names the member that carries the name (rule:v12 wording)
        r["match_why"] = site.match_why(r["grade"], r["method"], r["evidence"],
                                        member=site.nice_name(r["matched_entity"]),
                                        is_top=r["matched_entity_id"] == fam["top_entity_id"])
    shown = records if record_cap is None else records[:record_cap]
    pshown = possible[:possible_cap]
    totals = _totals(records)
    totals["possible_match_count"] = len(possible)
    return {"family_id": fam["family_id"], "slug": fam["slug"], "display_name": fam["display_name"],
            "label": site.nice_name(fam["display_name"]),
            "tier": fam["tier"], "top_entity": ents.public(fam["top_entity_id"]), "members": members,
            "family_size": family_size,
            "totals": totals, "records": shown, "records_not_shown": len(records) - len(shown),
            "possible_matches": pshown, "possible_matches_not_shown": len(possible) - len(pshown),
            "sources": [sources[s] for s in sorted({r["source"] for r in shown + pshown}) if s in (sources or {})]}


# ---------------------------------------------------------------- search

def _row(e: tuple) -> list:
    """A search row: [name, slug, tier, record_count] plus records_confirmed when the entry has it."""
    return list(e[1:])


def build_search(entries: list[tuple]) -> tuple[dict[str, bytes], int]:
    """entries: (key, name, slug, tier, record_count[, records_confirmed]). Returns {prefix: shard bytes},
    max prefix length. record_count keeps its old meaning; records_confirmed (5th) is the number shown."""
    entries = sorted(set(entries))
    shards: dict[str, bytes] = {}

    def place(prefix: str, items: list):
        data = _json([_row(e) for e in items])
        if len(data) <= SEARCH_SHARD_BYTES or len(prefix) >= SEARCH_MAX_PREFIX:
            if len(data) > MAX_FILE_BYTES:
                raise ExportError(f"search shard {prefix!r} is {len(data)} bytes")
            shards[prefix] = data
            return
        here = [e for e in items if len(e[0]) <= len(prefix)]
        if here:
            shards[prefix] = _json([_row(e) for e in here])
        sub: dict[str, list] = defaultdict(list)
        for e in items:
            if len(e[0]) > len(prefix):
                sub[e[0][:len(prefix) + 1]].append(e)
        for p in sorted(sub):
            place(p, sub[p])

    first: dict[str, list] = defaultdict(list)
    for e in entries:
        first[e[0][:2]].append(e)
    for p in sorted(first):
        place(p, first[p])
    return shards, max((len(p) for p in shards), default=2)


def _same_matter_stats(groups: list[dict], companies: dict) -> dict:
    """Export stats of ``same_matter``: groups and folded records (per family: a record on two families
    counts on each), the amount left out of family totals, groups by basis, and the largest groups."""
    biggest = sorted(groups, key=lambda g: (-g["amount"] * (len(g["records"]) - 1), g["family_id"],
                                            g["records"][0]["record_id"]))[:SAME_MATTER_REPORT]
    basis: dict[str, int] = {}
    for g in groups:
        basis[g["basis"]] = basis.get(g["basis"], 0) + 1
    return {"same_matter_groups": len(groups),
            "same_matter_records_folded": sum(len(g["records"]) - 1 for g in groups),
            "amount_removed_from_totals": round(sum(g["amount"] * (len(g["records"]) - 1) for g in groups), 2),
            "same_matter_by_basis": dict(sorted(basis.items())),
            "same_matter_largest": [
                {"family": companies[g["family_id"]]["display_name"], "slug": companies[g["family_id"]]["slug"],
                 "agency": g["records"][0]["agency"], "source": g["records"][0]["source"],
                 "date": g["records"][0]["event_date"], "amount": g["amount"], "basis": g["basis"],
                 "record_ids": [r["record_id"] for r in g["records"]],
                 "titles": [_clip_title(r["title"]) for r in g["records"]]} for g in biggest]}


def _clip_title(t: str | None) -> str:
    t = t or ""
    return t if len(t) <= 90 else t[:89] + "…"


def _site_stats(con, companies: dict, sources: dict, grades: dict) -> dict:
    """Whole-dataset figures for the home page and the method page."""
    by_source = dict(con.execute(
        "SELECT source_id, count(*) FROM record WHERE withdrawn_at IS NULL GROUP BY source_id").fetchall())
    by_decade: dict[str, dict] = {}
    for dec, n, pen in con.execute(
            "SELECT substr(event_date, 1, 3) || '0s', count(*), coalesce(sum(amount_usd), 0) FROM record "
            "WHERE withdrawn_at IS NULL AND event_date GLOB '[12][0-9][0-9][0-9]*' GROUP BY 1 ORDER BY 1"):
        by_decade[dec] = {"records": n, "penalty_usd": round(pen, 2)}
    penalties = con.execute("SELECT coalesce(sum(amount_usd), 0) FROM record WHERE withdrawn_at IS NULL "
                            "AND amount_kind IS NOT 'contract'").fetchone()[0]
    # a matter filed under several case numbers counts once here too: take out the later case numbers
    # (each record once, whichever family folded it)
    folded = {r["record_id"]: r["penalty_usd"] or 0.0 for c in companies.values() for r in c["records"]
              if r.get("same_matter_as") and r.get("amount_kind") != "contract"}
    penalties -= sum(folded.values())
    names = [sources[k]["publisher"] for k in sorted(by_source, key=lambda k: -by_source[k]) if k in sources]
    return {"records": sum(by_source.values()), "by_source": by_source,
            "records_note": "from " + ", ".join(dict.fromkeys(names)) if names else "from public sources",
            "entities": con.execute("SELECT count(*) FROM entity").fetchone()[0],
            "companies": con.execute("SELECT count(*) FROM entity WHERE entity_kind = 'company' "
                                     "AND status = 'active'").fetchone()[0],
            "penalties": round(penalties, 2), "by_decade": by_decade,
            "dated": sum(d["records"] for d in by_decade.values()),
            "grades": grades, "families": len(companies)}


def _highlights(companies: dict, order: list[str], built_at: str) -> dict:
    """Largest single penalties and the newest dated records, each record once (under its best-ranked family)."""
    seen: dict[str, dict] = {}
    for fid in order:
        c = companies[fid]
        for r in c["records"]:
            if r["record_id"] in seen or r.get("summary_label") or r.get("same_matter_as"):
                continue
            seen[r["record_id"]] = {
                "title": r["title"] or r["record_id"], "event_date": r["event_date"], "agency": r["agency"],
                "penalty_usd": r["penalty_usd"], "official_url": r["official_url"], "status": r["status"],
                "company": c["display_name"], "slug": c["slug"], "tier": c["tier"]}
    rows = [seen[k] for k in sorted(seen)]
    today = built_at[:10]
    biggest = sorted((r for r in rows if r["penalty_usd"]), key=lambda r: -r["penalty_usd"])[:8]
    latest = sorted((r for r in rows if r["event_date"] and r["event_date"] <= today),
                    key=lambda r: r["event_date"], reverse=True)[:8]
    return {"top_penalties": biggest, "latest": latest}


def _browse(companies: dict, order: list[str]) -> dict:
    """Totals by headquarters state of the parent and by agency, with the leading families of each."""
    by_state: dict[str, dict] = {}
    by_agency: dict[str, dict] = {}
    for fid in order:                      # already ranked by confirmed records
        c = companies[fid]
        t = c["totals"]
        st = (c["top_entity"].get("hq_state") or "").upper()
        n_conf, n_summ = t["records_confirmed"], t["summaries"]
        if st in site.STATES and (t["record_count"] or t["possible_match_count"]):
            s = by_state.setdefault(st, {"families": 0, "records": 0, "summaries": 0, "penalty_usd": 0.0,
                                         "list": []})
            if t["record_count"]:
                s["families"] += 1
                s["records"] += n_conf
                s["summaries"] += n_summ
                s["penalty_usd"] = round(s["penalty_usd"] + t["penalty_total_usd"], 2)
                if len(s["list"]) < site.STATE_LIST_CAP:
                    s["list"].append({"slug": c["slug"], "tier": c["tier"], "name": c["display_name"],
                                      "city": c["top_entity"].get("hq_city"), "record_count": t["record_count"],
                                      "records_confirmed": n_conf, "summaries": n_summ,
                                      "penalty_total_usd": t["penalty_total_usd"]})
        for agency, v in t["by_agency"].items():
            if agency == violations.AGENCY:        # employer summaries are counted per agency, apart
                continue
            a = by_agency.setdefault(agency, {"families": 0, "records": 0, "summaries": 0, "penalty_usd": 0.0,
                                              "top": [], "by_decade": {}})
            if len(t["by_agency"]) == 1:          # exact: every record of this family is this agency's
                for dec, d in t["by_decade"].items():
                    if d["records_confirmed"]:
                        a["by_decade"].setdefault(dec, {"records": 0})["records"] += d["records_confirmed"]
            else:                                 # from the listed records (a long family may be capped)
                for r in c["records"]:
                    if (r["agency"] or "unknown") == agency and counted(r):
                        dec = (r["event_date"][:3] + "0s") if r["event_date"] else "undated"
                        a["by_decade"].setdefault(dec, {"records": 0})["records"] += 1
            a["families"] += 1
            a["records"] += v["records_confirmed"]
            a["summaries"] += v["summaries"]
            a["penalty_usd"] = round(a["penalty_usd"] + v["penalty_usd"], 2)
            a["top"].append({"slug": c["slug"], "tier": c["tier"], "name": c["display_name"],
                             "n": v["records_confirmed"], "s": v["summaries"], "pen": v["penalty_usd"]})
    for a in by_agency.values():
        a["top"] = sorted(a["top"], key=lambda f: (-f["n"], -f["s"], f["name"]))[:site.AGENCY_LIST_CAP]
    return {"by_state": by_state, "by_agency": by_agency}


def _spotlight(companies: dict, ranked_pages: list[str]) -> dict | None:
    """The best-ranked family whose records are filed under at least two other company names."""
    for fid in ranked_pages[:50]:
        c = companies[fid]
        kids = sorted(((m["name"], m["records_confirmed"]) for m in c["members"]
                       if not m["is_top"] and m["records_confirmed"]), key=lambda k: (-k[1], k[0]))
        if len(kids) >= 2:
            own = sum(m["records_confirmed"] for m in c["members"] if m["is_top"])
            return {"name": c["display_name"], "slug": c["slug"], "kids": kids[:3], "own_count": own,
                    "family_size": c["family_size"] or len(c["members"]),
                    "record_count": c["totals"]["records_confirmed"]}
    return None



# ---------------------------------------------------------------- run

def _prepare_out(out: Path) -> None:
    """Remove ``out`` if it is empty or a previous export; refuse anything else."""
    if out.exists():
        if not out.is_dir() or (any(out.iterdir()) and not (out / "api" / "v1" / "index.json").exists()):
            raise ExportError(f"{out} is not empty and is not a previous export; refusing to clear it")
        shutil.rmtree(out)
    out.parent.mkdir(parents=True, exist_ok=True)


def run(con, out_dir, *, page_families: int = 500, built_at: str | None = None, own=None,
        max_files: int | None = None) -> dict:
    built_at = built_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    max_files = config.MAX_STATIC_FILES if max_files is None else max_files
    stats: dict = {}
    if own is None:
        resolve.canon_table(con)
        own = families.Ownership(con)
    elif not con.execute("SELECT 1 FROM sqlite_temp_master WHERE name = 'canon'").fetchone():
        resolve.canon_table(con)
    stats["page_families_ranked"] = families.rank_families(con, page_families, where="record_count > 0")

    keys: dict = {}
    data, since = _load(con, own, stats, keys)
    fams = {r["family_id"]: dict(r) for r in con.execute(
        "SELECT family_id, top_entity_id, display_name, slug, tier FROM family ORDER BY family_id")}
    exported = sorted({fid for fid in data if fid in fams} |
                      {fid for fid, f in fams.items() if f["tier"] == "page"})
    for fid in exported:
        data.setdefault(fid, {"records": [], "possible": []})
    used, unsafe = set(), 0
    for fid in exported:
        f = fams[fid]
        slug = safe_slug(f["slug"], fid)
        if slug != f["slug"]:
            unsafe += 1
        if slug in used:
            slug = f"{slug[:100]}-{_sha(fid)[:8]}"
        used.add(slug)
        f["slug"] = slug
    stats["slugs_made_safe"] = unsafe

    ids = {fams[f]["top_entity_id"] for f in exported}
    for fid in exported:
        ids.update(r["matched_entity_id"] for r in data[fid]["records"] + data[fid]["possible"])
    ents = _Entities(con, ids)

    sources = {r["source_id"]: {"source_id": r["source_id"], "name": r["name"], "publisher": r["publisher"],
                                "licence": r["licence"], "home_url": r["home_url"]}
               for r in con.execute("SELECT source_id, name, publisher, licence, home_url FROM source")
               if _ok_url(r["home_url"])}
    sizes = dict(con.execute("SELECT family_id, count(*) FROM family_member GROUP BY family_id").fetchall())
    companies: dict[str, dict] = {}
    groups: list[dict] = []
    for fid in exported:
        f = fams[fid]
        page = f["tier"] == "page"
        companies[fid] = _company(f, data[fid], ents, own, since, record_cap=None if page else TAIL_RECORD_CAP,
                                  possible_cap=POSSIBLE_CAP if page else TAIL_RECORD_CAP, sources=sources,
                                  family_size=sizes.get(fid), keys=keys, groups=groups)
    stats.update(_same_matter_stats(groups, companies))
    pages = [fid for fid in exported if fams[fid]["tier"] == "page"]
    tails = [fid for fid in exported if fams[fid]["tier"] != "page"]

    # search entries
    entries, unindexable = set(), 0
    for fid in exported:
        c = companies[fid]
        f = fams[fid]
        names = {c["display_name"]}
        for m in c["members"]:
            names.add(m["name"])
        for eid in {f["top_entity_id"], *(m["entity_id"] for m in c["members"])}:
            names.update(n["name"] for n in ents.names.get(eid, ()) if n["kind"] == "former")
        for n in sorted(names):
            k = search_key(n)
            if not k:
                unindexable += 1
                continue
            entries.add((k, n, f["slug"], "page" if f["tier"] == "page" else "tail", c["totals"]["record_count"],
                         c["totals"]["records_confirmed"]))
    shards, max_prefix = build_search(list(entries))
    stats["search_names"] = len(entries)
    stats["search_names_unindexable"] = unindexable

    def ranked(fids):
        return sorted(fids, key=lambda f: (-companies[f]["totals"]["records_confirmed"],
                                           -companies[f]["totals"]["penalty_total_usd"], f))
    listing = [{"slug": fams[f]["slug"], "name": companies[f]["display_name"],
                "record_count": companies[f]["totals"]["record_count"],
                "records_confirmed": companies[f]["totals"]["records_confirmed"],
                "summaries": companies[f]["totals"]["summaries"],
                "penalty_total_usd": companies[f]["totals"]["penalty_total_usd"],
                "family_size": companies[f]["family_size"]} for f in ranked(pages)]
    grades = {"A": 0, "B": 0, "C": 0}
    for fid in exported:
        for r in data[fid]["records"] + data[fid]["possible"]:
            grades[r["grade"]] += 1
    site_ctx = {"stats": _site_stats(con, companies, sources, grades), "listing": listing,
                "letters": {site.letter_of(f["name"]) for f in listing},
                "spotlight": _spotlight(companies, ranked(pages)),
                "sources": [sources[k] for k in sorted(sources)], "built_at": built_at}
    site_ctx.update(_highlights(companies, ranked(exported), built_at))
    site_ctx.update(_browse(companies, ranked(exported)))
    site_ctx["summaries"] = _employer_summaries(companies, ranked(exported), con)

    planned = 3 * len(pages) + 256 + len(shards) + FIXED_FILES
    stats["files_planned"] = planned
    if planned > max_files:
        raise ExportError(f"static export would write {planned} files, over the limit of {max_files} "
                          f"({len(pages)} pages x 3, 256 tail bundles, {len(shards)} search shards, {FIXED_FILES} fixed); "
                          "lower page_families")

    final = Path(out_dir)
    _prepare_out(final)
    out = final.with_name(final.name + ".partial")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    try:
        _write_all(out, stats, companies, fams, pages, tails, shards, max_prefix, listing, built_at, max_files,
                   site_ctx)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    out.rename(final)
    return stats


def _write_all(out, stats, companies, fams, pages, tails, shards, max_prefix, listing, built_at, max_files,
               site_ctx):
    written = {"files": 0, "bytes": 0, "largest": ("", 0)}

    def write(rel: str, data: bytes | str):
        if isinstance(data, str):
            data = data.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ExportError(f"{rel} is {len(data)} bytes, over the per-file limit of {MAX_FILE_BYTES}")
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        written["files"] += 1
        written["bytes"] += len(data)
        if len(data) > written["largest"][1]:
            written["largest"] = (rel, len(data))
        if written["files"] > max_files:
            raise ExportError(f"static export wrote more than {max_files} files")

    # "recent" on company pages is read against the newest record date in the build, never after the
    # build date, so a page does not change just because the clock moved
    today = built_at[:10]
    ref_date = max((r["event_date"] for c in companies.values() for r in c["records"]
                    if r["event_date"] and r["event_date"][:4].isdigit() and r["event_date"] <= today), default=None)
    for fid in pages:
        c = companies[fid]
        write(f"c/{c['slug']}/index.html", company_html(c, ref_date))
        write(f"api/v1/company/{c['slug']}.json", _json(c))
        write(f"api/v1/company/{c['slug']}.csv", site.company_csv(c))
    bundles: dict[str, dict] = {f"{i:02x}": {} for i in range(256)}
    for fid in tails:
        c = companies[fid]
        bundles[tail_shard(c["slug"])][c["slug"]] = c
    for h in sorted(bundles):
        write(f"api/v1/tail/{h}.json", _json(bundles[h]))
    for p in sorted(shards):
        write(f"search/{p}.json", shards[p])
    write("search/manifest.json", _json({"key": "NFKD, lower case, only a-z and 0-9 kept", "max_prefix": max_prefix,
                                         "min_query": 2, "shards": sorted(shards),
                                         "entry": ["name", "slug", "tier", "record_count", "records_confirmed"]}))
    write("index.html", site.home_html(site_ctx))
    write("companies/index.html", site.directory_html(site_ctx))
    write("method/index.html", site.method_html(site_ctx["sources"], site_ctx["stats"]))
    write("docs/index.html", site.docs_html())
    write("states/index.html", site.states_html(site_ctx))
    for st in sorted(site.STATES):
        write(f"states/{st.lower()}/index.html", site.state_html(st, site_ctx["by_state"].get(st) or {
            "families": 0, "records": 0, "penalty_usd": 0.0, "list": []}))
    write("agencies/index.html", site.agencies_html(site_ctx))
    write("compare/index.html", site.compare_html(site_ctx))
    write("agencies/employer-summaries/index.html", site.summaries_html(site_ctx))
    write("404.html", site.notfound_html())
    write("t/index.html", tail_html())
    write("favicon.svg", site.FAVICON)
    write("_headers", site.HEADERS)
    for name in ASSET_FILES:
        write(f"assets/{name}", (ASSETS_DIR / name).read_bytes())
    write("api/v1/companies.json", _json(listing))
    counts = {"page_families": len(pages), "tail_families": len(tails),
              "page_records": sum(companies[f]["totals"]["record_count"] for f in pages),
              "tail_records": sum(companies[f]["totals"]["record_count"] for f in tails),
              "page_records_confirmed": sum(companies[f]["totals"]["records_confirmed"] for f in pages),
              "tail_records_confirmed": sum(companies[f]["totals"]["records_confirmed"] for f in tails),
              "summaries": sum(c["totals"]["summaries"] for c in companies.values()),
              "possible_matches": sum(c["totals"]["possible_match_count"] for c in companies.values()),
              "search_shards": len(shards)}
    write("api/v1/index.json", json.dumps({
        "product": config.PRODUCT, "schema_version": SCHEMA_VERSION, "built_at": built_at, "counts": counts,
        "endpoints": [
            {"path": "/api/v1/index.json", "description": "this file"},
            {"path": "/api/v1/companies.json", "description": "every family with its own page: slug, name, records_confirmed (the number shown), summaries, record_count (every A/B row), penalty_total_usd"},
            {"path": "/api/v1/company/{slug}.json", "description": "one company family with its own page"},
            {"path": "/api/v1/tail/{hh}.json", "description": "other families keyed by slug; hh = first 2 hex chars of sha256(slug)"},
            {"path": "/search/manifest.json", "description": "search shard list"},
            {"path": "/search/{prefix}.json", "description": "[name, slug, tier, record_count, records_confirmed] by name prefix"},
        ]}, sort_keys=True, ensure_ascii=False, indent=1).encode("utf-8"))

    on_disk = sum(1 for p in out.rglob("*") if p.is_file())
    if on_disk != written["files"] or on_disk > max_files:
        raise ExportError(f"{on_disk} files on disk, {written['files']} written, limit {max_files}")
    stats.update(counts)
    stats["files_written"] = written["files"]
    stats["bytes_written"] = written["bytes"]
    stats["largest_file"] = {"path": written["largest"][0], "bytes": written["largest"][1]}
