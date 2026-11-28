"""SAM.gov exclusions (firms excluded from federal procurement and assistance), firms only.
Needs the env var ``SAM_API_KEY``.

What the source is (samples fetched 2026-11-28 from GitHub Actions)
    * ``https://api.sam.gov/data-services/v1/extracts?fileType=EXCLUSION&api_key=<key>``
      answers the bulk extract itself, not a pointer: ``application/zip`` holding one CSV
      ``SAM_Exclusions_Public_Extract_V2_<yyddd>.CSV`` (78.7 MB uncompressed, 11.9 MB
      deflated; the 600,000-byte sample inflates to 9,374 rows). UTF-8 without BOM, LF line
      ends, every field quoted, 31 columns: Classification, Name, Prefix, First, Middle, Last,
      Suffix, Address 1-4, City, State / Province, Country, Zip Code, Open Data Flag,
      Blank (Deprecated), Unique Entity ID, Exclusion Program, Excluding Agency, CT Code,
      Exclusion Type, Additional Comments, Active Date (YYYY-MM-DD), Termination Date
      (YYYY-MM-DD or "Indefinite"), Record Status, Cross-Reference, SAM Number (unique per
      row in the sample), CAGE, NPI, Creation_Date.
      The sample's rows are all Individual (the file starts with them), so the Firm rows of the
      test fixture are the API sample's Firm entries written in the extract's columns.
    * The search API ``/entity-information/v4/exclusions?classification=Firm&page=0&size=25``
      reports ``totalRecords`` 8,375 Firm exclusions (169,133 of all classifications); 25 is
      the largest page size seen working. It is the fallback only.

Request budget
    Personal keys allow very few requests a day, so one build makes at most
    ``MAX_REQUESTS`` (5): the extract with one retry (2 requests); only if both fail, up to 3
    single-try API pages of 25 Firm rows (75 of 8,375, under 1%; such a run withdraws
    nothing). The key is appended to the request URL last and never stored, logged or put in
    an error (see ``_dolapi``); stored URLs carry no key.

What is loaded, and what never is
    Only rows with Classification "Firm". Individual rows (and Vessel / Special Entity
    Designation rows) are skipped while streaming and only counted; their name columns are
    never read. A Firm row with any of Prefix/First/Middle/Last/Suffix filled, or whose Name
    looks like a person (``_dolapi.person_reason``), is skipped too (``persons_skipped``).

Record (record_type 'exclusion', agency 'GSA': SAM is run by GSA; the agency that excluded
the firm is in extra_json)
    native_id 20 hex of sha256 over Name, UEI, CAGE, Excluding Agency, Exclusion Type, Active
    Date (ISO), Address 1, City and State: fields the extract and the API both carry, so the
    fallback does not duplicate extract records. (The extract's SAM Number is unique per row
    in the sample but the API does not return it and its stability is not known; it is kept
    in extra_json.) title the Name; event_date Active Date; resolved_date Termination Date
    only when it is a date not after today (most are far in the future or "Indefinite");
    status Record Status as written ("Active"); amount_usd NULL. extra_json:
    exclusion_type, exclusion_program, excluding_agency, termination_date as written,
    ct_code, additional_comments, cross_reference, creation_date, uei, cage,
    official_url_kind "search_landing_page". official_url ``SEARCH_URL``: SAM has no stable
    public page per exclusion without signing in.
Party
    One 'respondent': Name with Address 1, City, State / Province, Zip Code (5 digits, US)
    and identifiers {uei, cage}.
Withdrawal
    After a full extract run (no limit), firm exclusions no longer in the file get
    withdrawn_at (with the under-half guard of ``_records``).
"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from .. import http
from ..normalize import name_key
from . import _dolapi, _records

SOURCE_ID = "sam_exclusions"
AGENCY = "GSA"
ENV_KEY = "SAM_API_KEY"
EXTRACT_URL = "https://api.sam.gov/data-services/v1/extracts?fileType=EXCLUSION"
API_URL = "https://api.sam.gov/entity-information/v4/exclusions"
SEARCH_URL = "https://sam.gov/search/?index=ex"
MAX_REQUESTS = 5
EXTRACT_RETRIES = 1              # 2 requests at most
API_PAGE_SIZE = 25               # largest size seen working in the samples
COMMIT_EVERY = 5000

EXPECTED = ("Classification", "Name", "Prefix", "First", "Middle", "Last", "Suffix", "Address 1", "Address 2",
            "Address 3", "Address 4", "City", "State / Province", "Country", "Zip Code", "Open Data Flag",
            "Blank (Deprecated)", "Unique Entity ID", "Exclusion Program", "Excluding Agency", "CT Code",
            "Exclusion Type", "Additional Comments", "Active Date", "Termination Date", "Record Status",
            "Cross-Reference", "SAM Number", "CAGE", "NPI", "Creation_Date")
REQUIRED = ("Classification", "Name", "Active Date")
PERSON_COLUMNS = ("Prefix", "First", "Middle", "Last", "Suffix")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "SAM.gov exclusions, firms only",
    "publisher": "U.S. General Services Administration, System for Award Management",
    "home_url": "https://sam.gov/",
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "daily",
    "coverage_note": ("Firms listed in SAM.gov as excluded from federal contracts, subcontracts and assistance, "
                      "from SAM's public exclusions extract. Individuals on the list are not loaded."),
    "known_gaps": ("SAM has no public page per exclusion without signing in, so every record links to the SAM "
                   "exclusions search. Entries removed from the extract show here as withdrawn. Firms whose name "
                   "looks like a person's are not loaded."),
}


# ---------------------------------------------------------------- fetch

def _with_key(url: str, key: str) -> str:
    return url + ("&" if "?" in url else "?") + "api_key=" + quote(key, safe="")


def fetch(tmp_dir) -> dict[str, Path]:
    key = _dolapi.api_key(ENV_KEY)
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"source_id": SOURCE_ID, "requests": 0, "notes": [], "pages": []}
    dest = tmp_dir / "exclusions_extract.zip"
    try:
        manifest["requests"] += EXTRACT_RETRIES + 1          # counted as spent whatever happened
        info = http.download(_with_key(EXTRACT_URL, key), dest, timeout=300, retries=EXTRACT_RETRIES)
        if not zipfile.is_zipfile(dest):
            raise RuntimeError("the extract answer is not a zip file")
        manifest.update({"mode": "extract", "url": EXTRACT_URL, "bytes": info.get("bytes"),
                         "sha256": info.get("sha256")})
        return {"extract": dest, "manifest": _dolapi.write_manifest(tmp_dir, manifest)}
    except Exception as err:  # noqa: BLE001 - message scrubbed, chain dropped
        manifest["notes"].append("extract failed: " + _dolapi.scrub(str(err), key)[:300])
        dest.unlink(missing_ok=True)

    manifest["mode"] = "api_pages"
    paths: dict[str, Path] = {}
    page = 0
    while manifest["requests"] < MAX_REQUESTS:
        params = {"classification": "Firm", "page": page, "size": API_PAGE_SIZE}
        public = API_URL + "?" + urlencode(params)
        manifest["requests"] += 1
        try:
            resp = http.fetch(_with_key(public, key), retries=0, timeout=120)
        except Exception as err:  # noqa: BLE001
            manifest["pages"].append({"url": public, "status": 0, "failed": True,
                                      "error": _dolapi.scrub(type(err).__name__, key)})
            page += 1
            continue
        body = resp.body.replace(key.encode(), b"REDACTED") if key.encode() in resp.body else resp.body
        entry = {"url": public, "status": resp.status}
        manifest["pages"].append(entry)
        try:
            doc = json.loads(body.decode("utf-8", errors="replace")) if resp.status == 200 else None
        except ValueError:
            doc = None
        if not isinstance(doc, dict) or not isinstance(doc.get("excludedEntity"), list):
            entry["failed"] = True
            page += 1
            continue
        name = f"api_page_{page:04d}.json"
        paths[name] = _dolapi.write_page(tmp_dir, name, body)
        entry.update({"file": name, "rows": len(doc["excludedEntity"]), "total_records": doc.get("totalRecords")})
        if len(doc["excludedEntity"]) < API_PAGE_SIZE:
            break
        page += 1
    if not paths:
        raise _dolapi.SourceError("SAM exclusions: the extract and the API pages all failed "
                                  f"({manifest['requests']} requests; {'; '.join(manifest['notes'])})")
    paths["manifest"] = _dolapi.write_manifest(tmp_dir, manifest)
    return paths


# ---------------------------------------------------------------- parsing helpers

def parse_date(value) -> str | None:
    """'2024-10-09' (extract) or '12-18-2006' (API) -> ISO; else None."""
    text = _dolapi.clean(value)
    for fmt in ("%Y-%m-%d", "%m-%d-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _today_iso() -> str:
    return datetime.now().date().isoformat()


def _bump(d: dict, key: str) -> None:
    d[key] = d.get(key, 0) + 1


def build_row(v: dict, stats: dict) -> tuple[dict, list[dict]] | None:
    """(record, parties) for one Firm row in extract column names, or None."""
    name = _dolapi.clean(v.get("Name"))
    if not name:
        _bump(stats["rows_skipped"], "no_name")
        return None
    if any(_dolapi.clean(v.get(c)) for c in PERSON_COLUMNS):
        _bump(stats["persons_skipped"], "person_name_columns_filled")
        return None
    reason = _dolapi.person_reason(name)
    if reason:
        _bump(stats["persons_skipped"], reason)
        return None
    active_raw, term_raw = _dolapi.clean(v.get("Active Date")), _dolapi.clean(v.get("Termination Date"))
    active, term = parse_date(active_raw), parse_date(term_raw)
    if active is None:
        stats["bad_dates"] += 1
    uei, cage = _dolapi.clean(v.get("Unique Entity ID")), _dolapi.clean(v.get("CAGE"))
    agency, etype = _dolapi.clean(v.get("Excluding Agency")), _dolapi.clean(v.get("Exclusion Type"))
    sam_number = _dolapi.clean(v.get("SAM Number"))
    country = _dolapi.clean(v.get("Country")).upper()
    state = _dolapi.clean(v.get("State / Province"))
    us = country in ("USA", "US", "")
    postal = _dolapi.zip5(v.get("Zip Code")) if us else None
    state2 = _dolapi.state2(state) if us else None
    street = ", ".join(x for x in (_dolapi.clean(v.get(f"Address {i}")) for i in (1, 2, 3, 4)) if x)
    city = _dolapi.clean(v.get("City"))
    nid = _records.native_id(name, uei, cage, agency, etype, active or active_raw, _dolapi.clean(v.get("Address 1")),
                             city, state)
    if not sam_number:
        stats["rows_without_sam_number"] += 1
    status = _dolapi.clean(v.get("Record Status")) or None
    extra = {
        "official_url_kind": "search_landing_page",
        "exclusion_type": etype, "exclusion_program": _dolapi.clean(v.get("Exclusion Program")),
        "excluding_agency": agency, "active_date": active, "termination_date": term_raw,
        "ct_code": _dolapi.clean(v.get("CT Code")), "additional_comments": _dolapi.clean(v.get("Additional Comments")),
        "cross_reference": _dolapi.clean(v.get("Cross-Reference")), "creation_date": parse_date(v.get("Creation_Date")),
        "uei": uei, "cage": cage, "country": country, "state_or_province": state if not state2 else None,
        "sam_number": sam_number,
    }
    record = {
        "record_id": f"{SOURCE_ID}:{nid}",
        "native_id": nid,
        "record_type": "exclusion",
        "agency": AGENCY,
        "title": name,
        "summary": None,
        "event_date": active,
        "resolved_date": term if term and term <= _today_iso() else None,
        "status": status,
        "amount_usd": None,
        "amount_kind": None,
        "name_as_written": name,
        "addr_state": state2,
        "addr_city": city or None,
        "addr_postal": postal,
        "official_url": SEARCH_URL,
        "extra_json": _records.compact_json(extra),
    }
    idents = {k: x for k, x in (("uei", uei), ("cage", cage)) if x}
    party = {"role": "respondent", "name": name, "norm": name_key(name), "street": street, "city": city,
             "state": state2, "postal": postal, "identifiers": idents}
    return record, [party]


def api_entity_as_row(e: dict) -> dict:
    """One API ``excludedEntity`` in extract column names (only the columns used)."""
    det = e.get("exclusionDetails") or {}
    ident = e.get("exclusionIdentification") or {}
    addr = e.get("exclusionPrimaryAddress") or {}
    other = e.get("exclusionOtherInformation") or {}
    actions = ((e.get("exclusionActions") or {}).get("listOfActions") or [{}])
    act = actions[0] if actions else {}
    return {
        "Classification": det.get("classificationType"), "Name": ident.get("entityName"),
        "Prefix": ident.get("prefix"), "First": ident.get("firstName"), "Middle": ident.get("middleName"),
        "Last": ident.get("lastName"), "Suffix": ident.get("suffix"),
        "Address 1": addr.get("addressLine1"), "Address 2": addr.get("addressLine2"), "City": addr.get("city"),
        "State / Province": addr.get("stateOrProvinceCode"), "Country": addr.get("countryCode"),
        "Zip Code": addr.get("zipCode"), "Unique Entity ID": ident.get("ueiSAM"), "CAGE": ident.get("cageCode"),
        "Exclusion Program": det.get("exclusionProgram"), "Excluding Agency": det.get("excludingAgencyCode"),
        "Exclusion Type": det.get("exclusionType"), "CT Code": other.get("ctCode"),
        "Additional Comments": other.get("additionalComments"), "Active Date": act.get("activateDate"),
        "Termination Date": act.get("terminationDate"), "Record Status": act.get("recordStatus"),
        "Creation_Date": act.get("createDate"), "SAM Number": None,
    }


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"mode": None, "header": [], "columns_missing": [], "rows_read": 0, "rows_loaded": 0,
                  "classification_counts": {}, "non_firm_rows_skipped": 0, "rows_skipped": {},
                  "persons_skipped": {}, "bad_dates": 0, "rows_without_sam_number": 0, "parties_stored": 0,
                  "status_counts": {}})
    return stats


def _iter_extract(path: Path, stats: dict):
    with zipfile.ZipFile(path) as zf:
        members = [n for n in zf.namelist() if n.upper().endswith(".CSV")]
        if not members:
            raise ValueError(f"{path.name}: no CSV inside the extract zip")
        stats["extract_member"] = members[0]
        with zf.open(members[0]) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline=""))
            header = [h.strip() for h in next(reader, [])]
            stats["header"] = header
            stats["columns_missing"] = [c for c in EXPECTED if c not in header]
            missing = [c for c in REQUIRED if c not in header]
            if missing:
                raise ValueError(f"{members[0]}: required columns {missing} missing; header was {header[:31]}")
            ci = header.index("Classification")
            for row in reader:
                if not row or (len(row) == 1 and not row[0].strip()):
                    continue
                cls = row[ci].strip() if ci < len(row) else ""
                if cls != "Firm":
                    yield cls, None              # person columns of other rows are never read
                    continue
                yield cls, {h: (row[i] if i < len(row) else "") for i, h in enumerate(header)}


def _iter_api(paths: list[Path]):
    for path in paths:
        doc = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        for e in doc.get("excludedEntity") or []:
            cls = _dolapi.clean((e.get("exclusionDetails") or {}).get("classificationType"))
            yield cls, (api_entity_as_row(e) if cls == "Firm" else None)


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load firm exclusions from the extract (or the fallback API pages). ``limit`` caps rows
    read (and turns off withdrawal)."""
    when = _now()
    stats = _new_stats()
    full_list = "extract" in paths
    stats["mode"] = "extract" if full_list else "api_pages"
    if full_list:
        source_path, url = Path(paths["extract"]), EXTRACT_URL
        rows = _iter_extract(source_path, stats)
    else:
        api_paths = [Path(paths[k]) for k in sorted(paths) if k.startswith("api_page")]
        source_path, url = api_paths[0], API_URL + "?classification=Firm"
        rows = _iter_api(api_paths)
    seen: set[str] = set()
    try:
        _records.upsert_source(con, SOURCE)
        capture_id = _records.capture(con, SOURCE_ID, url, source_path, when)
        live_before = _records.live_count(con, SOURCE_ID)
        for cls, v in rows:
            if limit is not None and stats["rows_read"] >= limit:
                break
            stats["rows_read"] += 1
            _bump(stats["classification_counts"], cls or "(blank)")
            if v is None:
                stats["non_firm_rows_skipped"] += 1
                continue
            built = build_row(v, stats)
            if built is None:
                continue
            record, parties = built
            if record["native_id"] in seen:
                _bump(stats["rows_skipped"], "duplicate_key")
                continue
            seen.add(record["native_id"])
            _bump(stats["status_counts"], record["status"] or "(blank)")
            _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
            stats["rows_loaded"] += 1
            stats["parties_stored"] += len(parties)
            if stats["rows_loaded"] % COMMIT_EVERY == 0:
                con.commit()
        if full_list and limit is None:
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        else:
            stats["withdrawal"] = "not run: partial input"
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    stats["capture_id"] = capture_id
    return stats
