"""NLRB unfair labor practice charges against employers (recent filings list), organisations only.

Source: the NLRB "Recent Charges and Petitions Filings" list,
``https://www.nlrb.gov/reports/graphs-data/recent-filings``, newest first, 20 filings a page,
pages ``?page=0`` .. (the sample, fetched 2026-11-28, showed "Displaying 1 - 20 of 522607" and
pager links ``?page=1`` .. ``?page=26130``). The sampled "CSV export" (``nlrb_recent_csv.csv``)
is the same HTML page, not a CSV: the "Download CSV" button starts a browser-side job, so it is
not used. Each filing is a ``<div class='rer-content'>`` with the case name in ``<h3>`` and
``<b>Label</b>: value`` fields: Case Number (linked to ``/case/<number>``), Date Filed
(MM/DD/YYYY), Status ("Open", "Closed", ...), No Employees, Location ("City, ST"), Region
Assigned; closed cases may carry Date Closed and Reason Closed (read when present; not in the
sample).

What is stored
    Only charges against an employer: case numbers of type ``CA`` (``10-CA-400063``). Charges
    against unions (CB, CC, CD, ...), representation petitions (RC, RM, RD, ...) and other types
    are counted (``records_skipped["case_type_<XX>"]``) and not stored. One `record` per CA case:
    - record_type ``charge_filed``: a filed charge is an allegation by the charging party; the
      NLRB has not decided it. agency ``NLRB``. status: the list's Status, as written.
    - native_id: the case number. title: "<case name> (<case number>)", the name as listed.
    - event_date: Date Filed. resolved_date: Date Closed when given.
    - official_url: the case page ``https://www.nlrb.gov/case/<case number>``.
    - addr_city / addr_state on the record and the party: the Location field.
    - extra_json: case_type, region, employees (the list's "No Employees", as written),
      reason_closed, status_seen_at (when the status was read), official_url_kind 'case_page'.

Party
    The case name of a CA case is the charged employer. It is stored (role ``respondent``) only
    when it passes ``_orgnames.org_reason`` (an organisation word such as Inc, LLC, Company,
    Hospital, Market ...) and is not a government body (the U.S. Postal Service and other
    agencies are skipped as ``government_skipped``). Case names that are individuals, or that
    have no organisation word ("Hudson Elms"), are not stored (``persons_skipped``); a case
    without a stored party is not stored either. The charging party (a union or an individual)
    is not in the list and is never stored.

Scope and the store between builds
    ``fetch`` reads the newest ``MAX_PAGES`` pages (3,000 filings, about six to eight weeks of
    filings) within ``TIME_BUDGET_SECONDS``. With ``DILIGRAPH_CACHE`` set, the CA filings read
    are also kept in a store (``kept.jsonl``, newest reading wins) and loaded again by later
    builds, for filings made in the last ``KEEP_DAYS`` days; their status is then the status
    last read (``extra_json.status_seen_at``). Nothing is withdrawn (the list is a moving
    window).
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from .. import http
from . import _notices, _orgnames, _records

SOURCE_ID = "nlrb_cases"
AGENCY = "NLRB"
BASE_URL = "https://www.nlrb.gov"
LIST_URL = "https://www.nlrb.gov/reports/graphs-data/recent-filings"
MAX_PAGES = 150
TIME_BUDGET_SECONDS = 240
KEEP_DAYS = 3 * 365
CASE_TYPE = "CA"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "NLRB unfair labor practice charges against employers",
    "publisher": "National Labor Relations Board",
    "home_url": LIST_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "html",
    "refresh_cadence": "daily",
    "coverage_note": ("Unfair labor practice charges filed with the National Labor Relations Board against "
                      "employers (case type CA), from the Board's list of recent filings, one row per case, with "
                      "the charged employer as party. A charge is an allegation filed by a union, a worker or "
                      "another party; most charges are withdrawn, dismissed or settled, and the status shown is "
                      "the Board's own."),
    "known_gaps": ("Only recent filings are read (the newest pages of the list at each build, plus filings kept "
                   "from earlier builds); the status of an older case is the one last read. Employers named "
                   "without an organisation word, and employers that are individuals, are not loaded. Charges "
                   "against unions and representation petitions are not loaded."),
}

_BLOCK_SPLIT = re.compile(r"<div class=['\"]rer-content['\"]>")
_NAME = re.compile(r"<h3>(.*?)</h3>", re.S)
_FIELD = re.compile(r"<b>([^<]+)</b>\s*:\s*(.*?)</div>", re.S)
_CASE_HREF = re.compile(r'href="(/case/[^"]+)"')
_CASE_NO = re.compile(r"^\d{2}-([A-Z]{2})-\d+$")
_TOTAL = re.compile(r"Displaying\s+[\d,]+\s*-\s*[\d,]+\s+of\s+([\d,]+)")


# ---------------------------------------------------------------- parsing

def parse_page(body: str) -> dict:
    filings = []
    for block in _BLOCK_SPLIT.split(body)[1:]:
        name = _NAME.search(block)
        fields = {_notices.text(k): _notices.text(v) for k, v in _FIELD.findall(block)}
        number = fields.get("Case Number", "")
        if not name or not number:
            continue
        href = _CASE_HREF.search(block)
        filings.append({"name": _notices.text(name.group(1)), "case_number": number,
                        "href": href.group(1) if href else None, "fields": fields})
    total = _TOTAL.search(body)
    return {"filings": filings, "total": int(total.group(1).replace(",", "")) if total else None}


def case_type(number: str) -> str | None:
    m = _CASE_NO.match((number or "").strip().upper())
    return m.group(1) if m else None


def us_date(value: str | None) -> str | None:
    try:
        return datetime.strptime((value or "").strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def location(value: str | None) -> tuple[str | None, str | None]:
    """'Kennesaw, GA' -> ('Kennesaw', 'GA')."""
    text = (value or "").strip()
    if "," not in text:
        return None, None
    city, state = text.rsplit(",", 1)
    return (city.strip() or None), _orgnames.state_code(state.strip())


# ---------------------------------------------------------------- fetch

def page_url(page: int) -> str:
    return LIST_URL if page == 0 else f"{LIST_URL}?page={page}"


def _get(url: str) -> bytes:
    resp = http.fetch(url, timeout=60, headers={"Accept": "text/html"})
    if resp.status != 200:
        raise RuntimeError(f"NLRB list {url}: HTTP {resp.status or 'no answer'}")
    return resp.body


def _now() -> str:
    return _records.now()


def _read_kept(store: Path | None) -> dict:
    kept: dict[str, dict] = {}
    if not store:
        return kept
    try:
        with open(store / "kept.jsonl", encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                    kept[item["case_number"]] = item
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return kept


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    store = _notices.store_dir(SOURCE_ID)
    kept = _read_kept(store)
    kept_before = len(kept)
    paths: dict[str, Path] = {}
    log = {"pages": 0, "store": bool(store), "stop_reason": "page_cap"}
    seen_at = _now()
    for page in range(MAX_PAGES):
        if page and time.monotonic() - started > TIME_BUDGET_SECONDS:
            log["stop_reason"] = "time_budget"
            break
        url = page_url(page)
        try:
            body = _get(url)
        except RuntimeError as err:
            if page == 0:
                raise
            log["stop_reason"] = str(err)[:200]
            break
        name = f"page_{page:04d}"
        (out / f"{name}.html").write_bytes(body)
        paths[name] = out / f"{name}.html"
        parsed = parse_page(body.decode("utf-8", errors="replace"))
        log["pages"] += 1
        if page == 0:
            log["total"] = parsed["total"]
        if not parsed["filings"]:
            log["stop_reason"] = "empty_page"
            break
        if store:
            for f in parsed["filings"]:
                if case_type(f["case_number"]) == CASE_TYPE:
                    kept[f["case_number"]] = {**f, "seen_at": seen_at}
    if store:
        floor = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
        kept = {k: v for k, v in kept.items()
                if (us_date(v.get("fields", {}).get("Date Filed")) or "9999") >= floor}
        store.mkdir(parents=True, exist_ok=True)
        with open(store / "kept.jsonl", "w", encoding="utf-8") as fh:
            for item in kept.values():
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        kept_path = out / "kept.jsonl"
        kept_path.write_bytes((store / "kept.jsonl").read_bytes())
        paths["kept"] = kept_path
        log["kept"] = {"before": kept_before, "after": len(kept)}
    log["seconds"] = round(time.monotonic() - started, 1)
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def build(f: dict, stats: dict, seen_at: str | None):
    number = f["case_number"].strip().upper()
    kind = case_type(number)
    if kind != CASE_TYPE:
        _notices.bump(stats["records_skipped"], f"case_type_{kind or 'unknown'}")
        return None
    fields = f.get("fields") or {}
    city, state = location(fields.get("Location"))
    ps, _left = _notices.parties([f["name"]], "respondent", stats, test="register",
                                 fields={"city": city, "state": state})
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    filed = us_date(fields.get("Date Filed"))
    if filed is None:
        stats["bad_dates"] += 1
    status = fields.get("Status") or None
    if status:
        _notices.bump(stats["status_counts"], status)
    extra = {"case_type": kind, "region": fields.get("Region Assigned"), "employees": fields.get("No Employees"),
             "reason_closed": fields.get("Reason Closed"), "status_seen_at": seen_at,
             "official_url_kind": "case_page"}
    href = f.get("href") or f"/case/{number}"
    rec = _notices.record(record_type="charge_filed", agency=AGENCY, title=f"{ps[0]['name']} ({number})",
                          event_date=filed, resolved_date=us_date(fields.get("Date Closed")), status=status,
                          official_url=BASE_URL + href if href.startswith("/") else href,
                          name_as_written=ps[0]["name"], addr_city=city, addr_state=state, extra_json=extra)
    return number, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    when = _now()
    stats = _notices.new_stats(pages_read=0, kept_read=0, status_counts={}, list_total=None, fetch=None)
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
            stats["fetch"] = {k: log.get(k) for k in ("pages", "stop_reason", "store", "kept", "seconds")}
            stats["list_total"] = log.get("total")
        except (OSError, ValueError):
            pass
    pages = [Path(p) for k, p in sorted(paths.items()) if re.fullmatch(r"page_\d{4}", k)]
    if not pages:
        raise RuntimeError("NLRB: no pages to load")

    def items():
        for path in pages:
            stats["pages_read"] += 1
            for f in parse_page(path.read_text(encoding="utf-8", errors="replace"))["filings"]:
                yield build(f, stats, when)
        if paths.get("kept"):
            with open(paths["kept"], encoding="utf-8") as fh:
                for line in fh:
                    try:
                        f = json.loads(line)
                    except ValueError:
                        continue
                    stats["kept_read"] += 1
                    yield build(f, stats, f.get("seen_at"))

    return _notices.write_records(con, SOURCE, page_url(int(pages[0].stem.split("_")[1])), pages[0], items(),
                                  stats, limit=limit, withdraw=False, when=when)
