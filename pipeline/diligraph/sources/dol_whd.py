"""Wage and Hour Division compliance actions with back wages or civil money penalties, from the
Labor Department API v4 (``WHD/enforcement``). Needs the env var ``DOL_API_KEY``.

What the table is (from the API's metadata and data samples, 2026-11-28)
    One row per concluded WHD case: ``case_id`` (unique), ``trade_nm`` (employer name),
    ``legal_name``, ``street_addr_1_txt``, ``cty_nm``, ``st_cd``, ``zip_cd``, ``naic_cd``,
    ``naics_code_description``, ``case_violtn_cnt``, ``cmp_assd`` (total civil money penalties
    assessed), ``bw_atp_amt`` (total back wages agreed to pay), ``ee_atp_cnt``,
    ``ee_violtd_cnt``, ``findings_start_date`` / ``findings_end_date`` (ISO date-times), then
    per-act columns ``<act>_violtn_cnt``, ``<act>_bw_atp_amt``, ``<act>_cmp_assd_amt``
    (FLSA, SCA, MSPA, H1B, FMLA, FLSA child labor, DBRA, H2A, H2B ...) and
    ``flsa_repeat_violator`` (R/W/RW, "N/A"). Numbers are JSON numbers (0.0 when none).
    There is no case-closing date column and no status column.

Scope (module constants), filled in over builds through a store (``_dolapi``)
    Two queries sorted ``findings_end_date desc``, ``PAGE_SIZE`` rows a page: cases with
    ``cmp_assd gt 0`` (civil money penalties) and cases with ``bw_atp_amt gt BACK_WAGE_FLOOR``
    ($50,000 of back wages, penalty or not). Each build reads the newest pages of each until
    one holds a case already stored (head, at most ``HEAD_PAGES``), then the next pages from
    each stored offset in turn (backfill) until the end, within ``_dolapi.CALL_BUDGET`` paced
    calls. Cases are kept by ``case_id`` (one row per case, so the two queries de-duplicate),
    without their null and zero columns; cases whose legal or trade name looks like a natural
    person are never written to the store. A repeated 429, a failed page or the budget stop
    the fetch cleanly and ``load`` reads whatever the store holds. The manifest reports calls,
    statuses, stop reason, store size and the oldest findings end date reached. Cases with
    back wages up to $50,000 and no penalty are not fetched (the old date window loaded
    them). Pages saved by the earlier fetch (``enforcement_NNNN`` keys) still load.

Record (record_type 'compliance_action', agency 'WHD')
    native_id ``case_id``; title the trade name (the legal name when there is none);
    event_date ``findings_end_date`` (the last date of the findings period: the table has no
    date of the action itself; ``extra_json["event_date_basis"]`` says so); status NULL;
    amount_usd ``cmp_assd`` when above 0 (amount_kind 'penalty'); back wages are not a
    penalty and stay in extra_json (``back_wages_agreed_usd``) with the employee counts, the
    per-act figures that are not 0, the findings start date and the NAICS text.
    official_url ``OFFICIAL_URL`` (WHD's data page): WHD publishes no page per case, so
    ``extra_json["official_url_kind"]`` is "dataset_page", as LEIE does.
Party
    One 'respondent': the legal name (else the trade name) with the street, city, state, ZIP
    and NAICS fields. A case is skipped (counted in ``persons_skipped``) when its legal name or
    its trade name looks like a natural person (``_dolapi.person_reason``): sole proprietors
    are people.
Withdrawal
    None: the scope is a moving window.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from ..normalize import name_key
from . import _dolapi, _records

SOURCE_ID = "dol_whd"
AGENCY = "WHD"
ENV_KEY = _dolapi.ENV_DOL
OFFICIAL_URL = "https://www.dol.gov/agencies/whd/data"
PAGE_SIZE = 1500                 # rows are about 2.8 KB of JSON each; a response above 6 MB is refused
BACK_WAGE_FLOOR = 50000          # second query: back wages above this, whatever the penalty
HEAD_PAGES = 2                   # newest pages read each build at most, per query
FETCH_BUDGET_SECONDS = 900       # safety stop; CALL_BUDGET with 30 s gaps takes about 5 minutes
COMMIT_EVERY = 2000
_ACT_AMOUNT = re.compile(r"^(?P<act>[a-z0-9_]+?)_(?:bw_atp_amt|bw_amt|cmp_assd_amt)$")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "WHD compliance actions with back wages or civil money penalties (Labor Department API)",
    "publisher": "U.S. Department of Labor, Wage and Hour Division",
    "home_url": OFFICIAL_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "daily",
    "coverage_note": ("Concluded WHD cases with civil money penalties assessed, or with more than "
                      f"${BACK_WAGE_FLOOR:,} of back wages agreed to, newest findings period first, filled in over "
                      "successive builds."),
    "known_gaps": ("Cases with smaller back wages and no penalty are not included; the older history arrives over "
                   "several builds (rate limited API). The date shown is the end of the findings period; "
                   "the data has no date of the action. WHD publishes no page per case, so every record links to "
                   "WHD's data page. Cases of employers named like a natural person (including sole proprietors) "
                   "are not loaded."),
}


# ---------------------------------------------------------------- fetch

QUERIES = {   # name -> cursor query; both sorted findings_end_date desc (null dates come first)
    "cmp": {"sort_by": "findings_end_date", "field": "cmp_assd", "operator": "gt", "value": 0, "limit": PAGE_SIZE},
    "bw": {"sort_by": "findings_end_date", "field": "bw_atp_amt", "operator": "gt", "value": BACK_WAGE_FLOOR,
           "limit": PAGE_SIZE},
}
STORE_CASES = "cases.jsonl"


def _today() -> date:
    return date.today()


def _check(name: str):
    spec = QUERIES[name]
    return lambda row: (_dolapi.number(row.get(spec["field"])) or 0) > spec["value"]


def _case_id(row) -> str | None:
    n = _dolapi.number(row.get("case_id"))
    return str(int(n)) if n is not None and n == int(n) else None


def _read_store(store: Path):
    state = _dolapi.read_json(store / "state.json", {})
    saved = state.get("cursors") if isinstance(state.get("cursors"), dict) else {}
    cursors = {}
    for name, spec in QUERIES.items():
        c = saved.get(name)
        cursors[name] = c if isinstance(c, dict) and {"offset", "done", "limit"} <= set(c) else _dolapi.new_cursor(spec)
    return cursors, _dolapi.read_jsonl(store / STORE_CASES, "case_id")


def fetch(tmp_dir) -> dict[str, Path]:
    """Each build: the newest pages of both queries until known cases (head), then older pages
    from the stored cursors in turn (backfill), within ``CALL_BUDGET`` calls. Cases go to the
    store, which is what ``load`` reads."""
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    store = _dolapi.store_dir(SOURCE_ID, tmp_dir)
    cursors, cases = _read_store(store)
    manifest = {"source_id": SOURCE_ID, "mode": "store", "back_wage_floor": BACK_WAGE_FLOOR, "notes": [],
                "store_before": {"cases": len(cases)}}
    try:
        key = _dolapi.api_key(ENV_KEY)
    except _dolapi.MissingKeyError:
        if not cases:
            raise
        key = None
        manifest["stop_reason"] = "missing_key"
    session = _dolapi.Session(key) if key else None
    start = _dolapi._clock()
    skipped = {"persons": 0, "no_case_id": 0}

    def keep(rows):
        for row in rows:
            cid = _case_id(row)
            if cid is None:
                skipped["no_case_id"] += 1
                continue
            names = [_dolapi.clean(row.get(c)) for c in ("legal_name", "trade_nm")]
            if any(_dolapi.person_reason(n) for n in names if n):   # a natural person is never stored
                skipped["persons"] += 1
                continue
            cases[cid] = _dolapi.compact(row)

    def known(row):
        return _case_id(row) in cases and _dolapi.iso_date(row.get("findings_end_date")) is not None

    heads, backs = {}, {name: {"pages": 0, "rows": 0} for name in QUERIES}
    try:
        if session:
            for name, spec in QUERIES.items():
                heads[name] = _dolapi.head_pass(session, AGENCY, "enforcement", spec, cursors[name],
                                                check=_check(name), known=known, keep=keep, max_pages=HEAD_PAGES)
            blocked: set[str] = set()
            stop = None
            turn = 0
            while session.left() > 0:
                if _dolapi._clock() - start > FETCH_BUDGET_SECONDS:
                    stop = "time_budget"
                    break
                open_ = [n for n in QUERIES if not cursors[n]["done"] and n not in blocked]
                if not open_:
                    stop = "errors" if blocked else "nothing_left"
                    break
                name = open_[turn % len(open_)]
                turn += 1
                if not _dolapi.backfill_step(session, AGENCY, "enforcement", QUERIES[name], cursors[name],
                                             check=_check(name), keep=keep, log=backs[name]):
                    blocked.add(name)
            manifest["stop_reason"] = session.stopped or stop or "call_budget"
    finally:
        _dolapi.write_atomic(store / STORE_CASES, (cases[c] for c in sorted(cases, key=int)))
        _dolapi.write_atomic(store / "state.json", json.dumps({"version": 1, "cursors": cursors}, sort_keys=True))
    oldest = [c.get("oldest") for c in cursors.values() if c.get("oldest")]
    manifest.update({
        "session": session.report() if session else None, "head": heads, "backfill": backs, "cursors": cursors,
        "skipped_at_fetch": skipped, "oldest_findings_end_date_reached": {n: c.get("oldest") for n, c in cursors.items()},
        "store": {"cases": len(cases)}, "seconds": round(_dolapi._clock() - start, 1),
    })
    manifest["oldest_date_reached"] = max(oldest) if len(oldest) == len(cursors) else None
    if session and 200 not in session.statuses and not cases:
        raise _dolapi.SourceError(f"WHD: no page came back (HTTP statuses {session.statuses}) and the store is empty")
    return {"manifest": _dolapi.write_manifest(tmp_dir, manifest), "store_cases": store / STORE_CASES}


# ---------------------------------------------------------------- one row

def _bump(d: dict, key: str) -> None:
    d[key] = d.get(key, 0) + 1


def _money(row: dict, col: str) -> float:
    return round(_dolapi.number(row.get(col)) or 0.0, 2)


def build_row(row: dict, floor: str | None, stats: dict) -> tuple[dict, list[dict]] | None:
    case_id = _dolapi.number(row.get("case_id"))
    if case_id is None or case_id != int(case_id):
        _bump(stats["rows_skipped"], "no_case_id")
        return None
    case_id = int(case_id)
    back_wages, cmp = _money(row, "bw_atp_amt"), _money(row, "cmp_assd")
    if back_wages <= 0 and cmp <= 0:
        _bump(stats["rows_skipped"], "no_back_wages_or_penalty")
        return None
    end = _dolapi.iso_date(row.get("findings_end_date"))
    if floor and not (end and end > floor):
        _bump(stats["rows_skipped"], "outside_window")
        return None
    trade, legal = _dolapi.clean(row.get("trade_nm")), _dolapi.clean(row.get("legal_name"))
    name = legal or trade
    if not name:
        _bump(stats["rows_skipped"], "no_name")
        return None
    for value in (legal, trade):
        reason = _dolapi.person_reason(value) if value else None
        if reason:
            _bump(stats["persons_skipped"], reason)
            return None
    if end is None:
        stats["bad_dates"] += 1
    street, city = _dolapi.clean(row.get("street_addr_1_txt")), _dolapi.clean(row.get("cty_nm"))
    state, postal = _dolapi.state2(row.get("st_cd")), _dolapi.zip5(row.get("zip_cd"))
    naics = _dolapi.clean(row.get("naic_cd"))
    naics = naics if naics.isdigit() and set(naics) != {"0"} else ""
    by_act = {}
    for col in sorted(row):
        m = _ACT_AMOUNT.match(col)
        if m and (_dolapi.number(row.get(col)) or 0) > 0:
            by_act[col] = _money(row, col)
    repeat = _dolapi.clean(row.get("flsa_repeat_violator"))
    extra = {
        "official_url_kind": "dataset_page",
        "event_date_basis": "findings_end_date",
        "back_wages_agreed_usd": back_wages or None,
        "civil_money_penalties_assessed_usd": cmp or None,
        "employees_agreed_to_pay": _dolapi.number(row.get("ee_atp_cnt")) or None,
        "employees_in_violation": _dolapi.number(row.get("ee_violtd_cnt")) or None,
        "case_violation_count": _dolapi.number(row.get("case_violtn_cnt")) or None,
        "findings_start_date": _dolapi.iso_date(row.get("findings_start_date")),
        "trade_name": trade if trade and trade != name else None,
        "naics_code": naics, "naics_description": _dolapi.clean(row.get("naics_code_description")),
        "flsa_repeat_violator": repeat if repeat and repeat.upper() != "N/A" else None,
        "amounts_by_act": by_act,
        "window_floor": floor,
    }
    record = {
        "record_id": f"{SOURCE_ID}:{case_id}",
        "native_id": str(case_id),
        "record_type": "compliance_action",
        "agency": AGENCY,
        "title": trade or legal,
        "summary": None,
        "event_date": end,
        "resolved_date": None,
        "status": None,
        "amount_usd": cmp if cmp > 0 else None,
        "amount_kind": "penalty" if cmp > 0 else None,
        "name_as_written": name,
        "addr_state": state,
        "addr_city": city or None,
        "addr_postal": postal,
        "official_url": OFFICIAL_URL,
        "extra_json": _records.compact_json(extra),
    }
    party = {"role": "respondent", "name": name, "norm": name_key(name), "street": street, "city": city,
             "state": state, "postal": postal, "naics": naics}
    return record, [party]


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"mode": None, "rows_read": 0, "rows_loaded": 0, "rows_skipped": {}, "persons_skipped": {},
                  "bad_dates": 0, "parties_stored": 0, "pages_failed": 0, "with_penalty": 0, "with_back_wages": 0,
                  "withdrawal": "not run: records stay once read", "fetch": None})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load cases from the store ``fetch`` keeps (key ``store_cases``) and from any saved pages
    (``enforcement_*``). ``limit`` caps rows read."""
    manifest = json.loads(Path(paths["manifest"]).read_text(encoding="utf-8"))
    when = _now()
    stats = _new_stats()
    stats["mode"] = manifest.get("mode")
    stats["pages_failed"] = sum(1 for p in manifest.get("pages", []) if p.get("failed"))
    if manifest.get("mode") == "store":
        session = manifest.get("session") or {}
        stats["fetch"] = {"calls": session.get("calls"), "statuses": session.get("statuses"),
                          "stop_reason": manifest.get("stop_reason"), "store": manifest.get("store"),
                          "store_before": manifest.get("store_before"),
                          "oldest_date_reached": manifest.get("oldest_findings_end_date_reached"),
                          "backfill_done": {n: c.get("done") for n, c in (manifest.get("cursors") or {}).items()},
                          "head": manifest.get("head"), "backfill": manifest.get("backfill"),
                          "skipped_at_fetch": manifest.get("skipped_at_fetch"), "seconds": manifest.get("seconds")}
    floor = manifest.get("floor") if manifest.get("mode") == "filtered" else None
    urls = {p.get("file"): p.get("url") for p in manifest.get("pages", []) if p.get("file")}
    pages = [(Path(paths[k]), urls.get(Path(paths[k]).name) or Path(paths[k]).name, "page")
             for k in sorted(paths) if k.startswith("enforcement")]
    if paths.get("store_cases") and Path(paths["store_cases"]).is_file():
        pages.insert(0, (Path(paths["store_cases"]), f"{SOURCE_ID} store: {STORE_CASES}", "jsonl"))
    seen: set[str] = set()
    try:
        _records.upsert_source(con, SOURCE)
        done = False
        for path, url, kind in pages:
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            rows = (_dolapi.read_jsonl(path, "case_id").values() if kind == "jsonl"
                    else _dolapi.rows_of(path.read_bytes()) or [])
            for row in rows:
                if limit is not None and stats["rows_read"] >= limit:
                    done = True
                    break
                stats["rows_read"] += 1
                built = build_row(row, floor, stats)
                if built is None:
                    continue
                record, parties = built
                if record["native_id"] in seen:
                    _bump(stats["rows_skipped"], "duplicate")
                    continue
                seen.add(record["native_id"])
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["rows_loaded"] += 1
                stats["parties_stored"] += len(parties)
                stats["with_penalty"] += record["amount_usd"] is not None
                stats["with_back_wages"] += '"back_wages_agreed_usd"' in (record["extra_json"] or "")
                if stats["rows_loaded"] % COMMIT_EVERY == 0:
                    con.commit()
            if done:
                break
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return stats
