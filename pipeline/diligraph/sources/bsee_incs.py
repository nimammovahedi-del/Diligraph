"""BSEE incidents of noncompliance (INCs) issued to offshore oil and gas operators, one summary
per operator and year.

Source: the BSEE Data Center raw data file ``https://www.data.bsee.gov/Company/Files/INCSRawData.zip``
(linked as "Delimit" from the Incidents of Non-Compliance query page). The second-round sample
(first 600 KB of the zip) holds the member ``INCSRawData/mv_incs_by_oper.txt`` whole: comma
separated, quoted, CRLF, header ``"INC_DATE","REGION","BUS_ASC_CODE","BUS_ASC_NAME","WARNING_INCS",
"COMP_SHUTIN_INCS","FAC_SHUTIN_INCS"``, 52,555 rows (one per operator and issue date: "1/12/2022
10:23:40 AM","G","03035","Fieldwood Energy Offshore LLC","1","0","0"), 674 operators, 1948 to 2026
(nearly all from 1986), regions G (Gulf of America), P (Pacific), Y (Alaska). The other members
(inspections and facility shut-ins by region) are not read.

Why summaries
    The rows are counts by issue date, not single enforcement actions, and there are over 50,000 of
    them, so they are added up per operator (BUS_ASC_CODE, the BSEE company number) and calendar
    year: about 4,600 records. Each is a summary (record_type ``noncompliance_summary``), not one
    action: an INC is BSEE's written notice of a violation found at an inspection, and the
    enforcement it carries is in its type (a warning, a shut-in of a component, or a shut-in of
    the facility). Civil penalties are a separate BSEE programme and are not in this file.

What is stored
    native_id "<company number>-<year>"; title "Incidents of noncompliance <year>: <operator>
    (<n> INCs)"; event_date the latest issue date that year (the earliest is in extra_json);
    status NULL; amount NULL; summary "<w> warnings, <c> component shut-ins, <f> facility shut-ins
    on <d> dates"; official_url the Data Center's INC query page (the file has no per-INC page),
    extra_json ``official_url_kind`` 'query_page' plus the counts, regions and the company number.
    Party: the operator (role ``respondent``, identifier ``bsee_company_number``), when it passes
    ``operator_reason`` (in the full file: 4,622 operator-years, 4,601 kept; "The Estate of
    ...", "B. E. Quinn III" and names like "Kelly-Brock" are skipped as possible persons).

Withdrawal: a complete file is the whole list (``_records`` rules, under-half guard).
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path

from .. import http
from ..normalize import name_key
from . import _health, _notices, _records, _strictnames

SOURCE_ID = "bsee_incs"
AGENCY = "BSEE"
ZIP_URL = "https://www.data.bsee.gov/Company/Files/INCSRawData.zip"
QUERY_PAGE = "https://www.data.bsee.gov/Company/INCs/Default.aspx"
MEMBER = "mv_incs_by_oper.txt"
COLUMNS = ("INC_DATE", "REGION", "BUS_ASC_CODE", "BUS_ASC_NAME", "WARNING_INCS", "COMP_SHUTIN_INCS",
           "FAC_SHUTIN_INCS")
REGIONS = {"G": "Gulf of America", "P": "Pacific", "Y": "Alaska"}

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "BSEE incidents of noncompliance by offshore operator",
    "publisher": "Bureau of Safety and Environmental Enforcement (US Department of the Interior)",
    "home_url": QUERY_PAGE,
    "licence": "US federal government work (public domain)",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": ("Incidents of noncompliance (written notices of violations found at inspections of offshore oil "
                      "and gas facilities) issued to each operator, added up per calendar year since 1986: warnings, "
                      "component shut-ins and facility shut-ins. A summary row counts many notices together and is "
                      "not a single action."),
    "known_gaps": ("Counts per operator and year only: the file does not say which facility or regulation each notice "
                   "concerns, and rows link to BSEE's query page. Civil penalties paid by operators are a separate "
                   "BSEE list and are not loaded."),
}


class LayoutError(ValueError):
    """The INC file does not have the expected columns."""


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir) / SOURCE_ID
    tmp.mkdir(parents=True, exist_ok=True)
    dest = tmp / "INCSRawData.zip"
    http.download(ZIP_URL, dest, timeout=600)
    return {"zip": dest}


def _date(value: str) -> str | None:
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", value or "")
    return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else None


def _int(value: str) -> int:
    try:
        return int(float(value or 0))
    except ValueError:
        return 0


def iter_rows(path: Path):
    path = Path(path)
    if path.suffix.lower() == ".zip":
        zf = zipfile.ZipFile(path)
        names = [n for n in zf.namelist() if n.lower().endswith(MEMBER)]
        if not names:
            zf.close()
            raise LayoutError(f"{path.name}: no {MEMBER} in the zip")
        fh = io.TextIOWrapper(zf.open(names[0]), encoding="utf-8", errors="replace", newline="")
    else:
        zf, fh = None, open(path, encoding="utf-8", errors="replace", newline="")
    try:
        reader = csv.reader(fh)
        header = tuple(h.strip().upper() for h in next(reader, []))
        if header != COLUMNS:
            raise LayoutError(f"{MEMBER}: header {header} is not {COLUMNS}")
        for cells in reader:
            if len(cells) == len(COLUMNS):
                yield dict(zip(COLUMNS, (c.strip() for c in cells)))
    finally:
        fh.close()
        if zf is not None:
            zf.close()


def fold(rows, stats: dict) -> dict[str, dict]:
    groups: dict[str, dict] = {}
    for row in rows:
        stats["rows_read"] += 1
        when = _date(row["INC_DATE"])
        code = row["BUS_ASC_CODE"]
        if not when or not code:
            stats["rows_without_date_or_operator"] += 1
            continue
        key = f"{code}-{when[:4]}"
        g = groups.setdefault(key, {"code": code, "year": when[:4], "names": [], "regions": [], "dates": set(),
                                    "warnings": 0, "component_shutins": 0, "facility_shutins": 0,
                                    "first": when, "last": when})
        name = " ".join(row["BUS_ASC_NAME"].split())
        if name and name not in g["names"]:
            g["names"].append(name)
        region = REGIONS.get(row["REGION"], row["REGION"])
        if region and region not in g["regions"]:
            g["regions"].append(region)
        g["dates"].add(when)
        g["warnings"] += _int(row["WARNING_INCS"])
        g["component_shutins"] += _int(row["COMP_SHUTIN_INCS"])
        g["facility_shutins"] += _int(row["FAC_SHUTIN_INCS"])
        g["first"], g["last"] = min(g["first"], when), max(g["last"], when)
    return groups


def operator_reason(name: str) -> str | None:
    """None when the operator is kept: it passes ``_strictnames.org_reason`` (dotted forms such as
    "L.L.C." and roman numerals as in "Peregrine Oil & Gas II, LLC" are fine there), or it is a
    registered operator name that ``_health.registrant_reason`` accepts ("WesternGeco", "Nexen")
    and that is not personal, an estate or a public body."""
    strict = _strictnames.org_reason(name)
    if strict is None:
        return None
    if strict in ("government", "personal_capacity", "estate_or_trustee", "empty_name"):
        return strict
    return _health.registrant_reason(name)


def build(key: str, g: dict, stats: dict):
    name = g["names"][-1] if g["names"] else ""
    reason = operator_reason(name)
    if reason:
        if reason == "government":
            stats["government_skipped"] += 1
        else:
            stats["persons_skipped"] += 1
        _notices.bump(stats["names_rejected"], reason)
        ps = []
    else:
        ps = [{"role": "respondent", "name": name, "norm": name_key(name),
               "identifiers": {"bsee_company_number": g["code"]}}]
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    total = g["warnings"] + g["component_shutins"] + g["facility_shutins"]
    summary = (f"{g['warnings']} warnings, {g['component_shutins']} component shut-ins, "
               f"{g['facility_shutins']} facility shut-ins on {len(g['dates'])} dates")
    extra = {"year": g["year"], "bsee_company_number": g["code"], "warnings": g["warnings"],
             "component_shutins": g["component_shutins"], "facility_shutins": g["facility_shutins"],
             "issue_dates": len(g["dates"]), "first_issue_date": g["first"], "regions": g["regions"],
             "names_in_year": g["names"] if len(g["names"]) > 1 else None, "official_url_kind": "query_page"}
    rec = _notices.record(record_type="noncompliance_summary", agency=AGENCY,
                          title=f"Incidents of noncompliance {g['year']}: {name} ({total} INCs)", summary=summary,
                          event_date=g["last"], official_url=QUERY_PAGE, name_as_written=name, extra_json=extra)
    return key, rec, ps


def _now() -> str:
    return _records.now()


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    path = Path(paths["zip"])
    stats = _notices.new_stats(rows_read=0, rows_without_date_or_operator=0)
    groups = fold(iter_rows(path), stats)
    stats["operator_years"] = len(groups)
    if not groups:
        raise RuntimeError("BSEE INCs: no rows")
    return _notices.write_records(con, SOURCE, ZIP_URL, path, (build(k, g, stats) for k, g in groups.items()),
                                  stats, limit=limit, withdraw=True, when=_now())
