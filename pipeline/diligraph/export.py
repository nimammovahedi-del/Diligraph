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
the top, owned_since, counts), totals (A/B only: record_count, penalty_total_usd, by_decade,
by_agency, by_source; possible_match_count), records (grade A/B), possible_matches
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

from . import config, families, match, resolve

SCHEMA_VERSION = 1
POSSIBLE_CAP = 200
TAIL_RECORD_CAP = 50
TOP_LIST = 100
MAX_FILE_BYTES = 20 * 1024 * 1024
SEARCH_SHARD_BYTES = 1024 * 1024
SEARCH_MAX_PREFIX = 8
PUBLIC_SCHEMES = ("cik", "lei", "ticker")
SAFE_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,119}$")
GRADE_TEXT = {
    "A": "A: the name matches and the record is corroborated by an address or identifier of the company.",
    "B": "B: the name matches one company family only, without address confirmation.",
    "C": "C: possible match, not confirmed; it may be a different business with the same name.",
}
HOW_MADE = (
    "Records on this page come from public enforcement data published by government agencies. "
    "They are matched to this company family by the name and location written in each record; "
    "nothing is added to what the source says, and each status is shown in the source's own words. "
    "Grade A means the name matches and an address or identifier in the record corroborates it. "
    "Grade B means the name matches this company family and no other, without address confirmation. "
    "Possible matches (grade C) share a name with the company but could not be confirmed and may "
    "concern a different business. Every row links to the official record, which is the authority. "
    "A row marked \"before recorded ownership\" is dated before the date from which our sources "
    "record the named company as owned by its current parent; the parent may not have owned it then."
)


# Record types that summarise many records (one row per employer, not one action): shown with
# this label and the record's summary text, never as a single enforcement action.
SUMMARY_TYPES = {"violation_summary": "Summary across agencies, not a single enforcement action"}


class ExportError(RuntimeError):
    pass


# ---------------------------------------------------------------- helpers

def _json(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tail_shard(slug: str) -> str:
    return _sha(slug)[:2]


def search_key(name: str | None) -> str:
    text = unicodedata.normalize("NFKD", name or "").lower()
    return re.sub(r"[^a-z0-9]+", "", text)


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


# ---------------------------------------------------------------- gathering

def _load(con, own, stats) -> tuple[dict, dict]:
    """family_id -> {'records': [...], 'possible': [...]} and entity ids named."""
    rows = con.execute(f"""
        SELECT fm.family_id, m.record_id, m.party_seq, coalesce(c.canon_id, m.entity_id) AS eid, m.grade,
               m.method, m.confidence, m.evidence, p.name_as_written AS party, r.source_id, r.agency, r.title,
               r.event_date, r.status, r.amount_usd, r.amount_kind, r.official_url, r.withdrawn_at,
               r.record_type, r.summary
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
                "record_type": r["record_type"]}
        if r["record_type"] in SUMMARY_TYPES:
            item["summary_label"] = SUMMARY_TYPES[r["record_type"]]
            item["summary"] = r["summary"]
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


def _totals(records: list[dict]) -> dict:
    def bump(d, key, r):
        x = d.setdefault(key, {"records": 0, "penalty_usd": 0.0})
        x["records"] += 1
        x["penalty_usd"] = round(x["penalty_usd"] + (r["penalty_usd"] or 0.0), 2)
    dec, agency, source = {}, {}, {}
    total = 0.0
    for r in sorted(records, key=lambda r: r["record_id"]):
        total += r["penalty_usd"] or 0.0
        bump(dec, (r["event_date"][:3] + "0s") if r["event_date"] else "undated", r)
        bump(agency, r["agency"] or "unknown", r)
        bump(source, r["source"], r)
    return {"record_count": len(records), "penalty_total_usd": round(total, 2),
            "by_decade": dec, "by_agency": agency, "by_source": source}


def _company(fam: dict, data: dict, ents: _Entities, own, since: dict, *, record_cap: int | None,
             possible_cap: int, sources: dict | None = None) -> dict:
    records = _date_desc(data["records"])
    possible = _date_desc(data["possible"])
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in records:
        counts[r["matched_entity_id"]][0] += 1
    for r in possible:
        counts[r["matched_entity_id"]][1] += 1
    members = []
    for eid in sorted(counts):
        m = ents.public(eid)
        m["chain_to_top"] = [{"kind": h["kind"], "parent_entity_id": h["parent"], "parent_name": ents.name(h["parent"]),
                              "valid_from": h["valid_from"], "source": h["source"]} for h in own.chain(eid)]
        m["owned_since"] = since.get(eid)
        m["is_top"] = eid == fam["top_entity_id"]
        m["record_count"], m["possible_match_count"] = counts[eid]
        members.append(m)
    for r in records + possible:
        r["matched_entity"] = ents.name(r["matched_entity_id"])
    shown = records if record_cap is None else records[:record_cap]
    pshown = possible[:possible_cap]
    totals = _totals(records)
    totals["possible_match_count"] = len(possible)
    return {"family_id": fam["family_id"], "slug": fam["slug"], "display_name": fam["display_name"],
            "tier": fam["tier"], "top_entity": ents.public(fam["top_entity_id"]), "members": members,
            "totals": totals, "records": shown, "records_not_shown": len(records) - len(shown),
            "possible_matches": pshown, "possible_matches_not_shown": len(possible) - len(pshown),
            "sources": [sources[s] for s in sorted({r["source"] for r in shown + pshown}) if s in (sources or {})]}


# ---------------------------------------------------------------- HTML

def _head(title: str, extra: str = "") -> str:
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{_e(title)}</title>\n{extra}</head>\n<body>\n"
            f"<header><p><a href=\"/\">{_e(config.PRODUCT)}</a></p></header>\n")


def _ids_text(ids: dict) -> str:
    return "; ".join(f"{k.upper()} {', '.join(v)}" for k, v in sorted(ids.items()))


def _place(city, state) -> str:
    return ", ".join(x for x in (city, state) if x)


def _rows_html(rows: list[dict], top: str) -> str:
    out = ["<table>\n<thead><tr><th scope=\"col\">Date</th><th scope=\"col\">Agency</th><th scope=\"col\">Title</th>"
           "<th scope=\"col\">Status</th><th scope=\"col\">Penalty</th><th scope=\"col\">Named party</th>"
           "<th scope=\"col\">Grade</th></tr></thead>\n<tbody>\n"]
    for r in rows:
        party = _e(r["party_name"])
        if r["matched_entity"] and search_key(r["matched_entity"]) != search_key(r["party_name"]):
            party += f"<br>matched to {_e(r['matched_entity'])}"
        if r["predates_recorded_ownership"]:
            party += f"<br><strong>before recorded ownership by {_e(top)}</strong>"
        title = f"<a href=\"{_e(r['official_url'])}\">{_e(r['title'] or r['record_id'])}</a>"
        if r.get("summary_label"):
            title += f"<br><strong>{_e(r['summary_label'])}</strong>"
            if r.get("summary"):
                title += f"<br>{_e(r['summary'])}"
        undated = "summary, undated" if r.get("summary_label") else "undated"
        out.append(f"<tr><td>{_e(r['event_date'] or undated)}</td><td>{_e(r['agency'])}</td>"
                   f"<td>{title}</td>"
                   f"<td>{_e(r['status'])}</td><td>{_e(_money(r['penalty_usd']))}</td><td>{party}</td>"
                   f"<td>{_e(r['grade'])}</td></tr>\n")
    out.append("</tbody>\n</table>\n")
    return "".join(out)


def _how_made() -> str:
    grades = "".join(f"<li>{_e(t)}</li>" for t in GRADE_TEXT.values())
    return f"<h2>How this page was made</h2>\n<p>{_e(HOW_MADE)}</p>\n<ul>{grades}</ul>\n"


def company_html(c: dict) -> str:
    top = c["top_entity"]
    name = c["display_name"]
    t = c["totals"]
    facts = [("Parent company", top["name"]),
             ("Identifiers", _ids_text(top["identifiers"])),
             ("Headquarters", _place(top["hq_city"], top["hq_state"])),
             ("Records", str(t["record_count"])),
             ("Total penalties", _money(t["penalty_total_usd"])),
             ("Possible matches (not confirmed)", str(t["possible_match_count"])),
             ("Sources", ", ".join(sorted(t["by_source"]))),
             ("Data", f"/api/v1/company/{c['slug']}.json")]
    out = [_head(f"{name} - {config.PRODUCT}",
                 f"<link rel=\"alternate\" type=\"application/json\" href=\"/api/v1/company/{_e(c['slug'])}.json\">\n"),
           f"<main>\n<h1>{_e(name)}</h1>\n<dl>\n"]
    for k, v in facts:
        if v:
            out.append(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>\n")
    out.append("</dl>\n<h2>Records</h2>\n")
    out.append(_rows_html(c["records"], name) if c["records"] else "<p>No confirmed records.</p>\n")
    if c["records_not_shown"]:
        out.append(f"<p>{c['records_not_shown']} more records are in the data file.</p>\n")
    out.append("<h2>Possible matches (not confirmed)</h2>\n<p>These records name a party with the same name as a "
               "company in this family but could not be confirmed. They may concern a different business and are "
               "not counted above.</p>\n")
    out.append(_rows_html(c["possible_matches"], name) if c["possible_matches"] else "<p>None.</p>\n")
    if c["possible_matches_not_shown"]:
        out.append(f"<p>{c['possible_matches_not_shown']} more possible matches are not listed.</p>\n")
    out.append("<h2>Companies named in these records</h2>\n<ul>\n")
    for m in c["members"]:
        bits = [m["name"]]
        if _place(m["hq_city"], m["hq_state"]):
            bits.append(_place(m["hq_city"], m["hq_state"]))
        if _ids_text(m["identifiers"]):
            bits.append(_ids_text(m["identifiers"]))
        if m["chain_to_top"]:
            bits.append("owned via " + " then ".join(h["parent_name"] for h in m["chain_to_top"]))
        if m["owned_since"]:
            bits.append(f"ownership recorded since {m['owned_since']}")
        bits.append(f"{m['record_count']} records, {m['possible_match_count']} possible matches")
        out.append(f"<li>{_e('; '.join(bits))}</li>\n")
    out.append("</ul>\n")
    if c.get("sources"):
        out.append("<h2>Sources</h2>\n<ul>\n")
        for src in c["sources"]:
            out.append(f"<li><a href=\"{_e(src['home_url'])}\">{_e(src['name'])}</a> ({_e(src['publisher'])}). "
                       f"Licence: {_e(src['licence'])}</li>\n")
        out.append("</ul>\n")
    out.append(_how_made())
    out.append("</main>\n</body>\n</html>\n")
    return "".join(out)


INDEX_SCRIPT = """<script>
var m, box = document.getElementById('q'), list = document.getElementById('results');
function key(s) { return s.normalize('NFKD').toLowerCase().replace(/[^a-z0-9]/g, ''); }
function getJSON(u) { return fetch(u).then(function (r) { return r.ok ? r.json() : []; }); }
function find() {
  var q = key(box.value);
  list.textContent = '';
  if (q.length < 2) return;
  (m ? Promise.resolve(m) : getJSON('/search/manifest.json').then(function (j) { return m = j; }))
  .then(function (man) {
    for (var n = Math.min(q.length, man.max_prefix); n > 0; n--)
      if (man.shards.indexOf(q.slice(0, n)) >= 0) return getJSON('/search/' + q.slice(0, n) + '.json');
    return [];
  }).then(function (rows) {
    if (key(box.value) !== q) return;
    rows.filter(function (e) { return key(e[0]).indexOf(q) === 0; }).slice(0, 50).forEach(function (e) {
      var li = document.createElement('li'), a = document.createElement('a');
      a.href = e[2] === 'page' ? '/c/' + e[1] + '/' : '/t/?s=' + encodeURIComponent(e[1]);
      a.textContent = e[0] + ' (' + e[3] + ' records)';
      li.appendChild(a);
      list.appendChild(li);
    });
  });
}
box.addEventListener('input', find);
</script>
"""

TAIL_SCRIPT = """<script>
(function () {
  var s = new URLSearchParams(location.search).get('s') || '', main = document.getElementById('company');
  function el(t, x, p) { var e = document.createElement(t); if (x != null) e.textContent = x; if (p) p.appendChild(e); return e; }
  function money(v) { return v == null ? '' : '$' + Number(v).toLocaleString('en-US', {maximumFractionDigits: 2}); }
  function table(rows, top) {
    if (!rows.length) { el('p', 'None.', main); return; }
    var t = el('table', null, main), h = el('tr', null, el('thead', null, t)), b = el('tbody', null, t);
    ['Date', 'Agency', 'Title', 'Status', 'Penalty', 'Named party', 'Grade'].forEach(function (c) { el('th', c, h).scope = 'col'; });
    rows.forEach(function (r) {
      var tr = el('tr', null, b), td;
      el('td', r.event_date || (r.summary_label ? 'summary, undated' : 'undated'), tr); el('td', r.agency || '', tr);
      td = el('td', null, tr);
      if (/^https?:\\/\\//.test(r.official_url)) el('a', r.title || r.record_id, td).href = r.official_url;
      if (r.summary_label) { el('br', null, td); el('strong', r.summary_label, td); if (r.summary) { el('br', null, td); td.appendChild(document.createTextNode(r.summary)); } }
      el('td', r.status || '', tr); el('td', money(r.penalty_usd), tr);
      td = el('td', r.party_name, tr);
      if (r.matched_entity && r.matched_entity !== r.party_name) { el('br', null, td); td.appendChild(document.createTextNode('matched to ' + r.matched_entity)); }
      if (r.predates_recorded_ownership) { el('br', null, td); el('strong', 'before recorded ownership by ' + top, td); }
      el('td', r.grade, tr);
    });
  }
  function show(c) {
    document.title = c.display_name + ' - Diligraph';
    main.textContent = '';
    el('h1', c.display_name, main);
    var dl = el('dl', null, main);
    [['Parent company', c.top_entity.name], ['Records', c.totals.record_count], ['Total penalties', money(c.totals.penalty_total_usd)],
     ['Possible matches (not confirmed)', c.totals.possible_match_count]].forEach(function (f) { el('dt', f[0], dl); el('dd', String(f[1]), dl); });
    el('h2', 'Records', main); table(c.records, c.display_name);
    if (c.records_not_shown) el('p', c.records_not_shown + ' more records are not listed.', main);
    el('h2', 'Possible matches (not confirmed)', main);
    el('p', 'These records name a party with the same name as a company in this family but could not be confirmed. They may concern a different business and are not counted above.', main);
    table(c.possible_matches, c.display_name);
    if (c.possible_matches_not_shown) el('p', c.possible_matches_not_shown + ' more possible matches are not listed.', main);
    if (c.sources && c.sources.length) { el('h2', 'Sources', main); var ul = el('ul', null, main);
      c.sources.forEach(function (x) { el('li', x.name + ' (' + x.publisher + '). Licence: ' + x.licence, ul); }); }
  }
  if (!/^[a-z0-9][a-z0-9_-]*$/.test(s)) { main.textContent = 'No company given.'; return; }
  crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)).then(function (d) {
    return fetch('/api/v1/tail/' + ('0' + new Uint8Array(d)[0].toString(16)).slice(-2) + '.json');
  }).then(function (r) { return r.json(); }).then(function (j) {
    if (Object.prototype.hasOwnProperty.call(j, s)) show(j[s]); else main.textContent = 'Company not found.';
  }).catch(function () { main.textContent = 'This company could not be loaded.'; });
})();
</script>
"""


def index_html(top: list[dict]) -> str:
    out = [_head(config.PRODUCT),
           f"<main>\n<h1>{_e(config.PRODUCT)}</h1>\n",
           "<p>Diligraph is a free public record of the enforcement actions official US sources have published "
           "about each company family, every one linked to the official record.</p>\n",
           "<form role=\"search\" action=\"/\" onsubmit=\"return false\">\n<label for=\"q\">Search companies</label>\n"
           "<input id=\"q\" type=\"search\" autocomplete=\"off\">\n</form>\n<ul id=\"results\"></ul>\n",
           "<noscript><p>Search needs JavaScript. The list below and /api/v1/companies.json work without it.</p></noscript>\n",
           f"<h2>Companies with the most records</h2>\n<ol>\n"]
    for f in top:
        out.append(f"<li><a href=\"/c/{_e(f['slug'])}/\">{_e(f['name'])}</a> ({f['record_count']} records)</li>\n")
    out.append("</ol>\n</main>\n" + INDEX_SCRIPT + "</body>\n</html>\n")
    return "".join(out)


def tail_html() -> str:
    return (_head(f"Company record - {config.PRODUCT}") +
            "<main>\n<div id=\"company\"><p>Loading.</p></div>\n" + _how_made() +
            "</main>\n" + TAIL_SCRIPT + "</body>\n</html>\n")


# ---------------------------------------------------------------- search

def build_search(entries: list[tuple[str, str, str, str, int]]) -> tuple[dict[str, bytes], int]:
    """entries: (key, name, slug, tier, record_count). Returns {prefix: shard bytes}, max prefix length."""
    entries = sorted(set(entries))
    shards: dict[str, bytes] = {}

    def place(prefix: str, items: list):
        data = _json([[n, s, t, c] for _k, n, s, t, c in items])
        if len(data) <= SEARCH_SHARD_BYTES or len(prefix) >= SEARCH_MAX_PREFIX:
            if len(data) > MAX_FILE_BYTES:
                raise ExportError(f"search shard {prefix!r} is {len(data)} bytes")
            shards[prefix] = data
            return
        here = [e for e in items if len(e[0]) <= len(prefix)]
        if here:
            shards[prefix] = _json([[n, s, t, c] for _k, n, s, t, c in here])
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

    data, since = _load(con, own, stats)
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
    companies: dict[str, dict] = {}
    for fid in exported:
        f = fams[fid]
        page = f["tier"] == "page"
        companies[fid] = _company(f, data[fid], ents, own, since, record_cap=None if page else TAIL_RECORD_CAP,
                                  possible_cap=POSSIBLE_CAP if page else TAIL_RECORD_CAP, sources=sources)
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
            entries.add((k, n, f["slug"], "page" if f["tier"] == "page" else "tail", c["totals"]["record_count"]))
    shards, max_prefix = build_search(list(entries))
    stats["search_names"] = len(entries)
    stats["search_names_unindexable"] = unindexable

    def ranked(fids):
        return sorted(fids, key=lambda f: (-companies[f]["totals"]["record_count"],
                                           -companies[f]["totals"]["penalty_total_usd"], f))
    listing = [{"slug": fams[f]["slug"], "name": companies[f]["display_name"],
                "record_count": companies[f]["totals"]["record_count"],
                "penalty_total_usd": companies[f]["totals"]["penalty_total_usd"]} for f in ranked(pages)]

    planned = 2 * len(pages) + 256 + len(shards) + 5
    stats["files_planned"] = planned
    if planned > max_files:
        raise ExportError(f"static export would write {planned} files, over the limit of {max_files} "
                          f"({len(pages)} pages x 2, 256 tail bundles, {len(shards)} search shards, 5 fixed); "
                          "lower page_families")

    final = Path(out_dir)
    _prepare_out(final)
    out = final.with_name(final.name + ".partial")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    try:
        _write_all(out, stats, companies, fams, pages, tails, shards, max_prefix, listing, built_at, max_files)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    out.rename(final)
    return stats


def _write_all(out, stats, companies, fams, pages, tails, shards, max_prefix, listing, built_at, max_files):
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

    for fid in pages:
        c = companies[fid]
        write(f"c/{c['slug']}/index.html", company_html(c))
        write(f"api/v1/company/{c['slug']}.json", _json(c))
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
                                         "entry": ["name", "slug", "tier", "record_count"]}))
    write("index.html", index_html(listing[:TOP_LIST]))
    write("t/index.html", tail_html())
    write("api/v1/companies.json", _json(listing))
    counts = {"page_families": len(pages), "tail_families": len(tails),
              "page_records": sum(companies[f]["totals"]["record_count"] for f in pages),
              "tail_records": sum(companies[f]["totals"]["record_count"] for f in tails),
              "possible_matches": sum(c["totals"]["possible_match_count"] for c in companies.values()),
              "search_shards": len(shards)}
    write("api/v1/index.json", json.dumps({
        "product": config.PRODUCT, "schema_version": SCHEMA_VERSION, "built_at": built_at, "counts": counts,
        "endpoints": [
            {"path": "/api/v1/index.json", "description": "this file"},
            {"path": "/api/v1/companies.json", "description": "every family with its own page: slug, name, record_count, penalty_total_usd"},
            {"path": "/api/v1/company/{slug}.json", "description": "one company family with its own page"},
            {"path": "/api/v1/tail/{hh}.json", "description": "other families keyed by slug; hh = first 2 hex chars of sha256(slug)"},
            {"path": "/search/manifest.json", "description": "search shard list"},
            {"path": "/search/{prefix}.json", "description": "[name, slug, tier, record_count] by name prefix"},
        ]}, sort_keys=True, ensure_ascii=False, indent=1).encode("utf-8"))

    on_disk = sum(1 for p in out.rglob("*") if p.is_file())
    if on_disk != written["files"] or on_disk > max_files:
        raise ExportError(f"{on_disk} files on disk, {written['files']} written, limit {max_files}")
    stats.update(counts)
    stats["files_written"] = written["files"]
    stats["bytes_written"] = written["bytes"]
    stats["largest_file"] = {"path": written["largest"][0], "bytes": written["largest"][1]}
