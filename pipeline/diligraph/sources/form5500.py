"""DOL EBSA Form 5500 filings: plan sponsors as a company register (one entity per sponsor EIN).

Source card ``dol_form5500``. Public domain (U.S. government work). Only ``entity`` rows are
written; plans, participants and financials are not stored.

Files
-----
* ``F_5500_<year>_Latest.zip`` (one CSV, 140 columns, about 232,000 filings and 140 MB for
  2023): the full Form 5500, filed by plans with 100 or more participants and by every
  multiemployer plan. Required: ``fetch`` raises when it cannot be downloaded.
* ``F_5500_SF_<year>_Latest.zip``: the short form filed by small plans. Its URL and column
  names are GUESSES (no sample was available): ``fetch`` tolerates any failure (a 404 leaves
  it out), and ``load`` reads it only when the columns in ``COLUMNS["short_form"]`` are all
  present, else it is skipped and ``stats["short_form"]`` says why.

Both are read as a stream from the zip (``zipfile`` opens one member; the CSV is never read
whole).

Scope
-----
* One entity per sponsor EIN (``SPONS_DFE_EIN``): the latest filing wins, ordered by tax period
  end (``FORM_TAX_PRD``), then date received, then ACK_ID. Filings are staged in a temporary
  SQLite table keyed by EIN (bounded memory, one upsert per filing), then written.
* Skipped and counted: multiemployer plans (``TYPE_PLAN_ENTITY_CD`` 1; the sponsor is a joint
  board of trustees, not an employer), direct filing entities (no plan entity code, a DFE
  code given: collective trusts and pooled accounts), no / malformed / all-zero EIN, no name,
  and every name that is not clearly an organisation (``_register.person_reason``; sole
  proprietors, "JOHN SMITH DDS", estates). Codes 2 (single-employer) and 3 (multiple-employer
  plan) are kept; the meaning of the codes is taken from the Form 5500 instructions, not
  from the sample.

Mapping
-------
* Entity id ``stable_id("de", "f5500_ein", ein)``; identifier ``ein`` (source
  ``dol_form5500``; used for matching and merging only, never published).
* ``legal_name`` = SPONSOR_DFE_NAME as written; ``entity_name`` legal row, plus the DBA name
  (SPONS_DFE_DBA_NAME) as a 'trading' row when it has a different key. A DBA needs no
  organisation word (it names the sponsor's business), but one that fails any other person
  test (or ``match.person_reason``) is skipped (``dba_not_an_organisation``).
* HQ: the sponsor's location address (SPONS_DFE_LOC_US_*) when it has a city and US state,
  else the mailing address (SPONS_DFE_MAIL_US_*). City, state and ZIP as written; the street
  has no column in the schema (counted only). A foreign-only address leaves the HQ NULL.
* ``naics`` = BUSINESS_CODE (the principal business activity code, NAICS based).
* ``entity_kind`` 'company' ('government' for a name that reads as a public body);
  ``status`` 'active'.
"""
from __future__ import annotations

import csv
import io
import json
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .. import db, http, match, normalize
from . import _register as reg

csv.field_size_limit(1 << 24)

SOURCE_ID = "dol_form5500"
YEAR = 2023
BASE = "https://www.askebsa.dol.gov/FOIA%20Files/{year}/Latest/"
URLS = {
    "form5500": BASE + "F_5500_{year}_Latest.zip",
    "short_form": BASE + "F_5500_SF_{year}_Latest.zip",      # GUESS: not verified against a sample
}
OPTIONAL_FILES = ("short_form",)

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "DOL EBSA Form 5500 filings (plan sponsors)",
    "publisher": "U.S. Department of Labor, Employee Benefits Security Administration",
    "home_url": "https://www.dol.gov/agencies/ebsa/about-ebsa/our-activities/public-disclosure/foia/form-5500-datasets",
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "monthly",
    "coverage_note": ("Employers that sponsor an employee benefit plan and file Form 5500: sponsor name, "
                      "DBA name, address, EIN and business code, one entry per EIN from the latest filing."),
    "known_gaps": ("Employers without a reportable plan are absent. Sole proprietors and names that are not "
                   "clearly an organisation are left out on purpose, as are multiemployer plan boards and "
                   "direct filing entities. Addresses are the sponsor's own report and may be a payroll or "
                   "benefits office."),
}

# Column names per file. The full form's names are checked against the 2023 sample; the short
# form's are a GUESS and the file is skipped when any required one is missing.
COLUMNS = {
    "form5500": {
        "ack": "ACK_ID", "tax_prd": "FORM_TAX_PRD", "received": "DATE_RECEIVED",
        "plan_type": "TYPE_PLAN_ENTITY_CD", "dfe_type": "TYPE_DFE_PLAN_ENTITY_CD",
        "name": "SPONSOR_DFE_NAME", "dba": "SPONS_DFE_DBA_NAME", "ein": "SPONS_DFE_EIN",
        "mail_street": "SPONS_DFE_MAIL_US_ADDRESS1", "mail_city": "SPONS_DFE_MAIL_US_CITY",
        "mail_state": "SPONS_DFE_MAIL_US_STATE", "mail_zip": "SPONS_DFE_MAIL_US_ZIP",
        "loc_street": "SPONS_DFE_LOC_US_ADDRESS1", "loc_city": "SPONS_DFE_LOC_US_CITY",
        "loc_state": "SPONS_DFE_LOC_US_STATE", "loc_zip": "SPONS_DFE_LOC_US_ZIP",
        "business_code": "BUSINESS_CODE",
    },
    "short_form": {
        "ack": "ACK_ID", "tax_prd": "SF_TAX_PRD", "received": "DATE_RECEIVED",
        "plan_type": None, "dfe_type": None,
        "name": "SF_SPONSOR_NAME", "dba": "SF_SPONSOR_DFE_DBA_NAME", "ein": "SF_SPONS_EIN",
        "mail_street": "SF_SPONS_US_ADDRESS1", "mail_city": "SF_SPONS_US_CITY",
        "mail_state": "SF_SPONS_US_STATE", "mail_zip": "SF_SPONS_US_ZIP",
        "loc_street": "SF_SPONS_LOC_US_ADDRESS1", "loc_city": "SF_SPONS_LOC_US_CITY",
        "loc_state": "SF_SPONS_LOC_US_STATE", "loc_zip": "SF_SPONS_LOC_US_ZIP",
        "business_code": "SF_BUSINESS_CODE",
    },
}
REQUIRED = ("ack", "name", "ein", "mail_city", "mail_state")
KEEP_PLAN_TYPES = frozenset({"2", "3"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def urls(year: int = YEAR) -> dict[str, str]:
    return {k: v.format(year=year) for k, v in URLS.items()}


def fetch(tmp_dir) -> dict[str, Path]:
    """Download the full-form zip (required, about 29 MB) and the short-form zip (optional)."""
    tmp_dir = Path(tmp_dir)
    out: dict[str, Path] = {}
    for key, url in urls().items():
        dest = tmp_dir / f"{key}.zip"
        try:
            http.download(url, dest, timeout=180, retries=2)
        except RuntimeError:
            if key in OPTIONAL_FILES:
                continue
            raise
        out[key] = dest
    return out


def _open(path: Path):
    """(csv.reader, closers) over a zip holding one CSV, or a bare CSV. Streams."""
    if zipfile.is_zipfile(path):
        archive = zipfile.ZipFile(path)
        members = [i for i in archive.infolist() if i.filename.lower().endswith(".csv")]
        if not members:
            archive.close()
            raise ValueError(f"no CSV inside {path.name}")
        handle = io.TextIOWrapper(archive.open(members[0]), encoding="utf-8-sig", errors="replace", newline="")
        return csv.reader(handle), (handle, archive)
    handle = open(path, encoding="utf-8-sig", errors="replace", newline="")
    return csv.reader(handle), (handle,)


def _getter(pos: dict, column: str | None):
    i = pos.get(column) if column else None
    if i is None:
        return lambda row: ""
    return lambda row: row[i].strip() if i < len(row) else ""


def _date(value: str) -> str:
    """'2024-07-01' or '07/01/2024' -> '2024-07-01' (sort key); anything else ''."""
    value = value.strip()
    if len(value) >= 10 and value[4] == "-" and value[7] == "-":
        return value[:10]
    if len(value) == 10 and value[2] == "/" and value[5] == "/":
        return f"{value[6:]}-{value[:2]}-{value[3:5]}"
    return ""


_STAGE_SQL = """
INSERT INTO temp.f5500_stage (ein, rank, payload) VALUES (?,?,?)
ON CONFLICT(ein) DO UPDATE SET rank=excluded.rank, payload=excluded.payload WHERE excluded.rank > f5500_stage.rank
"""


def _stage_file(con, path: Path, kind: str, stats: dict, limit) -> dict:
    """Read one file into temp.f5500_stage. Returns this file's counts."""
    info = {"rows_read": 0, "staged": 0}
    reader, closers = _open(path)
    try:
        header = next(reader, [])
        pos = {name.strip(): i for i, name in enumerate(header)}
        cols = COLUMNS[kind]
        missing = [cols[k] for k in REQUIRED if cols[k] not in pos]
        if missing:
            info["skipped_file"] = f"columns not recognised: {', '.join(missing)}"
            return info
        g = {k: _getter(pos, c) for k, c in cols.items()}
        batch = []
        for row in reader:
            if limit is not None and stats["rows_read"] >= limit:
                break
            stats["rows_read"] += 1
            info["rows_read"] += 1
            if not any(row):
                continue
            plan_type, dfe_type = g["plan_type"](row), g["dfe_type"](row)
            if cols["plan_type"]:
                if plan_type == "1":
                    reg.skip(stats, "multiemployer_plan")
                    continue
                if not plan_type and dfe_type:
                    reg.skip(stats, "direct_filing_entity")
                    continue
                if plan_type not in KEEP_PLAN_TYPES:
                    reg.skip(stats, f"plan_entity_code:{plan_type or 'blank'}")
                    continue
            value, problem = reg.ein(g["ein"](row))
            if problem:
                reg.skip(stats, problem)
                continue
            name = reg.text(g["name"](row))
            if not name:
                reg.skip(stats, "no_name")
                continue
            rank = f"{_date(g['tax_prd'](row))}|{_date(g['received'](row))}|{g['ack'](row)}"
            loc = (g["loc_street"](row), g["loc_city"](row), g["loc_state"](row), g["loc_zip"](row))
            mail = (g["mail_street"](row), g["mail_city"](row), g["mail_state"](row), g["mail_zip"](row))
            use_loc = bool(loc[1] and reg.us_state(loc[2]))
            street, city, state, postal = loc if use_loc else mail
            payload = [name, reg.text(g["dba"](row)), street, reg.text(city), reg.us_state(state),
                       postal.strip() or None, g["business_code"](row) or None, "location" if use_loc else "mailing",
                       kind]
            batch.append((value, rank, json.dumps(payload)))
            info["staged"] += 1
            if len(batch) >= reg.BATCH:
                con.executemany(_STAGE_SQL, batch)
                batch = []
        con.executemany(_STAGE_SQL, batch)
    finally:
        for c in closers:
            c.close()
    return info


def prepare(value: str, payload: list, stats: dict) -> tuple | None:
    """Rows for one sponsor, or None when it is skipped (reason counted)."""
    name, dba, street, city, state, postal, business, addr_kind, kind = payload
    reason = reg.person_reason(name)
    if reason:
        reg.skip(stats, reason)
        return None
    key = normalize.name_key(name)
    if not key:
        reg.skip(stats, "name_empty_key", name)
        return None
    entity_id = db.stable_id("de", "f5500_ein", value)
    stats["counts"][f"hq_from_{addr_kind}_address"] += 1
    stats["counts"][f"from_{kind}"] += 1
    if street:
        stats["counts"]["street_not_stored"] += 1
    if not state:
        stats["counts"]["no_us_hq_state"] += 1
    names = [(name, key, "legal")]
    if dba and normalize.name_key(dba) and normalize.name_key(dba) != key:
        why = reg.person_reason(dba)
        if why == "no_organisation_word":    # a trade name of an organisation needs no legal form,
            why = match.person_reason(dba)   # but must not read as a person's name
        if why:
            reg.skip(stats, "dba_not_an_organisation")
        else:
            names.append((dba, normalize.name_key(dba), "trading"))
            stats["counts"]["with_dba"] += 1
    entity = (entity_id, name, key, reg.entity_kind(name, "company"), None, state, city or None, postal,
              None, business, "active")
    return entity, [("ein", value, None, None)], names


def load(con, paths, *, limit=None) -> dict:
    """Load sponsors from paths['form5500'] (and paths['short_form'] when given). Each may be the
    zip or a bare CSV. ``limit`` caps the number of filings read over both files."""
    now = _now()
    stats = reg.new_stats()
    try:
        reg.upsert_source(con, SOURCE, now)
        stats["capture_ids"] = {}
        for key in ("form5500", "short_form"):
            p = reg.path_of(paths, key)
            if p is not None:
                stats["capture_ids"][key] = reg.capture(con, SOURCE_ID, urls()[key], p, now)
        con.execute("DROP TABLE IF EXISTS temp.f5500_stage")
        con.execute("CREATE TEMP TABLE f5500_stage (ein TEXT PRIMARY KEY, rank TEXT NOT NULL, payload TEXT NOT NULL)")
        stats["files"] = {}
        for key in ("form5500", "short_form"):
            p = reg.path_of(paths, key)
            if p is None:
                stats["files"][key] = {"skipped_file": "not fetched"}
                continue
            stats["files"][key] = _stage_file(con, p, key, stats, limit)
        stats["short_form"] = stats["files"]["short_form"].get("skipped_file", "loaded")
        stats["sponsor_eins"] = con.execute("SELECT count(*) FROM temp.f5500_stage").fetchone()[0]
        writer = reg.Writer(con, SOURCE_ID, now, stats)
        for value, payload in con.execute("SELECT ein, payload FROM temp.f5500_stage ORDER BY ein"):
            prepared = prepare(value, json.loads(payload), stats)
            if prepared:
                writer.add(*prepared)
        writer.finish(limit is None, "ein")
        con.execute("DROP TABLE IF EXISTS temp.f5500_stage")
        if any(stats["changes"].values()):
            con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (now, SOURCE_ID))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return reg.finish_stats(stats)


if __name__ == "__main__":  # PYTHONPATH=pipeline python -m diligraph.sources.form5500 DB F_5500.zip [SF.zip]
    import pprint

    connection = db.connect(sys.argv[1])
    given = {"form5500": sys.argv[2]}
    if len(sys.argv) > 3:
        given["short_form"] = sys.argv[3]
    pprint.pprint(load(connection, given))
