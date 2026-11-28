"""OSHA inspections with penalties, from the Labor Department API v4 (``OSHA/inspection`` and
``OSHA/violation``). Needs the env var ``DOL_API_KEY``.

What the tables are (from the API's metadata samples, 2026-11-28)
    * ``inspection``: one row per inspection, ``activity_nr`` (unique id), ``estab_name``,
      ``site_address/city/state/zip``, ``owner_type`` (A private, B local, C state, D federal
      government), ``sic_code``, ``naics_code`` ("000000" when absent), ``insp_type``,
      ``insp_scope``, ``open_date``, ``close_case_date`` (ISO date-times "2004-06-14T00:00:00").
      It holds no penalty column.
    * ``violation``: one row per citation item, ``activity_nr``, ``citation_id``,
      ``delete_flag``, ``viol_type`` (S, W, R, O ...), ``issuance_date``, ``current_penalty``
      and ``initial_penalty`` (typed varchar in the metadata, JSON numbers in the sample),
      ``fta_penalty``.
    Both tables hold millions of rows; the API pages with ``limit``/``offset``.

Scope (module constants)
    1. Violations whose ``issuance_date`` is after today minus ``WINDOW_DAYS`` (365), pages of
       ``PAGE_SIZE`` up to ``MAX_VIOLATION_PAGES``, with ``filter_object`` (GUESS, see
       ``_dolapi``). Per inspection: sums of current and initial penalties over the items not
       flagged deleted.
    2. The ``MAX_INSPECTIONS`` (5,000) inspections with the largest current penalty totals
       (then initial), fetched by ``activity_nr`` with an ``in`` filter in batches of
       ``IN_BATCH`` (GUESS).
    If a filtered page comes back with rows the filter should have excluded, or the filtered
    call is refused (4xx), the filter is taken as unsupported and fetch falls back to plain
    paging from offset 0 (``PLAIN_VIOLATION_PAGES`` / ``PLAIN_INSPECTION_PAGES``): then only
    inspections that appear in both fetched slices are loaded, an arbitrary and small share of
    the tables (the manifest's ``mode`` says which scope ran). A page that still fails after
    the retries of ``http.fetch`` is listed in the manifest and skipped; fetch stops a table
    after ``MAX_CONSECUTIVE_FAILURES`` failed pages in a row and fails only when no page of a
    table came back. Time: violations stop after half of ``FETCH_BUDGET_SECONDS`` (300),
    inspection batches when the whole budget is spent (both noted in the manifest).

Record (record_type 'inspection', agency 'OSHA')
    native_id ``activity_nr``; title the establishment name; event_date ``open_date``;
    resolved_date ``close_case_date``; status NULL (the tables carry no status wording);
    amount_usd the sum of ``current_penalty`` over the fetched citation items when above 0
    (amount_kind 'penalty'), else NULL; official_url
    ``https://www.osha.gov/ords/imis/establishment.inspection_detail?id=<activity_nr>``
    (OSHA's long-standing public inspection detail page; not checked from this sandbox).
    extra_json: initial penalty total, item counts by viol_type, first/last issuance date,
    FTA penalty total, inspection type/scope/owner type codes, SIC/NAICS, the window floor.
Party
    One 'respondent': ``estab_name`` with the site address fields, SIC and NAICS. Names that
    look like a natural person (``_dolapi.person_reason``) are skipped with their record and
    counted in ``persons_skipped``.
Withdrawal
    None: the scope is a moving window, so a record leaving it is not a withdrawal by OSHA.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from ..normalize import name_key
from . import _dolapi, _records

SOURCE_ID = "dol_osha"
AGENCY = "OSHA"
ENV_KEY = _dolapi.ENV_DOL
DETAIL_URL = "https://www.osha.gov/ords/imis/establishment.inspection_detail?id={}"
WINDOW_DAYS = 365
PAGE_SIZE = 5000                 # GUESS: the largest limit the API accepts is not documented in the samples
MAX_VIOLATION_PAGES = 40
MAX_INSPECTIONS = 5000
IN_BATCH = 100
PLAIN_VIOLATION_PAGES = 20
PLAIN_INSPECTION_PAGES = 20
MAX_CONSECUTIVE_FAILURES = 3
FETCH_BUDGET_SECONDS = 300      # whole fetch; paging stops (and is noted) when spent
COMMIT_EVERY = 2000

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "OSHA inspections with penalties (Labor Department API)",
    "publisher": "U.S. Department of Labor, Occupational Safety and Health Administration",
    "home_url": "https://data.dol.gov/",
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "daily",
    "coverage_note": (f"OSHA inspections with citations issued in the last {WINDOW_DAYS} days, up to the "
                      f"{MAX_INSPECTIONS:,} with the largest current penalty totals; penalty totals are the sum "
                      "of the citation items in that window."),
    "known_gaps": ("A moving window of recent citations, not OSHA's full history. Penalties are summed from the "
                   "violation table as published (current penalty); items flagged deleted are left out. "
                   "Inspections of establishments named like a natural person are not loaded. Records that leave "
                   "the window stay on the site and are not marked withdrawn."),
}


# ---------------------------------------------------------------- fetch

def _today() -> date:
    return date.today()


def fetch(tmp_dir) -> dict[str, Path]:
    key = _dolapi.api_key(ENV_KEY)
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    floor = (_today() - timedelta(days=WINDOW_DAYS)).isoformat()
    manifest = {"source_id": SOURCE_ID, "floor": floor, "page_size": PAGE_SIZE, "pages": [], "notes": []}
    paths: dict[str, Path] = {}
    start = time.monotonic()
    deadline = start + FETCH_BUDGET_SECONDS

    def in_window(row):
        d = _dolapi.iso_date(row.get("issuance_date"))
        return d is not None and d > floor

    vmode = _dolapi.page_table(tmp_dir, "OSHA", "violation", key, manifest, paths, page_size=PAGE_SIZE,
                               filt=_dolapi.filter_param("issuance_date", "gt", floor), check=in_window,
                               max_pages=MAX_VIOLATION_PAGES, plain_pages=PLAIN_VIOLATION_PAGES, prefix="violation",
                               max_failures=MAX_CONSECUTIVE_FAILURES, deadline=start + FETCH_BUDGET_SECONDS / 2)
    manifest["violation_mode"] = vmode
    totals = aggregate([paths[p] for p in sorted(paths) if p.startswith("violation")],
                       floor if vmode == "filtered" else None, Counter())
    chosen = select(totals)
    manifest["inspections_selected"] = len(chosen)

    imode = "filtered"
    if vmode == "filtered" and chosen:
        n = 0
        failures = 0
        for i in range(0, len(chosen), IN_BATCH):
            if time.monotonic() > deadline:
                manifest["notes"].append(f"inspection: time budget of {FETCH_BUDGET_SECONDS}s spent; "
                                         f"{len(chosen) - i} selected inspections not fetched")
                break
            batch = chosen[i:i + IN_BATCH]
            params = {"limit": len(batch) * 2, "offset": 0,
                      "filter_object": _dolapi.filter_param("activity_nr", "in", batch)}
            status, body = _dolapi.get("OSHA", "inspection", params, key)
            rows = _dolapi.rows_of(body) if status == 200 else None
            entry = {"url": _dolapi.public_url("OSHA", "inspection", params), "status": status, "mode": "filtered"}
            if rows is None:
                entry["failed"] = True
                manifest["pages"].append(entry)
                failures += 1
                if n == 0 and 400 <= status < 500:
                    imode = "plain"
                    manifest["notes"].append(f"inspection: 'in' filter refused (HTTP {status}); plain paging used")
                    break
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    manifest["notes"].append(f"inspection: stopped after {failures} failed batches in a row")
                    break
                continue
            wanted = set(batch)
            if rows and not all(_int(r.get("activity_nr")) in wanted for r in rows):
                imode = "plain"
                manifest["notes"].append("inspection: 'in' filter not applied by the API; plain paging used")
                break
            failures = 0
            name = f"inspection_{n:04d}.json"
            paths[name] = _dolapi.write_page(tmp_dir, name, body)
            entry.update({"file": name, "rows": len(rows)})
            manifest["pages"].append(entry)
            n += 1
        if imode == "filtered" and n == 0:
            raise _dolapi.SourceError("OSHA inspection: no batch came back")
    else:
        imode = "plain"
    if imode == "plain":
        for p in [p for p in paths if p.startswith("inspection")]:
            paths.pop(p).unlink(missing_ok=True)
        _dolapi.page_table(tmp_dir, "OSHA", "inspection", key, manifest, paths, page_size=PAGE_SIZE,
                           filt=None, check=None,
                           max_pages=PLAIN_INSPECTION_PAGES, plain_pages=PLAIN_INSPECTION_PAGES, prefix="inspection",
                           max_failures=MAX_CONSECUTIVE_FAILURES, deadline=deadline)
    manifest["inspection_mode"] = imode
    manifest["mode"] = "filtered" if (vmode, imode) == ("filtered", "filtered") else "plain"
    paths["manifest"] = _dolapi.write_manifest(tmp_dir, manifest)
    return paths


def _int(value) -> int | None:
    n = _dolapi.number(value)
    return int(n) if n is not None and n == int(n) else None


# ---------------------------------------------------------------- violations

def aggregate(paths, floor: str | None, stats: Counter) -> dict[int, dict]:
    """Per activity_nr: penalty sums and item counts over violation pages (one page in memory
    at a time). Items flagged deleted, and (when ``floor``) items issued on or before it, are
    left out."""
    totals: dict[int, dict] = {}
    for path in paths:
        rows = _dolapi.rows_of(Path(path).read_bytes()) or []
        for row in rows:
            stats["violation_rows_read"] += 1
            nr = _int(row.get("activity_nr"))
            if nr is None:
                stats["violation_rows_without_activity_nr"] += 1
                continue
            if _dolapi.clean(row.get("delete_flag")):
                stats["violation_rows_deleted_flag"] += 1
                continue
            issued = _dolapi.iso_date(row.get("issuance_date"))
            if floor and not (issued and issued > floor):
                stats["violation_rows_outside_window"] += 1
                continue
            t = totals.setdefault(nr, {"current": 0.0, "initial": 0.0, "fta": 0.0, "items": 0, "types": Counter(),
                                       "first": None, "last": None, "citations": set()})
            cid = _dolapi.clean(row.get("citation_id"))
            if cid and cid in t["citations"]:
                stats["violation_rows_duplicate"] += 1
                continue
            t["citations"].add(cid)
            t["items"] += 1
            t["current"] += _dolapi.number(row.get("current_penalty")) or 0.0
            t["initial"] += _dolapi.number(row.get("initial_penalty")) or 0.0
            t["fta"] += _dolapi.number(row.get("fta_penalty")) or 0.0
            t["types"][_dolapi.clean(row.get("viol_type")) or "(blank)"] += 1
            if issued:
                t["first"] = min(t["first"] or issued, issued)
                t["last"] = max(t["last"] or issued, issued)
    return totals


def select(totals: dict[int, dict]) -> list[int]:
    """activity_nrs with a penalty, largest current (then initial) total first, capped."""
    with_penalty = [(t["current"], t["initial"], nr) for nr, t in totals.items() if t["current"] > 0 or t["initial"] > 0]
    with_penalty.sort(key=lambda x: (-x[0], -x[1], x[2]))
    return [nr for _, _, nr in with_penalty[:MAX_INSPECTIONS]]


# ---------------------------------------------------------------- one row

def build_row(row: dict, t: dict, floor: str | None, stats: dict) -> tuple[dict, list[dict]] | None:
    nr = _int(row.get("activity_nr"))
    name = _dolapi.clean(row.get("estab_name"))
    if not name:
        stats["rows_skipped"]["no_name"] = stats["rows_skipped"].get("no_name", 0) + 1
        return None
    reason = _dolapi.person_reason(name)
    if reason:
        stats["persons_skipped"][reason] = stats["persons_skipped"].get(reason, 0) + 1
        return None
    event = _dolapi.iso_date(row.get("open_date"))
    if event is None:
        stats["bad_dates"] += 1
    closed = _dolapi.iso_date(row.get("close_case_date"))
    street, city = _dolapi.clean(row.get("site_address")), _dolapi.clean(row.get("site_city"))
    state, postal = _dolapi.state2(row.get("site_state")), _dolapi.zip5(row.get("site_zip"))
    sic = _dolapi.clean(row.get("sic_code"))
    naics = _dolapi.clean(row.get("naics_code"))
    naics = naics if naics.isdigit() and set(naics) != {"0"} else ""
    sic = sic if sic.isdigit() and set(sic) != {"0"} else ""
    current = round(t["current"], 2)
    extra = {
        "official_url_kind": "inspection_detail_page",
        "current_penalty_total": current, "initial_penalty_total": round(t["initial"], 2),
        "fta_penalty_total": round(t["fta"], 2) or None, "citation_items": t["items"],
        "citation_items_by_viol_type": dict(sorted(t["types"].items())),
        "first_issuance_date": t["first"], "last_issuance_date": t["last"],
        "penalty_window_floor": floor,
        "reporting_id": _dolapi.clean(row.get("reporting_id")), "owner_type": _dolapi.clean(row.get("owner_type")),
        "insp_type": _dolapi.clean(row.get("insp_type")), "insp_scope": _dolapi.clean(row.get("insp_scope")),
        "safety_hlth": _dolapi.clean(row.get("safety_hlth")), "nr_in_estab": _dolapi.clean(row.get("nr_in_estab")),
        "sic_code": sic, "naics_code": naics,
    }
    record = {
        "record_id": f"{SOURCE_ID}:{nr}",
        "native_id": str(nr),
        "record_type": "inspection",
        "agency": AGENCY,
        "title": name,
        "summary": None,
        "event_date": event,
        "resolved_date": closed,
        "status": None,
        "amount_usd": current if current > 0 else None,
        "amount_kind": "penalty" if current > 0 else None,
        "name_as_written": name,
        "addr_state": state,
        "addr_city": city or None,
        "addr_postal": postal,
        "official_url": DETAIL_URL.format(nr),
        "extra_json": _records.compact_json(extra),
    }
    party = {"role": "respondent", "name": name, "norm": name_key(name), "street": street, "city": city,
             "state": state, "postal": postal, "sic": sic, "naics": naics}
    return record, [party]


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"mode": None, "inspection_rows_read": 0, "rows_loaded": 0, "rows_skipped": {},
                  "persons_skipped": {}, "bad_dates": 0, "parties_stored": 0, "pages_failed": 0,
                  "withdrawal": "not run: the scope is a moving window"})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load inspections from the pages ``fetch`` saved. ``limit`` caps inspection rows read."""
    manifest = json.loads(Path(paths["manifest"]).read_text(encoding="utf-8"))
    when = _now()
    stats = _new_stats()
    stats["mode"] = manifest.get("mode")
    stats["pages_failed"] = sum(1 for p in manifest.get("pages", []) if p.get("failed"))
    floor = manifest.get("floor") if manifest.get("violation_mode") == "filtered" else None
    counts: Counter = Counter()
    vpaths = [Path(paths[k]) for k in sorted(paths) if k.startswith("violation")]
    ipaths = [Path(paths[k]) for k in sorted(paths) if k.startswith("inspection")]
    totals = aggregate(vpaths, floor, counts)
    stats.update(counts)
    chosen = set(select(totals))
    urls = {p.get("file"): p.get("url") for p in manifest.get("pages", []) if p.get("file")}
    seen: set[str] = set()
    try:
        _records.upsert_source(con, SOURCE)
        for path in vpaths:
            _records.capture(con, SOURCE_ID, urls.get(path.name) or path.name, path, when)
        done = False
        for path in ipaths:
            capture_id = _records.capture(con, SOURCE_ID, urls.get(path.name) or path.name, path, when)
            for row in _dolapi.rows_of(path.read_bytes()) or []:
                if limit is not None and stats["inspection_rows_read"] >= limit:
                    done = True
                    break
                stats["inspection_rows_read"] += 1
                nr = _int(row.get("activity_nr"))
                if nr is None or nr not in chosen:
                    key = "no_activity_nr" if nr is None else "no_penalty_in_fetched_violations"
                    stats["rows_skipped"][key] = stats["rows_skipped"].get(key, 0) + 1
                    continue
                if str(nr) in seen:
                    stats["rows_skipped"]["duplicate"] = stats["rows_skipped"].get("duplicate", 0) + 1
                    continue
                built = build_row(row, totals[nr], floor, stats)
                if built is None:
                    continue
                seen.add(str(nr))
                record, parties = built
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["rows_loaded"] += 1
                stats["parties_stored"] += len(parties)
                if stats["rows_loaded"] % COMMIT_EVERY == 0:
                    con.commit()
            if done:
                break
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    stats["inspections_with_penalty_in_window"] = len(chosen)
    return stats
