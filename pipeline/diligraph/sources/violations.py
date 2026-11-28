"""Cross-Agency Federal Violations (FastDOL), one summary record per employer row.

File: ``multi_agency_violators.csv`` of the Hugging Face dataset
``FastDOLz/cross-agency-federal-violations`` (CC BY 4.0; a mirror of the dataset FastDOL
publishes at fastdol.com, version DOI 10.5281/zenodo.20031853).

What the file is
    Confirmed from the dataset card and the Hugging Face dataset viewer (2026-11-28): one row
    per employer location (name, city, state, ZIP), aggregating that employer's records at
    OSHA, WHD, MSHA, EPA and NLRB as counts and dollar totals, with FastDOL's own parent
    rollup, a SAM.gov debarment flag and a FastDOL risk score. About 76,310 rows, 9.7 MB.
    The viewer lists 20 columns: employer_name, city, state, zip (integer: leading zeros
    lost, NJ "8110"), naics_code (float in the viewer, e.g. 492110.0), naics_description,
    parent_name, agencies_with_violations, osha_violations, osha_penalties, osha_fatalities,
    whd_cases, whd_backwages, msha_violations, msha_penalties, epa_noncompliance_quarters,
    epa_penalties, nlrb_cases, debarred (bool), risk_score. No dates, no case ids, no EIN.
    Some names carry a leading numeric id ("153952 - HOUSE OF RAEFORD FARMS, INC.").
    Assumed: the CSV text spells these as the viewer shows (booleans True/False or
    true/false or 1/0 are all read); the card lists more fields (inspection counts, severe
    violator flag, employees affected, EPA formal actions, NLRB ULP / representation cases,
    risk tier, peer percentile) that the viewer does not show: they have aliases below and
    are used when present.

Reading
    The header is read at run time and mapped through ``COLUMNS`` (canonical name ->
    accepted header spellings, case and punctuation ignored). Header columns that map to
    nothing are reported in ``stats["columns_unmapped"]`` and not stored. Columns in
    ``DROPPED`` (EIN and other tax ids) are never read past the header, whatever the file
    holds, and are reported in ``stats["columns_dropped_by_rule"]``. FastDOL's risk score,
    tier and percentile are model outputs, not agency facts: ``IGNORED``, reported, not
    stored. employer_name and state are required.

Representation
    The rows are aggregates, so they are not presented as enforcement actions: record_type
    'violation_summary', agency ``AGENCY``, no event_date (the file has none), status NULL,
    title the employer name, summary = a sentence saying it is a summary row of a
    third-party compilation followed by each agency's figures exactly as the file gives
    them (numbers formatted with thousands separators only). amount_usd is set only when the
    file has a total-penalties column (``total_penalties`` aliases); otherwise NULL: the
    columns mix penalties and back wages and the EPA figures may repeat EPA ECHO cases loaded
    separately, so nothing is summed. official_url is the dataset page (no per-row page
    exists). The CC BY attribution is in the source row's ``licence`` value.

Party
    One 'respondent' party: the employer name (a leading "<digits> - " id removed, counted in
    ``names_numeric_prefix_removed``; the raw name kept in extra_json["employer_name_raw"]),
    city, state, 5-digit ZIP (3-4 digit values zero-padded), NAICS (an integer-valued float
    "492110.0" read as "492110"). identifiers_json stays empty: the file carries no id that
    names the employer, and an EIN would never be stored.

native_id
    20 hex of sha256 over the raw employer name, city, state and 5-digit ZIP (the identity
    FastDOL resolves on, per the card: name, state, ZIP), so a new version with changed counts
    updates the record in place. Later rows repeating a key are skipped and counted
    (``rows_skipped["duplicate_key"]``, a few samples in ``duplicate_key_samples``).

Idempotency and disappearance: as ``_records`` (withdrawn_at for rows gone from a full run,
cleared when they come back; under half of the live rows seen -> nothing withdrawn).
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

from .. import http
from ..normalize import name_key
from . import _records

SOURCE_ID = "fastdol_cross_agency"
DATASET_URL = "https://huggingface.co/datasets/FastDOLz/cross-agency-federal-violations"
URL = DATASET_URL + "/resolve/main/multi_agency_violators.csv"
AGENCY = "Multiple agencies (FastDOL compilation)"
ATTRIBUTION = ("CC BY 4.0. Attribution: FastDOL (2026), Cross-Agency Federal Violations Database, fastdol.com, "
               "https://doi.org/10.5281/zenodo.20031852; copy from " + DATASET_URL + ". Figures are shown as "
               "published; Diligraph removed leading numeric ids from some employer names and restored leading "
               "zeros of ZIP codes.")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "Cross-Agency Federal Violations (FastDOL), per-employer summaries",
    "publisher": "FastDOL",
    "home_url": DATASET_URL,
    "licence": ATTRIBUTION,
    "access": "bulk",
    "refresh_cadence": "monthly",
    "coverage_note": ("US employers with federal enforcement records at two or more of OSHA, WHD, MSHA, EPA and "
                      "NLRB (plus a 20% sample of single-agency employers), one row per employer location with "
                      "per-agency counts and dollar totals, compiled by FastDOL from the agencies' data."),
    "known_gaps": ("A third-party compilation, not an agency record: the counts depend on FastDOL's joining of "
                   "agency data by employer name, state and ZIP. No dates, no case numbers, no per-case links. "
                   "Penalty columns are not summed here. EPA figures may overlap EPA ECHO cases shown separately."),
}

# canonical -> (kind, accepted header spellings after _key()). kinds: text, int, money, bool, zip, naics
COLUMNS = {
    "employer_name": ("text", ("employer_name", "employer", "name", "establishment_name", "company_name")),
    "street": ("text", ("address", "street", "street_address", "site_address")),
    "city": ("text", ("city", "site_city")),
    "state": ("text", ("state", "site_state", "state_code")),
    "zip": ("zip", ("zip", "zip_code", "zipcode", "postal_code", "site_zip")),
    "naics_code": ("naics", ("naics_code", "naics")),
    "naics_description": ("text", ("naics_description", "naics_desc", "industry")),
    "parent_name": ("text", ("parent_name", "parent_company", "parent")),
    "agencies_with_violations": ("int", ("agencies_with_violations", "agency_count", "num_agencies")),
    "osha_inspections": ("int", ("osha_inspections", "osha_inspection_count")),
    "osha_violations": ("int", ("osha_violations", "osha_violation_count")),
    "osha_penalties": ("money", ("osha_penalties", "osha_penalty_total", "osha_total_penalties")),
    "osha_fatalities": ("int", ("osha_fatalities",)),
    "osha_severe_violator": ("bool", ("osha_severe_violator", "severe_violator", "svep")),
    "whd_cases": ("int", ("whd_cases", "whd_case_count")),
    "whd_backwages": ("money", ("whd_backwages", "whd_back_wages", "whd_total_backwages")),
    "whd_employees_affected": ("int", ("whd_employees_affected", "whd_ees_affected")),
    "msha_violations": ("int", ("msha_violations",)),
    "msha_penalties": ("money", ("msha_penalties", "msha_assessed_penalties")),
    "epa_inspections": ("int", ("epa_inspections",)),
    "epa_formal_actions": ("int", ("epa_formal_actions",)),
    "epa_noncompliance_quarters": ("int", ("epa_noncompliance_quarters", "epa_qtrs_noncompliance")),
    "epa_penalties": ("money", ("epa_penalties", "epa_total_penalties")),
    "nlrb_cases": ("int", ("nlrb_cases", "nlrb_total_cases")),
    "nlrb_ulp_cases": ("int", ("nlrb_ulp_cases",)),
    "nlrb_representation_cases": ("int", ("nlrb_representation_cases", "nlrb_rep_cases")),
    "debarred": ("bool", ("debarred", "sam_debarred", "is_debarred")),
    "total_penalties": ("money", ("total_penalties", "penalties_total", "total_penalty_usd")),
}
DROPPED = frozenset(("ein", "fein", "employer_ein", "tax_id", "taxid", "tin", "ssn"))
IGNORED = frozenset(("risk_score", "risk_tier", "fastdol_risk_score", "peer_percentile", "risk_percentile"))
REQUIRED = ("employer_name", "state")

# Summary layout: (agency label, [(canonical, singular, plural)]); money columns read "$x <label>".
AGENCY_FIGURES = (
    ("OSHA", (("osha_inspections", "inspection", "inspections"), ("osha_violations", "violation", "violations"),
              ("osha_penalties", "penalties", "penalties"), ("osha_fatalities", "fatality", "fatalities"))),
    ("WHD", (("whd_cases", "case", "cases"), ("whd_backwages", "back wages", "back wages"),
             ("whd_employees_affected", "employee affected", "employees affected"))),
    ("MSHA", (("msha_violations", "violation", "violations"), ("msha_penalties", "penalties", "penalties"))),
    ("EPA", (("epa_inspections", "inspection", "inspections"), ("epa_formal_actions", "formal action", "formal actions"),
             ("epa_noncompliance_quarters", "quarter in non-compliance", "quarters in non-compliance"),
             ("epa_penalties", "penalties", "penalties"))),
    ("NLRB", (("nlrb_cases", "case", "cases"), ("nlrb_ulp_cases", "unfair labor practice case", "unfair labor practice cases"),
              ("nlrb_representation_cases", "representation case", "representation cases"))),
)
COMMIT_EVERY = 5000
_NUM_PREFIX = re.compile(r"^\s*\d+\s+-\s+(?=\S)")
_SPACES = re.compile(r"\s+")
_TRUE, _FALSE = {"true", "t", "yes", "y", "1"}, {"false", "f", "no", "n", "0"}

csv.field_size_limit(min(sys.maxsize, 1 << 30))


def _key(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (header or "").strip().lower()).strip("_")


ALIAS = {alias: canon for canon, (_kind, aliases) in COLUMNS.items() for alias in aliases}


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    dest = Path(tmp_dir) / "multi_agency_violators.csv"
    http.download(URL, dest, timeout=300)
    return {"violations": dest}


# ---------------------------------------------------------------- values

def _clean(value: str | None) -> str:
    return _SPACES.sub(" ", value or "").strip()


def _number(text: str):
    text = (text or "").strip().replace(",", "").replace("$", "")
    if not text or text.lower() in ("nan", "none", "null", "na", "n/a"):
        return None
    try:
        value = float(text)
    except ValueError:
        raise ValueError(text) from None
    return int(value) if value.is_integer() else value


def parse_value(kind: str, text: str, stats: dict, canon: str):
    """Typed value of one cell; a cell that does not parse is counted in ``bad_values`` and gives None."""
    text = (text or "").strip()
    try:
        if kind == "text":
            return _clean(text) or None
        if kind in ("int", "money"):
            return _number(text)
        if kind == "bool":
            low = text.lower()
            if not low:
                return None
            if low in _TRUE:
                return True
            if low in _FALSE:
                return False
            raise ValueError(text)
        if kind == "zip":
            n = _number(text.split("-")[0]) if text else None
            if n is None:
                return None
            if not isinstance(n, int) or n <= 0:
                raise ValueError(text)
            digits = str(n)
            if len(digits) in (3, 4):
                stats["zip_zero_padded"] += 1
                return digits.zfill(5)
            if len(digits) == 5:
                return digits
            if len(digits) == 9:
                return digits[:5]
            raise ValueError(text)
        if kind == "naics":
            n = _number(text)
            if n is None:
                return None
            if not isinstance(n, int):
                raise ValueError(text)
            if "." in text:
                stats["naics_float_form"] += 1
            return str(n)
    except ValueError:
        b = stats["bad_values"].setdefault(canon, {"count": 0, "samples": []})
        b["count"] += 1
        if len(b["samples"]) < 5:
            b["samples"].append(text[:40])
        return None
    raise AssertionError(kind)


def _fmt(value, money: bool) -> str:
    if money:
        return f"${value:,.0f}" if float(value).is_integer() else f"${value:,.2f}"
    return f"{value:,}"


def summary_text(v: dict) -> str:
    parts = ["Summary row of a third-party compilation (FastDOL Cross-Agency Federal Violations), not a single "
             "enforcement action; figures as published for this employer location."]
    if v.get("agencies_with_violations") is not None:
        parts.append(f"Agencies with violations: {_fmt(v['agencies_with_violations'], False)}.")
    for label, figures in AGENCY_FIGURES:
        bits = []
        for canon, one, many in figures:
            value = v.get(canon)
            if value is None:
                continue
            if COLUMNS[canon][0] == "money":
                bits.append(f"{_fmt(value, True)} {many}")
            else:
                bits.append(f"{_fmt(value, False)} {one if value == 1 else many}")
        if label == "OSHA" and v.get("osha_severe_violator") is not None:
            bits.append("severe violator program: " + ("yes" if v["osha_severe_violator"] else "no"))
        if bits:
            parts.append(f"{label}: {', '.join(bits)}.")
    if v.get("total_penalties") is not None:
        parts.append(f"Total penalties in the file: {_fmt(v['total_penalties'], True)}.")
    if v.get("debarred") is not None:
        parts.append("SAM.gov debarment flag: " + ("yes." if v["debarred"] else "no."))
    if v.get("parent_name"):
        parent = v["parent_name"]
        parts.append(f"Parent company per FastDOL: {parent}" + ("" if parent.endswith(".") else "."))
    return " ".join(parts)


# ---------------------------------------------------------------- one row

def build_row(v: dict, stats: dict) -> tuple[dict, list[dict], tuple] | None:
    """(record, parties, identity key) for one row's typed values, or None to skip."""
    raw_name = v.get("employer_name") or ""
    name = _NUM_PREFIX.sub("", raw_name).strip()
    if name != raw_name:
        stats["names_numeric_prefix_removed"] += 1
    if not name:
        stats["rows_skipped"]["no_name"] = stats["rows_skipped"].get("no_name", 0) + 1
        return None
    state = (v.get("state") or "").upper()
    if state and not re.fullmatch(r"[A-Z]{2}", state):
        stats["state_other_shape"][state] = stats["state_other_shape"].get(state, 0) + 1
    city, postal = v.get("city") or "", v.get("zip")
    nid = _records.native_id(raw_name, city, state, postal or "")
    figures = {k: v.get(k) for k in COLUMNS if COLUMNS[k][0] in ("int", "money", "bool") and v.get(k) is not None}
    extra = {"employer_name_raw": raw_name if raw_name != name else None, "parent_name": v.get("parent_name"),
             "naics_description": v.get("naics_description"), "figures": figures, "official_url_kind": "dataset_page"}
    total = v.get("total_penalties")
    record = {
        "record_id": f"{SOURCE_ID}:{nid}",
        "native_id": nid,
        "record_type": "violation_summary",
        "agency": AGENCY,
        "title": name,
        "summary": summary_text(v),
        "event_date": None,
        "resolved_date": None,
        "status": None,
        "amount_usd": float(total) if total is not None else None,
        "amount_kind": "penalty_total" if total is not None else None,
        "name_as_written": name,
        "addr_state": state or None,
        "addr_city": city or None,
        "addr_postal": postal,
        "official_url": DATASET_URL,
        "extra_json": _records.compact_json(extra),
    }
    party = {"role": "respondent", "name": name, "norm": name_key(name), "street": v.get("street"),
             "city": city, "state": state, "postal": postal, "naics": v.get("naics_code"), "identifiers": {}}
    return record, [party], (raw_name, city, state, postal)


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"header": [], "columns_mapped": {}, "columns_unmapped": [], "columns_dropped_by_rule": [],
                  "columns_ignored": [], "columns_duplicate_alias": [], "canonical_missing": [], "rows_read": 0,
                  "rows_loaded": 0, "rows_skipped": {}, "duplicate_key_samples": [],
                  "names_numeric_prefix_removed": 0, "zip_zero_padded": 0, "naics_float_form": 0, "bad_values": {},
                  "state_other_shape": {}, "rows_with_replacement_chars": 0, "short_rows": 0,
                  "amount_basis": "none"})
    return stats


def map_header(header: list[str], stats: dict) -> dict[str, int]:
    """canonical -> column index; fills the columns_* stats."""
    index: dict[str, int] = {}
    for i, h in enumerate(header):
        k = _key(h)
        if k in DROPPED:
            stats["columns_dropped_by_rule"].append(h)
        elif k in IGNORED:
            stats["columns_ignored"].append(h)
        elif k in ALIAS:
            canon = ALIAS[k]
            if canon in index:
                stats["columns_duplicate_alias"].append(h)
            else:
                index[canon] = i
                stats["columns_mapped"][canon] = h
        else:
            stats["columns_unmapped"].append(h)
    stats["canonical_missing"] = [c for c in COLUMNS if c not in index]
    stats["amount_basis"] = "total_penalties column" if "total_penalties" in index else "none (no total column)"
    return index


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load employer summary rows from paths["violations"]. Returns stats."""
    path = Path(paths["violations"])
    when = _now()
    stats = _new_stats()
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, [])
        stats["header"] = [h.strip() for h in header]
        index = map_header(header, stats)
        missing = [c for c in REQUIRED if c not in index]
        if missing:
            raise ValueError(f"{path.name}: required columns {missing} not found; header was {stats['header'][:40]}")
        try:
            _records.upsert_source(con, SOURCE)
            capture_id = _records.capture(con, SOURCE_ID, URL, path, when)
            live_before = _records.live_count(con, SOURCE_ID)
            seen: set[str] = set()
            for row in reader:
                if not row or (len(row) == 1 and not row[0].strip()):
                    continue
                if limit is not None and stats["rows_read"] >= limit:
                    break
                stats["rows_read"] += 1
                if len(row) < len(header):
                    stats["short_rows"] += 1
                if any("�" in cell for cell in row):
                    stats["rows_with_replacement_chars"] += 1
                values = {canon: parse_value(COLUMNS[canon][0], row[i] if i < len(row) else "", stats, canon)
                          for canon, i in index.items()}
                built = build_row(values, stats)
                if built is None:
                    continue
                record, parties, key = built
                if record["native_id"] in seen:
                    stats["rows_skipped"]["duplicate_key"] = stats["rows_skipped"].get("duplicate_key", 0) + 1
                    if len(stats["duplicate_key_samples"]) < 5:
                        stats["duplicate_key_samples"].append(" | ".join(str(x or "") for x in key))
                    continue
                seen.add(record["native_id"])
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["rows_loaded"] += 1
                if stats["rows_loaded"] % COMMIT_EVERY == 0:
                    con.commit()
            if limit is None:
                _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
            _records.finish(con, SOURCE_ID, when, stats)
            con.commit()
        except BaseException:
            con.rollback()
            raise
    stats["capture_id"] = capture_id
    return stats
