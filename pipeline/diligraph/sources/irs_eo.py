"""IRS Exempt Organizations Business Master File (EO BMF): tax-exempt organisations as a
register (hospitals, universities, nursing homes, large charities, unions, trade groups).

Source card ``irs_eo_bmf``. Public domain (U.S. government work). Only ``entity`` rows.

Files
-----
The four region files listed on the IRS EO BMF page (``REGION_FILES``; the page also lists
one file per state, which hold the same rows): eo1 Northeast, eo2 Mid-Atlantic and Great
Lakes, eo3 Gulf Coast and Pacific Coast, eo4 all other areas (international and others).
eo1 is about 49 MB; one CSV each, 28 columns (EIN, NAME, ICO, STREET, CITY, STATE, ZIP, GROUP,
SUBSECTION, AFFILIATION, ..., INCOME_CD, ..., NTEE_CD, SORT_NAME). Each file is streamed with
``csv``; ``fetch`` needs every file and raises when one cannot be downloaded.

Scope (floor)
-------------
About 1.9 million organisations are listed, most of them small congregations, clubs, lodges
and booster groups that no agency record names. An organisation is kept when:
* ``INCOME_CD`` is at least ``MIN_INCOME_CD`` (6: gross receipts of $1,000,000 or more).
  Code 0 (no amount on file) is below the floor. Hospitals, nursing homes, colleges, health
  systems, community action agencies and large social-service providers all clear it; a
  parish, a soccer club or a lodge rarely does.
* ``AFFILIATION`` is not 9 (a subordinate in a group exemption: a chapter, post or lodge that
  carries the parent's name in NAME and its own designation only in SORT_NAME, so it can never
  be told apart by name and would only make the parent's name ambiguous).
Skipped rows are counted by reason (``below_income_floor``, ``subordinate_chapter``, ...).

Never persons: NAME is the organisation's name; ICO ("in care of", usually an officer) is
never read. A NAME that is not clearly an organisation (``_register.person_reason``: a
"<person> TR" trust, ESTATE OF, no organisation word) is skipped and counted.

Mapping
-------
* Entity id ``stable_id("de", "irs_eo_ein", ein)``; identifier ``ein`` (source
  ``irs_eo_bmf``; matching and merging only, never published).
* ``legal_name`` = NAME as written; one 'legal' name row.
* HQ = CITY, STATE (US codes only), ZIP as written; STREET is not stored (no column).
* ``entity_kind`` 'nonprofit' ('government' for a name that reads as a public body, e.g. a
  hospital authority). ``status`` 'active' (the BMF lists current exempt organisations).
* Not stored, counted only: SUBSECTION, NTEE_CD, ASSET_CD.
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

from .. import db, http, normalize
from . import _register as reg

csv.field_size_limit(1 << 24)

SOURCE_ID = "irs_eo_bmf"
PAGE_URL = "https://www.irs.gov/charities-non-profits/exempt-organizations-business-master-file-extract-eo-bmf"
FILE_URL = "https://www.irs.gov/pub/irs-soi/{name}.csv"
REGION_FILES = ("eo1", "eo2", "eo3", "eo4")
MIN_INCOME_CD = 6
SUBORDINATE = "9"
EXPECTED = ("EIN", "NAME", "CITY", "STATE", "ZIP", "AFFILIATION", "INCOME_CD")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "IRS Exempt Organizations Business Master File extract",
    "publisher": "Internal Revenue Service",
    "home_url": PAGE_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "monthly",
    "coverage_note": ("Tax-exempt organisations with gross receipts of $1 million or more: name, address and "
                      "EIN."),
    "known_gaps": ("Organisations under the $1 million floor, and chapters filed under a parent's group "
                   "exemption, are left out on purpose. Churches that never applied for recognition are "
                   "absent."),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fetch(tmp_dir) -> dict[str, Path]:
    """Download the four region CSVs (eo1 is about 49 MB). Every one is required."""
    tmp_dir = Path(tmp_dir)
    out: dict[str, Path] = {}
    for name in REGION_FILES:
        dest = tmp_dir / f"{name}.csv"
        http.download(FILE_URL.format(name=name), dest, timeout=180, retries=2)
        out[name] = dest
    return out


def _income_cd(value: str) -> int | None:
    value = (value or "").strip()
    return int(value) if value.isdigit() else None


def prepare(row: dict, stats: dict) -> tuple | None:
    value, problem = reg.ein(row.get("EIN"))
    if problem:
        reg.skip(stats, problem)
        return None
    income = _income_cd(row.get("INCOME_CD", ""))
    if income is None or income < MIN_INCOME_CD:
        reg.skip(stats, "below_income_floor")
        return None
    if (row.get("AFFILIATION") or "").strip() == SUBORDINATE:
        reg.skip(stats, "subordinate_chapter")
        return None
    name = reg.text(row.get("NAME"))
    if not name:
        reg.skip(stats, "no_name")
        return None
    reason = reg.person_reason(name)
    if reason:
        reg.skip(stats, reason)
        return None
    key = normalize.name_key(name)
    if not key:
        reg.skip(stats, "name_empty_key", name)
        return None
    state = reg.us_state(row.get("STATE"))
    if not state:
        stats["counts"]["no_us_hq_state"] += 1
    if reg.text(row.get("STREET")):
        stats["counts"]["street_not_stored"] += 1
    stats["kept_by_income_cd"][str(income)] += 1
    stats["kept_by_subsection"][(row.get("SUBSECTION") or "").strip() or "blank"] += 1
    entity_id = db.stable_id("de", "irs_eo_ein", value)
    entity = (entity_id, name, key, reg.entity_kind(name, "nonprofit"), None, state,
              reg.text(row.get("CITY")) or None, (row.get("ZIP") or "").strip() or None, None, None, "active")
    return value, entity, [("ein", value, None, None)], [(name, key, "legal")]


def load(con, paths, *, limit=None) -> dict:
    """Load organisations from the region CSVs in ``paths`` (any keys, read in key order).
    ``limit`` caps the number of data rows read over all files."""
    from collections import Counter

    now = _now()
    stats = reg.new_stats()
    stats["kept_by_income_cd"], stats["kept_by_subsection"] = Counter(), Counter()
    stats["files"] = {}
    seen: set[int] = set()
    try:
        reg.upsert_source(con, SOURCE, now)
        stats["capture_ids"] = {k: reg.capture(con, SOURCE_ID, FILE_URL.format(name=k), p, now)
                                for k, p in sorted(paths.items())}
        writer = reg.Writer(con, SOURCE_ID, now, stats)
        for key, path in sorted(paths.items()):
            rows = 0
            with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
                reader = csv.DictReader(fh)
                missing = [c for c in EXPECTED if c not in (reader.fieldnames or [])]
                if missing:
                    raise ValueError(f"{Path(path).name}: columns missing: {', '.join(missing)}")
                for row in reader:
                    if limit is not None and stats["rows_read"] >= limit:
                        break
                    stats["rows_read"] += 1
                    rows += 1
                    if None in row:          # more fields than the header: a broken line
                        reg.skip(stats, "malformed_row")
                        continue
                    prepared = prepare(row, stats)
                    if prepared is None:
                        continue
                    value, entity, idents, names = prepared
                    if int(value) in seen:
                        reg.skip(stats, "duplicate_ein")
                        continue
                    seen.add(int(value))
                    writer.add(entity, idents, names)
            stats["files"][key] = rows
        writer.finish(limit is None, "ein")
        if any(stats["changes"].values()):
            con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (now, SOURCE_ID))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return reg.finish_stats(stats)


if __name__ == "__main__":  # PYTHONPATH=pipeline python -m diligraph.sources.irs_eo DB eo1.csv [eo2.csv ...]
    import pprint

    connection = db.connect(sys.argv[1])
    pprint.pprint(load(connection, {Path(p).stem: p for p in sys.argv[2:]}))
