"""CFPB enforcement actions (the Bureau's public list), organisations only.

One `record` (record_type 'enforcement_action') per action on
``https://www.consumerfinance.gov/enforcement/actions/``, with the organisations named in the
action's title as its `record_party` rows (role 'respondent').

What the list is (from pages 1 and 2 fetched 2026-11-28)
    A server-rendered filterable list, 25 actions a page, newest first: "386 filtered results",
    "1 out of 16 total pages", next page ``?page=2``. Each action is an
    ``<article class="o-post-preview">`` with a "Date filed:" ``<time datetime="YYYY-MM-DD...">``,
    an ``<h3 class="o-post-preview__title"><a href="/enforcement/actions/<slug>/">`` whose text
    is the respondent(s), and a one-sentence ``o-post-preview__description`` written by the
    Bureau. The list shows no status. Its filter form (GET, ``action="."``) has a multi-select
    ``statuses`` (Expired/Terminated/Dismissed, Pending Litigation, Post Order/Post Judgment)
    and ``categories`` (Administrative Proceeding, Civil Action).

What ``fetch`` does
    Page 1, then ``?page=2`` .. ``?page=<last>`` (the "of N" of page 1, capped at
    ``MAX_PAGES``; it stops early at a page with no actions). Then, to learn each action's
    status and category, the same list filtered by each option of ``statuses`` and
    ``categories`` read from page 1's form: ``?<param>=<value>`` and ``&page=<n>``. These
    filtered URLs are built from the form's field names; no filtered page was in the samples
    (see ``known_gaps``). A filtered list is used only when its "N filtered results" is
    smaller than the unfiltered total and every action on it is also on the unfiltered list;
    otherwise it is ignored (``stats["filters_ignored"]``) and the actions keep a NULL status.
    About 16 + 18 + 16 requests at the ``http`` pacing (0.5 s): well under a minute.
    A manifest (``manifest.json``) lists every page fetched, with its URL and filter.
    Each page is asked for in the plain form, then with ordinary Accept headers, then as one
    keep-alive request (``_routes_a``; the keep-alive shape got the list in the route check of
    2026-11-29). The RSS feed (``/enforcement/actions/feed/``) is not used as a fallback: on
    2026-11-29 it was last built on 2025-09-22, so it adds no action the list does not have.

Respondents and persons (``split_respondents``)
    The title is split on ";" and then on ", and" / ", " / " and " only where the part before
    ends in a legal form (INC, LLC, CORP, CORPORATION, CO, COMPANY, LTD, PLC, LP, LLP, NA, N.A.,
    ...) or the next part starts with "and ". A comma part that is only a legal form
    ("Inc.", "N.A.", "National Association") or starts with d/b/a, dba, f/k/a, fka, a/k/a stays
    with the name before it. A trailing "et al." is dropped (extra_json["et_al"]). Each name is
    stored only when it carries an organisation word (``match.ORG_MARKERS`` plus the consumer
    finance words in ``EXTRA_MARKERS``: CREDIT, FINANCIAL, MORTGAGE, LENDING, ...) and
    ``match.person_reason`` does not read it as a person; otherwise it is skipped and counted
    (``persons_skipped`` by reason), never stored; so are descriptions with no capital letter
    ("45 real estate brokerage affiliates", ``not_a_name``). "TransUnion" alone is skipped by this rule:
    it loses a party, it never stores a person.
    When any name of a title is skipped, the record's title is rebuilt from the stored names
    plus "; and other respondents". The Bureau's description can name people the title does not
    (the StratFS "et al." action names four individuals in it), so it is stored as summary only
    when no name of the title was skipped, the title has no "et al.", and the description has
    none of the words in ``_PERSON_HINTS`` (individual, CEO, chief, officer, founder, owner,
    president, shareholder, director, executive, employee, Mr/Ms/Mrs/Dr, his, her...);
    otherwise summary is NULL (``summaries_dropped``). An action whose names are all skipped is not stored
    (``actions_skipped["no_organisation"]``).

Field rules
    native_id      20 hex of sha256 over the slug of the action's URL (slugs can hold a
                   person's name, so the slug itself is not used as the id).
    title          the title as written (or rebuilt, above). summary the description, under
                   the rule above.
    event_date     the "Date filed" date. resolved_date NULL.
    status         the label of the ``statuses`` filter list(s) the action is on, as the
                   Bureau writes it ("Pending Litigation"); several are joined with "; ".
                   NULL when the action is on none or the filters could not be used.
    amount_usd     NULL (the list states no amounts).
    official_url   the action's page, https://www.consumerfinance.gov/enforcement/actions/<slug>/.
    extra_json     category (label(s) of the ``categories`` filters), dates (other labelled
                   dates on the card), et_al, respondents_not_listed (count), official_url_kind
                   'action_page', status_from 'list_filter'.

Idempotency and disappearance: as ``_records``. Withdrawal after a full run only when every
unfiltered page was read (a run that stopped at ``MAX_PAGES`` or read under half the live
records withdraws nothing).
"""
from __future__ import annotations

import html
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

from .. import http  # noqa: F401  (tests patch http through this name)
from ..match import ORG_MARKERS, person_reason as match_person_reason
from ..normalize import _DBA, name_key
from . import _records, _routes_a

SOURCE_ID = "cfpb_enforcement"
AGENCY = "CFPB"
BASE_URL = "https://www.consumerfinance.gov/"
LIST_URL = "https://www.consumerfinance.gov/enforcement/actions/"
MAX_PAGES = 40                       # 1,000 actions; the list had 386 (16 pages) on 2026-11-28
FILTER_PARAMS = ("statuses", "categories")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "CFPB enforcement actions",
    "publisher": "Consumer Financial Protection Bureau",
    "home_url": LIST_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Public enforcement actions of the Consumer Financial Protection Bureau (administrative "
                      "proceedings and civil actions), one row per action, with the organisations named in its "
                      "title. Individuals named as respondents are not loaded."),
    "known_gaps": ("Status and category come from the list's own filters and are blank when the filtered lists "
                   "could not be read. Names are split from one title line; a list of names the Bureau wrote "
                   "without legal forms may stay joined. Organisation names without a business word (for example "
                   "a bare brand name) are not loaded. Amounts are on the action pages only and are not loaded."),
}

EXTRA_MARKERS = frozenset("CREDIT FINANCIAL FINANCE MORTGAGE LENDING LENDERS LENDER LOAN LOANS AGENCY TRUSTS "
                          "FUNDING ACCEPTANCE PAYMENTS PAYMENT BANCORP BANCSHARES BANKS SERVICING SERVICER "
                          "INSURANCE ASSURANCE EXCHANGE SECURITIES BROKERAGE ADVANCE CASH".split())
SPLIT_FORMS = frozenset("INC INCORPORATED LLC LC CORP CORPORATION CO COMPANY LTD LIMITED PLC LP LLP LLLP PLLC NA "
                        "ASSOCIATION FSB BANCORP".split())
FORM_ONLY = frozenset("INC INCORPORATED LLC LC CORP CORPORATION CO LTD LIMITED PLC LP LLP LLLP PLLC NA FSB "
                      "NATIONAL ASSOCIATION".split())

_SPACES = re.compile(r"\s+")
_WORDS = re.compile(r"[A-Za-z0-9]+")
_ARTICLE = re.compile(r'<article class="o-post-preview"[^>]*>(.*?)</article>', re.S)
_TITLE = re.compile(r'<h3 class="o-post-preview__title">\s*<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_DESC = re.compile(r'<div class="o-post-preview__description">(.*?)</div>', re.S)
_META = re.compile(r'<span class="a-date">(.*?)<time datetime="([^"]+)"', re.S)
_TOTAL = re.compile(r"([\d,]+)\s+filtered results")
_PAGES = re.compile(r"\d+\s+out of\s+(\d+)\s+total pages")
_TAGS = re.compile(r"<[^>]+>")
_ET_AL = re.compile(r",?\s*\bet\.?\s*al\.?\s*$", re.I)
_LEAD_AND = re.compile(r"^(?:and|&)\s+", re.I)
_AND_INSIDE = re.compile(r"\s+and\s+", re.I)
_ATTACH = re.compile(r"^(?:d\s*/\s*b\s*/\s*a|dba|f\s*/\s*k\s*/\s*a|fka|a\s*/\s*k\s*/\s*a|aka|doing business as|"
                     r"formerly)\b", re.I)
_DOTTED_FORM = re.compile(r"\b(?:[A-Za-z]\.)+[A-Za-z]\b\.?")
_PERSON_HINTS = re.compile(r"\b(?:individuals?|individually|CEO|chief|officers?|founder|co-founder|owners?|"
                           r"president|shareholders?|directors?|executives?|employees?|Mr|Ms|Mrs|Dr|his|her|"
                           r"himself|herself)\b\.?", re.I)
_CAPACITY = re.compile(r"\b(?:INDIVIDUALLY|AS AN OFFICER|AS OFFICER|AS A DIRECTOR|AS AN OWNER|AS OWNER)\b")


# ---------------------------------------------------------------- page parsing

def _text(fragment: str) -> str:
    return _SPACES.sub(" ", html.unescape(_TAGS.sub(" ", fragment or ""))).strip()


def parse_page(body: str) -> dict:
    """{'actions': [...], 'total': int|None, 'pages': int|None, 'filters': {param: [(value, label)]}}"""
    actions = []
    for block in _ARTICLE.findall(body):
        t = _TITLE.search(block)
        if not t:
            continue
        dates = {}
        for label, stamp in _META.findall(block):
            dates[_text(label).rstrip(":").strip() or "Date"] = stamp[:10]
        d = _DESC.search(block)
        actions.append({"href": t.group(1).strip(), "title": _text(t.group(2)), "dates": dates,
                        "description": _text(d.group(1)) if d else ""})
    total = _TOTAL.search(body)
    pages = _PAGES.search(body)
    filters = {}
    for param in FILTER_PARAMS:
        m = re.search(r'<select name="%s"[^>]*>(.*?)</select>' % re.escape(param), body, re.S)
        if m:
            filters[param] = [(v.strip(), _text(lbl)) for v, lbl in
                              re.findall(r'<option value="([^"]*)"[^>]*>(.*?)</option>', m.group(1), re.S)
                              if v.strip()]
    return {"actions": actions, "total": int(total.group(1).replace(",", "")) if total else None,
            "pages": int(pages.group(1)) if pages else None, "filters": filters}


def slug_of(href: str) -> str:
    path = urlparse(urljoin(BASE_URL, href)).path
    return path.rstrip("/").rsplit("/", 1)[-1]


# ---------------------------------------------------------------- fetch

# Request shapes, best first: the old form read the list on 2026-11-28; the keep-alive shape
# (r_shape_ka_cfpb) also got it in the route check of 2026-11-29. The shape that answers moves
# to the front for the next page. The User-Agent stays our own.
SHAPES = ["plain", "browserish", "keepalive"]


def _get(url: str) -> bytes:
    resp, shape = _routes_a.get(url, shapes=tuple(SHAPES), timeout=60)
    if resp.status != 200:
        raise RuntimeError(f"CFPB list {url}: HTTP {resp.status or 'no answer'}")
    SHAPES.remove(shape)
    SHAPES.insert(0, shape)
    return resp.body


def page_url(page: int, param: str | None = None, value: str | None = None) -> str:
    query = []
    if param:
        query.append((param, value))
    if page > 1:
        query.append(("page", str(page)))
    return LIST_URL + ("?" + urlencode(query) if query else "")


def _fetch_listing(tmp: Path, prefix: str, param, value, first_body: bytes | None = None) -> dict:
    pages, total, last = [], None, 1
    n = 1
    while n <= min(last, MAX_PAGES):
        url = page_url(n, param, value)
        body = first_body if (n == 1 and first_body is not None) else _get(url)
        name = f"{prefix}_p{n:03d}.html"
        (tmp / name).write_bytes(body)
        parsed = parse_page(body.decode("utf-8", errors="replace"))
        pages.append({"page": n, "url": url, "file": name, "actions": len(parsed["actions"])})
        if n == 1:
            total, last = parsed["total"], parsed["pages"] or 1
        if not parsed["actions"]:
            break
        n += 1
    return {"param": param, "value": value, "total": total, "last_page": last, "pages": pages,
            "complete": len(pages) >= last and last <= MAX_PAGES}


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir) / "cfpb"
    tmp.mkdir(parents=True, exist_ok=True)
    first = _get(LIST_URL)
    parsed = parse_page(first.decode("utf-8", errors="replace"))
    manifest = {"list": _fetch_listing(tmp, "list", None, None, first), "filters": []}
    for param in FILTER_PARAMS:
        for value, label in parsed["filters"].get(param, []):
            safe = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
            try:
                entry = _fetch_listing(tmp, f"{param}-{safe}", param, value)
            except RuntimeError as err:
                entry = {"param": param, "value": value, "pages": [], "error": str(err)[:200]}
            entry["label"] = label
            manifest["filters"].append(entry)
    mpath = tmp / "manifest.json"
    mpath.write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
    return {"manifest": mpath}


# ---------------------------------------------------------------- names

def _clean(value: str | None) -> str:
    return _SPACES.sub(" ", value or "").strip()


def _undot(name: str) -> str:
    return _DOTTED_FORM.sub(lambda m: m.group(0).replace(".", ""), name)


def _words(text: str) -> list[str]:
    return [w.upper() for w in _WORDS.findall(_undot(text))]


def _ends_in_form(text: str) -> bool:
    words = _words(text)
    return bool(words) and words[-1] in SPLIT_FORMS


def _form_only(text: str) -> bool:
    words = _words(text)
    return bool(words) and all(w in FORM_ONLY for w in words)


def _full_name(tok: str) -> bool:
    """A comma part that is a whole company name by itself ("Trans Union LLC"): 2+ words,
    ending in a legal form, not starting with one, not a d/b/a part."""
    words = _words(tok)
    return len(words) >= 2 and words[-1] in SPLIT_FORMS and words[0] not in FORM_ONLY \
        and not _form_only(tok) and not _ATTACH.match(tok)


def split_respondents(title: str) -> tuple[list[str], bool]:
    """(names, et_al) from an action title."""
    title = _clean(title)
    et_al = bool(_ET_AL.search(title))
    title = _ET_AL.sub("", title).strip()
    names: list[str] = []
    for chunk in re.split(r"\s*;\s*", title):
        chunk = _LEAD_AND.sub("", chunk.strip())
        if not chunk:
            continue
        current: list[str] = []

        def close():
            name = ", ".join(p for p in current if p).strip(" ,")
            if name:
                names.append(name)
            current.clear()

        tokens = [t.strip() for t in chunk.split(",")]
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if not tok:
                i += 1
                continue
            led = bool(_LEAD_AND.match(tok))
            tok = _LEAD_AND.sub("", tok).strip()
            if current and (led or (_ends_in_form(current[-1]) and not _form_only(tok) and not _ATTACH.match(tok))
                            or _full_name(tok)):
                close()
            m = next((c for c in _AND_INSIDE.finditer(tok) if _ends_in_form(tok[:c.start()])), None)
            if m:
                current.append(tok[:m.start()].strip())
                close()
                tokens[i] = tok[m.end():].strip()
                continue
            current.append(tok)
            i += 1
        close()
    return names, et_al


def person_reason(name: str) -> str | None:
    """Why a respondent name is not stored, or None for an organisation. Conservative: an
    organisation needs an organisation word."""
    undotted = _undot(name)
    upper = undotted.upper()
    plain = " ".join(_words(name))
    if _CAPACITY.search(plain):
        return "personal_capacity"
    base = _DBA.sub("", upper).strip()
    words = [w.upper() for w in _WORDS.findall(base.replace("'", ""))]
    if not words:
        return "empty_name"
    if not re.search(r"[A-Z]", name):
        return "not_a_name"          # "45 real estate brokerage affiliates"
    if not any(w in ORG_MARKERS or w in EXTRA_MARKERS for w in words) and "&" not in base:
        return "no_organisation_word"
    return match_person_reason(undotted)


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _iso(value: str | None) -> str | None:
    try:
        return date.fromisoformat((value or "")[:10]).isoformat() if value else None
    except ValueError:
        return None


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({
        "pages_read": 0, "list_total": None, "list_complete": None, "actions_read": 0, "actions_loaded": 0,
        "actions_skipped": {}, "duplicate_actions": 0, "parties_stored": 0, "persons_skipped": {},
        "records_with_names_removed": 0, "bad_dates": 0, "filters_used": {}, "filters_ignored": {},
        "status_counts": {}, "category_counts": {}, "actions_on_several_statuses": 0, "et_al": 0,
        "summaries_dropped": 0,
    })
    return stats


def _read_listing(base: Path, entry: dict, stats: dict) -> list[dict]:
    actions = []
    for p in entry.get("pages", []):
        path = base / p["file"]
        stats["pages_read"] += 1
        actions.extend(parse_page(path.read_text(encoding="utf-8", errors="replace"))["actions"])
    return actions


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load actions from the pages listed in paths["manifest"]. ``limit`` caps the actions
    read (and turns off withdrawal). Returns stats."""
    mpath = Path(paths["manifest"])
    base = mpath.parent
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    when = _now()
    stats = _new_stats()

    listing = manifest["list"]
    actions = _read_listing(base, listing, stats)
    stats["list_total"] = listing.get("total")
    stats["list_complete"] = bool(listing.get("complete"))
    on_list = {slug_of(a["href"]) for a in actions}
    total = listing.get("total") or len(on_list)

    tags: dict[str, dict[str, list[str]]] = {}
    for entry in manifest.get("filters", []):
        param, label = entry.get("param"), entry.get("label") or entry.get("value")
        key = f"{param}={entry.get('value')}"
        if entry.get("error") or not entry.get("pages"):
            stats["filters_ignored"][key] = entry.get("error") or "no pages"
            continue
        slugs = {slug_of(a["href"]) for a in _read_listing(base, entry, stats)}
        ftotal = entry.get("total")
        if ftotal is None or ftotal >= total or not slugs <= on_list or not entry.get("complete"):
            why = ("not filtered (same total as the full list)" if ftotal is not None and ftotal >= total
                   else "actions not on the full list" if not slugs <= on_list
                   else "incomplete" if not entry.get("complete") else "no total")
            stats["filters_ignored"][key] = why
            continue
        stats["filters_used"][key] = len(slugs)
        for s in slugs:
            tags.setdefault(s, {}).setdefault(param, []).append(label)

    first_page = listing["pages"][0] if listing.get("pages") else None
    try:
        _records.upsert_source(con, SOURCE)
        capture_id = _records.capture(con, SOURCE_ID, first_page["url"] if first_page else LIST_URL,
                                      base / first_page["file"] if first_page else mpath, when)
        live_before = _records.live_count(con, SOURCE_ID)
        seen: set[str] = set()
        for a in actions:
            if limit is not None and stats["actions_read"] >= limit:
                break
            stats["actions_read"] += 1
            slug = slug_of(a["href"])
            nid = _records.native_id(slug)
            if nid in seen:
                stats["duplicate_actions"] += 1
                continue
            seen.add(nid)       # seen even when skipped below, so it is never withdrawn by mistake
            built = build_action(a, slug, tags.get(slug, {}), stats)
            if built is None:
                continue
            record, parties = built
            record["record_id"], record["native_id"] = f"{SOURCE_ID}:{nid}", nid
            _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
            stats["actions_loaded"] += 1
        if limit is None and stats["list_complete"]:
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        elif limit is None:
            stats["withdrawal_skipped"] = "the list was not read to its last page"
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    stats["capture_id"] = capture_id
    return stats


def build_action(a: dict, slug: str, tag: dict, stats: dict) -> tuple[dict, list[dict]] | None:
    names, et_al = split_respondents(a["title"])
    parties, skipped = [], 0
    for name in names:
        reason = person_reason(name)
        if reason:
            _bump(stats["persons_skipped"], reason)
            skipped += 1
            continue
        if any(p["name"].casefold() == name.casefold() for p in parties):
            continue
        parties.append({"role": "respondent", "name": name, "norm": name_key(name)})
    if not parties:
        _bump(stats["actions_skipped"], "no_organisation")
        return None
    if et_al:
        stats["et_al"] += 1
    if skipped:
        stats["records_with_names_removed"] += 1
        title = "; ".join(p["name"] for p in parties) + "; and other respondents"
    else:
        title = _clean(a["title"])
    summary = a["description"] or None
    if summary and (skipped or et_al or _PERSON_HINTS.search(summary)):
        stats["summaries_dropped"] += 1
        summary = None
    filed = a["dates"].get("Date filed")
    if filed is None and a["dates"]:
        filed = next(iter(a["dates"].values()))
    event = _iso(filed)
    if event is None:
        stats["bad_dates"] += 1
    statuses = tag.get("statuses", [])
    categories = tag.get("categories", [])
    for s in statuses:
        _bump(stats["status_counts"], s)
    for c in categories:
        _bump(stats["category_counts"], c)
    if len(statuses) > 1:
        stats["actions_on_several_statuses"] += 1
    other_dates = {k: v for k, v in a["dates"].items() if k != "Date filed"}
    extra = {"category": "; ".join(categories) or None, "dates": other_dates or None,
             "et_al": True if et_al else None, "respondents_not_listed": skipped or None,
             "official_url_kind": "action_page", "status_from": "list_filter" if statuses else None}
    stats["parties_stored"] += len(parties)
    record = {
        "record_type": "enforcement_action",
        "agency": AGENCY,
        "title": title,
        "summary": summary,
        "event_date": event,
        "resolved_date": None,
        "status": "; ".join(statuses) or None,
        "amount_usd": None,
        "amount_kind": None,
        "name_as_written": parties[0]["name"],
        "addr_state": None,
        "addr_city": None,
        "addr_postal": None,
        "official_url": urljoin(BASE_URL, a["href"]),
        "extra_json": _records.compact_json(extra),
    }
    return record, parties
