"""Justice Department consent decree notices in the Federal Register, organisations only.

Source: the Federal Register API, ``/api/v1/documents.json`` with
``conditions[term]="consent decree"`` and ``conditions[agencies][]=justice-department``
(5,726 documents on 2026-11-28). Seen in the sample (``order=newest``, ``per_page=20``):
``count``, ``total_pages``, ``next_page_url`` (``page=2``), and ``results[]`` with ``title``,
``type`` ("Notice"), ``abstract`` (null in every sampled notice), ``document_number``,
``html_url``, ``pdf_url``, ``public_inspection_pdf_url``, ``publication_date``
(YYYY-MM-DD), ``agencies`` and ``excerpts`` (the passages around the search term, with
``<span class="match">`` highlighting).

Scope and fetch
    The API returns at most 2,000 results for one query, so ``fetch`` asks one query per
    publication year (``conditions[publication_date][year]=YYYY``, ``FIRST_YEAR`` to this
    year) and reads each year's pages to its ``total_pages``. ``PER_PAGE`` is 100: the
    sample used 20, so 100 is a GUESS from the API documentation; paging follows the
    ``total_pages`` the API reports, so a smaller page size only costs more requests.
    About 60 to 90 requests in all; ``TIME_BUDGET_SECONDS`` stops early (the run is then
    marked incomplete and nothing is withdrawn). Each response is written as it came.

What is stored
    One `record` per notice (record_type ``consent_decree_notice``, agency ``DOJ``) whose case
    caption names at least one organisation defendant; other notices are counted
    (``records_skipped["no_organisation_named"]``) and not stored.
    - native_id: ``document_number``. title: the notice title as published (when its caption
      names an individual, the caption is rebuilt from the stored names + "and others"). event_date:
      ``publication_date``. status, amount_usd, summary: NULL (penalties are only in prose).
    - official_url: the notice's ``html_url``.
    - extra_json: document_number, document_type, pdf_url, caption_from ('title' or 'excerpt'),
      defendants_not_listed (count of names left out), official_url_kind 'federal_register_notice'.

Case caption (``caption``)
    "United States ... v. <defendants>" taken from the title when the title starts with it
    ("United States v. KKR & Co. Inc., et al.; Proposed Final Judgment ..."), else from the
    first excerpt passage of the form "lawsuit / case / action entitled|captioned|styled
    United States ... v. <defendants>, Civil Action No. ..." or "should refer to United States
    ... v. <defendants>, D.J. Ref. ...". The defendant part must be followed by one of those
    terminators, so a caption cut off at the end of an excerpt, and court citations such as
    "United States v. BNS, Inc., 858 F.2d 456", are not read. The defendants are split with
    ``_notices.split_names`` (";", ", and", " and ", "et al.").
    Each name must pass ``_strictnames.org_reason``: persons are never stored
    (``persons_skipped``), and cities, counties, states and agencies are not parties
    (``government_skipped``). Party role ``defendant``.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from .. import http
from . import _notices, _records

SOURCE_ID = "fedreg_consent_decrees"
AGENCY = "DOJ"
API_URL = "https://www.federalregister.gov/api/v1/documents.json"
SEARCH_TERM = '"consent decree"'
AGENCY_SLUG = "justice-department"
FIRST_YEAR = 1994                 # the API's documents start in 1994
PER_PAGE = 100                    # GUESS: the sample used 20; the API documents up to 1000
MAX_PAGES_PER_YEAR = 25           # 2,500 notices; the most in one year is far lower
MAX_REQUESTS = 250
TIME_BUDGET_SECONDS = 270

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "Justice Department consent decree notices (Federal Register)",
    "publisher": "Office of the Federal Register / U.S. Department of Justice",
    "home_url": "https://www.federalregister.gov/agencies/justice-department",
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "weekly",
    "coverage_note": ("Federal Register notices of the Justice Department that mention a consent decree (notices of "
                      "lodging of proposed consent decrees, modifications, comment periods, and antitrust final "
                      "judgments), from 1994, one row per notice, with the organisations named as defendants in "
                      "the case caption. A notice of lodging opens a public comment period on a proposed decree; "
                      "it is not a court finding."),
    "known_gaps": ("Defendants are read from the notice title or from the search excerpts the API returns; a notice "
                   "whose caption is not in either is not loaded. Long defendant lists are cut at 'et al.'. "
                   "Organisations named without a legal-form or business word are not loaded, and individuals are "
                   "never loaded. Penalty amounts are only in the notice text and are not loaded."),
}

_EXCERPT_CAPTION = re.compile(
    r"(?:entitled|captioned|styled|refer to|case of|matter of)\s+"
    r"(?P<plaintiff>United States(?: of America)?\b[^;]{0,160}?)\s+v[s]?\.\s+"
    r"(?P<defendants>[^;]{2,400}?(?:;[^;]{2,200}?){0,8}?)"
    r"\s*,?\s*(?=(?:Civil Action|Civil Case|Civil No|Case No|C\.A\.|No\.|Nos\.|D\.J\.|DJ Ref|DJ #|Docket No|"
    r"Civ\. No|Civ\. Action|C\.V\.|CV\s*No)|\(\s*(?:D\.|S\.D\.|N\.D\.|E\.D\.|W\.D\.|M\.D\.|C\.D\.))",
    re.I)
_TITLE_CAPTION = re.compile(r"^(?P<plaintiff>United States(?: of America)?\b[^;]{0,160}?)\s+v[s]?\.\s+"
                            r"(?P<defendants>[^;]+?(?:;\s*(?:and\s+)?[^;]+?)*?);\s*"
                            r"(?=(?:Proposed|Response|Public|Amended|Revised|Notice|Competitive|Final|Modification|"
                            r"Motion|Termination|Second|Third|Supplemental|Corrected|Correction))", re.I)


# ---------------------------------------------------------------- captions

def caption(item: dict) -> tuple[str, str] | None:
    """(defendant text, 'title'|'excerpt') or None."""
    title = _notices.text(item.get("title"))
    m = _TITLE_CAPTION.match(title)
    if m:
        return m.group("defendants").strip(), "title"
    for source in (item.get("abstract"), item.get("excerpts")):
        body = _notices.text(source)
        if not body:
            continue
        m = _EXCERPT_CAPTION.search(body)
        if m:
            return m.group("defendants").strip(), "excerpt"
    return None


def defendant_names(defendants: str) -> list[str]:
    return _notices.split_names(defendants)


# ---------------------------------------------------------------- fetch

def page_url(year: int, page: int) -> str:
    query = [("conditions[agencies][]", AGENCY_SLUG), ("conditions[publication_date][year]", str(year)),
             ("conditions[term]", SEARCH_TERM), ("order", "newest"), ("page", str(page)),
             ("per_page", str(PER_PAGE))]
    return API_URL + "?" + urlencode(query)


def _get(url: str) -> tuple[bytes | None, dict | None, str | None]:
    resp = http.fetch(url, timeout=60, headers={"Accept": "application/json"})
    if resp.status != 200:
        return None, None, f"HTTP {resp.status or 'no answer'}"
    try:
        doc = json.loads(resp.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        return None, None, f"not JSON: {err}"[:200]
    if not isinstance(doc, dict):
        return None, None, "not a JSON object"
    return resp.body, doc, None


def _now_year() -> int:
    return date.today().year


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    paths: dict[str, Path] = {}
    log = {"per_page": PER_PAGE, "years": {}, "complete": True, "stop_reason": "done"}
    requests = 0
    for year in range(_now_year(), FIRST_YEAR - 1, -1):
        page, last, got = 1, 1, 0
        entry = {"count": None, "pages": 0}
        while page <= min(last, MAX_PAGES_PER_YEAR):
            if requests >= MAX_REQUESTS or (requests and time.monotonic() - started > TIME_BUDGET_SECONDS):
                log["complete"] = False
                log["stop_reason"] = "request_cap" if requests >= MAX_REQUESTS else "time_budget"
                break
            url = page_url(year, page)
            body, doc, problem = _get(url)
            requests += 1
            if problem:
                if not paths and year == _now_year() and page == 1:
                    raise RuntimeError(f"Federal Register API {url}: {problem}")
                entry["error"] = f"page {page}: {problem}"
                log["complete"] = False
                break
            key = f"y{year}_p{page:03d}"
            path = out / f"{key}.json"
            path.write_bytes(body)
            paths[key] = path
            results = doc.get("results") or []
            got += len(results)
            if page == 1:
                entry["count"] = doc.get("count")
                last = int(doc.get("total_pages") or 1)
            entry["pages"] += 1
            if not results:
                break
            page += 1
        if last > MAX_PAGES_PER_YEAR:
            log["complete"] = False
            entry["capped"] = True
        entry["results"] = got
        log["years"][str(year)] = entry
        if log["stop_reason"] != "done":
            break
    log["requests"] = requests
    log["seconds"] = round(time.monotonic() - started, 1)
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _iso(value) -> str | None:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat() if value else None
    except ValueError:
        return None


def build(item: dict, stats: dict):
    nid = str(item.get("document_number") or "").strip()
    if not nid:
        _notices.bump(stats["records_skipped"], "no_document_number")
        return None
    found = caption(item)
    if not found:
        _notices.bump(stats["records_skipped"], "no_caption")
        return None
    defendants, where = found
    ps, left_out = _notices.parties(defendant_names(defendants), "defendant", stats)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    _notices.bump(stats["caption_from"], where)
    event = _iso(item.get("publication_date"))
    if event is None:
        stats["bad_dates"] += 1
    url = item.get("html_url") or f"https://www.federalregister.gov/d/{nid}"
    extra = {"document_number": nid, "document_type": item.get("type"), "pdf_url": item.get("pdf_url"),
             "caption_from": where, "defendants_not_listed": left_out or None,
             "official_url_kind": "federal_register_notice"}
    title = _notices.text(item.get("title")) or f"Federal Register notice {nid}"
    if where == "title" and left_out:
        # The caption in the title names an individual: rebuild it from the stored names.
        m = _TITLE_CAPTION.match(title)
        title = (f"{m.group('plaintiff')} v. " + "; ".join(p["name"] for p in ps) + " and others; "
                 + title[m.end():])
    rec = _notices.record(record_type="consent_decree_notice", agency=AGENCY,
                          title=title,
                          event_date=event, official_url=url, name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def _pages(paths: dict) -> list[Path]:
    return [Path(p) for k, p in sorted(paths.items(), reverse=True) if re.fullmatch(r"y\d{4}_p\d{3}", k)]


def _url_of(path: Path) -> str:
    m = re.fullmatch(r"y(\d{4})_p(\d{3})\.json", path.name)
    return page_url(int(m.group(1)), int(m.group(2))) if m else API_URL


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    stats = _notices.new_stats(pages_read=0, caption_from={}, fetch=None)
    log = {}
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log = {}
    stats["fetch"] = {k: log.get(k) for k in ("complete", "stop_reason", "requests", "seconds")} or None
    pages = _pages(paths)
    if not pages:
        raise RuntimeError("Federal Register: no pages to load")

    def items():
        for path in pages:
            stats["pages_read"] += 1
            doc = json.loads(path.read_text(encoding="utf-8"))
            for item in doc.get("results") or []:
                if isinstance(item, dict):
                    yield build(item, stats)

    complete = bool(log.get("complete"))
    if not complete:
        stats["withdrawal_skipped"] = "the fetch did not read every year to its last page"
    return _notices.write_records(con, SOURCE, _url_of(pages[0]), pages[0], items(), stats, limit=limit,
                                  withdraw=complete, when=_now())
