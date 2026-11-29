"""FTC cases and proceedings (the Commission's legal library list), organisations only.

Source: ``https://www.ftc.gov/legal-library/browse/cases-proceedings``, a server-rendered list
sorted newest first by its "Last Updated" date. Seen in the samples (2026-11-29, pages 0 and
300): "Displaying 1 - 20 of 6131", 20 a page, pager links ``?page=N`` from 0 to 306; a
"Show:" select ``items_per_page`` with options 20 / 50 / 100. Each item is an
``<article about="/legal-library/browse/cases-proceedings/<slug>" class="node node--type-case
node--view-mode-search-result node--<nid>">`` with an ``<h3 class="node-title">`` link (the
case name), an optional body (the FTC's summary), and labelled fields: "Type of Action"
(Administrative / Federal), "Last Updated" (``<time datetime>``), "FTC Matter/File Number" and
"Docket Number" (each may hold several values), "Case Status", and the record-type links
("Cases and Proceedings", sometimes "Adjudicative Proceedings"). Other nodes on the page
(related articles, press releases, events, "Commission Decision Volumes" on the oldest pages)
are not cases and are skipped.

What ``fetch`` does (``_pagestore.crawl``)
    Asks for ``items_per_page=PAGE_SIZE_WANTED`` (100; the parameter name is the select's
    ``name`` and is a GUESS for a GET parameter: the page size actually used is read from the
    "Displaying a - b of N" line, and page 0 is asked again without it if it gives nothing).
    Then the head pass (``HEAD_PAGES`` newest pages, every build) and the backfill from where
    the last build stopped, kept in ``$DILIGRAPH_CACHE/ftc_cases/``, within
    ``TIME_BUDGET_SECONDS`` and one request every ``REQUEST_DELAY`` seconds. At 20 a page the
    307 pages take about four builds; at 100 a page about one. Without a cache directory only
    the newest pages that fit in the budget are read. Pages are written cut to the list
    (the inline SVG and scripts around it are dropped).

What is stored
    One `record` per case item with at least one organisation party: record_id
    ``ftc_cases:<nid>`` (the Drupal node number; slugs can hold a person's name);
    record_type ``ftc_case``; agency ``FTC``; title the case name as published (rebuilt from
    the stored names plus "and other respondents/defendants" when a name was not stored);
    event_date the "Last Updated" date (NOT the filing or order date; extra_json
    ``date_kind`` = "last_updated"); status "Case Status" as written; amount_usd NULL;
    official_url the case page; summary NULL (the FTC's summaries often name individual
    defendants; the summary is read only to confirm a company name, below); extra_json
    action_type, matter_numbers, docket_numbers,
    matter_label (a trailing parenthesis of the title), record_categories, party_basis,
    date_kind, official_url_kind "case_page".

Parties (``title_parties``)
    From the title: a trailing "(...)" label, ", In the Matter of", "In re", the plaintiff
    block ("FTC v.", ", FTC, et al. v.", "U.S. v.", "United States v.", "Federal Trade
    Commission v.") and ", et al." are removed; the rest is split on "/" and ";" (d/b/a and
    the like are protected), on comma lists ("A, B, and C"; a comma part that is only a legal
    form, or starts with d/b/a, stays with the name before it; a comma list without a legal
    form or "and" is not split, so "Smith, John" stays one name), and on " and " when the
    part before it carries an organisation word or both sides are brand-like. Role
    ``defendant`` for "Federal" actions, ``respondent`` otherwise.
    Each name is then tested (``party_reason``): the strict organisation test
    (``_strictnames``); else the loose one (``_orgnames``: ``match.ORG_MARKERS`` words) with
    ``match.person_reason``; else, because every matter on this list is about a business or a
    named individual, a name without any organisation word may still be kept when it is
    brand-like: a single word ("SHEIN", "Beretta"), or a word written in capitals, with an
    inner capital, a digit or "&" ("CVET Topco", "GovAssist"), or a plain name that the FTC's
    own summary writes with a legal form ("Northrop Grumman" / "Northrop Grumman
    Corporation"). Never kept: anything ``match.person_reason`` calls a person, a name with a
    common first name or an initial, names without an organisation word in "Adjudicative
    Proceedings" (where the person matters are filed), and every other plain two-to-four-word
    name ("Erin Thompson"): when in doubt, dropped. Dropped names are counted
    (``persons_skipped`` by reason), never stored; a case with no name kept is not stored.

Overlap with ``aftermath_ftc_orders``
    FTC orders from 2021 on also appear under the Aftermath source. The Aftermath export
    carries no docket or matter numbers, so no case is skipped; ``stats["same_case_page_as_aftermath"]``
    counts the cases whose case page is also an Aftermath order's official_url.

Idempotency: upserts through ``_records``; nothing is withdrawn (the list is read over
several builds).
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from ..match import FIRST_NAMES, person_reason as match_person_reason
from ..normalize import name_key
from . import _orgnames, _pagestore, _records, _strictnames

SOURCE_ID = "ftc_cases"
AGENCY = "FTC"
BASE = "https://www.ftc.gov"
LIST_URL = "https://www.ftc.gov/legal-library/browse/cases-proceedings"
PAGE_SIZE_WANTED = 100
HEAD_PAGES = 2
TIME_BUDGET_SECONDS = 240
REQUEST_DELAY = 1.5
MAX_PAGES = 400
COMMIT_EVERY = 500
AFTERMATH_SOURCE_ID = "aftermath_ftc_orders"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FTC cases and proceedings",
    "publisher": "Federal Trade Commission",
    "home_url": LIST_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "html",
    "refresh_cadence": "daily",
    "coverage_note": ("Cases and proceedings in the FTC's legal library (administrative matters and cases in "
                      "federal court), one row per case, with the companies named in the case title. The list "
                      "is read newest first and filled in over several builds. FTC orders from 2021 on also "
                      "appear under the Aftermath source, so a case can be listed twice."),
    "known_gaps": ("The date shown is the case's 'Last Updated' date on the FTC list, not the date the case "
                   "was filed or the order issued. Names come from the case title only: a company named "
                   "only in the case documents, or written like a person's name without a business word, is "
                   "not loaded. Individuals are never loaded. Amounts are not loaded."),
}

_SPACES = re.compile(r"\s+")
_TAGS = re.compile(r"<[^>]+>")
_ARTICLE = re.compile(r'<article about="([^"]+)" class="([^"]*)"[^>]*>(.*?)</article>', re.S)
_NID = re.compile(r"\bnode--(\d+)\b")
_H3 = re.compile(r'<h3 class="node-title">\s*<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_FIELD = re.compile(r'<div class="field field--name-([\w-]+)[^"]*">(.*?</div>)\s*</div>\s*</div>', re.S)
_ITEM = re.compile(r'<div class="field__item">(.*?)</div>', re.S)
_DATETIME = re.compile(r'<time datetime="(\d{4}-\d{2}-\d{2})')
_PARA = re.compile(r"<p>(.*?)</p>", re.S)
def _text(fragment: str) -> str:
    return _SPACES.sub(" ", html.unescape(_TAGS.sub(" ", fragment or ""))).strip()


def trim(page: str) -> str:
    """The list part of a page (from the view summary to the pager), else the whole page."""
    start = page.find('<div class="view-summary">')
    end = page.find('<nav class="pager"', start)
    if start < 0:
        return page
    return page[start:end + 2000 if end > 0 else len(page)]


def parse_page(page: str) -> list[dict]:
    """The case items of a list page (non-case nodes skipped)."""
    items = []
    for about, cls, block in _ARTICLE.findall(page or ""):
        if "node--type-case" not in cls.split() or "node--view-mode-search-result" not in cls.split():
            continue
        nid = _NID.search(cls)
        h3 = _H3.search(block)
        if not nid or not h3:
            continue
        item = {"id": nid.group(1), "path": html.unescape(h3.group(1)).strip() or about,
                "title": _text(h3.group(2)), "summary": None, "action_type": None, "last_updated": None,
                "matter_numbers": [], "docket_numbers": [], "status": None, "categories": []}
        for name, body in _FIELD.findall(block):
            values = [_text(v) for v in _ITEM.findall(body)]
            values = [v for v in values if v]
            if name == "field-legal-library-record-types":
                item["categories"] = values
            elif name == "body":
                paras = [_text(p) for p in _PARA.findall(body)]
                item["summary"] = next((p for p in paras if p), None) or (values[0] if values else None)
            elif name == "field-case-action-type":
                item["action_type"] = values[0] if values else None
            elif name == "field-date":
                d = _DATETIME.search(body)
                item["last_updated"] = d.group(1) if d else None
            elif name == "field-matter-number":
                item["matter_numbers"] = values
            elif name == "field-docket-number":
                item["docket_numbers"] = values
            elif name == "field-case-status":
                item["status"] = values[0] if values else None
        items.append(item)
    return items


# ---------------------------------------------------------------- title parsing

_PAREN_END = re.compile(r"\s*\(([^()]*)\)\s*$")
_MATTER = re.compile(r",?\s*\b(?:In\s+the\s+Matter\s+of|In\s+re)\s*$", re.I)
_MATTER_LEAD = re.compile(r"^\s*(?:In\s+the\s+Matter\s+of|In\s+re)\b[\s,:]*", re.I)
_PLAINTIFF = (r"(?:the\s+)?(?:(?:FTC|Federal\s+Trade\s+Commission|USA|United\s+States|State|States|People|Commonwealth|"
              r"District)\b|U\.\s?S\.(?:\s?A\.)?)")
_PLAINTIFF_END = re.compile(r",\s*" + _PLAINTIFF + r"[^,]*(?:,[^,]*)*?\s+v\.?\s*$", re.I)
_PLAINTIFF_LEAD = re.compile(r"^\s*" + _PLAINTIFF + r".*?\s+v\.?\s+", re.I)
_ET_AL = re.compile(r",?\s*\bet\.?\s*al\.?\s*$", re.I)
_DBA = re.compile(r"\b(?:d\s*/\s*b\s*/\s*a|a\s*/\s*k\s*/\s*a|f\s*/\s*k\s*/\s*a|n\s*/\s*k\s*/\s*a)\b", re.I)
_ATTACH = re.compile(r"^(?:\x00|dba|fka|aka|doing business as|formerly|also)\b", re.I)
FORM_ONLY = frozenset("INC INCORPORATED LLC LC CORP CORPORATION CO LTD LIMITED PLC LP LLP LLLP PLLC NA SA AG NV BV "
                      "SE GMBH PC PA SAS SRL SPA SARL PTY PTE".split())
_AND = re.compile(r"\s+and\s+", re.I)


def _form_only(part: str) -> bool:
    ws = _strictnames.words(part)
    return bool(ws) and all(w in FORM_ONLY for w in ws) and len(ws) <= 3


def _ends_in_form(part: str) -> bool:
    ws = _strictnames.words(part)
    return bool(ws) and ws[-1] in FORM_ONLY


def clean_title(title: str) -> tuple[str, str | None, bool]:
    """(names part, trailing label, et_al) of a case title."""
    t = _SPACES.sub(" ", title or "").strip()
    label = None
    et_al = False
    for _ in range(3):
        before = t
        m = _PAREN_END.search(t)
        if m and t[:m.start()].strip():
            label = label or m.group(1).strip()
            t = t[:m.start()].strip()
        t = _MATTER.sub("", t).strip()
        t = _PLAINTIFF_END.sub("", t).strip()
        if _ET_AL.search(t):
            et_al = True
            t = _ET_AL.sub("", t).strip()
        t = _MATTER_LEAD.sub("", t).strip()
        t = _PLAINTIFF_LEAD.sub("", t).strip()
        t = t.strip(" ,;")
        if t == before:
            break
    return t, label, et_al


def _brandish(word: str) -> bool:
    return (any(c.isdigit() for c in word) or "&" in word or (len(word) >= 2 and word.isupper())
            or bool(re.search(r"[a-z][A-Z]", word)))


def split_names(names: str, ok=None, strong=None) -> list[str]:
    """Split a names part into names. ``ok(name)`` says whether a piece would be kept on its
    own, ``strong(name)`` whether it would be kept for an organisation or business word.
    " and " is split when the part before it would be kept, or when the whole would not be
    kept for such a word ("Northrop Grumman and Orbital ATK" splits, "Bed Bath and Beyond
    Inc." does not)."""
    ok = ok or (lambda n: _orgnames.org_reason(n) is None)
    strong = strong or ok
    protected = _DBA.sub(lambda m: "\x00" + m.group(0).replace("/", "\x01"), names)
    out = []
    for seg in re.split(r"\s*[/;]\s*", protected):
        seg = seg.strip(" ,")
        if not seg:
            continue
        parts = [p.strip() for p in seg.split(",")]
        merged: list[str] = []
        for p in parts:
            if not p:
                continue
            if merged and (_form_only(p) or _ATTACH.match(p)):
                merged[-1] = f"{merged[-1]}, {p}"
            else:
                merged.append(p)
        if len(merged) > 1:
            last_and = bool(re.match(r"^(?:and|&)\s+", merged[-1], re.I))
            formed = all(_ends_in_form(m) for m in merged[:-1])
            if not (last_and or formed):
                merged = [", ".join(merged)]              # "Smith, John": not a list
            else:
                merged[-1] = re.sub(r"^(?:and|&)\s+", "", merged[-1], flags=re.I)
        for m in merged:
            out.extend(_split_and(m, ok, strong))
    return [n.replace("\x00", "").replace("\x01", "/").strip(" ,") for n in out if n.strip(" ,")]


def _split_and(name: str, ok, strong) -> list[str]:
    m = _AND.search(name)
    if not m:
        return [name]
    left, right = name[:m.start()], name[m.end():]
    if not right[:1].isupper() and not right[:1].isdigit():
        return [left]                                     # "Acme Inc. and its subsidiaries"
    if _form_only(right) or right.upper().rstrip(".") in ("SONS", "CO", "COMPANY", "ASSOCIATES") or left == right:
        return [name]
    if ok(_restore(left)) or not strong(_restore(name)):
        return [left] + _split_and(right, ok, strong)
    return [name]                                         # "Bed Bath and Beyond Inc."


def _restore(name: str) -> str:
    return name.replace("\x00", "").replace("\x01", "/")


def party_reason(name: str, *, adjudicative: bool, summary: str | None) -> tuple[str | None, str]:
    """(None, basis) when the name is kept, else (reason, "")."""
    if not name[:1].isupper() and not name[:1].isdigit():
        return "not_a_name", ""
    strict = _strictnames.org_reason(name)
    if strict is None:
        return None, "organisation_word"
    if strict != "no_organisation_word":
        return strict, ""
    if match_person_reason(name):
        return "person_like", ""
    loose = _orgnames.org_reason(name)
    if loose is None:
        return None, "business_word"
    if loose != "no_organisation_word":
        return loose, ""
    ws = name.split()
    upper = _strictnames.words(name)
    if adjudicative:
        return "adjudicative_without_organisation_word", ""
    if any(w in FIRST_NAMES for w in upper):
        return "first_name", ""
    if any(re.fullmatch(r"[A-Z]\.?", w) for w in ws):
        return "initial", ""
    if len(ws) > 6:
        return "too_long", ""
    if len(ws) == 1 and len(name) >= 3:
        return None, "single_word_name"
    if any(_brandish(w) for w in ws):
        return None, "brand_form"
    if summary and re.search(re.escape(name) + r",?\s+(?:Inc|Corp|Corporation|Company|Co|LLC|L\.L\.C|Ltd|Limited|"
                             r"Holdings?|Group|plc|S\.A|N\.V|AG|GmbH|LP|L\.P)\b", summary):
        return None, "legal_form_in_summary"
    return "possible_person", ""


def title_parties(item: dict, stats: dict | None = None) -> tuple[list[dict], dict]:
    """Organisation parties of a case item, and facts about the title."""
    names_part, label, et_al = clean_title(item.get("title") or "")
    adjudicative = any("adjudicative" in c.lower() for c in item.get("categories") or [])
    role = "defendant" if (item.get("action_type") or "").strip().lower() == "federal" else "respondent"
    parties, seen, dropped = [], set(), 0
    def judge(name):
        return party_reason(name, adjudicative=adjudicative, summary=item.get("summary"))

    for name in split_names(names_part, lambda n: judge(n)[0] is None,
                            lambda n: judge(n)[1] in ("organisation_word", "business_word")):
        reason, basis = judge(name)
        if reason:
            dropped += 1
            if stats is not None:
                bucket = "government_skipped" if reason == "government" else "persons_skipped"
                stats[bucket] += 1
                stats["names_skipped"][reason] = stats["names_skipped"].get(reason, 0) + 1
            continue
        key = name_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        parties.append({"role": role, "name": name, "norm": key, "basis": basis})
    return parties, {"label": label, "et_al": et_al, "dropped": dropped, "role": role}


# ---------------------------------------------------------------- fetch

def page_url(page: int, sized: bool = True) -> str:
    params = []
    if sized:
        params.append(f"items_per_page={PAGE_SIZE_WANTED}")
    if page:
        params.append(f"page={page}")
    return LIST_URL + ("?" + "&".join(params) if params else "")


def _keep(item: dict) -> bool:
    return bool(title_parties(item)[0])


def fetch(tmp_dir) -> dict[str, Path]:
    return _pagestore.crawl(source_id=SOURCE_ID, out_dir=Path(tmp_dir) / SOURCE_ID, page_url=page_url,
                            parse=parse_page, keep=_keep, head_pages=HEAD_PAGES, budget=TIME_BUDGET_SECONDS,
                            delay=REQUEST_DELAY, max_pages=MAX_PAGES, label="FTC cases list", trim=trim)


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _case_url(path: str) -> str | None:
    path = (path or "").strip()
    if path.startswith(BASE + "/"):
        path = path[len(BASE):]
    if not path.startswith("/legal-library/browse/cases-proceedings/"):
        return None
    return BASE + path


def build(item: dict, stats: dict) -> tuple[dict, list[dict]] | None:
    url = _case_url(item.get("path"))
    if not item.get("id") or not url:
        stats["skipped"]["no_id_or_url"] = stats["skipped"].get("no_id_or_url", 0) + 1
        return None
    parties, facts = title_parties(item, stats)
    if not parties:
        stats["skipped"]["no_organisation"] = stats["skipped"].get("no_organisation", 0) + 1
        return None
    title = _SPACES.sub(" ", item.get("title") or "").strip()
    if facts["dropped"]:
        title = "; ".join(p["name"] for p in parties) + f" and other {facts['role']}s"
        stats["titles_rebuilt"] += 1
    date = item.get("last_updated")
    if not (date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)):
        date = None
        stats["bad_dates"] += 1
    extra = {"action_type": item.get("action_type"), "matter_numbers": item.get("matter_numbers"),
             "docket_numbers": item.get("docket_numbers"), "matter_label": facts["label"],
             "record_categories": [c for c in item.get("categories") or [] if c != "Cases and Proceedings"],
             "et_al": facts["et_al"] or None, "date_kind": "last_updated",
             "party_basis": [{"name": p["name"], "basis": p["basis"]} for p in parties],
             "official_url_kind": "case_page"}
    record = {
        "record_id": f"{SOURCE_ID}:{item['id']}", "native_id": str(item["id"]), "record_type": "ftc_case",
        "agency": AGENCY, "title": title, "summary": None, "event_date": date, "resolved_date": None,
        "status": item.get("status") or None, "amount_usd": None, "amount_kind": None,
        "name_as_written": parties[0]["name"], "addr_state": None, "addr_city": None, "addr_postal": None,
        "official_url": url, "extra_json": _records.compact_json(extra),
    }
    return record, [{"role": p["role"], "name": p["name"], "norm": p["norm"]} for p in parties]


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"pages_read": 0, "items_read": 0, "records_loaded": 0, "duplicates": 0, "skipped": {},
                  "parties_stored": 0, "parties_by_role": {}, "persons_skipped": 0, "government_skipped": 0,
                  "names_skipped": {}, "titles_rebuilt": 0, "bad_dates": 0,
                  "store_items": 0, "same_case_page_as_aftermath": 0, "list_total": None,
                  "date_range": None, "fetch_log": None})
    return stats


def _aftermath_urls(con) -> set:
    try:
        return {r[0].rstrip("/") for r in con.execute(
            "SELECT official_url FROM record WHERE source_id = ? AND official_url IS NOT NULL", (AFTERMATH_SOURCE_ID,))}
    except Exception:
        return set()


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load fetched pages (``page_NNNN``) and the store (``store``). Never withdraws."""
    when = _now()
    stats = _new_stats()
    stats["fetch_log"], urls = _pagestore.read_log(paths)
    if stats["fetch_log"]:
        stats["list_total"] = stats["fetch_log"].get("total")
    pages = sorted((k, Path(p)) for k, p in paths.items() if k.startswith("page_"))
    aftermath = _aftermath_urls(con)
    seen: set[str] = set()
    dates: list[str] = []
    batches = []
    for key, path in pages:
        seq = int(key.split("_")[1])
        url = urls[seq] if seq < len(urls) and urls[seq] else LIST_URL
        batches.append((url, path, None))
    if paths.get("store") and Path(paths["store"]).exists():
        items = json.loads(Path(paths["store"]).read_text(encoding="utf-8")).get("items") or []
        stats["store_items"] = len(items)
        batches.append((LIST_URL, Path(paths["store"]), items))
    try:
        _records.upsert_source(con, SOURCE)
        for url, path, items in batches:
            if limit is not None and stats["items_read"] >= limit:
                break
            if items is None:
                items = parse_page(path.read_text(encoding="utf-8", errors="replace"))
                stats["pages_read"] += 1
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            for item in items:
                if limit is not None and stats["items_read"] >= limit:
                    break
                if not isinstance(item, dict):
                    continue
                if str(item.get("id")) in seen:
                    stats["duplicates"] += 1
                    continue
                seen.add(str(item.get("id")))
                stats["items_read"] += 1
                built = build(item, stats)
                if built is None:
                    continue
                record, parties = built
                if record["event_date"]:
                    dates.append(record["event_date"])
                if record["official_url"].rstrip("/") in aftermath:
                    stats["same_case_page_as_aftermath"] += 1
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["records_loaded"] += 1
                stats["parties_stored"] += len(parties)
                for p in parties:
                    stats["parties_by_role"][p["role"]] = stats["parties_by_role"].get(p["role"], 0) + 1
                if stats["records_loaded"] % COMMIT_EVERY == 0:
                    con.commit()
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    if dates:
        stats["date_range"] = [min(dates), max(dates)]
    return stats
