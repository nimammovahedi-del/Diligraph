"""OFAC civil penalties and enforcement information (Treasury), organisations only.

One `record` (record_type 'enforcement_action') per row of OFAC's yearly "Civil Penalties
Information Chart", with the organisations the row names as `record_party` rows (role
'respondent').

The source (samples fetched 2026-11-28)
    ``INDEX_URL`` holds the current year's chart and links "Browse OFAC Enforcement Actions
    By Year" to ``/civil-penalties-and-enforcement-information/<year>-enforcement-information``
    (2003 to last year). Each page has one ``<table summary="Table of OFAC-issued Civil
    Penalties">`` whose header is exactly: "Detailed Penalties/ Findings of Violation
    Information" | "Name" | "Aggregate Number of Penalties, Settlements, or Findings of
    Violation" | "Penalties/Settlements Total in USD". Each body row is
        <td><a href="/media/<id>/download?inline" title="<file>.pdf"><strong>MM/DD/YYYY</strong></a></td>
        <td>Name</td><td><p>1</p></td><td><p>3,103,360</p></td>
    and a last row "Year to date totals:". Individuals are written "An Individual" (also
    "Family International Realty LLC and an Individual").

Parsing is strict (no guessing): a page whose chart header differs from the one above is
not parsed (``pages_unparsed``, and nothing is withdrawn in that run); a row is taken only
when it has four cells, exactly one link in the first cell and a MM/DD/YYYY date there
(``rows_skipped`` by reason otherwise). Only the 2025 and 2026 pages were seen; older years
are read only if they have the same chart.

Field rules
    native_id      "media-<id>" from the release link (/media/<id>/download); for another
                   link shape, 20 hex of sha256 over the link (``_records.native_id``).
    title          the Name cell as written. event_date the date in the first cell.
    official_url   the release document link, absolute on https://ofac.treasury.gov.
    amount_usd     the last cell when it is a plain figure ("3,103,360", optional $ and
                   cents); 0, blank or anything else -> NULL (as written in extra_json).
    amount_kind    "penalty_or_settlement" (the column is "Penalties/Settlements Total").
    status NULL. agency "OFAC". summary: which chart it is from and the count column.
    extra_json     year, document_title (the PDF file name), aggregate_count, amount_as_written.

Natural persons
    The Name cell is split on " and " and ";". Pieces that say "an individual" / "individuals"
    are dropped. When every remaining piece passes ``_orgnames.org_reason`` each becomes a
    party; when a piece fails, the row is unsure and no party is stored for it. A row with no
    organisation stored is not loaded at all (``records_skipped``), so rows naming only
    individuals never appear; skipped pieces are counted in ``persons_skipped``.

Scope: every year the index links from ``FLOOR_YEAR`` on (2003: the whole chart series),
about 25 pages and a few hundred rows; one request per page.
"""
from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..normalize import name_key
from . import _orgnames, _records

SOURCE_ID = "ofac_enforcement"
AGENCY = "OFAC"
BASE = "https://ofac.treasury.gov"
INDEX_URL = f"{BASE}/civil-penalties-and-enforcement-information"
FLOOR_YEAR = 2003
EXPECTED_HEADER = ("Detailed Penalties/ Findings of Violation Information", "Name",
                   "Aggregate Number of Penalties, Settlements, or Findings of Violation",
                   "Penalties/Settlements Total in USD")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "OFAC civil penalties and enforcement information",
    "publisher": "U.S. Department of the Treasury, Office of Foreign Assets Control",
    "home_url": INDEX_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Civil penalties, settlements and findings of violation OFAC lists in its yearly charts, "
                      "one row per enforcement release, with the organisations each row names."),
    "known_gaps": ("Rows naming only individuals are not loaded; OFAC itself names most individuals \"An "
                   "Individual\". Amounts are the chart's total for the row; a finding of violation carries no "
                   "amount. Years whose chart layout differs from OFAC's current one are not parsed."),
}

_YEAR_LINK = re.compile(r'href="(/civil-penalties-and-enforcement-information/(\d{4})-enforcement-information)"')
_MEDIA = re.compile(r"^/media/(\d+)/download")
_AMOUNT = re.compile(r"^\$?\s*(\d{1,3}(?:,\d{3})*|\d+)(\.\d{1,2})?$")
_SPLIT = re.compile(r"\s+and\s+|\s*;\s*", re.I)
_INDIVIDUAL = re.compile(r"^(?:an?|one|two|three|four|five|several|\d+)?\s*(?:u\.?s\.?\s+)?individuals?\.?$", re.I)
_SPACES = re.compile(r"\s+")


# ---------------------------------------------------------------- fetch

def year_urls(index_html: str) -> dict[int, str]:
    """{year: absolute url} of the yearly pages the index links to."""
    out = {}
    for m in _YEAR_LINK.finditer(index_html):
        out[int(m.group(2))] = urljoin(BASE, m.group(1))
    return out


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir)
    tmp.mkdir(parents=True, exist_ok=True)
    resp = http.fetch(INDEX_URL, timeout=60)
    if resp.status != 200:
        raise RuntimeError(f"{INDEX_URL}: HTTP {resp.status or 'no answer'}")
    index = tmp / "ofac_index.html"
    index.write_bytes(resp.body)
    out = {"index": index}
    links = year_urls(resp.body.decode("utf-8", errors="replace"))
    for year in sorted(links):
        if year < FLOOR_YEAR:
            continue
        dest = tmp / f"ofac_{year}.html"
        http.download(links[year], dest, timeout=60)
        out[f"year_{year}"] = dest
    return out


# ---------------------------------------------------------------- HTML tables

class _Tables(HTMLParser):
    """Collects every table: rows of cells; a cell is {"text", "links": [(href, title)]}."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self._stack: list[dict] = []
        self._cell: dict | None = None
        self._link: list | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            t = {"summary": a.get("summary") or "", "rows": []}
            self.tables.append(t)
            self._stack.append(t)
        elif not self._stack:
            return
        elif tag == "tr":
            self._stack[-1]["rows"].append([])
        elif tag in ("td", "th") and self._stack[-1]["rows"]:
            self._cell = {"tag": tag, "text": [], "links": []}
            self._stack[-1]["rows"][-1].append(self._cell)
        elif tag == "a" and self._cell is not None:
            self._link = [a.get("href") or "", a.get("title") or ""]
            self._cell["links"].append(self._link)
        elif tag in ("br", "p", "li") and self._cell is not None:
            self._cell["text"].append(" ")

    def handle_endtag(self, tag):
        if tag == "table" and self._stack:
            self._stack.pop()
            self._cell = None
        elif tag in ("td", "th"):
            self._cell = None
        elif tag == "a":
            self._link = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"].append(data)


def _cell_text(cell: dict) -> str:
    return _SPACES.sub(" ", "".join(cell["text"]).replace("\xa0", " ")).strip()


def _older_header(header: tuple) -> bool:
    """Year pages before 2021 word the same four columns differently."""
    return (len(header) == 4 and header[0].startswith("Detailed Penalties") and header[1] == "Name"
            and header[2].startswith("Aggregate Number") and header[3].endswith("Total in USD"))


def chart_rows(html_text: str) -> list[list[dict]] | None:
    """Body rows (lists of cells with "text" and "links") of the penalties chart, or None when
    the page has no chart whose header is ``EXPECTED_HEADER``."""
    p = _Tables()
    p.feed(html_text)
    p.close()
    for t in p.tables:
        rows = [r for r in t["rows"] if r]
        if not rows:
            continue
        header = tuple(_cell_text(c) for c in rows[0])
        if header == EXPECTED_HEADER or _older_header(header):
            for r in rows:
                for c in r:
                    c["text"] = _cell_text(c)
            return rows[1:]
    return None


# ---------------------------------------------------------------- values

def us_date(value: str) -> str | None:
    try:
        return datetime.strptime(value.strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def amount(value: str) -> float | None:
    m = _AMOUNT.match((value or "").strip())
    if not m:
        return None
    v = float(m.group(1).replace(",", "") + (m.group(2) or ""))
    return v if v > 0 else None


def org_parties(name: str, stats: dict) -> list[str]:
    """The organisation names in a Name cell (see module doc); [] when unsure."""
    pieces = [p.strip(" ,") for p in _SPLIT.split(name) if p.strip(" ,.")]
    kept, unsure = [], False
    for piece in pieces:
        if _INDIVIDUAL.match(piece):
            _bump(stats["persons_skipped"], "an_individual")
            continue
        reason = _orgnames.org_reason(piece)
        if reason:
            _bump(stats["persons_skipped"], reason)
            unsure = True
            continue
        kept.append(piece)
    if unsure and kept:
        stats["rows_unsure_no_party"] += 1
        return []
    # A piece cut by " and " that is really part of one name ("Commerce and Trade Ltd") fails
    # the test above and makes the row unsure: the loss is accepted.
    return kept


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


# ---------------------------------------------------------------- one row

def build_row(cells: list[dict], year: int | None, stats: dict) -> tuple[dict, list[dict]] | None:
    if len(cells) != 4:
        _bump(stats["rows_skipped"], "not_four_cells")
        return None
    first, name_cell, count_cell, amount_cell = cells
    if first["text"].lower().startswith("year to date"):
        stats["total_rows"] += 1
        return None
    if len(first["links"]) != 1:
        _bump(stats["rows_skipped"], "not_one_link")
        return None
    event = us_date(first["text"])
    if event is None:
        _bump(stats["rows_skipped"], "no_date")
        return None
    href, doc_title = first["links"][0]
    href = (href or "").strip()
    if not href:
        _bump(stats["rows_skipped"], "not_one_link")
        return None
    path = href[len(BASE):] if href.startswith(BASE) else href
    m = _MEDIA.match(path)
    nid = f"media-{m.group(1)}" if m else _records.native_id(href)
    name = name_cell["text"]
    if not name:
        _bump(stats["rows_skipped"], "no_name")
        return None
    orgs = org_parties(name, stats)
    if not orgs:
        _bump(stats["records_skipped"], "no_organisation_named")
        return None
    amt = amount(amount_cell["text"])
    if amt is None and amount_cell["text"]:
        _bump(stats["amount_not_a_figure"], amount_cell["text"][:30])
    count = count_cell["text"]
    chart = f"OFAC's {year} Civil Penalties Information Chart" if year else "OFAC's Civil Penalties Information Chart"
    summary = f"Listed in {chart}"
    if count.isdigit():
        n = int(count)
        summary += f": {n} penalt{'y' if n == 1 else 'ies'}, settlement{'' if n == 1 else 's'} or finding{'' if n == 1 else 's'} of violation."
    else:
        summary += "."
    extra = {"year": year, "document_title": doc_title or None, "aggregate_count": count or None,
             "amount_as_written": amount_cell["text"] or None}
    record = {
        "record_id": f"{SOURCE_ID}:{nid}",
        "native_id": nid,
        "record_type": "enforcement_action",
        "agency": AGENCY,
        "title": name,
        "summary": summary,
        "event_date": event,
        "resolved_date": None,
        "status": None,
        "amount_usd": amt,
        "amount_kind": "penalty_or_settlement" if amt is not None else None,
        "name_as_written": orgs[0],
        "addr_state": None,
        "addr_city": None,
        "addr_postal": None,
        "official_url": urljoin(BASE + "/", href),
        "extra_json": _records.compact_json(extra),
    }
    parties = [{"role": "respondent", "name": o, "norm": name_key(o)} for o in orgs]
    return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"pages": 0, "pages_unparsed": [], "rows_read": 0, "records_loaded": 0, "rows_skipped": {},
                  "records_skipped": {}, "total_rows": 0, "duplicate_ids": 0, "parties_stored": 0,
                  "persons_skipped": {}, "rows_unsure_no_party": 0, "amount_not_a_figure": {},
                  "with_amount": 0})
    return stats


def _page_year(key: str, html_text: str) -> int | None:
    m = re.search(r"(\d{4})", key)
    if m:
        return int(m.group(1))
    m = re.search(r"<h3>\s*(\d{4}) Civil Penalties Information Chart", html_text)
    return int(m.group(1)) if m else None


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load chart rows from the pages in ``paths`` ("index" and "year_<YYYY>"). ``limit`` caps
    the rows read (and turns off withdrawal). Returns stats."""
    when = _now()
    stats = _new_stats()
    try:
        _records.upsert_source(con, SOURCE)
        live_before = _records.live_count(con, SOURCE_ID)
        seen: set[str] = set()
        stopped = False
        for key in sorted(paths, key=lambda k: (k != "index", k)):
            if stopped:
                break
            path = Path(paths[key])
            html_text = path.read_text(encoding="utf-8", errors="replace")   # pages are ~60 KB
            year = _page_year(key, html_text)
            url = INDEX_URL if key == "index" else f"{INDEX_URL}/{year}-enforcement-information"
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            stats["pages"] += 1
            rows = chart_rows(html_text)
            if rows is None:
                stats["pages_unparsed"].append(path.name)
                continue
            for cells in rows:
                if limit is not None and stats["rows_read"] >= limit:
                    stopped = True
                    break
                stats["rows_read"] += 1
                built = build_row(cells, year, stats)
                if built is None:
                    continue
                record, parties = built
                if record["native_id"] in seen:
                    # Older pages link one monthly document from several rows: key each by its name.
                    record["native_id"] += "-" + _records.native_id(record["title"])[:10]
                    record["record_id"] = f"{SOURCE_ID}:{record['native_id']}"
                if record["native_id"] in seen:
                    stats["duplicate_ids"] += 1
                    continue
                seen.add(record["native_id"])
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["records_loaded"] += 1
                stats["parties_stored"] += len(parties)
                if record["amount_usd"] is not None:
                    stats["with_amount"] += 1
        if limit is None and not stats["pages_unparsed"]:
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        elif limit is None:
            stats["withdrawal_skipped"] = f"pages not parsed {stats['pages_unparsed']}; nothing withdrawn"
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return stats
