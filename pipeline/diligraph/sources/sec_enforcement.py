"""SEC litigation releases and administrative proceedings that name an organisation.

Source: the two list pages of sec.gov (Drupal views, 100 rows a page, newest first):
    https://www.sec.gov/enforcement-litigation/litigation-releases          (``?page=N``)
    https://www.sec.gov/enforcement-litigation/administrative-proceedings   (``?page=N``)
Seen in the samples (2026-11-28): each row is ``<tr class="pr-list-page-row">`` with
``<time datetime="...Z">Nov. 24, 2026</time>`` (the text is the Eastern date; the attribute
is UTC and can be the next day), a ``release-view__respondents`` div holding one link whose
text is the respondents or defendants ("Michael P. Hanlon and J. Streicher Financial, LLC",
"GTV Media Group, Inc., Saraca Media Group, Inc., and Voice of Guo Media, Inc.", lists split
by ";" with labels such as ", Relief Defendant"), then subfields "Release No." (one or more,
"LR-26657, AAER-4603", "33-11456, 34-106959"), "File Number:" (administrative proceedings,
"3-20497") and "See Also" (litigation releases: complaint and judgment PDFs; not stored, their
titles and file names name individuals). Litigation release links are the release's own page
(``/enforcement-litigation/litigation-releases/lr-26696``, relative); administrative
proceeding links are the order PDF (``https://www.sec.gov/files/litigation/admin/2026/
34-106997.pdf``, absolute). The pager shows ``?page=1`` .. ``?page=120`` (litigation releases,
about 12,100 rows) and ``?page=187`` (administrative proceedings, about 18,800 rows).
The RSS feeds of both lists hold only the newest rows, which page 0 already has; they are not read.

Scope
    The newest ``MAX_PAGES[kind]`` pages of each list (up to 300 and 400 pages of 100 rows,
    raised 2026-11-29 from 50 each so that years before 2018 are read as well). In the samples one page is about four months of
    litigation releases and about ten weeks of proceedings, but older years were busier, so
    the date range covered is not fixed; ``stats["date_range"]`` reports it. Pages are fetched
    one at a time through ``http`` (0.25 s per-host pacing) plus ``PAGE_PAUSE`` seconds, so at
    most about one request a second (sec.gov allows 10); 100 pages take about 2 minutes.
    ``TIME_BUDGET_SECONDS`` (420 s per list) stops a list earlier when sec.gov is slow.
    Paging stops at a page that is not HTTP 200 or has no rows (page 0 failing raises), or
    when the pager has no next page.

What is stored
    One `record` per row that names at least one organisation; rows naming only individuals
    are counted (``rows_without_org``) and not stored. record_id ``sec_enforcement:<release
    no>`` (litigation releases ``LR-26696``; proceedings the first release number,
    ``34-106997``, or the PDF file name when the row has none); record_type
    ``litigation_release`` or ``administrative_proceeding``; agency ``SEC``; title the
    organisations named, joined by "; ", with " and others" when individuals were left out (so
    no person's name is stored); event_date the date shown; status NULL; amount_usd NULL;
    official_url the row's link (absolute); extra_json {release_numbers, file_numbers,
    list (which list), persons_left_out (a count)}.

Names (``split_names``)
    "SEC v." / "In the Matter of" prefixes and "et al." are dropped; the text is split at ";",
    then at ",", re-joining pieces that are a legal-form suffix (", Inc.", ", LLC", ", L.P.") or a
    personal suffix (", Jr.", ", III", ", C.P.A."), or start with d/b/a, a/k/a, f/k/a, or a
    role label (", Relief Defendant"); then at " and " unless a side is a single word
    ("Douglas and Joshua Dalton") or the right side is only generic words ("First Bank and
    Trust Company"). A role label ("Defendants", "Relief Defendant(s)", "Respondents") sets
    the role of the names of its ";" chunk: ``relief_defendant`` (not read by matching),
    otherwise ``defendant`` for litigation releases and ``respondent`` for proceedings.

Persons are never stored: every name must pass ``_strictnames.org_reason`` (a strong
organisation word before any d/b/a, no capacity or estate wording, not a government body);
the others are counted in ``persons_skipped`` / ``government_skipped`` and dropped.

Idempotency: upserts through ``_records``. The window moves, so rows that leave it are not
withdrawn (no withdrawal is run for this source).
"""
from __future__ import annotations

import html
import json
import re
import time
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..match import ORG_MARKERS
from ..normalize import name_key
from . import _strictnames, _records

SOURCE_ID = "sec_enforcement"
BASE = "https://www.sec.gov"
LISTS = {
    "litigation_release": f"{BASE}/enforcement-litigation/litigation-releases",
    "administrative_proceeding": f"{BASE}/enforcement-litigation/administrative-proceedings",
}
MAX_PAGES = {"litigation_release": 300, "administrative_proceeding": 400}
PAGE_PAUSE = 0.75
TIME_BUDGET_SECONDS = 420          # per list
COMMIT_EVERY = 500
DEFAULT_ROLE = {"litigation_release": "defendant", "administrative_proceeding": "respondent"}

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "SEC litigation releases and administrative proceedings naming an organisation",
    "publisher": "U.S. Securities and Exchange Commission",
    "home_url": "https://www.sec.gov/enforcement-litigation",
    "licence": "Public domain (U.S. government work)",
    "access": "html_list",
    "refresh_cadence": "daily",
    "coverage_note": ("The newest 5,000 litigation releases (civil actions the SEC filed in federal court) and the "
                      "newest 5,000 administrative proceedings (orders and notices of SEC proceedings) at each "
                      "build, kept when they name a company or other organisation. A release reports a step in a "
                      "case (complaint, judgment, settlement, order), as the SEC published it."),
    "known_gaps": ("Older releases are not read. Names come from the list pages only; an organisation written "
                   "without a legal-form or business word is missed. Individuals are never stored, so a release "
                   "naming only individuals is not loaded, and titles list only the organisations. Litigation "
                   "releases link to their SEC page; administrative proceedings link to the order PDF."),
}

_ROW = re.compile(r'<tr class="pr-list-page-row">(.*?)</tr>', re.S)
_TIME = re.compile(r'<time datetime="([^"]*)"[^>]*>([^<]*)</time>')
_LINK = re.compile(r"""release-view__respondents['"]>\s*<a href=['"]([^'"]*)['"][^>]*>(.*?)</a>""", re.S)
_SUB = re.compile(r'view-table_subfield_(release_number|file_number)">.*?view-table_subfield_value">(.*?)</span>',
                  re.S)
_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")
_MONTHS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}
_DATE_TEXT = re.compile(r"([A-Za-z]+)\.?\s+(\d{1,2}),\s*(\d{4})")


# ---------------------------------------------------------------- fetch

def page_url(kind: str, page: int) -> str:
    return LISTS[kind] if page == 0 else f"{LISTS[kind]}?page={page}"


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    paths: dict[str, Path] = {}
    log = {"max_pages": MAX_PAGES, "lists": {}}
    first = True
    for kind in LISTS:
        entry = {"pages": [], "stop_reason": "page_cap"}
        log["lists"][kind] = entry
        list_started = time.monotonic()
        for page in range(MAX_PAGES[kind]):
            if page and time.monotonic() - list_started > TIME_BUDGET_SECONDS:
                entry["stop_reason"] = "time_budget"
                break
            if not first:
                _sleep(PAGE_PAUSE)
            first = False
            url = page_url(kind, page)
            resp = http.fetch(url, timeout=60, headers={"Accept": "text/html"})
            text = resp.body.decode("utf-8", errors="replace") if resp.status == 200 else ""
            rows = len(_ROW.findall(text))
            if resp.status != 200 or not rows:
                problem = f"HTTP {resp.status or 'no answer'}" if resp.status != 200 else "no rows"
                if page == 0:
                    raise RuntimeError(f"SEC {kind} list page 0: {problem}")
                entry["stop_reason"] = f"page {page}: {problem}"
                break
            key = f"{kind}_{page:04d}"
            path = out / f"{key}.html"
            path.write_bytes(resp.body)
            paths[key] = path
            entry["pages"].append({"page": page, "url": url, "rows": rows})
            if f"?page={page + 1}" not in text:
                entry["stop_reason"] = "last_page"
                break
    log["seconds"] = round(time.monotonic() - started, 1)
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1))
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- parsing

def _text(fragment: str) -> str:
    return _SPACES.sub(" ", html.unescape(_TAG.sub(" ", fragment or ""))).strip()


def parse_date(text: str) -> str | None:
    """'Nov. 24, 2026', 'Sept. 1, 2026', 'April 3, 2026' -> ISO date."""
    m = _DATE_TEXT.search(text or "")
    if not m:
        return None
    month = _MONTHS.get(m.group(1)[:3].upper())
    try:
        return date(int(m.group(3)), month, int(m.group(2))).isoformat() if month else None
    except ValueError:
        return None


def parse_rows(text: str) -> list[dict]:
    rows = []
    for m in _ROW.finditer(text):
        body = m.group(1)
        t = _TIME.search(body)
        link = _LINK.search(body)
        subs: dict[str, list[str]] = {"release_number": [], "file_number": []}
        for sm in _SUB.finditer(body):
            for part in _text(sm.group(2)).split(","):
                part = re.sub(r"\s+", "", part)
                if part:
                    subs[sm.group(1)].append(part.upper())
        rows.append({
            "datetime": t.group(1) if t else None,
            "date_text": _text(t.group(2)) if t else "",
            "href": html.unescape(link.group(1)).strip() if link else None,
            "names": _text(link.group(2)) if link else "",
            "release_numbers": subs["release_number"],
            "file_numbers": subs["file_number"],
        })
    return rows


_SUFFIX = re.compile(r"^(?:INC|INCORPORATED|CORP|CORPORATION|CO|COMPANY|LLC|L ?L ?C|LLP|L ?L ?P|LP|L ?P|LLLP|LTD|"
                     r"LIMITED|PLC|PLLC|N ?A|S ?A|AG|GMBH|PC|P ?C|PA|P ?A|JR|SR|II|III|IV|ESQ|CPA|C ?P ?A|MD|"
                     r"PH ?D|ET AL)$")
_LEADS = re.compile(r"^(?:D\s*/?\s*B\s*/?\s*A|DBA|A\s*/\s*K\s*/\s*A|F\s*/\s*K\s*/\s*A|DOING BUSINESS AS|FORMERLY)\b",
                    re.I)
_LABEL = re.compile(r"^(?:AND\s+)?(?:RELIEF\s+)?(?:DEFENDANTS?|RESPONDENTS?)\.?$", re.I)
_PREFIX = re.compile(r"^\s*(?:SEC|U\.?S\.? SECURITIES AND EXCHANGE COMMISSION|SECURITIES AND EXCHANGE COMMISSION)"
                     r"\s+v(?:s)?\.?\s+|^\s*In the Matter of\s+", re.I)
_ET_AL = re.compile(r",?\s*\bet\.?\s*al\.?\s*$", re.I)


def _key(piece: str) -> str:
    return " ".join(_strictnames.words(piece))


_AND = re.compile(r"(\s+(?:and|&)\s+)", re.I)
_LEAD_LABEL = re.compile(r"^(?:and\s+)?((?:relief\s+)?(?:defendants?|respondents?))[:\s]+(?=\S)", re.I)
_AMBIGUOUS_LEAD = frozenset("SA S A PA P A PC P C NA N A AG A G CO MD II IV".split(" ")) | {"S A", "P A", "P C", "N A", "A G"}
_LEAD_SUFFIX = re.compile(r"^((?:[A-Za-z]\.){2,}|[A-Za-z]+\.?)(?=\s|$)\s*(.*)$")


def _split_and(piece: str) -> list[str]:
    if "(" in piece:
        return [piece]                     # "X (dba Y and Z)": one name
    parts = _AND.split(piece)              # [name, sep, name, sep, ...]
    if len(parts) == 1:
        return parts
    out = [parts[0]]
    for sep, right in zip(parts[1::2], parts[2::2]):
        left = out[-1]
        rw = _strictnames.words(right)
        if len(_strictnames.words(left)) < 2 or len(rw) < 2 or all(w in ORG_MARKERS for w in rw):
            out[-1] = f"{left}{sep}{right}"
        else:
            out.append(right)
    return out


def _commas(chunk: str) -> list[str]:
    """Split at commas outside parentheses."""
    parts, depth, cur = [], 0, []
    for ch in chunk:
        if ch in "([":
            depth += 1
        elif ch in ")]" and depth:
            depth -= 1
        if ch == "," and not depth:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _label_of(text: str) -> str:
    return "relief_defendant" if "RELIEF" in text.upper() else text.lower().rstrip("s")


def split_names(text: str) -> list[tuple[str, str | None]]:
    """[(name, label)] where label is 'relief_defendant', 'defendant', 'respondent' or None."""
    text = _ET_AL.sub("", _PREFIX.sub("", text or "")).strip()
    found = []
    for chunk in text.split(";"):
        chunk = chunk.strip().strip(",").strip()
        chunk = re.sub(r"^and\s+", "", chunk, flags=re.I)
        if not chunk:
            continue
        pieces: list[str] = []
        label = None
        lead = _LEAD_LABEL.match(chunk)
        if lead:
            label = _label_of(lead.group(1))
            chunk = chunk[lead.end():]
        for raw in _commas(chunk):
            piece = re.sub(r"^(?:and|&)\s+", "", raw.strip(), flags=re.I)
            if not piece:
                continue
            if _LABEL.match(piece):
                label = _label_of(piece.rstrip("."))
                continue
            if pieces and _LEADS.match(piece):
                pieces[-1] = f"{pieces[-1]}, {piece}"
                continue
            m = _LEAD_SUFFIX.match(piece)
            if pieces and m and _SUFFIX.match(_key(m.group(1))) and (
                    _key(m.group(1)) not in _AMBIGUOUS_LEAD or not m.group(2).strip()
                    or re.match(r"(?:and|&)\s", m.group(2).strip(), re.I) or _LEADS.match(m.group(2).strip())):
                pieces[-1] = f"{pieces[-1]}, {m.group(1)}"
                rest = re.sub(r"^(?:and|&)\s+", "", m.group(2).strip(), flags=re.I)
                if rest and _LEADS.match(rest):
                    pieces[-1] = f"{pieces[-1]} {rest}"
                elif rest:
                    pieces.append(rest)
                continue
            pieces.append(piece)
        for piece in pieces:
            for name in _split_and(piece):
                name = re.sub(r"^(?:and|&)\s+", "", name.strip(), flags=re.I).strip()
                if name:
                    found.append((name, label))
    return found


# ---------------------------------------------------------------- one row

def native_id(kind: str, row: dict) -> str | None:
    href = row.get("href") or ""
    if kind == "litigation_release":
        m = re.search(r"/(lr-\d+)/?$", href, re.I)
        if m:
            return m.group(1).upper()
    nums = row.get("release_numbers") or []
    if nums:
        return nums[0]
    base = href.rstrip("/").rsplit("/", 1)[-1]
    base = re.sub(r"\.(?:pdf|htm|html|txt)$", "", base, flags=re.I)
    return base.upper() or None


def build_row(kind: str, row: dict, list_url: str, stats: dict) -> tuple[dict, list[dict]] | None:
    nid = native_id(kind, row)
    if not nid:
        stats["rows_skipped"]["no_release_number"] = stats["rows_skipped"].get("no_release_number", 0) + 1
        return None
    names = split_names(row["names"])
    parties, seen, left_out = [], set(), 0
    for name, label in names:
        reason = _strictnames.org_reason(name)
        if reason:
            if reason == "government":
                stats["government_skipped"] += 1
            else:
                stats["persons_skipped"] += 1
                left_out += 1
            stats["names_rejected"][reason] = stats["names_rejected"].get(reason, 0) + 1
            continue
        norm = name_key(name)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        role = "relief_defendant" if label == "relief_defendant" else DEFAULT_ROLE[kind]
        parties.append({"role": role, "name": name, "norm": norm})
    if not parties:
        stats["rows_without_org"] += 1
        return None
    event = parse_date(row.get("date_text"))
    if event is None:
        stats["bad_dates"] += 1
    href = row.get("href")
    if href:
        official = urljoin(BASE + "/", href)
    else:
        official = list_url
        stats["official_url_fallbacks"] += 1
    title = "; ".join(p["name"] for p in parties) + (" and others" if left_out else "")
    extra = {"list": kind, "release_numbers": row.get("release_numbers"), "file_numbers": row.get("file_numbers"),
             "persons_left_out": left_out or None,
             "official_url_kind": None if href else "list_page"}
    record = {
        "record_id": f"{SOURCE_ID}:{nid}", "native_id": nid, "record_type": kind, "agency": "SEC",
        "title": title, "summary": None, "event_date": event, "resolved_date": None, "status": None,
        "amount_usd": None, "amount_kind": None, "name_as_written": parties[0]["name"], "addr_state": None,
        "addr_city": None, "addr_postal": None, "official_url": official, "extra_json": _records.compact_json(extra),
    }
    return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"pages_read": 0, "rows_read": 0, "records_loaded": 0, "rows_without_org": 0, "duplicates": 0,
                  "rows_skipped": {}, "parties_stored": 0, "parties_by_role": {}, "persons_skipped": 0,
                  "government_skipped": 0, "names_rejected": {}, "bad_dates": 0, "official_url_fallbacks": 0,
                  "by_type": {}, "date_range": {}, "fetch_log": None})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load the fetched list pages (keys ``<record_type>_NNNN``). ``limit`` caps the rows read.
    Never withdraws (the window moves each build)."""
    when = _now()
    stats = _new_stats()
    if paths.get("fetch_log") and Path(paths["fetch_log"]).exists():
        log = json.loads(Path(paths["fetch_log"]).read_text())
        stats["fetch_log"] = {"seconds": log.get("seconds"), "lists": {
            k: {"pages": len(v.get("pages") or []), "stop_reason": v.get("stop_reason")}
            for k, v in (log.get("lists") or {}).items()}}
    pages = sorted((k, Path(p)) for k, p in paths.items() if k.rsplit("_", 1)[0] in LISTS)
    seen: set[str] = set()
    dates: dict[str, list[str]] = {}
    try:
        _records.upsert_source(con, SOURCE)
        for key, path in pages:
            if limit is not None and stats["rows_read"] >= limit:
                break
            kind, page = key.rsplit("_", 1)
            url = page_url(kind, int(page))
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            stats["pages_read"] += 1
            for row in parse_rows(path.read_text(encoding="utf-8", errors="replace")):
                if limit is not None and stats["rows_read"] >= limit:
                    break
                stats["rows_read"] += 1
                d = parse_date(row.get("date_text"))
                if d:
                    dates.setdefault(kind, []).append(d)
                built = build_row(kind, row, url, stats)
                if built is None:
                    continue
                record, parties = built
                if record["native_id"] in seen:
                    stats["duplicates"] += 1
                    continue
                seen.add(record["native_id"])
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["records_loaded"] += 1
                stats["by_type"][kind] = stats["by_type"].get(kind, 0) + 1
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
    stats["date_range"] = {k: [min(v), max(v)] for k, v in dates.items()}
    return stats
