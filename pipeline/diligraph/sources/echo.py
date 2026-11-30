"""EPA ECHO federal civil enforcement cases (ICIS FE&C "case_downloads.zip").

One `record` per row of CASE_ENFORCEMENTS.csv (one enforcement case, keyed by
ACTIVITY_ID), with defendants and facilities as `record_party` rows.

Reading
    Members are read straight from the zip by file name (any folder, any case), as a
    stream through zipfile + csv. Text is decoded as UTF-8 with replacement; rows that
    needed a replacement character are counted per member in the stats. CASE_ENFORCEMENTS
    and CASE_DEFENDANTS are required; every other member is optional and its absence is
    reported in ``stats["members_missing"]``.

Memory
    CASE_ENFORCEMENTS (about 95 MB, 137k rows) is streamed row by row and never held.
    The child files used here (defendants, facilities, penalties, conclusions, milestones,
    law sections, violations, enforcement types, programs, regional dockets; each under
    50 MB on disk) are each grouped in memory by ACTIVITY_ID, keeping only the columns this
    module uses, with repeated strings interned. Peak memory is therefore the sum of those
    groupings (estimated at a few hundred MB for the full download; not measured). With
    ``limit`` set, the first ``limit`` case ids are read first and child rows for other
    cases are dropped as they are read.

Field rules
    title          CASE_NAME (falls back to ACTIVITY_NAME, which is space padded).
    summary        ENF_SUMMARY_TEXT with line endings normalised to "\\n", runs of spaces
                   collapsed and each line trimmed. Never filled from anything else.
    status         ACTIVITY_STATUS_DESC verbatim (outer whitespace trimmed).
    agency         "EPA". The raw LEAD value is kept in extra_json["lead"], with
                   extra_json["epa_led"] true when LEAD is "EPA", false when it is another
                   non-blank value, absent when blank.
    event_date     first of: earliest milestone among initiation milestones
                   (RHQ referred to HQ, DOJ referred to DOJ, CPOA complaint filed / proposed
                   order, CMF complaint filed with court); earliest conclusion
                   SETTLEMENT_LODGED_DATE; resolved_date; ACTIVITY_STATUS_DATE.
    resolved_date  first of: latest conclusion SETTLEMENT_ENTERED_DATE; earliest milestone
                   among final milestones (FOE final order entered, CAFO final order issued,
                   CONCJ concluded); ACTIVITY_STATUS_DATE when ACTIVITY_STATUS_CODE is CLS
                   (closed) or FOI (final order issued); otherwise NULL.
                   Which rule fired is kept in extra_json["event_date_basis"] and
                   ["resolved_date_basis"]. Source dates are MM/DD/YYYY; stored ISO.
    amount_usd     federal penalty assessed, first of: CASE_PENALTIES.FED_PENALTY (explicitly
                   federal, one row per case); sum of CASE_ENFORCEMENT_CONCLUSIONS
                   .FED_PENALTY_ASSESSED_AMT; CASE_ENFORCEMENTS.TOTAL_PENALTY_ASSESSED_AMT
                   (blank on most post-2007 cases even when the outcome is "Final Order With
                   Penalty", which is why it is the last resort). A zero or blank result
                   stores NULL (CASE_PENALTIES writes 0 where the conclusions are blank, so
                   0 cannot be told from "not recorded"). amount_kind is "penalty" when
                   amount_usd is set. All other dollar figures go to extra_json["dollars"].
    conclusions    extra_json["conclusions"]: one item per CASE_ENFORCEMENT_CONCLUSIONS row (capped), with
                   "id" = ENF_CONCLUSION_ID when the download has it (optional column). One settlement
                   filed under several case numbers may carry one conclusion id on each case; the
                   number of ids seen on 2+ cases is ``stats["conclusion_ids_on_several_cases"]`` (with
                   examples). The export counts such cases once (``export.same_matter_groups``).
    official_url   https://echo.epa.gov/enforcement-case-report?id=<CASE_NUMBER>
                   (pattern assumed, not confirmed from the downloaded material).

Parties
    party_seq 0 is the primary defendant and repeats record.name_as_written. Defendant
    rows are de-duplicated on the trimmed name (flags OR-ed) and ordered by:
      1. name_key equals the case name's key (a trailing "ET AL" removed), then
         the case name's key starts with the defendant's key (whole words);
      2. NAMED_IN_SETTLEMENT_FLAG = Y first; 3. NAMED_IN_COMPLAINT_FLAG = Y first;
      4. name_norm; 5. the name as written.
    Flags are kept in identifiers_json as {"named_in_complaint": .., "named_in_settlement": ..}.
    Facilities follow (role "facility"), one per REGISTRY_ID (CASE_FACILITIES repeats a
    facility once per SIC/NAICS pair), ordered by REGISTRY_ID then name; facilities with
    no REGISTRY_ID are de-duplicated on name + address and come last. sic/naics are the
    lowest non-blank code (NAICS 999999 only when nothing else exists); every code is kept
    in extra_json["facility_codes"] when a facility has more than one. When a case has no
    defendant rows, party 0 is the case name with role "respondent" and
    extra_json["primary_from_case_name"] is true. Ordering never depends on file order,
    so a re-run assigns the same party_seq.

Idempotency
    Records are upserted. first_seen_at is kept; updated_at and capture_id change only when
    the record's content or its parties change. Parties are replaced in the same
    transaction as their record; record_match rows pointing at the old parties of that
    record are deleted then (counted as matches_cleared), because party_seq may now name
    a different party. After a full run (no limit), records of this source not in the file
    get withdrawn_at; a withdrawn record that reappears has withdrawn_at cleared.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .. import http
from ..normalize import name_key

SOURCE_ID = "epa_echo_cases"
URL = "https://echo.epa.gov/files/echodownloads/case_downloads.zip"
CASE_REPORT_URL = "https://echo.epa.gov/enforcement-case-report?id={}"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "EPA ECHO federal enforcement cases (ICIS FE&C)",
    "publisher": "U.S. Environmental Protection Agency",
    "home_url": "https://echo.epa.gov/tools/data-downloads",
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": ("EPA federal civil enforcement cases from ICIS (administrative and judicial), "
                      "with defendants, facilities, penalties and milestones."),
    "known_gaps": ("State-only enforcement and criminal cases are not in this file. Many recent cases "
                   "leave the summary penalty column blank. Party type (company, individual, "
                   "government) is not given by the source."),
}

REQUIRED = ("CASE_ENFORCEMENTS", "CASE_DEFENDANTS")
LIST_CAP = 25
PARTY_CAP = 1000
COMMIT_EVERY = 2000

INITIATION_MILESTONES = ("RHQ", "DOJ", "CPOA", "CMF")
FINAL_MILESTONES = ("FOE", "CAFO", "CONCJ")
RESOLVED_STATUS_CODES = ("CLS", "FOI")

# Child members: name -> columns kept (ACTIVITY_ID is always the key).
CHILDREN = {
    "CASE_DEFENDANTS": ("DEFENDANT_NAME", "NAMED_IN_COMPLAINT_FLAG", "NAMED_IN_SETTLEMENT_FLAG"),
    "CASE_FACILITIES": ("REGISTRY_ID", "FACILITY_NAME", "LOCATION_ADDRESS", "CITY", "STATE_CODE", "ZIP",
                        "PRIMARY_SIC_CODE", "PRIMARY_NAICS_CODE"),
    "CASE_PENALTIES": ("FED_PENALTY", "ST_LCL_PENALTY", "TOTAL_SEP", "COMPLIANCE_ACTION_COST",
                       "FEDERAL_COST_RECOVERY_AMT", "STATE_LOCAL_COST_RECOVERY_AMT", "PENALTY_COLLECTED_AMT"),
    "CASE_ENFORCEMENT_CONCLUSIONS": ("ENF_CONCLUSION_NMBR", "ENF_CONCLUSION_ACTION_CODE", "ENF_CONCLUSION_NAME",
                                     "SETTLEMENT_LODGED_DATE", "SETTLEMENT_ENTERED_DATE", "SETTLEMENT_FY",
                                     "PRIMARY_LAW", "FED_PENALTY_ASSESSED_AMT", "STATE_LOCAL_PENALTY_AMT",
                                     "SEP_AMT", "COMPLIANCE_ACTION_COST", "COST_RECOVERY_AWARDED_AMT",
                                     "ENF_CONCLUSION_ID"),
    "CASE_MILESTONES": ("SUB_ACTIVITY_TYPE_CODE", "SUB_ACTIVITY_TYPE_DESC", "ACTUAL_DATE"),
    "CASE_LAW_SECTIONS": ("RANK_ORDER", "STATUTE_CODE", "LAW_SECTION_CODE", "LAW_SECTION_DESC"),
    "CASE_VIOLATIONS": ("RANK_ORDER", "VIOLATION_TYPE_CODE", "VIOLATION_TYPE_DESC"),
    "CASE_ENFORCEMENT_TYPE": ("ENF_TYPE_CODE", "ENF_TYPE_DESC"),
    "CASE_PROGRAMS": ("PROGRAM_CODE", "PROGRAM_DESC"),
    "CASE_REGIONAL_DOCKETS": ("REGIONAL_DOCKET_NMBR",),
}
CASE_COLUMNS = ("ACTIVITY_ID", "CASE_NUMBER", "CASE_NAME")
# Child columns read when present and left blank when a download lacks them (the member is still read).
OPTIONAL_COLUMNS = {"CASE_ENFORCEMENT_CONCLUSIONS": ("ENF_CONCLUSION_ID",)}
SHARED_CONCLUSION_EXAMPLES = 15

# Obvious government markers only; nothing is inferred for individuals.
_GOV_MARKERS = [
    ("city_town_county_of", re.compile(r"\b(?:CITY|TOWN|VILLAGE|COUNTY|BOROUGH|TOWNSHIP|COMMONWEALTH|STATE) OF\b")),
    ("department_of", re.compile(r"\b(?:DEPARTMENT|DEPT\.?) OF\b")),
    ("school_district", re.compile(r"\bSCHOOL DISTRICT\b")),
    ("district_of_columbia", re.compile(r"\bDISTRICT OF COLUMBIA\b")),
    ("us_military", re.compile(r"\bU\.?S\.? (?:ARMY|NAVY|AIR FORCE|MARINE CORPS)\b")),
    ("united_states", re.compile(r"\bUNITED STATES\b")),
]
_ET_AL = re.compile(r",?\s*\bET\.?\s*AL\.?\s*$", re.I)
_OWNERSHIP = re.compile(r"\bOWNERSHIP:\s+([A-Z]+)")
_SPACES = re.compile(r"[ \t]+")

csv.field_size_limit(min(sys.maxsize, 1 << 30))


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    dest = Path(tmp_dir) / "case_downloads.zip"
    http.download(URL, dest, timeout=300)
    return {"cases": dest}


# ---------------------------------------------------------------- parsing helpers

def parse_date(value: str | None) -> str | None:
    """'05/14/1990' -> '1990-05-14'. Also accepts ISO and a trailing time. Bad -> None."""
    value = (value or "").strip()
    if not value:
        return None
    value = value.split(" ")[0].split("T")[0]
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_amount(value: str | None) -> float | None:
    value = (value or "").strip().replace(",", "").replace("$", "")
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def clean_text(value: str | None) -> str | None:
    if not value:
        return None
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_SPACES.sub(" ", line).strip() for line in text.split("\n")]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out or None


def _num(value: float | None):
    if value is None:
        return None
    return int(value) if float(value).is_integer() else value


def _compact(obj):
    """Drop None, empty strings, empty lists and dicts, recursively."""
    if isinstance(obj, dict):
        out = {k: _compact(v) for k, v in obj.items()}
        return {k: v for k, v in out.items() if v not in (None, "", [], {})}
    if isinstance(obj, list):
        return [_compact(v) for v in obj]
    return obj


def _capped(items: list, key: str, extra: dict) -> None:
    if len(items) > LIST_CAP:
        extra[key + "_total"] = len(items)
        items = items[:LIST_CAP]
    extra[key] = items


# ---------------------------------------------------------------- zip reading

class _Archive:
    def __init__(self, path: Path, stats: dict):
        self.zip = zipfile.ZipFile(path)
        self.stats = stats
        self.members = {}
        for info in self.zip.infolist():
            stem = Path(info.filename).name
            if stem.lower().endswith(".csv"):
                self.members.setdefault(stem[:-4].upper(), info)

    def close(self):
        self.zip.close()

    def rows(self, member: str, needed: tuple[str, ...]):
        """Yield (row_dict) for a member; None if absent or lacking needed columns."""
        info = self.members.get(member)
        if info is None:
            return None
        handle = self.zip.open(info)
        text = io.TextIOWrapper(handle, encoding="utf-8-sig", errors="replace", newline="")
        reader = csv.reader(text)
        header = [h.strip().upper() for h in next(reader, [])]
        missing = [c for c in needed if c not in header]
        if missing:
            text.close()
            self.stats["member_problems"][member] = f"missing columns {missing}"
            return None
        index = {name: i for i, name in enumerate(header)}
        return self._iter(member, reader, index, text)

    def _iter(self, member, reader, index, text):
        width = len(index)
        bad = 0
        try:
            for row in reader:
                if not row or (len(row) == 1 and not row[0].strip()):
                    continue
                if any("�" in cell for cell in row):
                    bad += 1
                if len(row) < width:
                    row = row + [""] * (width - len(row))
                yield index, row
        finally:
            if bad:
                self.stats["rows_with_replacement_chars"][member] = bad
            text.close()


def _group_children(archive: _Archive, stats: dict, only: set[str] | None) -> dict[str, dict]:
    groups: dict[str, dict] = {}
    for member, cols in CHILDREN.items():
        optional = OPTIONAL_COLUMNS.get(member, ())
        rows = archive.rows(member, ("ACTIVITY_ID",) + tuple(c for c in cols if c not in optional))
        if rows is None:
            if member not in archive.members:  # else: recorded in member_problems
                stats["members_missing"].append(member)
            if member in REQUIRED:
                raise ValueError(f"{member}.csv is required but "
                                 f"{stats['member_problems'].get(member, 'missing from the zip')}")
            groups[member] = {}
            continue
        by_id: dict[str, list] = {}
        n = 0
        for index, row in rows:
            aid = row[index["ACTIVITY_ID"]].strip()
            if not aid:
                stats["child_rows_skipped"][member] = stats["child_rows_skipped"].get(member, 0) + 1
                continue
            if only is not None and aid not in only:
                continue
            n += 1
            by_id.setdefault(sys.intern(aid), []).append(
                tuple(sys.intern(row[index[c]].strip()) if c in index else "" for c in cols))
        groups[member] = by_id
        stats["child_rows_read"][member] = n
    return groups


# ---------------------------------------------------------------- building one case

def _flag(value: str) -> str:
    return (value or "").strip().upper()


def _case_key(case_name: str) -> str:
    return name_key(_ET_AL.sub("", case_name or ""))


def _defendants(rows: list, case_name: str) -> list[dict]:
    merged: dict[str, dict] = {}
    for name, complaint, settlement in rows:
        name = _SPACES.sub(" ", name).strip()
        if not name:
            continue
        entry = merged.setdefault(name, {"name": name, "complaint": "", "settlement": ""})
        for key, value in (("complaint", _flag(complaint)), ("settlement", _flag(settlement))):
            if value == "Y" or not entry[key]:
                entry[key] = value or entry[key]
    ckey = _case_key(case_name)
    out = []
    for entry in merged.values():
        norm = name_key(entry["name"])
        if norm and norm == ckey:
            match = 0
        elif norm and ckey.startswith(norm + " "):
            match = 1
        else:
            match = 2
        entry["norm"] = norm
        entry["rank"] = (match, entry["settlement"] != "Y", entry["complaint"] != "Y", norm, entry["name"])
        out.append(entry)
    out.sort(key=lambda e: e["rank"])
    return out


def _pick_code(codes: set[str], placeholder: str) -> str | None:
    real = sorted(c for c in codes if c and c != placeholder)
    if real:
        return real[0]
    return placeholder if placeholder in codes else None


def _facilities(rows: list) -> list[dict]:
    merged: dict[tuple, dict] = {}
    for frs, name, street, city, state, postal, sic, naics in rows:
        name = _SPACES.sub(" ", name).strip()
        key = ("0", frs) if frs else ("1", name.upper(), street.upper(), city.upper(), state.upper(), postal)
        entry = merged.get(key)
        if entry is None:
            entry = merged[key] = {"frs": frs, "name": name, "street": street, "city": city, "state": state,
                                   "postal": postal, "sic": set(), "naics": set(), "key": key}
        else:
            # keep a deterministic representative: lowest (name, street) seen
            if (name, street) < (entry["name"], entry["street"]):
                entry.update(name=name, street=street, city=city, state=state, postal=postal)
        if sic:
            entry["sic"].add(sic)
        if naics:
            entry["naics"].add(naics)
    out = sorted(merged.values(), key=lambda e: (e["key"], e["name"]))
    for entry in out:
        entry["sic_one"] = _pick_code(entry["sic"], "9999")
        entry["naics_one"] = _pick_code(entry["naics"], "999999")
        if not entry["name"]:
            entry["name"] = entry["frs"] or ""
    return [e for e in out if e["name"]]


def _sorted_unique(values) -> list:
    seen, out = set(), []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _rank(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1 << 30


def build_case(index: dict, row: list, groups: dict, stats: dict) -> tuple[dict, list[dict]] | None:
    """Return (record fields, parties) for one CASE_ENFORCEMENTS row, or None to skip."""
    def col(name: str) -> str:
        i = index.get(name)
        return row[i].strip() if i is not None and i < len(row) else ""

    aid = col("ACTIVITY_ID")
    case_number = col("CASE_NUMBER")
    case_name = _SPACES.sub(" ", col("CASE_NAME")) or _SPACES.sub(" ", col("ACTIVITY_NAME"))
    if not case_number:
        stats["rows_skipped"]["no_case_number"] = stats["rows_skipped"].get("no_case_number", 0) + 1
        return None

    def kids(member):
        return groups.get(member, {}).get(aid, [])

    def date(value):
        if not value:
            return None
        parsed = parse_date(value)
        if parsed is None:
            stats["bad_dates"] += 1
        return parsed

    extra: dict = {
        "case_number": case_number,
        "doj_docket": col("DOJ_DOCKET_NMBR"),
        "region": col("REGION_CODE"),
        "state_code": col("STATE_CODE"),
        "fiscal_year": col("FISCAL_YEAR"),
        "activity_type": col("ACTIVITY_TYPE_DESC"),
        "activity_type_code": col("ACTIVITY_TYPE_CODE"),
        "status_code": col("ACTIVITY_STATUS_CODE"),
        "status_date": date(col("ACTIVITY_STATUS_DATE")),
        "case_status_date": date(col("CASE_STATUS_DATE")),
        "outcome": col("ENF_OUTCOME_DESC"),
        "outcome_code": col("ENF_OUTCOME_CODE"),
        "hq_division": col("HQ_DIVISION"),
        "branch": col("BRANCH"),
        "voluntary_disclosure": col("VOLUNTARY_SELF_DISCLOSURE_FLAG"),
        "multimedia": col("MULTIMEDIA_FLAG"),
        "lead": col("LEAD"),
    }
    lead = col("LEAD").upper()
    if lead:
        extra["epa_led"] = lead == "EPA"

    regional = _sorted_unique(r[0] for r in kids("CASE_REGIONAL_DOCKETS"))
    _capped(regional, "regional_dockets", extra)

    laws = sorted(kids("CASE_LAW_SECTIONS"), key=lambda r: (_rank(r[0]), r[1], r[2]))
    extra["statutes"] = sorted({r[1] for r in laws if r[1]})
    law_list = _sorted_unique(f"{r[1]} {r[2]}".strip() + (f": {r[3]}" if r[3] else "") for r in laws)
    _capped(law_list, "law_sections", extra)

    viols = sorted(kids("CASE_VIOLATIONS"), key=lambda r: (_rank(r[0]), r[1]))
    _capped(_sorted_unique(r[2] or r[1] for r in viols), "violation_types", extra)
    _capped(sorted({r[1] or r[0] for r in kids("CASE_ENFORCEMENT_TYPE") if r[1] or r[0]}), "enforcement_types", extra)
    _capped(sorted({r[1] or r[0] for r in kids("CASE_PROGRAMS") if r[1] or r[0]}), "programs", extra)

    # ---- dollars
    summary_pen = parse_amount(col("TOTAL_PENALTY_ASSESSED_AMT"))
    dollars = {
        "summary_total_penalty_assessed": _num(summary_pen),
        "summary_total_cost_recovery": _num(parse_amount(col("TOTAL_COST_RECOVERY_AMT"))),
        "summary_total_compliance_action": _num(parse_amount(col("TOTAL_COMP_ACTION_AMT"))),
    }
    pen_rows = kids("CASE_PENALTIES")
    fed_from_penalties = None
    if pen_rows:
        p = pen_rows[0]
        fed_from_penalties = parse_amount(p[0])
        dollars.update({
            "fed_penalty": _num(fed_from_penalties),
            "state_local_penalty": _num(parse_amount(p[1])),
            "sep": _num(parse_amount(p[2])),
            "compliance_action_cost": _num(parse_amount(p[3])),
            "federal_cost_recovery": _num(parse_amount(p[4])),
            "state_local_cost_recovery": _num(parse_amount(p[5])),
            "penalty_collected": _num(parse_amount(p[6])),
        })
        if len(pen_rows) > 1:
            stats["cases_with_several_penalty_rows"] += 1

    conclusions = sorted(kids("CASE_ENFORCEMENT_CONCLUSIONS"), key=lambda r: (_rank(r[0]), r[2], r[4]))
    concl_fed = [parse_amount(r[7]) for r in conclusions]
    concl_fed_sum = sum(v for v in concl_fed if v is not None) if any(v is not None for v in concl_fed) else None
    concl_list = [{
        "n": r[0], "action": r[1], "name": r[2], "lodged": date(r[3]), "entered": date(r[4]), "fy": r[5],
        "law": r[6], "fed_penalty": _num(parse_amount(r[7])), "state_local_penalty": _num(parse_amount(r[8])),
        "sep": _num(parse_amount(r[9])), "compliance_action_cost": _num(parse_amount(r[10])),
        "cost_recovery": _num(parse_amount(r[11])), **({"id": r[12]} if r[12] else {}),
    } for r in conclusions]
    shared = stats.setdefault("_conclusion_cases", {})
    for r in conclusions:
        if r[12]:
            shared.setdefault(r[12], set()).add(case_number)
    _capped(concl_list, "conclusions", extra)
    dollars["conclusions_fed_penalty_sum"] = _num(concl_fed_sum)
    extra["dollars"] = dollars

    if fed_from_penalties is not None and fed_from_penalties > 0:
        amount, basis = fed_from_penalties, "case_penalties.fed_penalty"
    elif concl_fed_sum is not None and concl_fed_sum > 0:
        amount, basis = concl_fed_sum, "conclusions.fed_penalty_assessed_amt"
    elif summary_pen is not None and summary_pen > 0:
        amount, basis = summary_pen, "case_enforcements.total_penalty_assessed_amt"
    else:
        amount, basis = None, "none"
    extra["penalty_basis"] = basis
    stats["penalty_basis"][basis] = stats["penalty_basis"].get(basis, 0) + 1
    if amount is not None and summary_pen is not None and summary_pen > 0 and summary_pen != amount:
        stats["penalty_summary_disagrees"] += 1
        extra["penalty_summary_disagrees"] = True

    # ---- dates
    milestones: dict[str, list[str]] = {}
    for code, _desc, when in kids("CASE_MILESTONES"):
        parsed = date(when)
        if parsed:
            milestones.setdefault(code, []).append(parsed)
    entered = [c["entered"] for c in concl_list if c.get("entered")]
    lodged = [c["lodged"] for c in concl_list if c.get("lodged")]
    finals = [(min(milestones[c]), c) for c in FINAL_MILESTONES if c in milestones]
    status_date = extra["status_date"]
    if entered:
        resolved, rbasis = max(entered), "conclusion.settlement_entered_date"
    elif finals:
        resolved, code = min(finals)
        rbasis = f"milestone.{code}"
    elif status_date and col("ACTIVITY_STATUS_CODE").upper() in RESOLVED_STATUS_CODES:
        resolved, rbasis = status_date, "activity_status_date"
    else:
        resolved, rbasis = None, "none"
    starts = [(min(milestones[c]), c) for c in INITIATION_MILESTONES if c in milestones]
    if starts:
        event, code = min(starts)
        ebasis = f"milestone.{code}"
    elif lodged:
        event, ebasis = min(lodged), "conclusion.settlement_lodged_date"
    elif resolved:
        event, ebasis = resolved, "resolved_date"
    elif status_date:
        event, ebasis = status_date, "activity_status_date"
    else:
        event, ebasis = None, "none"
    extra["event_date_basis"] = ebasis
    extra["resolved_date_basis"] = rbasis
    ms = sorted((d, c) for c, ds in milestones.items() for d in ds)
    _capped([f"{d} {c}" for d, c in ms], "milestones", extra)

    # ---- parties
    defendants = _defendants(kids("CASE_DEFENDANTS"), case_name)
    facilities = _facilities(kids("CASE_FACILITIES"))
    parties: list[dict] = []
    for d in defendants:
        parties.append({"role": "defendant", "name": d["name"], "norm": d["norm"],
                        "identifiers": {"named_in_complaint": d["complaint"], "named_in_settlement": d["settlement"]}})
    if not defendants:
        if not case_name:
            stats["rows_skipped"]["no_name"] = stats["rows_skipped"].get("no_name", 0) + 1
            return None
        stats["cases_without_defendants"] += 1
        extra["primary_from_case_name"] = True
        parties.append({"role": "respondent", "name": case_name, "norm": name_key(case_name), "identifiers": {}})
    codes = {}
    for f in facilities:
        parties.append({"role": "facility", "name": f["name"], "norm": name_key(f["name"]),
                        "street": f["street"], "city": f["city"], "state": f["state"], "postal": f["postal"],
                        "sic": f["sic_one"], "naics": f["naics_one"],
                        "identifiers": {"frs": f["frs"]} if f["frs"] else {}})
        if len(f["sic"]) > 1 or len(f["naics"]) > 1:
            codes[f["frs"] or f["name"]] = {"sic": sorted(f["sic"]), "naics": sorted(f["naics"])}
    if codes:
        extra["facility_codes"] = dict(list(sorted(codes.items()))[:LIST_CAP])
    if len(parties) > PARTY_CAP:
        stats["parties_truncated"] += len(parties) - PARTY_CAP
        extra["parties_total"] = len(parties)
        parties = parties[:PARTY_CAP]
    extra["defendant_count"] = len(defendants)
    extra["facility_count"] = len(facilities)

    # ---- party-kind signals (source fields and obvious name markers only)
    signals = []
    if col("HQ_DIVISION").upper() == "FFE":
        signals.append("hq_division=FFE")
    for f in facilities:
        if any(n.startswith("92") for n in f["naics"]):
            signals.append("facility_naics_92")
            break
    primary_name = parties[0]["name"]
    upper_names = {case_name.upper(), primary_name.upper()}
    for label, pattern in _GOV_MARKERS:
        if any(pattern.search(n) for n in upper_names):
            signals.append("name:" + label)
    summary = clean_text(col("ENF_SUMMARY_TEXT"))
    if summary:
        own = _OWNERSHIP.search(summary.upper())
        if own:
            extra["summary_ownership"] = own.group(1)
    if signals:
        extra["party_kind_signals"] = signals
        extra["party_kind"] = "federal_facility" if "hq_division=FFE" in signals else "government"

    single = facilities[0] if len(facilities) == 1 else None
    record = {
        "record_id": f"{SOURCE_ID}:{aid}",
        "native_id": aid,
        "record_type": "enforcement",
        "agency": "EPA",
        "title": case_name or None,
        "summary": summary,
        "event_date": event,
        "resolved_date": resolved,
        "status": col("ACTIVITY_STATUS_DESC") or None,
        "amount_usd": float(amount) if amount is not None else None,
        "amount_kind": "penalty" if amount is not None else None,
        "name_as_written": primary_name,
        "addr_state": (single["state"] or None) if single else None,
        "addr_city": (single["city"] or None) if single else None,
        "addr_postal": (single["postal"] or None) if single else None,
        "official_url": CASE_REPORT_URL.format(quote(case_number, safe="-")),
        "extra_json": json.dumps(_compact(extra), sort_keys=True, separators=(",", ":"), ensure_ascii=False),
    }
    return record, parties


# ---------------------------------------------------------------- database writes

CONTENT_COLS = ("record_type", "agency", "title", "summary", "event_date", "resolved_date", "status",
                "amount_usd", "amount_kind", "name_as_written", "addr_state", "addr_city", "addr_postal",
                "official_url", "extra_json")
PARTY_COLS = ("party_seq", "role", "name_as_written", "name_norm", "addr_street", "addr_city", "addr_state",
              "addr_postal", "sic", "naics", "identifiers_json")


def _party_rows(record_id: str, parties: list[dict]) -> list[tuple]:
    rows = []
    for seq, p in enumerate(parties):
        ident = json.dumps(p["identifiers"], sort_keys=True, separators=(",", ":")) if p["identifiers"] else None
        rows.append((seq, p["role"], p["name"], p["norm"], p.get("street") or None, p.get("city") or None,
                     p.get("state") or None, p.get("postal") or None, p.get("sic") or None,
                     p.get("naics") or None, ident))
    return rows


def _upsert_source(con, now: str) -> None:
    cols = ("source_id", "name", "publisher", "home_url", "licence", "access", "refresh_cadence",
            "coverage_note", "known_gaps")
    con.execute(
        f"INSERT INTO source ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
        "ON CONFLICT(source_id) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in cols[1:]),
        tuple(SOURCE[c] for c in cols))


def _capture(con, path: Path, now: str) -> int:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    sha = digest.hexdigest()
    con.execute("INSERT OR IGNORE INTO capture (source_id, url, sha256, fetched_at, bytes) VALUES (?,?,?,?,?)",
                (SOURCE_ID, URL, sha, now, size))
    return con.execute("SELECT capture_id FROM capture WHERE url=? AND sha256=?", (URL, sha)).fetchone()[0]


def _write(con, record: dict, parties: list[dict], capture_id: int, now: str, stats: dict) -> None:
    rid = record["record_id"]
    new_content = tuple(record[c] for c in CONTENT_COLS)
    new_parties = _party_rows(rid, parties)
    old = con.execute(f"SELECT {','.join(CONTENT_COLS)}, withdrawn_at FROM record WHERE record_id=?",
                      (rid,)).fetchone()
    if old is None:
        cols = ("record_id", "source_id", "native_id") + CONTENT_COLS + ("capture_id", "first_seen_at", "updated_at")
        con.execute(f"INSERT INTO record ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    (rid, SOURCE_ID, record["native_id"]) + new_content + (capture_id, now, now))
        con.executemany(f"INSERT INTO record_party (record_id,{','.join(PARTY_COLS)}) "
                        f"VALUES (?,{','.join('?' * len(PARTY_COLS))})", [(rid,) + p for p in new_parties])
        stats["records_inserted"] += 1
        return
    old_parties = [tuple(r) for r in con.execute(
        f"SELECT {','.join(PARTY_COLS)} FROM record_party WHERE record_id=? ORDER BY party_seq", (rid,))]
    content_same = tuple(old)[:len(CONTENT_COLS)] == new_content
    parties_same = old_parties == new_parties
    was_withdrawn = old[len(CONTENT_COLS)] is not None
    if content_same and parties_same and not was_withdrawn:
        stats["records_unchanged"] += 1
        return
    con.execute(f"UPDATE record SET {','.join(c + '=?' for c in CONTENT_COLS)}, capture_id=?, updated_at=?, "
                "withdrawn_at=NULL WHERE record_id=?", new_content + (capture_id, now, rid))
    if not parties_same:
        cur = con.execute("DELETE FROM record_match WHERE record_id=?", (rid,))
        stats["matches_cleared"] += max(cur.rowcount, 0)
        con.execute("DELETE FROM record_party WHERE record_id=?", (rid,))
        con.executemany(f"INSERT INTO record_party (record_id,{','.join(PARTY_COLS)}) "
                        f"VALUES (?,{','.join('?' * len(PARTY_COLS))})", [(rid,) + p for p in new_parties])
    stats["records_updated"] += 1
    if was_withdrawn:
        stats["records_restored"] += 1


# ---------------------------------------------------------------- load

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load cases from paths["cases"] (the case_downloads.zip). Returns stats."""
    path = Path(paths["cases"])
    now = _now()
    stats: dict = {
        "records_inserted": 0, "records_updated": 0, "records_unchanged": 0, "records_withdrawn": 0,
        "records_restored": 0, "parties_by_role": {}, "cases_without_defendants": 0,
        "rows_skipped": {}, "child_rows_read": {}, "child_rows_skipped": {}, "child_rows_orphaned": {},
        "members_missing": [], "member_problems": {}, "rows_with_replacement_chars": {},
        "penalty_basis": {}, "penalty_summary_disagrees": 0, "cases_with_several_penalty_rows": 0,
        "bad_dates": 0, "parties_truncated": 0, "matches_cleared": 0,
    }
    archive = _Archive(path, stats)
    try:
        for member in REQUIRED:
            if member not in archive.members:
                raise ValueError(f"{member}.csv is required but missing from {path.name}")
        only = None
        if limit is not None:
            first = archive.rows("CASE_ENFORCEMENTS", CASE_COLUMNS)
            if first is None:
                raise ValueError(f"CASE_ENFORCEMENTS.csv is required but {stats['member_problems'].get('CASE_ENFORCEMENTS')}")
            only = set()
            for index, row in first:
                if len(only) >= limit:
                    break
                aid = row[index["ACTIVITY_ID"]].strip()
                if aid:
                    only.add(aid)
            first.close()
        groups = _group_children(archive, stats, only)

        _upsert_source(con, now)
        capture_id = _capture(con, path, now)
        con.commit()

        rows = archive.rows("CASE_ENFORCEMENTS", CASE_COLUMNS)
        if rows is None:
            raise ValueError(f"CASE_ENFORCEMENTS.csv is required but {stats['member_problems'].get('CASE_ENFORCEMENTS')}")
        seen: set[str] = set()
        processed = 0
        for index, row in rows:
            if limit is not None and processed >= limit:
                break
            aid = row[index["ACTIVITY_ID"]].strip()
            if not aid:
                stats["rows_skipped"]["no_activity_id"] = stats["rows_skipped"].get("no_activity_id", 0) + 1
                continue
            if aid in seen:
                stats["rows_skipped"]["duplicate_activity_id"] = stats["rows_skipped"].get("duplicate_activity_id", 0) + 1
                continue
            seen.add(aid)
            processed += 1
            built = build_case(index, row, groups, stats)
            if built is None:
                continue
            record, parties = built
            for p in parties:
                stats["parties_by_role"][p["role"]] = stats["parties_by_role"].get(p["role"], 0) + 1
            _write(con, record, parties, capture_id, now, stats)
            if processed % COMMIT_EVERY == 0:
                con.commit()
        rows.close()

        for member, by_id in groups.items():
            orphans = sum(len(v) for k, v in by_id.items() if k not in seen)
            if orphans:
                stats["child_rows_orphaned"][member] = orphans

        if limit is None:
            live = [r[0] for r in con.execute(
                "SELECT native_id FROM record WHERE source_id=? AND withdrawn_at IS NULL", (SOURCE_ID,))]
            gone = [n for n in live if n not in seen]
            for i in range(0, len(gone), 500):
                chunk = gone[i:i + 500]
                con.execute(f"UPDATE record SET withdrawn_at=?, updated_at=? WHERE source_id=? AND native_id IN "
                            f"({','.join('?' * len(chunk))})", [now, now, SOURCE_ID] + chunk)
            stats["records_withdrawn"] = len(gone)

        changed = stats["records_inserted"] + stats["records_updated"] + stats["records_withdrawn"]
        con.execute("UPDATE source SET last_fetched_at=? WHERE source_id=?", (now, SOURCE_ID))
        if changed:
            con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (now, SOURCE_ID))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        archive.close()
    stats["capture_id"] = capture_id
    stats["parties_by_role"] = dict(sorted(stats["parties_by_role"].items()))
    # one settlement (enforcement conclusion) recorded under several case numbers: export counts such
    # cases once (export.same_matter); this shows how often the download itself says so
    shared = {k: v for k, v in stats.pop("_conclusion_cases", {}).items() if len(v) > 1}
    stats["conclusion_ids_on_several_cases"] = len(shared)
    stats["conclusion_ids_on_several_cases_examples"] = [
        {"conclusion_id": k, "cases": sorted(v)[:6]}
        for k, v in sorted(shared.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:SHARED_CONCLUSION_EXAMPLES]]
    return stats
