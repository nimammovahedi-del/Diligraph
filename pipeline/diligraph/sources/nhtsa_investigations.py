"""NHTSA defect investigations (preliminary evaluations, engineering analyses, recall queries,
defect petitions), from the FLAT_INV bulk file, one record per investigation.

The source
    ``FLAT_URL`` (https://static.nhtsa.gov/odi/ffdd/inv/FLAT_INV.zip, the same static host as the
    recalls file): a zip holding ``FLAT_INV.txt``, one tab-delimited row per make / model / model
    year an investigation covers. The route check (2026-11-29) read the first 200,000 bytes and
    confirmed only the zip member name; the rows were not decoded. The column layout used here
    (``COLUMNS``, 11 fields) is NHTSA's published INV layout as remembered, NOT checked against a
    sample: it is a GUESS until a build loads the file. ``load`` stops with ``LayoutError`` when the
    first row does not have 11 fields or its first field is not an action number such as
    "PE24001", so a wrong layout fails the (optional) collector instead of loading bad rows.

Field rules
    native_id     the NHTSA action number. record_type ``defect_investigation``; agency ``NHTSA``.
    title         "<kind> <action number>: <manufacturer>, <subject>" (kind from the two-letter
                  prefix: PE preliminary evaluation, EA engineering analysis, RQ recall query, DP
                  defect petition, AQ audit query).
    summary       SUMMARY of the first row, cut at 1,000 characters. event_date ODATE (opened);
                  resolved_date CDATE (closed). status NULL (the file has no status words).
    official_url  the bulk file (the investigation's own page address is not in the file);
                  extra_json ``official_url_kind`` 'bulk_file'. extra_json: kind, recall
                  campaign number, components, makes, models, model years (capped), row count.
    parties       MFR_NAME (role ``manufacturer``), skipped when ``_health.registrant_reason``
                  finds a personal marker or a person-like name.
An investigation is NHTSA looking into a possible defect; it is not a finding or a penalty.
Withdrawal: a complete file is the whole list (``_records`` rules, under-half guard).
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import http
from ..normalize import name_key
from . import _health, _notices, _records, nhtsa_recalls

SOURCE_ID = "nhtsa_investigations"
AGENCY = "NHTSA"
FLAT_URL = "https://static.nhtsa.gov/odi/ffdd/inv/FLAT_INV.zip"
# GUESS: NHTSA's INV layout (not seen in a sample; see the module text).
COLUMNS = ("ACTION_NUMBER", "MAKE", "MODEL", "YEAR", "COMPNAME", "MFR_NAME", "ODATE", "CDATE", "CAMPNO",
           "SUBJECT", "SUMMARY")
KINDS = {"PE": "Preliminary evaluation", "EA": "Engineering analysis", "RQ": "Recall query",
         "DP": "Defect petition", "AQ": "Audit query", "RP": "Recall petition"}
_ACTION = re.compile(r"^[A-Z]{2}\d{5,6}$")
MAX_BAD_ROWS_SHARE = 0.01
MAX_LIST = 40

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "NHTSA defect investigations",
    "publisher": "U.S. National Highway Traffic Safety Administration, Office of Defects Investigation",
    "home_url": "https://www.nhtsa.gov/nhtsa-datasets-and-apis",
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": ("Investigations NHTSA's Office of Defects Investigation opened into possible safety defects in "
                      "vehicles and equipment (preliminary evaluations, engineering analyses, recall queries, defect "
                      "petitions), one row per investigation with the manufacturer."),
    "known_gaps": ("Each row links to NHTSA's bulk file, not to the investigation's own page. An investigation is not a "
                   "finding; its outcome (closed, upgraded, or a recall) is in NHTSA's documents. The manufacturer is "
                   "named as NHTSA lists it, without an address."),
}


class LayoutError(ValueError):
    """The flat file does not have the expected 11-field layout."""


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir) / SOURCE_ID
    tmp.mkdir(parents=True, exist_ok=True)
    dest = tmp / "FLAT_INV.zip"
    http.download(FLAT_URL, dest, timeout=600)
    return {"flat": dest}


def iter_rows(path: Path, stats: dict):
    zf, fh = nhtsa_recalls._open_lines(path)
    try:
        n = 0
        for line in fh:
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            cells = [c.strip() for c in line.split("\t")]
            n += 1
            if len(cells) != len(COLUMNS) or not _ACTION.match(cells[0]):
                if n == 1:
                    raise LayoutError(f"{Path(path).name}: first row has {len(cells)} fields starting "
                                      f"{cells[0][:12]!r}; expected {len(COLUMNS)} fields starting with an action "
                                      "number. Update nhtsa_investigations.COLUMNS from NHTSA's INV layout.")
                stats["bad_rows"] += 1
                if stats["bad_rows"] > 50 and stats["bad_rows"] > MAX_BAD_ROWS_SHARE * n:
                    raise LayoutError(f"{Path(path).name}: {stats['bad_rows']} of {n} rows do not fit the layout.")
                continue
            yield dict(zip(COLUMNS, cells))
    finally:
        fh.close()
        if zf is not None:
            zf.close()


def _date(value: str) -> str | None:
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", value or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def _add(lst: list, value: str) -> None:
    if value and value not in lst and len(lst) < MAX_LIST:
        lst.append(value)


def fold(rows, stats: dict) -> dict[str, dict]:
    invs: dict[str, dict] = {}
    for row in rows:
        stats["rows_read"] += 1
        key = row["ACTION_NUMBER"]
        c = invs.get(key)
        if c is None:
            c = invs[key] = {"first": row, "rows": 0, "makes": [], "models": [], "years": [], "components": []}
        c["rows"] += 1
        _add(c["makes"], row["MAKE"])
        _add(c["models"], row["MODEL"])
        if row["YEAR"] and row["YEAR"] != "9999":
            _add(c["years"], row["YEAR"])
        _add(c["components"], row["COMPNAME"])
    return invs


def build(action: str, c: dict, stats: dict):
    f = c["first"]
    mfr = _health.clean(f["MFR_NAME"])
    reason = _health.registrant_reason(mfr) if mfr else "empty_name"
    if reason:
        stats["persons_skipped"] += reason != "empty_name"
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    kind = KINDS.get(action[:2], "Investigation")
    _notices.bump(stats["kinds"], action[:2])
    event = _date(f["ODATE"])
    if event is None:
        stats["bad_dates"] += 1
    subject = _health.clean(f["SUBJECT"])
    title = f"{kind} {action}: {mfr}" + (f", {subject}" if subject else "")
    summary = _health.clean(f["SUMMARY"])[:1000] or None
    extra = {"kind": kind, "recall_campaign": f["CAMPNO"], "components": c["components"], "makes": c["makes"],
             "models": c["models"], "model_years": sorted(c["years"]), "vehicle_rows": c["rows"],
             "official_url_kind": "bulk_file"}
    rec = _notices.record(record_type="defect_investigation", agency=AGENCY, title=title, summary=summary,
                          event_date=event, resolved_date=_date(f["CDATE"]), official_url=FLAT_URL,
                          name_as_written=mfr, extra_json=extra)
    return action, rec, [{"role": "manufacturer", "name": mfr, "norm": name_key(mfr)}]


def _now() -> str:
    return _records.now()


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    path = Path(paths["flat"])
    stats = _notices.new_stats(rows_read=0, bad_rows=0, kinds={})
    invs = fold(iter_rows(path, stats), stats)
    stats["investigations"] = len(invs)
    return _notices.write_records(con, SOURCE, FLAT_URL, path, (build(a, c, stats) for a, c in invs.items()),
                                  stats, limit=limit, withdraw=True, when=_now())
