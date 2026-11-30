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

Where the pages come from (three layers, one page store)
    The site answers the runners only now and then (HTTP 400 to every request shape in some
    builds, the pages in others), so the list is kept page by page between builds in a store
    under ``$DILIGRAPH_CACHE/doj_corporate_crime/`` (``state.json`` and ``pages/``; without the
    env var the store lives for one run only). Each build:
    1. Live: asks for every page 0 .. N-1 (N from the pager, remembered in the store; 16 until a
       pager was read) whose live copy is missing or older than ``LIVE_FRESH_DAYS``, with the
       request shapes of ``_routes_a`` (ordinary Accept headers, keep-alive, the old form),
       ``LIVE_PAUSE`` seconds apart, backing off after a 400/403 and giving up live for the build
       after ``LIVE_MAX_REFUSALS`` refusals in a row. A page that answers with case cards is saved.
       An answer without cards past page 0 ends the list.
    2. Archive: each page that still has no copy of any kind is read from the Internet Archive's
       raw capture (``_routesb.wayback``: the list URL, ``?page=N`` from page 1; 4 s apart, at most
       ``ARCHIVE_MAX`` a build). Only a capture that parses to case cards is kept. Records read
       from it carry the archive URL and capture date in extra_json; ``official_url`` stays the
       case page on justice.gov. A later live copy of the page takes its place.
    3. Seed: files in ``curated/doj_ccdb_pages/`` named ``page-NN[-YYYY-MM-DD].html`` or ``.md``
       (NN the page number from 00; the date the copy was saved). HTML goes through
       ``parse_page``; Markdown through ``parse_markdown`` (a table with a header row, columns
       found by their header words, or the case links as headings or list items with the
       "Federal Court:" / "District or Division:" labels under them).
    Per page the copy loaded is (``choose``): a live copy younger than ``LIVE_FRESH_DAYS``; else a
    seed newer than the stored copy (a seed without a date beats only an archive copy); else the
    stored live copy; else the archive copy. The fetch succeeds whenever at least one page is
    available after this build's attempts; it fails (naming the last refusal) only when the store
    and the seeds hold nothing. Records of every available page are loaded; nothing is ever
    withdrawn because a page could not be read in a build.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .. import http  # noqa: F401  (tests patch http through this name)
from . import _notices, _records, _routes_a, _routesb

SOURCE_ID = "doj_corporate_crime"
AGENCY = "DOJ"
BASE_URL = "https://www.justice.gov/"
LIST_URL = "https://www.justice.gov/corporate-crime/corporate-crime-case-database"
MAX_PAGES = 40
DEFAULT_PAGES = 16          # the pager listed 16 pages (190 cases, 12 a page) on 2026-11-29
LIVE_FRESH_DAYS = 7
LIVE_PAUSE = 8.0            # seconds between two live page requests
LIVE_BACKOFF = 30.0         # extra seconds after a refusal, doubled for each refusal in a row
LIVE_MAX_REFUSALS = 3
ARCHIVE_MAX = 20            # Internet Archive requests a build
SEED_DIR = Path(__file__).resolve().parents[1] / "curated" / "doj_ccdb_pages"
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
                   "not loaded. The site often refuses automated requests: pages are kept between builds, and a page "
                   "that could not be read live may come from the Internet Archive's copy (its capture date is "
                   "kept with each record) or from a saved copy of the page."),
}

_CARD = re.compile(r'<article\b[^>]*\bnode-case\b[^>]*>(.*?)</article>', re.S)
_TITLE = re.compile(r'<h2[^>]*case-title[^>]*>\s*<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_OVERVIEW = re.compile(r'field_overview">(.*?)</div>', re.S)
_COURT = re.compile(r'field_federal_court">(.*?)</div>', re.S)
_DIVISION = re.compile(r'node-district-or-division">.*?<span class="field__item">(.*?)</span>', re.S)
_NEXT = re.compile(r'usa-pagination__next-page"[^>]*aria-label="Next page"|aria-label="Next page"[^>]*'
                   r'usa-pagination__next-page')
_PAGER_LINK = re.compile(r'href="(?:https://www\.justice\.gov/corporate-crime/corporate-crime-case-database)?\?page=(\d+)"')
_OPENING = re.compile(r"^\s*On\s+((?:January|February|March|April|May|June|July|August|September|October|"
                      r"November|December)\s+\d{1,2},\s+\d{4})")
_CAPTION = re.compile(r"^\s*(?:United States(?: of America)?|U\.\s?S\.(?: of America)?|USA)\s+v[s]?\.?\s+", re.I)
_ET_AL = re.compile(r",?\s*\bet\.?\s*al\.?\s*$", re.I)


_SEED_NAME = re.compile(r"^page-(\d{1,3})(?:-(\d{4}-\d{2}-\d{2}))?\.(html|md)$")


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



# ---------------------------------------------------------------- markdown

_MD_LINK = re.compile(r"\[([^\]]+)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_MD_CASE_LINE = re.compile(r"^\s*(?:#{1,6}\s*|[-*+]\s+|\d+\.\s+)?\**\s*\[([^\]]+)\]\(\s*<?([^)\s>]+)>?[^)]*\)\**\s*$")
_MD_LABEL = re.compile(r"^\s*[-*]?\s*\**\s*(Federal Court|District or Division)\s*:?\s*\**\s*:?\s*(.*)$", re.I)
_MD_SEP = re.compile(r"^\s*\|?\s*:?-{3,}")
_MD_PAGER = re.compile(r"[?&]page=(\d+)")
_DATE_FORMATS = ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%m/%d/%Y")


def is_case_href(href: str) -> bool:
    parts = urlsplit(href)
    return (parts.netloc in ("", "www.justice.gov", "justice.gov")) and bool(re.search(r"/[a-z0-9-]+/case/", parts.path))


def _case_path(href: str) -> str:
    return urlsplit(href).path or href


def _md_text(value: str) -> str:
    value = _MD_LINK.sub(lambda m: m.group(1), value or "")
    value = re.sub(r"[*_`]+", "", value).replace("\\|", "|")
    return " ".join(value.split()).strip()


def _cells(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)]


def _column(header: list[str], *words: str) -> int | None:
    for i, h in enumerate(header):
        low = _md_text(h).lower()
        if any(w in low for w in words):
            return i
    return None


def _md_tables(lines: list[str]) -> list[dict]:
    cards = []
    i = 0
    while i < len(lines) - 1:
        if "|" in lines[i] and _MD_SEP.match(lines[i + 1]):
            header = _cells(lines[i])
            c_title = _column(header, "case", "name", "title", "defendant")
            c_court = _column(header, "court")
            c_div = _column(header, "division", "district or", "component", "office")
            c_date = _column(header, "date", "resolved", "filed")
            c_over = _column(header, "overview", "summary", "description")
            i += 2
            while i < len(lines) and "|" in lines[i]:
                row = _cells(lines[i])
                i += 1
                links = [(t, h) for t, h in _MD_LINK.findall(lines[i - 1]) if is_case_href(h)]
                if not links:
                    continue
                title_cell = row[c_title] if c_title is not None and c_title < len(row) else ""
                own = [(t, h) for t, h in _MD_LINK.findall(title_cell) if is_case_href(h)]
                text_, href = (own or links)[0]

                def cell(c, row=row):
                    return _md_text(row[c]) if c is not None and c < len(row) else ""

                court = cell(c_court) if c_court != c_div else ""
                cards.append({"href": _case_path(href), "title": _md_text(text_), "overview": cell(c_over),
                              "court": court or None, "component": cell(c_div) or None,
                              "date": cell(c_date) or None})
            continue
        i += 1
    return cards


def _md_blocks(lines: list[str]) -> list[dict]:
    cards, card, label, prose = [], None, None, []
    for line in lines:
        m = _MD_CASE_LINE.match(line)
        if m and is_case_href(m.group(2)):
            if card:
                cards.append(card)
            card, label, prose = {"href": _case_path(m.group(2)), "title": _md_text(m.group(1)), "overview": "",
                                  "court": None, "component": None}, None, []
            continue
        if card is None:
            continue
        if re.match(r"^\s*#{1,6}\s", line) or _MD_LINK.search(line) and _MD_PAGER.search(line):
            cards.append(card)
            card = None
            continue
        lm = _MD_LABEL.match(line)
        if lm:
            label = "court" if lm.group(1).lower().startswith("federal") else "component"
            value = _md_text(lm.group(2))
            if value:
                card[label], label = value, None
            continue
        text_ = _md_text(line)
        if not text_:
            continue
        if label:
            card[label], label = text_, None
        elif not card["overview"]:
            card["overview"] = text_
    if card:
        cards.append(card)
    return cards


def parse_markdown(body: str) -> list[dict]:
    """Case cards from a Markdown rendering of a list page (a table, or headings / list items)."""
    lines = (body or "").replace("\r\n", "\n").split("\n")
    return _md_tables(lines) or _md_blocks(lines)


def md_pages_listed(body: str) -> int | None:
    found = [int(n) for n in _MD_PAGER.findall(body or "")]
    return max(found) + 1 if found else None


def parse_any(text_: str, kind: str) -> tuple[list[dict], int | None]:
    if kind == "md":
        return parse_markdown(text_), md_pages_listed(text_)
    return parse_page(text_), pages_listed(text_)


def parse_card_date(value: str | None) -> str | None:
    value = " ".join((value or "").replace(",", ", ").split()).replace(" ,", ",")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- store

def _page_url(page: int) -> str:
    return LIST_URL if page == 0 else f"{LIST_URL}?page={page}"


def _today() -> date:
    return datetime.now(timezone.utc).date()


def store_root(tmp_dir) -> Path:
    return _notices.store_dir(SOURCE_ID) or Path(tmp_dir) / SOURCE_ID / "store"


def read_state(root: Path) -> dict:
    try:
        state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    state.setdefault("pages", {})
    return state


def write_state(root: Path, state: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "state.json"
    tmp = root / "state.json.tmp"
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    return path


def seed_pages(seed_dir: Path | None = None) -> dict[int, dict]:
    """{page: {"file", "kind", "saved"}} from the curated directory (the newest file per page)."""
    out: dict[int, dict] = {}
    folder = Path(seed_dir) if seed_dir else SEED_DIR
    if not folder.is_dir():
        return out
    for f in sorted(folder.iterdir()):
        m = _SEED_NAME.match(f.name)
        if not m:
            continue
        n, saved, kind = int(m.group(1)), m.group(2), m.group(3)
        old = out.get(n)
        if old is None or (saved or "") >= (old["saved"] or ""):
            out[n] = {"file": str(f), "kind": kind, "saved": saved}
    return out


def _age_days(day: str | None, today: date) -> float:
    try:
        return (today - date.fromisoformat((day or "")[:10])).days
    except ValueError:
        return float("inf")


def choose(entry: dict, seed: dict | None, today: date) -> tuple[str, dict] | None:
    """The copy of one page to load: ("live" | "seed" | "archive", its description), or None."""
    live, archive = entry.get("live"), entry.get("archive")
    if live and _age_days(live.get("fetched"), today) <= LIVE_FRESH_DAYS:
        return "live", live
    stored = ("live", live) if live else ("archive", archive) if archive else None
    if seed:
        if stored is None or stored[0] == "archive":
            return "seed", seed
        if seed.get("saved") and seed["saved"] > (stored[1].get("fetched") or "")[:10]:
            return "seed", seed
    return stored


# ---------------------------------------------------------------- fetch

def _live(root: Path, state: dict, stats: dict) -> None:
    today = _today().isoformat()
    shapes = list(SHAPES)
    refusals, last = 0, 0.0
    n = 0
    while n < min(state.get("pages_listed") or DEFAULT_PAGES, MAX_PAGES):
        entry = state["pages"].setdefault(str(n), {})
        live = entry.get("live")
        if live and _age_days(live.get("fetched"), _today()) <= LIVE_FRESH_DAYS:
            n += 1
            continue
        if refusals >= LIVE_MAX_REFUSALS:
            stats["live_stopped"] = f"{refusals} refusals in a row"
            break
        wait = LIVE_PAUSE + (LIVE_BACKOFF * 2 ** (refusals - 1) if refusals else 0)
        if last:
            time.sleep(max(0.0, wait - (time.monotonic() - last)))
        last = time.monotonic()
        resp, shape = _routes_a.get(_page_url(n), shapes=tuple(shapes), timeout=60)
        stats["live_requests"] += 1
        if resp.status != 200:
            refusals += 1
            stats["last_error"] = f"HTTP {resp.status or 'no answer'} for {_page_url(n)} ({shape})"
            n += 1
            continue
        refusals = 0
        shapes.remove(shape)
        shapes.insert(0, shape)
        text_ = resp.body.decode("utf-8", errors="replace")
        cards, listed = parse_page(text_), pages_listed(text_)
        if not cards:
            if n > 0:
                state["pages_listed"] = n            # past the last page
                break
            stats["last_error"] = "page 0 answered without case cards"
            n += 1
            continue
        if listed:
            state["pages_listed"] = min(listed, MAX_PAGES)
        name = f"page-{n:02d}-live.html"
        (root / "pages").mkdir(parents=True, exist_ok=True)
        (root / "pages" / name).write_bytes(resp.body)
        entry["live"] = {"file": name, "fetched": today, "shape": shape, "cards": len(cards)}
        stats["live_pages_saved"] += 1
        n += 1


def _archive(root: Path, state: dict, seeds: dict, stats: dict) -> None:
    for n in range(min(state.get("pages_listed") or DEFAULT_PAGES, MAX_PAGES)):
        entry = state["pages"].setdefault(str(n), {})
        if entry.get("live") or entry.get("archive") or n in seeds:
            continue
        if stats["archive_requests"] >= ARCHIVE_MAX:
            stats["archive_capped"] = True
            break
        stats["archive_requests"] += 1
        got = _routesb.wayback(_page_url(n))
        if got.get("error"):
            stats["archive_errors"][str(n)] = got["error"]
            continue
        cards, listed = parse_page(got["text"]), pages_listed(got["text"])
        if not cards:
            stats["archive_errors"][str(n)] = "no case cards"
            continue
        if listed and not state.get("pages_listed"):
            state["pages_listed"] = min(listed, MAX_PAGES)
        name = f"page-{n:02d}-archive.html"
        (root / "pages").mkdir(parents=True, exist_ok=True)
        (root / "pages" / name).write_text(got["text"], encoding="utf-8")
        entry["archive"] = {"file": name, "fetched": _today().isoformat(), "archive_url": got["archive_url"],
                            "captured": got["captured"], "cards": len(cards)}
        stats["archive_pages_saved"] += 1


def fetch(tmp_dir) -> dict[str, Path]:
    root = store_root(tmp_dir)
    state = read_state(root)
    seeds = seed_pages()
    for info in seeds.values():                       # a seed's pager can tell N before any live read
        try:
            _, listed = parse_any(Path(info["file"]).read_text(encoding="utf-8", errors="replace"), info["kind"])
        except OSError:
            listed = None
        if listed and not state.get("pages_listed"):
            state["pages_listed"] = min(listed, MAX_PAGES)
    stats = {"live_requests": 0, "live_pages_saved": 0, "archive_requests": 0, "archive_pages_saved": 0,
             "archive_errors": {}, "last_error": None}
    _live(root, state, stats)
    _archive(root, state, seeds, stats)
    state["last_fetch"] = {"date": _today().isoformat(), **stats}
    path = write_state(root, state)
    have = [k for k, e in state["pages"].items() if e.get("live") or e.get("archive")]
    if not have and not seeds:
        raise FetchError("DOJ corporate crime case database: no page could be read live or from the archive, "
                         f"and none is stored ({stats['last_error'] or 'no answer'})")
    return {"state": path}


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def build(card: dict, page: int, stats: dict, *, origin: str = "live", info: dict | None = None):
    ps, left_out = _notices.parties(names(card["title"]), "defendant", stats)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    official = urljoin(BASE_URL, card["href"])
    nid = card["href"].strip("/") or _records.native_id(card["title"])
    event = opening_date(card["overview"])
    source_of_date = "overview_opening_date" if event else None
    if event is None and card.get("date"):
        event = parse_card_date(card["date"])
        source_of_date = "date_column" if event else None
    if event is None:
        stats["no_date"] += 1
    title = card["title"]
    if left_out:
        lead = _CAPTION.match(title)
        title = (lead.group(0) if lead else "") + "; ".join(p["name"] for p in ps) + " and other defendants"
    extra = {"component": card["component"], "federal_court": card["court"], "page": page,
             "event_date_source": source_of_date,
             "defendants_not_listed": left_out or None, "official_url_kind": "case_page",
             "page_from": origin}
    info = info or {}
    if origin == "archive":
        extra.update({"archive_url": info.get("archive_url"), "capture_date": info.get("captured")})
    elif origin == "seed":
        extra.update({"seed_file": Path(info.get("file", "")).name, "seed_saved": info.get("saved")})
    rec = _notices.record(record_type="corporate_case", agency=AGENCY, title=title, event_date=event,
                          official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load every page available: per page the copy ``choose`` picks among the store (live or
    archive) and the seed files. Never withdraws."""
    root = Path(paths["state"]).parent
    state = read_state(root)
    seeds = seed_pages(paths.get("seed_dir"))
    today = _today()
    stats = _notices.new_stats(pages_read=0, no_date=0, pages_live=0, pages_archive=0, pages_seed=0,
                               pages_missing=[], pages_unreadable=[])
    fetch_info = state.get("last_fetch") or {}
    stats["last_error"] = fetch_info.get("last_error")
    stats["pages_listed"] = state.get("pages_listed")
    numbers = set(int(k) for k in state["pages"]) | set(seeds)
    numbers |= set(range(min(state.get("pages_listed") or 0, MAX_PAGES)))
    chosen = []
    for n in sorted(numbers):
        pick = choose(state["pages"].get(str(n), {}), seeds.get(n), today)
        if pick is None:
            if n < (state.get("pages_listed") or 0):
                stats["pages_missing"].append(n)
            continue
        kind, info = pick
        path = Path(info["file"]) if kind == "seed" else root / "pages" / info["file"]
        try:
            text_ = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            stats["pages_unreadable"].append(n)
            continue
        cards, _ = parse_any(text_, info.get("kind", "html") if kind == "seed" else "html")
        if not cards:
            stats["pages_unreadable"].append(n)
            continue
        stats[f"pages_{kind}"] += 1
        chosen.append((n, kind, info, path, cards))
    if not chosen:
        raise RuntimeError("DOJ corporate crime: no stored or seed page holds a case")

    def items():
        for n, kind, info, _path, cards in chosen:
            stats["pages_read"] += 1
            for card in cards:
                yield build(card, n, stats, origin=kind, info=info)

    stats["withdrawal_skipped"] = "never withdrawn: pages are read over several builds"
    return _notices.write_records(con, SOURCE, LIST_URL, chosen[0][3], items(), stats, limit=limit,
                                  withdraw=False, when=_now())
