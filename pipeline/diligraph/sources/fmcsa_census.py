"""FMCSA Motor Carrier Census: active motor carriers with a fleet of ``MIN_POWER_UNITS`` or more
power units, as a register.

Source card ``fmcsa_census``. Public domain (U.S. government work). Only ``entity``,
``entity_name`` and ``entity_identifier`` rows.

Scope
-----
The census (Socrata dataset ``az4n-8mr2`` on data.transportation.gov) lists about 4.5 million
USDOT registrations, most of them owner-operators with one or two trucks who are natural
persons. Kept: carriers with ``status_code`` 'A' (active) and at least ``MIN_POWER_UNITS`` (20)
power units. The floor: a carrier that runs 20 or more tractors or trucks employs drivers and
is a business that agency records (FMCSA, OSHA, DOL, EPA) name; a one- or two-truck carrier is
usually a person trading under their own name, and no name test separates every such person
from a company. Then every name is screened like the other registers.

Query
-----
SoQL on ``RESOURCE_URL`` with ``$where`` = ``WHERE`` (``power_units`` is a TEXT column: a bare
``power_units >= 20`` is refused with "type-mismatch", as the sample query was, so it is cast with
``::number``), ``$select`` = only the columns in ``SELECT`` (no officer names, phone, fax or
e-mail columns are ever requested), ``$order`` = dot_number, ``$limit``/``$offset`` in pages of
``PAGE_SIZE``. ``fetch`` stops after ``MAX_SECONDS`` (about 4 minutes) or ``MAX_PAGES`` and then
writes ``meta.json`` with ``complete`` false; ``load`` then counts nothing as gone. A refused
page raises. GUESS: the cast and the row count are not verified against the live API (the sample
rows show the column names and that the values are digit strings).

Mapping
-------
* Entity id ``stable_id("de", "usdot", dot_number)``; identifier ``usdot`` (the USDOT number,
  a public registration number), source ``fmcsa_census``.
* ``legal_name`` = legal_name; dba_name as a 'trading' row when its key differs and it passes
  ``_register.trading_reason``.
* HQ = phy_city, phy_state (US codes only), phy_zip (the physical address; the mailing address
  is a PO box as often as not). Streets are not stored.
* ``entity_kind`` 'company' ('government' for a name that reads as a public body); ``status``
  'active'. power_units and classdef are counted only.

Natural persons
---------------
Rows whose legal name is not clearly an organisation (``_register.person_reason``) are skipped
and counted, and so are rows whose business_org_desc reads as an individual or sole proprietor
(GUESS: the sample shows only "CORPORATION"; the words tested are in ``PERSON_ORG_TYPES``).
company_officer_1/2, phone, cell_phone, fax, email_address and dun_bradstreet_no are never
requested or read.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .. import db, http, normalize
from . import _register as reg

SOURCE_ID = "fmcsa_census"
DATASET = "az4n-8mr2"
RESOURCE_URL = f"https://data.transportation.gov/resource/{DATASET}.json"
DATASET_URL = f"https://data.transportation.gov/d/{DATASET}"
MIN_POWER_UNITS = 20
WHERE = f"status_code = 'A' AND power_units::number >= {MIN_POWER_UNITS}"
SELECT = ("dot_number,legal_name,dba_name,status_code,business_org_desc,power_units,phy_city,phy_state,phy_zip,"
          "phy_country,classdef")
PAGE_SIZE = 10000
MAX_PAGES = 30
MAX_SECONDS = 240
MIN_ROWS = 5000
PERSON_ORG_TYPES = ("INDIVIDUAL", "PROPRIETOR")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FMCSA Motor Carrier Census (carriers with 20+ power units)",
    "publisher": "U.S. Department of Transportation, Federal Motor Carrier Safety Administration",
    "home_url": DATASET_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "monthly",
    "coverage_note": ("Active motor carriers with 20 or more power units: legal name, DBA name, physical "
                      "city, state, ZIP and USDOT number."),
    "known_gaps": ("Carriers with fewer than 20 power units, inactive registrations and names that are not "
                   "clearly an organisation are left out on purpose."),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def page_url(offset: int, limit: int = PAGE_SIZE) -> str:
    return RESOURCE_URL + "?" + urllib.parse.urlencode({
        "$select": SELECT, "$where": WHERE, "$order": "dot_number", "$limit": limit, "$offset": offset})


def fetch(tmp_dir) -> dict[str, Path]:
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    start = time.monotonic()
    offset, complete = 0, False
    for n in range(MAX_PAGES):
        if time.monotonic() - start > MAX_SECONDS:
            break
        resp = http.fetch(page_url(offset), timeout=120, retries=2, headers={"Accept": "application/json"})
        if resp.status != 200:
            raise RuntimeError(f"FMCSA census page at offset {offset} answered {resp.status}: "
                               f"{resp.body[:200].decode('utf-8', 'replace')}")
        rows = json.loads(resp.body)
        if not isinstance(rows, list):
            raise RuntimeError("FMCSA census: answer is not a list of rows")
        dest = tmp_dir / f"page_{n:04d}.json"
        dest.write_bytes(resp.body)
        out[f"page_{n:04d}"] = dest
        offset += len(rows)
        if len(rows) < PAGE_SIZE:
            complete = True
            break
    if offset < MIN_ROWS:
        raise RuntimeError(f"FMCSA census: only {offset} carriers above the floor")
    meta = tmp_dir / "meta.json"
    meta.write_text(json.dumps({"complete": complete, "rows": offset, "where": WHERE}))
    out["meta"] = meta
    return out


def _int(value) -> int | None:
    value = str(value or "").strip()
    if value.endswith(".0"):
        value = value[:-2]
    return int(value) if value.isdigit() else None


def prepare(row: dict, stats: dict) -> tuple | None:
    dot = _int(row.get("dot_number"))
    if not dot:
        reg.skip(stats, "no_dot_number")
        return None
    if reg.text(row.get("status_code")).upper() != "A":
        reg.skip(stats, "not_active")
        return None
    units = _int(row.get("power_units"))
    if units is None or units < MIN_POWER_UNITS:
        reg.skip(stats, "below_fleet_floor")
        return None
    org_type = reg.text(row.get("business_org_desc")).upper()
    if any(w in org_type for w in PERSON_ORG_TYPES):
        reg.skip(stats, "person_business_type")
        return None
    name = reg.text(row.get("legal_name"))
    if not name:
        reg.skip(stats, "no_name")
        return None
    why = reg.person_reason(name)
    if why:
        reg.skip(stats, why)
        return None
    key = normalize.name_key(name)
    if not key:
        reg.skip(stats, "name_empty_key", name)
        return None
    names = [(name, key, "legal")]
    dba = reg.text(row.get("dba_name"))
    if dba and normalize.name_key(dba) and normalize.name_key(dba) != key:
        if reg.trading_reason(dba):
            reg.skip(stats, "dba_not_an_organisation")
        else:
            names.append((dba, normalize.name_key(dba), "trading"))
            stats["counts"]["with_dba"] += 1
    state = reg.us_state(row.get("phy_state"))
    if not state:
        stats["counts"]["no_us_hq_state"] += 1
    band = "20-49" if units < 50 else "50-99" if units < 100 else "100-999" if units < 1000 else "1000+"
    stats["kept_by_power_units"][band] += 1
    entity = (db.stable_id("de", "usdot", str(dot)), name, key, reg.entity_kind(name, "company"), None, state,
              reg.text(row.get("phy_city")) or None, reg.text(row.get("phy_zip")) or None, None, None, "active")
    return str(dot), entity, [("usdot", str(dot), None, None)], names


def load(con, paths, *, limit=None) -> dict:
    """Load carriers from the page files in ``paths`` (``meta`` read for completeness).
    ``limit`` caps the number of rows read."""
    now = _now()
    stats = reg.new_stats()
    stats["kept_by_power_units"] = Counter()
    pages = {k: v for k, v in paths.items() if k != "meta"}
    meta = json.loads(Path(paths["meta"]).read_text()) if paths.get("meta") else {"complete": True}
    stats["complete"] = bool(meta.get("complete"))
    seen: set[str] = set()
    try:
        reg.upsert_source(con, SOURCE, now)
        stats["capture_ids"] = {k: reg.capture(con, SOURCE_ID, RESOURCE_URL, p, now) for k, p in sorted(pages.items())}
        writer = reg.Writer(con, SOURCE_ID, now, stats)
        for key, path in sorted(pages.items()):
            rows = json.loads(Path(path).read_text(encoding="utf-8"))
            for row in rows if isinstance(rows, list) else []:
                if limit is not None and stats["rows_read"] >= limit:
                    break
                stats["rows_read"] += 1
                prepared = prepare(row, stats)
                if prepared is None:
                    continue
                dot, entity, idents, names = prepared
                if dot in seen:
                    reg.skip(stats, "duplicate_dot_number")
                    continue
                seen.add(dot)
                writer.add(entity, idents, names)
        writer.finish(limit is None and stats["complete"], "usdot")
        if any(stats["changes"].values()):
            con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (now, SOURCE_ID))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return reg.finish_stats(stats)


if __name__ == "__main__":  # PYTHONPATH=pipeline python -m diligraph.sources.fmcsa_census DB page_0000.json [...]
    import pprint

    connection = db.connect(sys.argv[1])
    pprint.pprint(load(connection, {Path(p).stem: p for p in sys.argv[2:]}))
