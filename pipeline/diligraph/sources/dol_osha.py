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

Scope (module constants), filled in over builds through a store (``_dolapi``)
    1. Violations with ``initial_penalty`` above ``PENALTY_FLOOR`` ($25,000: willful, repeat
       and the largest serious items), sorted ``issuance_date desc``, ``VIOLATION_LIMIT`` rows a
       page. Each build reads the newest pages until one holds an item already stored (head,
       at most ``HEAD_PAGES``), then goes on from the stored offset (backfill) until the end
       of the table. Per inspection the store keeps the sums of current, initial and FTA
       penalties of the items read (not flagged deleted), item counts and the citation ids.
    2. The inspection row of each activity number in (1), through ``activity_nr in [...]``
       batches as long as the request URL stays under ``_dolapi.MAX_URL_CHARS`` (about 450
       numbers), largest current total first. Establishments named like a natural person
       are never written to the store (only their number, so they are not asked again), and
       numbers the inspection table does not hold are noted the same way.
    The calls of a build (``_dolapi.CALL_BUDGET``, paced) go to inspection batches while a
    full batch is pending, else to the next backfill page. A 429 that repeats, a failed page or
    the budget stop the fetch cleanly; ``load`` then reads whatever the store holds. The
    manifest reports calls, statuses, stop reason, store size and the oldest issuance date
    reached. Pages saved by the earlier fetch (``violation_NNNN`` / ``inspection_NNNN``
    keys, a manifest with a date ``floor``) still load.
    Limits: penalty totals sum only the items above the floor; an item's later change (a
    penalty reduced on contest, a deletion) is not seen once stored; rows OSHA adds with an
    older issuance date behind the backfill cursor are not read.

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
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import quote

from ..normalize import name_key
from . import _dolapi, _records

SOURCE_ID = "dol_osha"
AGENCY = "OSHA"
ENV_KEY = _dolapi.ENV_DOL
DETAIL_URL = "https://www.osha.gov/ords/imis/establishment.inspection_detail?id={}"
PENALTY_FLOOR = 25000            # violations read: initial_penalty above this (dollars)
VIOLATION_LIMIT = 5000           # rows per violation page (about 0.65 KB each; 10,000 gave HTTP 413)
HEAD_PAGES = 2                   # newest violation pages read each build at most, before the backfill
FETCH_BUDGET_SECONDS = 900       # safety stop; CALL_BUDGET with 30 s gaps takes about 5 minutes
COMMIT_EVERY = 2000

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "OSHA inspections with penalties (Labor Department API)",
    "publisher": "U.S. Department of Labor, Occupational Safety and Health Administration",
    "home_url": "https://data.dol.gov/",
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "daily",
    "coverage_note": (f"OSHA inspections with at least one citation item whose initial penalty is above "
                      f"${PENALTY_FLOOR:,}, newest first, filled in over successive builds; penalty totals are "
                      "the sum of those items."),
    "known_gaps": (f"Only inspections with an item above ${PENALTY_FLOOR:,}, and the totals sum only those items "
                   "(current penalty as published); items flagged deleted are left out. The older history arrives "
                   "over several builds (rate limited API). Changes OSHA makes to an item after it was read are not "
                   "seen. Inspections of establishments named like a natural person are not loaded."),
}


# ---------------------------------------------------------------- fetch

VIOLATION_SPEC = {"sort_by": "issuance_date", "field": "initial_penalty", "operator": "gt", "value": PENALTY_FLOOR,
                  "limit": VIOLATION_LIMIT}
INSPECTION_COLUMNS = ("activity_nr", "estab_name", "open_date", "close_case_date", "site_address", "site_city",
                      "site_state", "site_zip", "sic_code", "naics_code", "reporting_id", "owner_type", "insp_type",
                      "insp_scope", "safety_hlth", "nr_in_estab")
STORE_VIOLATIONS = "violations.jsonl"
STORE_INSPECTIONS = "inspections.jsonl"


def _today() -> date:
    return date.today()


def _above_floor(row) -> bool:
    return (_dolapi.number(row.get("initial_penalty")) or 0) > PENALTY_FLOOR


def _read_store(store: Path):
    state = _dolapi.read_json(store / "state.json", {})
    cursor = state.get("cursors", {}).get("violation") if isinstance(state.get("cursors"), dict) else None
    if not isinstance(cursor, dict) or not {"offset", "done", "limit"} <= set(cursor):
        cursor = _dolapi.new_cursor(VIOLATION_SPEC)
    not_kept = state.get("not_kept") if isinstance(state.get("not_kept"), dict) else {}
    aggs = {}
    for nr, item in _dolapi.read_jsonl(store / STORE_VIOLATIONS, "activity_nr").items():
        aggs[int(nr)] = _agg_from_store(item)
    inspections = {int(nr): row for nr, row in _dolapi.read_jsonl(store / STORE_INSPECTIONS, "activity_nr").items()}
    return cursor, {int(k): v for k, v in not_kept.items() if str(k).isdigit()}, aggs, inspections


def _agg_from_store(item: dict) -> dict:
    return {"current": float(item.get("current") or 0), "initial": float(item.get("initial") or 0),
            "fta": float(item.get("fta") or 0), "items": int(item.get("items") or 0),
            "types": Counter(item.get("types") or {}), "first": item.get("first"), "last": item.get("last"),
            "citations": set(item.get("citations") or [])}


def _agg_to_store(nr: int, t: dict) -> dict:
    return {"activity_nr": nr, "current": round(t["current"], 2), "initial": round(t["initial"], 2),
            "fta": round(t["fta"], 2), "items": t["items"], "types": dict(t["types"]), "first": t["first"],
            "last": t["last"], "citations": sorted(t["citations"])}


def _pending(aggs: dict, inspections: dict, not_kept: dict) -> list[int]:
    """activity_nrs with a penalty and no inspection row yet, largest current total first."""
    todo = {nr: t for nr, t in aggs.items() if nr not in inspections and nr not in not_kept}
    return select(todo)


def _inspection_params(batch: list[int]) -> dict:
    return {"limit": len(batch), "offset": 0, "filter_object": _dolapi.filter_param("activity_nr", "in", batch)}


def _batch(pending: list[int], key: str) -> list[int]:
    """As many pending numbers as keep the request URL (key included) under MAX_URL_CHARS."""
    extra = len("&X-API-KEY=") + len(quote(key, safe=""))
    batch: list[int] = []
    for nr in pending:
        url = _dolapi.public_url(AGENCY, "inspection", _inspection_params(batch + [nr]))
        if len(url) + extra > _dolapi.MAX_URL_CHARS:
            break
        batch.append(nr)
    return batch


def _keep_inspections(rows: list[dict], batch: list[int], limit: int, inspections: dict, not_kept: dict,
                      log: dict) -> bool:
    wanted = set(batch)
    if any(_int(r.get("activity_nr")) not in wanted for r in rows):
        log["stop"] = "filter_not_applied"
        return False
    got = set()
    for row in rows:
        nr = _int(row.get("activity_nr"))
        got.add(nr)
        name = _dolapi.clean(row.get("estab_name"))
        reason = "no_name" if not name else _dolapi.person_reason(name)
        if reason:            # a natural person's name is never written to the store
            not_kept[nr] = reason if reason == "no_name" else "person"
            log["not_kept"] = log.get("not_kept", 0) + 1
            continue
        inspections[nr] = _dolapi.compact(row, INSPECTION_COLUMNS)
        log["added"] = log.get("added", 0) + 1
    if len(rows) < limit:     # the API answered for the whole batch: the rest are not in the table
        for nr in wanted - got:
            not_kept[nr] = "not_in_inspection_table"
            log["missing"] = log.get("missing", 0) + 1
    return True


def fetch(tmp_dir) -> dict[str, Path]:
    """Each build: the newest violations above the floor until known ones (head), then, within
    ``CALL_BUDGET`` calls, inspection batches for the activity numbers still lacking one and
    older violation pages from the stored cursor (backfill). Everything goes to the store,
    which is what ``load`` reads."""
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    store = _dolapi.store_dir(SOURCE_ID, tmp_dir)
    cursor, not_kept, aggs, inspections = _read_store(store)
    before = {"violation_inspections": len(aggs), "inspections": len(inspections)}
    manifest = {"source_id": SOURCE_ID, "mode": "store", "penalty_floor": PENALTY_FLOOR, "notes": [],
                "store_before": before}
    try:
        key = _dolapi.api_key(ENV_KEY)
    except _dolapi.MissingKeyError:
        if not inspections:
            raise
        key = None
        manifest["stop_reason"] = "missing_key"
    session = _dolapi.Session(key) if key else None
    start = _dolapi._clock()
    counts: Counter = Counter()

    def keep_violations(rows):
        for row in rows:
            _add_violation(aggs, row, None, counts)

    def known(row):
        nr = _int(row.get("activity_nr"))
        return (nr in aggs and _dolapi.clean(row.get("citation_id")) in aggs[nr]["citations"]
                and _dolapi.iso_date(row.get("issuance_date")) is not None)

    head, back, insp = {}, {"pages": 0, "rows": 0}, {"calls": 0}
    try:
        if session:
            head = _dolapi.head_pass(session, AGENCY, "violation", VIOLATION_SPEC, cursor, check=_above_floor,
                                     known=known, keep=keep_violations, max_pages=HEAD_PAGES)
            blocked = set()
            stop = None
            while session.left() > 0:
                if _dolapi._clock() - start > FETCH_BUDGET_SECONDS:
                    stop = "time_budget"
                    break
                pending = _pending(aggs, inspections, not_kept) if "inspection" not in blocked else []
                batch = _batch(pending, key) if pending else []
                can_back = not cursor["done"] and "violation" not in blocked
                if batch and (len(batch) < len(pending) or not can_back):
                    status, rows, limit = session.page(AGENCY, "inspection", _inspection_params(batch))
                    insp["calls"] += 1
                    if rows is None or not _keep_inspections(rows, batch, limit, inspections, not_kept, insp):
                        insp.setdefault("stop", f"http_{status}")
                        blocked.add("inspection")
                elif can_back:
                    if not _dolapi.backfill_step(session, AGENCY, "violation", VIOLATION_SPEC, cursor,
                                                 check=_above_floor, keep=keep_violations, log=back):
                        blocked.add("violation")
                else:
                    stop = "errors" if blocked else "nothing_left"
                    break
            manifest["stop_reason"] = session.stopped or stop or "call_budget"
    finally:
        store.mkdir(parents=True, exist_ok=True)
        _dolapi.write_atomic(store / STORE_VIOLATIONS, (_agg_to_store(nr, t) for nr, t in sorted(aggs.items())))
        _dolapi.write_atomic(store / STORE_INSPECTIONS, (inspections[nr] for nr in sorted(inspections)))
        _dolapi.write_atomic(store / "state.json", json.dumps(
            {"version": 1, "cursors": {"violation": cursor}, "not_kept": {str(k): v for k, v in not_kept.items()}},
            sort_keys=True))
    pending = _pending(aggs, inspections, not_kept)
    manifest.update({
        "session": session.report() if session else None,
        "head": head, "backfill": back, "inspection_batches": insp, "violation_rows": dict(counts),
        "cursor": cursor, "oldest_issuance_date_reached": cursor.get("oldest"),
        "store": {"violation_inspections": len(aggs), "inspections": len(inspections),
                  "pending_inspections": len(pending), "not_kept": dict(Counter(not_kept.values()))},
        "seconds": round(_dolapi._clock() - start, 1),
    })
    if session and 200 not in session.statuses and not inspections:
        raise _dolapi.SourceError(f"OSHA: no page came back (HTTP statuses {session.statuses}) and the store "
                                  "is empty")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return {"manifest": _dolapi.write_manifest(tmp_dir, manifest),
            "store_violations": store / STORE_VIOLATIONS, "store_inspections": store / STORE_INSPECTIONS}


def _int(value) -> int | None:
    n = _dolapi.number(value)
    return int(n) if n is not None and n == int(n) else None


# ---------------------------------------------------------------- violations

def _add_violation(totals: dict, row: dict, floor: str | None, stats: Counter) -> None:
    stats["violation_rows_read"] += 1
    nr = _int(row.get("activity_nr"))
    if nr is None:
        stats["violation_rows_without_activity_nr"] += 1
        return
    if _dolapi.clean(row.get("delete_flag")):
        stats["violation_rows_deleted_flag"] += 1
        return
    issued = _dolapi.iso_date(row.get("issuance_date"))
    if floor and not (issued and issued > floor):
        stats["violation_rows_outside_window"] += 1
        return
    t = totals.setdefault(nr, {"current": 0.0, "initial": 0.0, "fta": 0.0, "items": 0, "types": Counter(),
                               "first": None, "last": None, "citations": set()})
    cid = _dolapi.clean(row.get("citation_id"))
    if cid and cid in t["citations"]:
        stats["violation_rows_duplicate"] += 1
        return
    t["citations"].add(cid)
    t["items"] += 1
    t["current"] += _dolapi.number(row.get("current_penalty")) or 0.0
    t["initial"] += _dolapi.number(row.get("initial_penalty")) or 0.0
    t["fta"] += _dolapi.number(row.get("fta_penalty")) or 0.0
    t["types"][_dolapi.clean(row.get("viol_type")) or "(blank)"] += 1
    if issued:
        t["first"] = min(t["first"] or issued, issued)
        t["last"] = max(t["last"] or issued, issued)


def aggregate(paths, floor: str | None, stats: Counter, totals: dict | None = None) -> dict[int, dict]:
    """Per activity_nr: penalty sums and item counts over violation pages (one page in memory
    at a time), added to ``totals``. Items flagged deleted, and (when ``floor``) items issued
    on or before it, are left out."""
    totals = {} if totals is None else totals
    for path in paths:
        for row in _dolapi.rows_of(Path(path).read_bytes()) or []:
            _add_violation(totals, row, floor, stats)
    return totals


def select(totals: dict[int, dict]) -> list[int]:
    """activity_nrs with a penalty, largest current (then initial) total first."""
    with_penalty = [(t["current"], t["initial"], nr) for nr, t in totals.items() if t["current"] > 0 or t["initial"] > 0]
    with_penalty.sort(key=lambda x: (-x[0], -x[1], x[2]))
    return [nr for _, _, nr in with_penalty]


# ---------------------------------------------------------------- one row

def build_row(row: dict, t: dict, floor: str | None, stats: dict, item_floor: float | None = None
              ) -> tuple[dict, list[dict]] | None:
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
        "penalty_item_floor": item_floor,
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
                  "withdrawal": "not run: records stay once read", "fetch": None})
    return stats


def _fetch_report(manifest: dict) -> dict | None:
    if manifest.get("mode") != "store":
        return None
    session = manifest.get("session") or {}
    return {"calls": session.get("calls"), "statuses": session.get("statuses"),
            "stop_reason": manifest.get("stop_reason"), "store": manifest.get("store"),
            "store_before": manifest.get("store_before"),
            "oldest_date_reached": manifest.get("oldest_issuance_date_reached"),
            "backfill_done": (manifest.get("cursor") or {}).get("done"), "head": manifest.get("head"),
            "backfill": manifest.get("backfill"), "inspection_batches": manifest.get("inspection_batches"),
            "seconds": manifest.get("seconds")}


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load inspections from the store ``fetch`` keeps (keys ``store_violations`` and
    ``store_inspections``) and from any saved pages (``violation_*`` / ``inspection_*``).
    ``limit`` caps inspection rows read."""
    manifest = json.loads(Path(paths["manifest"]).read_text(encoding="utf-8"))
    when = _now()
    stats = _new_stats()
    stats["mode"] = manifest.get("mode")
    stats["fetch"] = _fetch_report(manifest)
    stats["pages_failed"] = sum(1 for p in manifest.get("pages", []) if p.get("failed"))
    floor = manifest.get("floor") if manifest.get("violation_mode") == "filtered" else None
    item_floor = manifest.get("penalty_floor")
    counts: Counter = Counter()
    vpaths = [Path(paths[k]) for k in sorted(paths) if k.startswith("violation")]
    ipaths = [Path(paths[k]) for k in sorted(paths) if k.startswith("inspection")]
    totals: dict[int, dict] = {}
    store_v, store_i = paths.get("store_violations"), paths.get("store_inspections")
    if store_v and Path(store_v).is_file():
        for nr, item in _dolapi.read_jsonl(Path(store_v), "activity_nr").items():
            totals[int(nr)] = _agg_from_store(item)
    aggregate(vpaths, floor, counts, totals)
    stats.update(counts)
    chosen = set(select(totals))
    urls = {p.get("file"): p.get("url") for p in manifest.get("pages", []) if p.get("file")}
    sources = []
    if store_i and Path(store_i).is_file():
        sources.append((Path(store_i), f"{SOURCE_ID} store: {STORE_INSPECTIONS}", "jsonl"))
    sources += [(p, urls.get(p.name) or p.name, "page") for p in ipaths]
    seen: set[str] = set()
    try:
        _records.upsert_source(con, SOURCE)
        for path in vpaths:
            _records.capture(con, SOURCE_ID, urls.get(path.name) or path.name, path, when)
        if store_v and Path(store_v).is_file():
            _records.capture(con, SOURCE_ID, f"{SOURCE_ID} store: {STORE_VIOLATIONS}", Path(store_v), when)
        done = False
        for path, url, kind in sources:
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            rows = (_dolapi.read_jsonl(path, "activity_nr").values() if kind == "jsonl"
                    else _dolapi.rows_of(path.read_bytes()) or [])
            for row in rows:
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
                built = build_row(row, totals[nr], floor, stats, item_floor)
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
    stats["inspections_with_penalty"] = len(chosen)
    return stats
