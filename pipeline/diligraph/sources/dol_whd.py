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

Scope (module constants)
    Cases whose ``findings_end_date`` is after today minus ``WINDOW_DAYS`` (730), with
    ``filter_object`` (GUESS, see ``_dolapi``), pages of ``PAGE_SIZE`` up to ``MAX_PAGES``;
    kept when ``bw_atp_amt`` or ``cmp_assd`` is above 0. When the filter is refused or not
    applied, plain paging from offset 0 for ``PLAIN_PAGES`` pages is used instead (an
    arbitrary slice of the table, roughly the oldest-loaded rows; the manifest's ``mode`` says
    which ran). Failed pages are listed in the manifest and skipped.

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
import time
from datetime import date, timedelta
from pathlib import Path

from ..normalize import name_key
from . import _dolapi, _records

SOURCE_ID = "dol_whd"
AGENCY = "WHD"
ENV_KEY = _dolapi.ENV_DOL
OFFICIAL_URL = "https://www.dol.gov/agencies/whd/data"
WINDOW_DAYS = 730
PAGE_SIZE = 2000                 # rows are about 2.8 KB of JSON each
MAX_PAGES = 40
PLAIN_PAGES = 20
MAX_CONSECUTIVE_FAILURES = 3
FETCH_BUDGET_SECONDS = 300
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
    "coverage_note": (f"Concluded WHD cases whose findings period ended in the last {WINDOW_DAYS} days and that "
                      "list back wages agreed to or civil money penalties assessed."),
    "known_gaps": ("A moving window, not WHD's full history. The date shown is the end of the findings period; "
                   "the data has no date of the action. WHD publishes no page per case, so every record links to "
                   "WHD's data page. Cases of employers named like a natural person (including sole proprietors) "
                   "are not loaded. Records that leave the window are not marked withdrawn."),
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

    def in_window(row):
        d = _dolapi.iso_date(row.get("findings_end_date"))
        return d is not None and d > floor

    mode = _dolapi.page_table(tmp_dir, "WHD", "enforcement", key, manifest, paths, page_size=PAGE_SIZE,
                              filt=_dolapi.filter_param("findings_end_date", "gt", floor), check=in_window,
                              max_pages=MAX_PAGES, plain_pages=PLAIN_PAGES, prefix="enforcement",
                              max_failures=MAX_CONSECUTIVE_FAILURES,
                              deadline=time.monotonic() + FETCH_BUDGET_SECONDS)
    manifest["mode"] = mode
    paths["manifest"] = _dolapi.write_manifest(tmp_dir, manifest)
    return paths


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
                  "withdrawal": "not run: the scope is a moving window"})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load cases from the pages ``fetch`` saved. ``limit`` caps rows read."""
    manifest = json.loads(Path(paths["manifest"]).read_text(encoding="utf-8"))
    when = _now()
    stats = _new_stats()
    stats["mode"] = manifest.get("mode")
    stats["pages_failed"] = sum(1 for p in manifest.get("pages", []) if p.get("failed"))
    floor = manifest.get("floor") if manifest.get("mode") == "filtered" else None
    urls = {p.get("file"): p.get("url") for p in manifest.get("pages", []) if p.get("file")}
    pages = [Path(paths[k]) for k in sorted(paths) if k.startswith("enforcement")]
    seen: set[str] = set()
    try:
        _records.upsert_source(con, SOURCE)
        done = False
        for path in pages:
            capture_id = _records.capture(con, SOURCE_ID, urls.get(path.name) or path.name, path, when)
            for row in _dolapi.rows_of(path.read_bytes()) or []:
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
