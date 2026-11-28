"""HHS-OIG List of Excluded Individuals/Entities (LEIE), entities only.

One `record` (record_type 'exclusion') per business row of the full LEIE download
``UPDATED.csv``, with the business as its one `record_party` (role 'respondent').

What the file is (confirmed from OIG's pages, 2026-11)
    * "LEIE Database & Supplement Downloads": the CSV holds "the entire dataset of all
      exclusions in effect" and is replaced every month; "individuals and entities who have
      been reinstated are removed from this file".
    * "Current LEIE Database Record Layout" (PDF): LASTNAME 20, FIRSTNAME 15, MIDNAME 15,
      BUSNAME 30, GENERAL 20, SPECIALTY 20, UPIN 6, NPI 10, DOB 8, ADDRESS 30, CITY 20, STATE 2,
      ZIP CODE 5, EXCLTYPE 9, EXCLDATE 8, REINDATE 8, WAIVERDATE 8, WAIVERSTATE 2 characters.
      The CSV header (sample of the real file) spells the last two ZIP and WVRSTATE.
    * Seen in a 3,413-row sample of the real file (all business rows: the file sorts rows
      with an empty LASTNAME first): dates are YYYYMMDD; "no date" is written ``0`` (not
      00000000) in REINDATE and WAIVERDATE; NPI is ``0`` when absent; ZIP codes have lost
      their leading zeros (NJ "7xxx", PR "919"), and some are ``0``; DOB is empty on
      business rows; text is plain ASCII; lines end in CRLF.
    * BUSNAME is at most 30 characters, so long names are cut (counted in
      ``stats["busname_at_max_length"]``; matching sees the cut name).

What is loaded, and what never is
    Only rows with BUSNAME filled. Rows with BUSNAME empty are individuals: counted in
    ``stats["individual_rows_skipped"]`` and not stored anywhere. A row with BUSNAME and
    also a LASTNAME/FIRSTNAME/MIDNAME is skipped too (``business_rows_naming_a_person_skipped``)
    so no person's name is ever stored. LASTNAME, FIRSTNAME, MIDNAME and DOB are never
    copied: DOB is only tested for being non-empty on loaded rows
    (``dob_present_on_business_rows``, expected 0), never stored or emitted.

Field rules
    native_id      20 hex of sha256 over BUSNAME, EXCLTYPE, EXCLDATE, ADDRESS, CITY, STATE and
                   the 5-digit ZIP (upper case, spaces collapsed). Rows have no id of their own,
                   and one business excluded at several locations is one row per location (seen
                   in the sample), so the address is part of the key. Consequence: an address
                   correction by OIG withdraws the old record and inserts a new one. NPI is not
                   part of the key, so an NPI added later updates the record. Rows repeating a
                   key already seen are skipped (``rows_skipped["duplicate_key"]``).
    title          BUSNAME (spaces collapsed).
    event_date     EXCLDATE as ISO; unparsable -> NULL, counted in ``bad_dates``.
    status         "Excluded", or "Reinstated <date>" only when REINDATE is a real date (it
                   should never be, since reinstated rows leave the file; counted).
    resolved_date  the REINDATE when it is a real date.
    summary        The exclusion authority from ``EXCLTYPE_TEXT`` (the "Exclusion
                   Authorities" table on OIG's background page, copied verbatim with section
                   and U.S. Code numbers), the GENERAL / SPECIALTY wording, a waiver when
                   WAIVERDATE is a date, and a sentence saying OIG has no page per exclusion.
                   Codes not in the table are given raw and counted in ``excltype_unmapped``.
    official_url   https://exclusions.oig.hhs.gov/ (the LEIE online search). OIG publishes no
                   page per exclusion; the summary says so, and extra_json["official_url_kind"]
                   is "search_landing_page".
    agency         "HHS-OIG". amount_usd NULL (the list carries no amounts).
    party          role 'respondent'; ADDRESS, CITY, STATE and ZIP (zero-padded to 5 digits when
                   3-4 digits, ``zip_zero_padded``; "0" or other shapes -> NULL); NPI in
                   identifiers_json as {"npi": ...} when it is 10 digits and not 0.
    extra_json     excltype, general, specialty, upin, waiver_date, waiver_state, zip_as_written
                   (when padded), busname_may_be_cut (when 30 characters), official_url_kind.

Idempotency and disappearance
    As echo.py (see ``_records``): upserts, parties replaced with their record, and after a
    full run (no limit) records no longer in the file get withdrawn_at; for this list that
    usually means the entity was reinstated. A run that saw under half of the live records
    withdraws nothing (``withdrawal_skipped``).
"""
from __future__ import annotations

import csv
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from .. import http
from ..normalize import name_key
from . import _records

SOURCE_ID = "hhs_oig_leie"
URL = "https://oig.hhs.gov/exclusions/downloadables/UPDATED.csv"
SEARCH_URL = "https://exclusions.oig.hhs.gov/"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "HHS-OIG List of Excluded Individuals/Entities (LEIE), entities only",
    "publisher": "U.S. Department of Health and Human Services, Office of Inspector General",
    "home_url": "https://oig.hhs.gov/exclusions/leie-database-supplement-downloads/",
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "monthly",
    "coverage_note": ("Businesses currently excluded by HHS-OIG from Medicare, Medicaid and all other Federal "
                      "health care programs, one row per listed location. Individuals on the list are not "
                      "loaded."),
    "known_gaps": ("OIG removes reinstated exclusions from the file, so they show here as withdrawn, not as "
                   "reinstated. Business names are cut at 30 characters. The public file has no EIN; OIG "
                   "asks users to verify an identity with its online search. OIG publishes no page per "
                   "exclusion, so every row links to the online search. ZIP codes lose leading zeros in the "
                   "file and are zero-padded here."),
}

EXPECTED = ("LASTNAME", "FIRSTNAME", "MIDNAME", "BUSNAME", "GENERAL", "SPECIALTY", "UPIN", "NPI", "DOB",
            "ADDRESS", "CITY", "STATE", "ZIP", "EXCLTYPE", "EXCLDATE", "REINDATE", "WAIVERDATE", "WVRSTATE")
REQUIRED = ("BUSNAME", "EXCLTYPE", "EXCLDATE")
ALIASES = {"ZIP CODE": "ZIP", "ZIPCODE": "ZIP", "WAIVERSTATE": "WVRSTATE"}   # layout PDF spellings
PERSON_COLUMNS = ("LASTNAME", "FIRSTNAME", "MIDNAME")
BUSNAME_MAX = 30
COMMIT_EVERY = 5000

# EXCLTYPE code -> (Social Security Act section, 42 USC section, OIG's description).
# Copied from the "Exclusion Authorities" tables of
# https://oig.hhs.gov/exclusions/background-information-exclusion-authorities/ (read 2026-11-28).
# The codes as the file writes them are confirmed for 1128a1-a4, 1128b1-b8, 1128b11, 1128b14
# (sample); the spellings of the 1128b8A, 1128b9/b10/b12/b13/b15/b16, 1128c3Gi/ii and 1156 codes
# are assumed from that pattern. Codes seen in the file but not described in OIG's table:
# 1128Aa, 1160, BRCH SA, BRCH CIA (left raw, counted in stats["excltype_unmapped"]).
_P5, _P3 = "Minimum Period: 5 years", "Baseline Period: 3 years"
EXCLTYPE_TEXT = {
    "1128a1": ("1128(a)(1)", "1320a-7(a)(1)", f"Conviction of program-related crimes. {_P5}"),
    "1128a2": ("1128(a)(2)", "1320a-7(a)(2)", f"Conviction relating to patient abuse or neglect. {_P5}"),
    "1128a3": ("1128(a)(3)", "1320a-7(a)(3)", f"Felony conviction relating to health care fraud. {_P5}"),
    "1128a4": ("1128(a)(4)", "1320a-7(a)(4)", f"Felony conviction relating to controlled substance. {_P5}"),
    "1128c3Gi": ("1128(c)(3)(G)(i)", "1320a-7(c)(3)(G)(i)",
                 "Conviction of second mandatory exclusion offense. Minimum Period: 10 years"),
    "1128c3Gii": ("1128(c)(3)(G)(ii)", "1320a-7(c)(3)(G)(ii)",
                  "Conviction of third or more mandatory exclusion offenses. Permanent Exclusion"),
    "1128b1": ("1128(b)(1)", "1320a-7(b)(1)",
               f"(A) Misdemeanor conviction relating to health care fraud. {_P3}; or (B) Conviction relating "
               f"to fraud in non-health care programs. {_P3}"),
    "1128b2": ("1128(b)(2)", "1320a-7(b)(2)", f"Conviction relating to obstruction of an investigation or audit. {_P3}"),
    "1128b3": ("1128(b)(3)", "1320a-7(b)(3)", f"Misdemeanor conviction relating to controlled substance. {_P3}"),
    "1128b4": ("1128(b)(4)", "1320a-7(b)(4)", "License revocation, suspension, or surrender. Minimum Period: "
               "Period imposed by the state licensing authority."),
    "1128b5": ("1128(b)(5)", "1320a-7(b)(5)", "Exclusion or suspension under federal or state health care program. "
               "Minimum Period: No less than the period imposed by federal or state health care program."),
    "1128b6": ("1128(b)(6)", "1320a-7(b)(6)", "Claims for excessive charges, unnecessary services or services which "
               "fail to meet professionally recognized standards of health care, or failure of an HMO to furnish "
               "medically necessary services. Minimum Period: 1 year"),
    "1128b7": ("1128(b)(7)", "1320a-7(b)(7)", "Fraud, kickbacks, and other prohibited activities. Minimum Period: None"),
    "1128b8": ("1128(b)(8)", "1320a-7(b)(8)", "Entities controlled by a sanctioned individual. Minimum Period: Same "
               "as length of individual's exclusion."),
    "1128b8A": ("1128(b)(8)(A)", "1320a-7(b)(8)(A)", "Entities controlled by a family or household member of an "
                "excluded individual and where there has been a transfer of ownership/control. Minimum Period: "
                "Same as length of individual's exclusion."),
    "1128b12": ("1128(b)(12)", "1320a-7(b)(12)", "Failure to grant immediate access. Minimum Period: None"),
    "1128b13": ("1128(b)(13)", "1320a-7(b)(13)", "Failure to take corrective action. Minimum Period: None"),
    "1128b14": ("1128(b)(14)", "1320a-7(b)(14)", "Default on health education loan or scholarship obligations. "
                "Minimum Period: Until default or obligation has been resolved."),
    "1128b15": ("1128(b)(15)", "1320a-7(b)(15)", "Individuals controlling a sanctioned entity. Minimum Period: Same "
                "as length of entity's exclusion."),
    "1128b16": ("1128(b)(16)", "1320a-7(b)(16)", "Making false statement or misrepresentations of material fact. "
                "Minimum period: None."),
    "1156": ("1156", "1320c-5", "Failure to meet statutory obligations of practitioners and providers to provide "
             "medically necessary services meeting professionally recognized standards of health care (Quality "
             "Improvement Organization (QIO) findings). Minimum Period: 1 year"),
}
for _code in ("1128b9", "1128b10", "1128b11"):
    EXCLTYPE_TEXT[_code] = (_code.replace("1128b", "1128(b)(") + ")", _code.replace("1128b", "1320a-7(b)(") + ")",
                            "Failure to disclose required information, supply requested information on "
                            "subcontractors and suppliers; or supply payment information. Minimum Period: None")
_EXCLTYPE_FOLD = {k.casefold(): k for k in EXCLTYPE_TEXT}
MANDATORY = frozenset(("1128a1", "1128a2", "1128a3", "1128a4", "1128c3Gi", "1128c3Gii"))

_SPACES = re.compile(r"\s+")
NO_PAGE = ("OIG publishes no page per exclusion; the link opens the LEIE online search, where the entry can be "
           "looked up by name.")


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    dest = Path(tmp_dir) / "UPDATED.csv"
    http.download(URL, dest, timeout=300)
    return {"leie": dest}


# ---------------------------------------------------------------- parsing helpers

def _clean(value: str | None) -> str:
    return _SPACES.sub(" ", value or "").strip()


def parse_date(value: str | None) -> str | None:
    """'20200319' -> '2020-03-19'. '0', '00000000', blank or bad -> None."""
    value = (value or "").strip()
    if not value or set(value) == {"0"}:
        return None
    try:
        return datetime.strptime(value, "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def zip5(value: str | None, stats: dict | None = None) -> str | None:
    """5-digit ZIP. 3-4 digit values get their lost leading zeros back; 9 digits or ZIP+4 are
    cut to 5; '0', blank and other shapes give None."""
    value = (value or "").strip()
    digits = value.replace("-", "")
    if not digits.isdigit() or set(digits) == {"0"}:
        if stats is not None and value and value != "0":
            stats["zip_other_shape"] += 1
        return None
    if len(digits) in (3, 4):
        if stats is not None:
            stats["zip_zero_padded"] += 1
        return digits.zfill(5)
    if len(digits) == 5:
        return digits
    if len(digits) == 9:
        return digits[:5]
    if stats is not None:
        stats["zip_other_shape"] += 1
    return None


def excltype_code(raw: str) -> str | None:
    raw = (raw or "").strip()
    if raw in EXCLTYPE_TEXT:
        return raw
    return _EXCLTYPE_FOLD.get(raw.replace(" ", "").casefold())


def authority_text(raw: str) -> str:
    code = excltype_code(raw)
    if code is None:
        return (f"Excluded from participation in all Federal health care programs by HHS-OIG; exclusion type "
                f"{raw.strip() or '(blank)'} as written in the list (this code is not described in OIG's table of "
                "exclusion authorities).")
    act, usc, text = EXCLTYPE_TEXT[code]
    kind = "Mandatory" if code in MANDATORY else "Permissive"
    scope = "Medicare and State health care programs" if code == "1156" else "all Federal health care programs"
    return (f"Excluded from participation in {scope} by HHS-OIG. {kind} exclusion under "
            f"section {act} of the Social Security Act (42 U.S.C. {usc}): {text}")


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


# ---------------------------------------------------------------- one row

def build_row(col, stats: dict) -> tuple[dict, list[dict]] | None:
    """(record, parties) for one CSV row, or None when the row is not loaded. ``col(name)``
    returns the stripped cell or ''."""
    busname = _clean(col("BUSNAME"))
    if not busname:
        stats["individual_rows_skipped"] += 1
        return None
    if any(col(c) for c in PERSON_COLUMNS):
        stats["business_rows_naming_a_person_skipped"] += 1
        return None
    if col("DOB"):
        stats["dob_present_on_business_rows"] += 1      # counted only; never stored
    if len(busname) >= BUSNAME_MAX:
        stats["busname_at_max_length"] += 1

    raw_type = col("EXCLTYPE")
    code = excltype_code(raw_type)
    _bump(stats["excltype_counts"], raw_type or "(blank)")
    if code is None:
        _bump(stats["excltype_unmapped"], raw_type or "(blank)")

    excl_raw = col("EXCLDATE")
    event = parse_date(excl_raw)
    if event is None:
        stats["bad_dates"] += 1
    rein_raw, waiver_raw = col("REINDATE"), col("WAIVERDATE")
    rein, waiver = parse_date(rein_raw), parse_date(waiver_raw)
    if rein:
        stats["reindate_real_dates"] += 1
    else:
        _bump(stats["reindate_values"], rein_raw or "(blank)")
    if waiver:
        stats["waiverdate_real_dates"] += 1
    else:
        _bump(stats["waiverdate_values"], waiver_raw or "(blank)")

    zip_raw = col("ZIP")
    postal = zip5(zip_raw, stats)
    state = col("STATE").upper()
    if state and not re.fullmatch(r"[A-Z]{2}", state):
        _bump(stats["state_other_shape"], state)
    npi = col("NPI")
    idents = {}
    if npi.isdigit() and len(npi) == 10 and set(npi) != {"0"}:
        idents["npi"] = npi
        stats["npi_present"] += 1
    elif npi and set(npi) != {"0"}:
        stats["npi_other_shape"] += 1

    street, city = _clean(col("ADDRESS")), _clean(col("CITY"))
    general, specialty = _clean(col("GENERAL")), _clean(col("SPECIALTY"))
    summary = [authority_text(raw_type)]
    listed = " / ".join(x for x in (general, specialty) if x)
    if listed:
        summary.append(f"Listed by OIG as: {listed}.")
    if waiver:
        summary.append(f"OIG lists a waiver dated {waiver}" + (f" for {col('WVRSTATE')}." if col("WVRSTATE") else "."))
    summary.append(NO_PAGE)

    nid = _records.native_id(busname, raw_type, excl_raw, street, city, state, postal or "")
    extra = {"excltype": raw_type, "general": general, "specialty": specialty, "upin": col("UPIN"),
             "waiver_date": waiver, "waiver_state": col("WVRSTATE"),
             "zip_as_written": zip_raw if postal and postal != zip_raw else None,
             "busname_may_be_cut": True if len(busname) >= BUSNAME_MAX else None,
             "official_url_kind": "search_landing_page"}
    record = {
        "record_id": f"{SOURCE_ID}:{nid}",
        "native_id": nid,
        "record_type": "exclusion",
        "agency": "HHS-OIG",
        "title": busname,
        "summary": " ".join(summary),
        "event_date": event,
        "resolved_date": rein,
        "status": f"Reinstated {rein}" if rein else "Excluded",
        "amount_usd": None,
        "amount_kind": None,
        "name_as_written": busname,
        "addr_state": state or None,
        "addr_city": city or None,
        "addr_postal": postal,
        "official_url": SEARCH_URL,
        "extra_json": _records.compact_json(extra),
    }
    party = {"role": "respondent", "name": busname, "norm": name_key(busname), "street": street, "city": city,
             "state": state, "postal": postal, "identifiers": idents}
    return record, [party]


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({
        "header": [], "columns_missing": [], "columns_unexpected": [], "rows_read": 0, "rows_loaded": 0,
        "individual_rows_skipped": 0, "business_rows_naming_a_person_skipped": 0, "rows_skipped": {},
        "dob_present_on_business_rows": 0, "busname_at_max_length": 0, "excltype_counts": {},
        "excltype_unmapped": {}, "bad_dates": 0, "reindate_real_dates": 0, "reindate_values": {},
        "waiverdate_real_dates": 0, "waiverdate_values": {}, "zip_zero_padded": 0, "zip_other_shape": 0,
        "state_other_shape": {}, "npi_present": 0, "npi_other_shape": 0, "rows_with_replacement_chars": 0,
        "short_rows": 0,
    })
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load business exclusions from paths["leie"] (UPDATED.csv). ``limit`` caps the rows
    read (and turns off withdrawal). Returns stats."""
    path = Path(paths["leie"])
    when = _now()
    stats = _new_stats()
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        header = [ALIASES.get(h.strip().upper(), h.strip().upper()) for h in next(reader, [])]
        stats["header"] = header
        stats["columns_missing"] = [c for c in EXPECTED if c not in header]
        stats["columns_unexpected"] = [c for c in header if c not in EXPECTED]
        missing = [c for c in REQUIRED if c not in header]
        if missing:
            raise ValueError(f"{path.name}: required columns {missing} missing; header was {header[:30]}")
        index = {name: i for i, name in enumerate(header)}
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

                def col(name, row=row):
                    i = index.get(name)
                    return row[i].strip() if i is not None and i < len(row) else ""

                built = build_row(col, stats)
                if built is None:
                    continue
                record, parties = built
                if record["native_id"] in seen:
                    _bump(stats["rows_skipped"], "duplicate_key")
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
    for key in ("excltype_counts", "excltype_unmapped", "reindate_values", "waiverdate_values", "state_other_shape"):
        stats[key] = dict(Counter(stats[key]).most_common(40))
    return stats
