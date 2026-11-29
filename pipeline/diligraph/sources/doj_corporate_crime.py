"""DOJ Corporate Crime Case Database (corporate cases resolved since 2023), organisations only.

Source: ``https://www.justice.gov/corporate-crime/corporate-crime-case-database``. The sample
(fetched 2026-11-29) says "190 Results", shows 12 case cards a page and a pager with links
``?page=0`` .. ``?page=15`` ("Last page"). Each card is an ``<article class="... node-case">``
with: an ``<h2 class="case-title">`` link to the case page (``/atr/case/...``,
``/enrd/case/...``) whose text is the case name ("United States v. Seafood Supply Company,
L.P.", "U.S. v. Qual-Tran Products Company LLC", or only the company: "Oxford Road, LLC");
for most cards an overview in prose (``field_overview``) that opens "On <Month D, YYYY>, ...";
"Federal Court: <State>, <District>" (``field_federal_court``, not on every card) and
"District or Division: <component>". The cards show no date field, resolution type, amount
or document link of their own; those are in the overview prose or on the case page only.

What is stored
    One `record` per case card that names at least one organisation (record_type
    ``corporate_case``, agency ``DOJ``).
    - native_id: the case page path without the leading slash ("enrd/case/united-states-v-...").
    - title: the case name as published; when a name in it was left out (an individual), the
      names part is rebuilt from the stored organisations plus "and other defendants".
    - event_date: the date the overview opens with ("On September 1, 2026, ..."), else NULL;
      ``extra_json.event_date_source`` says 'overview_opening_date'. The overview itself is
      not stored (it names individuals). status, amount, summary NULL.
    - official_url: the case page. extra_json: component, federal_court, page.

Names
    The case name without "United States v." / "U.S. v." and "et al.", split with
    ``_notices.split_names``; each name must pass ``_strictnames.org_reason``. Individuals
    are never stored. Role ``defendant``. No address (the court's state is not the party's).

Fetch: each page is requested with ordinary browser-like Accept headers first, then as one
keep-alive request, then in the old form (``_routes_a``; the default request was answered 400
in the route check of 2026-11-29, the two others got the page); the shape that answered is
tried first for the next page, and ``fetch_log.json`` lists the shape of each page.
The list page, then ``?page=1``, ``?page=2`` .. until a page shows no case card or the
pager has no next link (cap ``MAX_PAGES``, ``PAGE_PAUSE`` seconds between pages). The site
sometimes answers 400 or 403 to a runner: each page is tried ``RETRIES`` + 1 times, then the
fetch fails with a clear error naming the status (the collector is optional). A refusal after
the first page keeps the pages read when at least half of the pages the pager lists (its
"Last page" link) were read; with fewer, the fetch fails too, so that the build loads its last
good copy instead of a short list. GUESS: the
pages after the first follow the pager's own ``?page=N`` links, which the sample shows, but a
request for page 2 was refused (403) when the sample was taken, so no later page was seen.
Withdrawal after a complete read (an empty page or no next link reached) only.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from .. import http  # noqa: F401  (tests patch http through this name)
from . import _notices, _records, _routes_a

SOURCE_ID = "doj_corporate_crime"
AGENCY = "DOJ"
BASE_URL = "https://www.justice.gov/"
LIST_URL = "https://www.justice.gov/corporate-crime/corporate-crime-case-database"
MAX_PAGES = 40
PAGE_PAUSE = 1.0
RETRIES = 4
# Request shapes, best first (route check of 2026-11-29: the default request got HTTP 400, while
# ordinary Accept/Accept-Language headers, r_shape_hdr_doj_ccdb, and the keep-alive shape,
# r_shape_ka_doj_ccdb, both got the list with its 153 links; the User-Agent stays our own).
SHAPES = ("browserish", "keepalive", "plain")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "DOJ Corporate Crime Case Database",
    "publisher": "US Department of Justice",
    "home_url": LIST_URL,
    "licence": "US federal government work (public domain)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Corporate criminal cases that Justice Department components and U.S. Attorney's Offices "
                      "list in the Department's Corporate Crime Case Database, resolved since the beginning of 2023, "
                      "one row per case, with the companies named in the case name."),
    "known_gaps": ("The Department says the database is still being populated. Names are read from the case name; "
                   "companies written without a legal-form or business word are not loaded, and individuals are "
                   "never loaded. Dates come from the opening of the case overview and are missing where the "
                   "overview does not open with one. Fines and resolution types are on the case pages only and are "
                   "not loaded."),
}

_CARD = re.compile(r'<article\b[^>]*\bnode-case\b[^>]*>(.*?)</article>', re.S)
_TITLE = re.compile(r'<h2[^>]*case-title[^>]*>\s*<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_OVERVIEW = re.compile(r'field_overview">(.*?)</div>', re.S)
_COURT = re.compile(r'field_federal_court">(.*?)</div>', re.S)
_DIVISION = re.compile(r'node-district-or-division">.*?<span class="field__item">(.*?)</span>', re.S)
_NEXT = re.compile(r'usa-pagination__next-page"[^>]*aria-label="Next page"|aria-label="Next page"[^>]*'
                   r'usa-pagination__next-page')
_PAGER_LINK = re.compile(r'href="\?page=(\d+)"')
_OPENING = re.compile(r"^\s*On\s+((?:January|February|March|April|May|June|July|August|September|October|"
                      r"November|December)\s+\d{1,2},\s+\d{4})")
_CAPTION = re.compile(r"^\s*(?:United States(?: of America)?|U\.\s?S\.(?: of America)?|USA)\s+v[s]?\.?\s+", re.I)
_ET_AL = re.compile(r",?\s*\bet\.?\s*al\.?\s*$", re.I)


class FetchError(RuntimeError):
    pass


# ---------------------------------------------------------------- parsing

def parse_page(body: str) -> list[dict]:
    cards = []
    for card in _CARD.findall(body):
        title = _TITLE.search(card)
        if not title:
            continue
        overview = _OVERVIEW.search(card)
        court = _COURT.search(card)
        division = _DIVISION.search(card)
        cards.append({"href": title.group(1).strip(), "title": _notices.text(title.group(2)),
                      "overview": _notices.text(overview.group(1)) if overview else "",
                      "court": _notices.text(court.group(1)) if court else None,
                      "component": _notices.text(division.group(1)) if division else None})
    return cards


def has_next(body: str) -> bool:
    return bool(_NEXT.search(body))


def pages_listed(body: str) -> int | None:
    """Pages the pager lists (its highest ``?page=N`` link + 1, the "Last page" link), or None."""
    found = [int(n) for n in _PAGER_LINK.findall(body)]
    return max(found) + 1 if found else None


def names(title: str) -> list[str]:
    text = _ET_AL.sub("", _CAPTION.sub("", title or "")).strip(" ,")
    return [n for n in _notices.split_names(text) if n]


def opening_date(overview: str) -> str | None:
    m = _OPENING.match(overview or "")
    if not m:
        return None
    try:
        return datetime.strptime(" ".join(m.group(1).split()), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


# ---------------------------------------------------------------- fetch

def _page_url(page: int) -> str:
    return LIST_URL if page == 0 else f"{LIST_URL}?page={page}"


def _get(url: str, shapes: list[str] | None = None) -> bytes:
    """One page. ``shapes`` (request shapes of ``_routes_a``, best first) is reordered in place so
    that the shape that answered is tried first for the next page."""
    shapes = shapes if shapes is not None else list(SHAPES)
    status = None
    for attempt in range(RETRIES + 1):
        resp, shape = _routes_a.get(url, shapes=tuple(shapes), timeout=60)
        if resp.status == 200:
            shapes.remove(shape)
            shapes.insert(0, shape)
            return resp.body
        status = resp.status
        if attempt < RETRIES:
            time.sleep(15 * (attempt + 1))
    raise FetchError(f"DOJ corporate crime case database: HTTP {status or 'no answer'} for {url} "
                     f"after {RETRIES + 1} tries")


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    log = {"pages": 0, "complete": False, "pages_listed": None, "shapes": []}
    shapes = list(SHAPES)
    for page in range(MAX_PAGES):
        if page:
            time.sleep(PAGE_PAUSE)
        try:
            body = _get(_page_url(page), shapes)
            log["shapes"].append(shapes[0])
        except FetchError as err:
            if not paths:
                raise
            listed = log["pages_listed"]
            if listed and log["pages"] * 2 < listed:
                # a short read must not replace a fuller copy: fail, so the build loads its last good copy
                raise FetchError(f"{err}; only {log['pages']} of the {listed} pages listed by the pager "
                                 "were read") from None
            log["error"] = str(err)
            break
        text = body.decode("utf-8", errors="replace")
        listed = pages_listed(text)
        if listed and listed > (log["pages_listed"] or 0):
            log["pages_listed"] = listed
        cards = parse_page(text)
        if not cards:
            log["complete"] = True
            break
        path = out / f"page_{page:03d}.html"
        path.write_bytes(body)
        paths[f"page_{page:03d}"] = path
        log["pages"] += 1
        if not has_next(text):
            log["complete"] = True
            break
    else:
        log["error"] = f"page cap {MAX_PAGES} reached"
    if not paths:
        raise FetchError("DOJ corporate crime case database: the first page shows no case")
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def build(card: dict, page: int, stats: dict):
    ps, left_out = _notices.parties(names(card["title"]), "defendant", stats)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    official = urljoin(BASE_URL, card["href"])
    nid = card["href"].strip("/") or _records.native_id(card["title"])
    event = opening_date(card["overview"])
    if event is None:
        stats["no_date"] += 1
    title = card["title"]
    if left_out:
        lead = _CAPTION.match(title)
        title = (lead.group(0) if lead else "") + "; ".join(p["name"] for p in ps) + " and other defendants"
    extra = {"component": card["component"], "federal_court": card["court"], "page": page,
             "event_date_source": "overview_opening_date" if event else None,
             "defendants_not_listed": left_out or None, "official_url_kind": "case_page"}
    rec = _notices.record(record_type="corporate_case", agency=AGENCY, title=title, event_date=event,
                          official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    stats = _notices.new_stats(pages_read=0, no_date=0)
    log = {}
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log = {}
    pages = sorted((k, Path(p)) for k, p in paths.items() if re.fullmatch(r"page_\d{3}", k))
    if not pages:
        raise RuntimeError("DOJ corporate crime: no pages to load")

    def items():
        for key, path in pages:
            stats["pages_read"] += 1
            for card in parse_page(path.read_text(encoding="utf-8", errors="replace")):
                yield build(card, int(key.split("_")[1]), stats)

    complete = bool(log.get("complete"))
    if not complete:
        stats["withdrawal_skipped"] = log.get("error") or "the pager was not read to its end"
    return _notices.write_records(con, SOURCE, LIST_URL, pages[0][1], items(), stats, limit=limit,
                                  withdraw=complete, when=_now())
