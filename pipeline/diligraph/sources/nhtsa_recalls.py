"""NHTSA vehicle and equipment safety recalls, from the FLAT_RCL bulk file.

One `record` (record_type 'recall') per NHTSA campaign number (e.g. "23V838000"), not per
vehicle row: the flat file has one row per make/model/model year (or equipment item) that a
campaign covers, and those rows are folded into one record. The party is the manufacturer
that filed the defect or noncompliance report (role 'manufacturer'). A recall is a safety
campaign usually started by the manufacturer; it is not a penalty.

The source
    ``FLAT_URL`` (https://static.nhtsa.gov/odi/ffdd/rcl/FLAT_RCL_POST_2010.zip): a zip holding
    one tab-delimited text file, ``FLAT_RCL_POST_2010.txt``, no header row, CRLF line ends,
    29 fields per row (``COLUMNS``). The sample (first 400 KB of the zip, decoded with raw
    deflate) held 4,284 complete rows, all with 29 fields, campaigns from 2010 on. The column
    NAMES are NHTSA's documented RCL layout (RCL.txt); the sample's values agree with them
    (CAMPNO "10V484000", MFGNAME "CARRIAGE, INC", RCDATE "20101014", DO_NOT_DRIVE "No"), but
    the names themselves are not in the file. ``load`` stops with ``LayoutError`` when the
    first row does not have 29 fields, or when more than ``MAX_BAD_ROWS_SHARE`` of rows differ.

Field rules
    native_id     CAMPNO. title "<MFGNAME> recall <CAMPNO>: <COMPNAME of the first row>".
    summary       DESC_DEFECT of the first row (NHTSA's defect summary).
    event_date    RCDATE (report received date). status NULL. amount_usd NULL.
    official_url  ``https://api.nhtsa.gov/recalls/campaignNumber?campaignNumber=<CAMPNO>``
                  (the per-campaign API, sampled as nhtsa_recalls_campaign.json);
                  extra_json["official_url_kind"] = "api_query". extra_json["web_url"] is the
                  recall page ``https://www.nhtsa.gov/recalls?nhtsaId=<CAMPNO>`` (a GUESS: not
                  seen in the samples).
    parties       MFGNAME (role 'manufacturer'); each other manufacturer text (MFGTXT, the
                  maker of the recalled vehicle or item, e.g. "Aston Martin The Americas")
                  whose name key differs, up to ``MAX_PARTIES`` in all. No address fields.
    extra_json    recall type (RCLTYPECD: V vehicle, E equipment, T tire, C child seat),
                  potentially affected units (POTAFF, the largest given), influenced by,
                  manufacturer campaign number, owner notification date, components, makes,
                  models and model years (capped), consequence, remedy, park-outside and
                  do-not-drive flags, vehicle row count.
Persons: manufacturers file Part 573 reports as registered firms, so a company word is not
required ("ASTON MARTIN"); a name is still skipped when ``_health.registrant_reason`` finds a
personal marker or a person-like name (``persons_skipped``).
Scope: the POST_2010 file (campaigns from 2010 on); the full FLAT_RCL file back to 1966 is not
loaded. Roughly 1,000 campaigns a year, about 16,000-17,000 records.
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

from .. import http
from ..normalize import name_key
from . import _health, _records

SOURCE_ID = "nhtsa_recalls"
AGENCY = "NHTSA"
FLAT_URL = "https://static.nhtsa.gov/odi/ffdd/rcl/FLAT_RCL_POST_2010.zip"
API_URL = "https://api.nhtsa.gov/recalls/campaignNumber?campaignNumber={campno}"
WEB_URL = "https://www.nhtsa.gov/recalls?nhtsaId={campno}"          # GUESS
# NHTSA's documented RCL layout, in file order (names from RCL.txt; see module docstring).
COLUMNS = ("RECORD_ID", "CAMPNO", "MAKETXT", "MODELTXT", "YEARTXT", "MFGCAMPNO", "COMPNAME", "MFGNAME",
           "BGMAN", "ENDMAN", "RCLTYPECD", "POTAFF", "ODATE", "INFLUENCED_BY", "MFGTXT", "RCDATE", "DATEA",
           "RPNO", "FMVSS", "DESC_DEFECT", "CONEQUENCE_DEFECT", "CORRECTIVE_ACTION", "NOTES", "RCL_CMPT_ID",
           "MFR_COMP_NAME", "MFR_COMP_DESC", "MFR_COMP_PTNO", "DO_NOT_DRIVE", "PARK_OUTSIDE")
MAX_BAD_ROWS_SHARE = 0.01
MAX_PARTIES = 4
MAX_LIST = 40
COMMIT_EVERY = 2000

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "NHTSA safety recalls",
    "publisher": "U.S. National Highway Traffic Safety Administration",
    "home_url": "https://www.nhtsa.gov/recalls",
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": ("Vehicle, equipment, tire and child seat safety recalls reported to NHTSA from 2010 on, one "
                      "row per recall campaign, with the manufacturer that filed it."),
    "known_gaps": ("Campaigns before 2010 are not loaded. The manufacturer is named as NHTSA lists it; no address "
                   "is given. A recall is usually started by the manufacturer; it is not a penalty."),
}


class LayoutError(ValueError):
    """The flat file does not have the documented 29-field layout."""


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir) / SOURCE_ID
    tmp.mkdir(parents=True, exist_ok=True)
    dest = tmp / "FLAT_RCL_POST_2010.zip"
    http.download(FLAT_URL, dest, timeout=600)
    return {"flat": dest}


# ---------------------------------------------------------------- reading

def _open_lines(path: Path):
    path = Path(path)
    if path.suffix.lower() == ".zip":
        zf = zipfile.ZipFile(path)
        members = [n for n in zf.namelist() if n.lower().endswith(".txt")]
        if not members:
            zf.close()
            raise LayoutError(f"{path.name}: no .txt member in the zip")
        raw = zf.open(members[0])
        return zf, io.TextIOWrapper(raw, encoding="cp1252", errors="replace", newline="")
    fh = open(path, encoding="cp1252", errors="replace", newline="")
    return None, fh


def iter_rows(path: Path, stats: dict):
    """Yield dicts keyed by ``COLUMNS``. Raises LayoutError on a layout change."""
    zf, fh = _open_lines(path)
    try:
        n = 0
        for line in fh:
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            cells = line.split("\t")
            n += 1
            if len(cells) != len(COLUMNS):
                if n == 1:
                    raise LayoutError(
                        f"{Path(path).name}: first row has {len(cells)} tab-separated fields, the documented "
                        f"FLAT_RCL layout has {len(COLUMNS)}; NHTSA may have changed the file layout. "
                        f"Update nhtsa_recalls.COLUMNS from RCL.txt before loading.")
                stats["bad_rows"] += 1
                if stats["bad_rows"] > 50 and stats["bad_rows"] > MAX_BAD_ROWS_SHARE * n:
                    raise LayoutError(f"{Path(path).name}: {stats['bad_rows']} of {n} rows do not have "
                                      f"{len(COLUMNS)} fields; the FLAT_RCL layout may have changed.")
                continue
            yield dict(zip(COLUMNS, (c.strip() for c in cells)))
    finally:
        fh.close()
        if zf is not None:
            zf.close()


# ---------------------------------------------------------------- campaigns

def _date(value: str) -> str | None:
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", value or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def _add(lst: list, value: str) -> None:
    if value and value not in lst and len(lst) < MAX_LIST:
        lst.append(value)


def fold(rows, stats: dict, limit: int | None = None) -> dict[str, dict]:
    """Fold vehicle rows into campaigns, keyed by CAMPNO, in file order."""
    camps: dict[str, dict] = {}
    for row in rows:
        stats["rows_read"] += 1
        campno = row["CAMPNO"]
        if not campno:
            stats["rows_without_campaign"] += 1
            continue
        c = camps.get(campno)
        if c is None:
            if limit is not None and len(camps) >= limit:
                break
            c = camps[campno] = {"first": row, "rows": 0, "makes": [], "models": [], "years": [],
                                 "components": [], "mfgtxt": [], "potaff": None}
        c["rows"] += 1
        _add(c["makes"], row["MAKETXT"])
        _add(c["models"], row["MODELTXT"])
        if row["YEARTXT"] and row["YEARTXT"] != "9999":
            _add(c["years"], row["YEARTXT"])
        _add(c["components"], row["COMPNAME"])
        _add(c["mfgtxt"], _health.clean(row["MFGTXT"]))
        if row["POTAFF"].isdigit():
            c["potaff"] = max(c["potaff"] or 0, int(row["POTAFF"]))
    return camps


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


def build_row(campno: str, c: dict, stats: dict):
    f = c["first"]
    mfg = _health.clean(f["MFGNAME"])
    event = _date(f["RCDATE"])
    if event is None:
        stats["bad_dates"] += 1
    names = [mfg] if mfg else []
    for t in c["mfgtxt"]:
        if len(names) >= MAX_PARTIES:
            break
        if t and all(name_key(t) != name_key(n) for n in names):
            names.append(t)
    parties = []
    for n in names:
        reason = _health.registrant_reason(n)
        if reason:
            _bump(stats["persons_skipped"], reason)
            continue
        parties.append({"role": "manufacturer", "name": n, "norm": name_key(n)})
    _bump(stats["recall_types"], f["RCLTYPECD"] or "(blank)")
    comp = f["COMPNAME"]
    title = f"{mfg or 'Recall'} recall {campno}" + (f": {comp}" if comp else "")
    extra = {
        "official_url_kind": "api_query", "web_url": WEB_URL.format(campno=campno),
        "recall_type": f["RCLTYPECD"], "potentially_affected": c["potaff"],
        "influenced_by": f["INFLUENCED_BY"], "mfr_campaign_number": f["MFGCAMPNO"],
        "owner_notification_date": _date(f["ODATE"]), "record_created": _date(f["DATEA"]),
        "components": c["components"], "makes": c["makes"], "models": c["models"],
        "model_years": sorted(c["years"]), "consequence": f["CONEQUENCE_DEFECT"],
        "remedy": f["CORRECTIVE_ACTION"], "fmvss": f["FMVSS"], "do_not_drive": f["DO_NOT_DRIVE"],
        "park_outside": f["PARK_OUTSIDE"], "vehicle_rows": c["rows"],
        "manufacturer_texts": c["mfgtxt"],
    }
    record = {
        "record_id": f"{SOURCE_ID}:{campno}", "native_id": campno, "record_type": "recall", "agency": AGENCY,
        "title": title, "summary": _health.clean(f["DESC_DEFECT"]) or None, "event_date": event,
        "resolved_date": None, "status": None, "amount_usd": None, "amount_kind": None,
        "name_as_written": mfg or title, "addr_state": None, "addr_city": None, "addr_postal": None,
        "official_url": API_URL.format(campno=campno), "extra_json": _records.compact_json(extra),
    }
    return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"rows_read": 0, "bad_rows": 0, "rows_without_campaign": 0, "campaigns": 0,
                  "records_loaded": 0, "bad_dates": 0, "parties_stored": 0, "persons_skipped": {},
                  "recall_types": {}})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load campaigns from ``paths['flat']`` (the zip, or its .txt). ``limit`` caps the
    campaigns (and turns off withdrawal)."""
    when = _now()
    stats = _new_stats()
    path = Path(paths["flat"])
    try:
        _records.upsert_source(con, SOURCE)
        live_before = _records.live_count(con, SOURCE_ID)
        capture_id = _records.capture(con, SOURCE_ID, FLAT_URL, path, when)
        camps = fold(iter_rows(path, stats), stats, limit)
        stats["campaigns"] = len(camps)
        for campno, c in camps.items():
            record, parties = build_row(campno, c, stats)
            _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
            stats["records_loaded"] += 1
            stats["parties_stored"] += len(parties)
            if stats["records_loaded"] % COMMIT_EVERY == 0:
                con.commit()
        if limit is None:
            _records.withdraw_missing(con, SOURCE_ID, set(camps), when, stats, live_before)
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return stats
