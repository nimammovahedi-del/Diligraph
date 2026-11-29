"""OCC enforcement actions (the Comptroller's EASearch CSV export), institutions and companies only.

One `record` (record_type 'enforcement_action') per row of
``https://apps.occ.gov/EASearch/Search/ExportToCsv`` that is about an institution or a company,
with that organisation as a `record_party` (role 'respondent').

What the file is (from a copy fetched 2026-11-29, cut at 900 KB: 4,471 whole rows)
    Header: Institution, CharterNumber, Company, Individual, Location, TypeCode, Type, Amount,
    StartDate, StartDocuments, TerminationDate, TerminationDocuments, DocketNumber,
    SubjectMatters. Dates are MM/DD/YYYY (1987 onwards). Location is "<City>, <ST>" (the
    institution's own place; empty for most Company-only rows). A row names an Individual
    (2,430 of the 4,471: an action against a person, with the bank the person was affiliated
    with in Institution) or not (2,041: an action against the institution, or against a company
    such as a bank service provider: then Institution is empty or "N/A" and Company holds its
    name). TypeCode/Type: CMP "Civil Money Penalty (CMP)", FA "Formal Agreement", C&D, REST
    "C&D or PC&D Requiring Restitution", PCAD, SEC, CD, GLBA, Notice, SASO, and for persons
    Prohibition, 1829, Suspension. Amount is "0.00", a figure, or "See Order" (restitution).
    TerminationDate is a date, empty, or "N/A" (penalties). DocketNumber is empty in 1,322 of
    the 2,041 organisation rows and is shared by rows of one action against several
    institutions or companies (and by the C&D and CMP of one case). StartDocuments is the
    OCC's document number ("AA-ENF-2024-110", "2011-053", "99-115"; once two joined by "; ").

What is loaded, and what never is
    Rows with Individual filled are skipped whole (``individual_rows_skipped``): nothing of
    such a row is stored, not even its institution. Organisation rows: the action is against
    the Company when Company is filled (Institution then names the bank it is tied to, as
    Institution does for an Individual: "First Central Bank, N.A." + "JayEast Development",
    "Capital One, National Association" + "Capital One Home Loans"; 35 rows), else against the
    Institution ("N/A" counts as empty). The respondent is that organisation; on a Company row
    a named Institution is a second party with role 'institution' (a role the matcher does not
    read), carrying Location and the charter number. When Company and Institution are the same
    name there is one party. Institution names with a CharterNumber are chartered institutions
    and are not put through the person test (it reads "Citibank, N.A." as initials); every
    Company name, and an Institution without a CharterNumber, goes through
    ``match.person_reason`` (dotted forms such as N.A. read as one word) and the row is skipped
    (``persons_skipped``) when it reads like a person.

Field rules
    native_id      "<docket or start document>-<TypeCode>-<8 hex>" (non-alphanumerics -> "-"),
                   the hex over (CharterNumber or Institution, Company, StartDate,
                   StartDocuments): one docket names several banks (Bank of China, three
                   charters) or companies,
                   plus "-<n>" for the n-th row with the same four values (none in the
                   sample). A row repeating an earlier row in every column is skipped
                   (``rows_skipped["duplicate_row"]``). Termination fields are not in the key,
                   so a termination updates the record.
    title          the party name as written; summary the Type as written.
    event_date     StartDate; resolved_date TerminationDate (bad values -> NULL, ``bad_dates``).
    status         "Terminated" when TerminationDate is a date, "Active" when it is empty,
                   NULL when "N/A" (a penalty has no termination). The CSV has no status
                   column; these two words are the EASearch page's own reading of the column.
    amount_usd     Amount when it is a number > 0; amount_kind 'penalty' (CMP), 'restitution'
                   (REST) or 'amount' (anything else). "See Order" -> NULL
                   (extra_json.amount_as_written).
    official_url   ``DOC_URL`` for the first StartDocuments number when it looks like an OCC
                   document number (``_DOC_NUMBER``); else the EASearch page. The pattern is
                   the link the EASearch result page itself uses for the AA-... numbers of
                   2025-2026; for older numbers ("2011-053", "99-115") it is the same pattern,
                   not seen in a sample. extra_json.official_url_kind says which.
    party          name; on the Institution party addr_city/addr_state from Location (state
                   upper-cased; also the record's addr_*) and identifiers
                   {"occ_charter": CharterNumber}. A Company respondent carries no address
                   (Location is the institution's). No register entity carries an
                   OCC charter number yet (``fdic`` stores fdic_cert, rssd and lei only), so the
                   identifier rule of the matcher cannot use it today.
    extra_json     type_code, docket_number, start_documents, termination_documents (lists),
                   termination_as_written ("N/A"), subject_matters (list), institution (on a
                   Company row), amount_as_written, official_url_kind.

Fetch (route check of 2026-11-29)
    The bare export URL was refused from the runners ("connection refused"), while the same
    export in the search form's q= shape (``?q=&startDteMin=01/01/2026``, route r_occ_export_q)
    answered with text/csv. ``fetch`` tries the q= form with a date floor of 1980 (all actions),
    then ``?q=`` alone, then the exact form that answered (this year's actions only, read as a
    partial list), then the bare URL; each with the request shapes plain, ordinary Accept
    headers, keep-alive (``_routes_a``). GUESS: the widened date floor and the bare ``?q=`` were
    not seen in a route check; a "full" answer without any action older than last year is read
    as partial. When no export answers, the HTML search page in the q= form (r_occ_search_q,
    one page of about ten rows, same columns) is converted to the export's columns, as a partial
    list. The search form page itself (r_shape_ka_occ_easearch, r_wb_occ_easearch) and the
    www.occ.gov information page (r_occ_www_ea) hold no action rows and are not used.
    ``fetch_log.json`` records each attempt.

Idempotency and disappearance: as ``_records`` (upserts; parties replaced with their record;
after a full run, rows gone from the file get withdrawn_at; a run that saw under half of the
live records, or read a partial list, withdraws nothing).
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .. import http  # noqa: F401  (tests patch http through this name)
from ..match import person_reason
from ..normalize import name_key
from . import _records, _routes_a

SOURCE_ID = "occ_enforcement"
AGENCY = "OCC"
URL = "https://apps.occ.gov/EASearch/Search/ExportToCsv"
SEARCH_URL = "https://apps.occ.gov/EASearch"
DOC_URL = "https://occ.gov/static/enforcement-actions/ea{doc}.pdf"
TIMEOUT = 180
EXPORT_FLOOR_YEAR = 1980         # before the first action (1987)

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "OCC enforcement actions",
    "publisher": "Office of the Comptroller of the Currency",
    "home_url": SEARCH_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": ("Enforcement actions the Office of the Comptroller of the Currency publishes against national "
                      "banks, federal savings associations and their service providers since 1987 (formal "
                      "agreements, cease and desist orders, civil money penalties, restitution orders and others), "
                      "from the OCC's full CSV export. Actions against individuals are not loaded."),
    "known_gaps": ("Older actions often have no docket number. Links to the order document follow the OCC's "
                   "document-number pattern and fall back to the search page when the number does not fit it. "
                   "Restitution amounts written 'See Order' are not loaded. When the OCC's full export does not answer, "
                   "only the actions of the current year (or one page of the search) are read and older actions keep "
                   "their last loaded state."),
}

EXPECTED = ("Institution", "CharterNumber", "Company", "Individual", "Location", "TypeCode", "Type", "Amount",
            "StartDate", "StartDocuments", "TerminationDate", "TerminationDocuments", "DocketNumber",
            "SubjectMatters")
REQUIRED = ("Institution", "Company", "Individual", "TypeCode", "StartDate")
COMMIT_EVERY = 1000
AMOUNT_KIND = {"CMP": "penalty", "REST": "restitution"}

_SPACES = re.compile(r"\s+")
_NON_ID = re.compile(r"[^A-Za-z0-9]+")
_DOC_NUMBER = re.compile(r"^(?:[A-Z]{2,3}-)*(?:\d{2}|\d{4})-\d{1,4}[A-Z]?$")
_DOTTED_FORM = re.compile(r"\b(?:[A-Za-z]\.\s?)+[A-Za-z]\b\.?")
_STATE = re.compile(r"^[A-Za-z]{2}$")
_NUMBER = re.compile(r"^\$?\s*[\d,]+(?:\.\d+)?$")


# ---------------------------------------------------------------- fetch

def export_attempts(year: int) -> list[tuple[str, str, str]]:
    """(name, url, scope) in the order tried. scope 'full' or 'partial' (a date-limited list)."""
    return [
        # the q= form that answered with text/csv on 2026-11-29 (r_occ_export_q), widened to 1980
        ("export_q_since_1980", f"{URL}?q=&startDteMin={quote('01/01/' + str(EXPORT_FLOOR_YEAR), safe='')}", "full"),
        ("export_q", f"{URL}?q=", "full"),
        # the exact form that answered (actions started this year only)
        ("export_q_this_year", f"{URL}?q=&startDteMin={quote(f'01/01/{year}', safe='')}", "partial"),
        ("export_plain", URL, "full"),          # the old URL: refused ("connection refused") on 2026-11-29
    ]


def _is_export(body: bytes) -> bool:
    return body.lstrip(b"\xef\xbb\xbf").lstrip()[:40].lower().startswith(b"institution,")


def _oldest_year(path: Path) -> int | None:
    years = []
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        header = [h.strip() for h in next(reader, [])]
        if "StartDate" not in header:
            return None
        i = header.index("StartDate")
        for row in reader:
            d = parse_date(row[i] if i < len(row) else "")
            if d:
                years.append(int(d[:4]))
    return min(years) if years else None


def fetch(tmp_dir) -> dict[str, Path]:
    """The CSV export, tried in the forms of ``export_attempts`` and each with the request shapes
    of ``_routes_a`` (plain, then ordinary Accept headers, then keep-alive). When no export
    answers, the HTML search page in the q= form (r_occ_search_q: one page of results) is read
    into the same CSV columns. ``fetch_log.json`` says which form gave the file and whether it
    is the full list; a partial list never withdraws records."""
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    dest = out / "occ_enforcement.csv"
    year = datetime.now().year
    log: dict = {"attempts": []}
    for name, url, scope in export_attempts(year):
        resp, shape = _routes_a.get(url, shapes=("plain", "browserish", "keepalive"), accept=None,
                                    timeout=TIMEOUT)
        ok = resp.status == 200 and _is_export(resp.body)
        log["attempts"].append({"form": name, "shape": shape, "status": resp.status, "csv": ok})
        if not ok:
            continue
        dest.write_bytes(resp.body)
        oldest = _oldest_year(dest)
        if scope == "full" and (oldest is None or oldest >= year - 1):
            scope = "partial"           # a "full" form that came back with this year's actions only
            log["note"] = f"{name} held no action older than {year - 1}; read as partial"
        log.update({"form": name, "url": url, "shape": shape, "scope": scope, "oldest_year": oldest})
        break
    else:
        url = f"{SEARCH_URL}/?q=&startDteMin={quote(f'01/01/{year}', safe='')}&pageSize=100"
        resp, shape = _routes_a.get(url, timeout=TIMEOUT)
        rows = parse_search_page(resp.body.decode("utf-8", errors="replace")) if resp.status == 200 else []
        log["attempts"].append({"form": "search_page", "shape": shape, "status": resp.status, "rows": len(rows)})
        if not rows:
            raise RuntimeError("OCC enforcement: no CSV export and no search result answered: "
                               + "; ".join(f"{a['form']} {a['shape']} HTTP {a['status'] or 'no answer'}"
                                           for a in log["attempts"]))
        with open(dest, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(EXPECTED)
            w.writerows([r.get(c, "") for c in EXPECTED] for r in rows)
        log.update({"form": "search_page", "url": url, "shape": shape, "scope": "partial"})
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    return {"occ": dest, "fetch_log": log_path}


# The search page's cells (data-th) -> export columns. Type: code is the cell text, label its title.
_SEARCH_CELLS = {"Institution": "Institution", "Charter Number": "CharterNumber", "Company Name": "Company",
                 "Individual": "Individual", "City, State": "Location", "Amount": "Amount",
                 "Start Date": "StartDate", "Start Doc": "StartDocuments", "Termination Date": "TerminationDate",
                 "Termination Doc": "TerminationDocuments", "Docket Number": "DocketNumber",
                 "Subject Matters": "SubjectMatters"}
_RESULT_ROW = re.compile(r'<tr class="show-results">(.*?)</tr>', re.S)
_CELL = re.compile(r'<td\b[^>]*data-th="([^"]+)"[^>]*>(.*?)</td>', re.S)
_TYPE_TITLE = re.compile(r'<span title="([^"]*)"')
_TAG = re.compile(r"<[^>]+>")


def _cell_text(fragment: str) -> str:
    return _clean(html.unescape(_TAG.sub(" ", fragment)).replace("\xa0", " "))


def parse_search_page(body: str) -> list[dict]:
    """Rows of an EASearch result page as dicts keyed by the export's column names."""
    rows = []
    for tr in _RESULT_ROW.findall(body):
        row = {}
        for label, cell in _CELL.findall(tr):
            if label == "Type":
                t = _TYPE_TITLE.search(cell)
                row["TypeCode"] = _cell_text(cell)
                row["Type"] = html.unescape(t.group(1)).strip() if t else ""
            elif label in _SEARCH_CELLS:
                text = _cell_text(cell)
                if label == "Amount":
                    text = text.replace("$", "").replace(",", "")
                row[_SEARCH_CELLS[label]] = text
        if row:
            rows.append(row)
    return rows


# ---------------------------------------------------------------- helpers

def _clean(value: str | None) -> str:
    return _SPACES.sub(" ", value or "").strip()


def parse_date(value: str | None) -> str | None:
    value = (value or "").strip()
    try:
        return datetime.strptime(value, "%m/%d/%Y").date().isoformat() if value else None
    except ValueError:
        return None


def split_location(value: str) -> tuple[str | None, str | None]:
    """'Canton, MA' -> ('Canton', 'MA'); anything else -> (None, None)."""
    city, _, state = _clean(value).rpartition(",")
    city, state = city.strip(), state.strip()
    if city and _STATE.match(state):
        return city, state.upper()
    return None, None


def documents(value: str) -> list[str]:
    return [d for d in (_clean(x) for x in (value or "").split(";")) if d and d.upper() != "N/A"]


def official_url(start_docs: list[str]) -> tuple[str, str]:
    doc = start_docs[0] if start_docs else ""
    if _DOC_NUMBER.match(doc):
        return DOC_URL.format(doc=doc), "document"
    return SEARCH_URL, "search_page"


def amount(raw: str) -> float | None:
    try:
        value = float((raw or "").replace(",", "").replace("$", "").strip())
    except ValueError:
        return None
    return value if value > 0 else None


def _undot(name: str) -> str:
    return _DOTTED_FORM.sub(lambda m: m.group(0).replace(".", "").replace(" ", ""), name)


def _slug(text: str) -> str:
    return _NON_ID.sub("-", text).strip("-")


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


# ---------------------------------------------------------------- one row

def build_row(col, stats: dict):
    if col("Individual"):
        stats["individual_rows_skipped"] += 1
        return None
    institution = _clean(col("Institution"))
    if institution.upper() == "N/A":
        institution = ""
    company = _clean(col("Company"))
    charter = _clean(col("CharterNumber"))
    if not (institution or company):
        _bump(stats["rows_skipped"], "no_organisation")
        return None
    same = bool(institution and company and name_key(company) == name_key(institution))
    on_company = bool(company) and not same        # the action is against the Company
    name = company if on_company else institution
    if on_company or not charter:
        reason = person_reason(_undot(name))
        if reason:
            _bump(stats["persons_skipped"], reason)
            _bump(stats["rows_skipped"], "name_reads_like_person")
            return None
    city, state = split_location(col("Location"))
    if col("Location") and not state:
        stats["bad_locations"] += 1
    code = _clean(col("TypeCode"))
    type_label = _clean(col("Type"))
    _bump(stats["type_counts"], code or "(none)")

    start_raw, term_raw = col("StartDate"), col("TerminationDate")
    event, term = parse_date(start_raw), parse_date(term_raw)
    if event is None:
        stats["bad_dates"] += 1
    term_na = term_raw.upper() == "N/A"
    if term_raw and not term_na and term is None:
        stats["bad_dates"] += 1
    status = "Terminated" if term else (None if term_na or (term_raw and term is None) else "Active")
    _bump(stats["status_counts"], status or "(none)")

    raw_amount = col("Amount")
    value = amount(raw_amount)
    if value is not None:
        stats["amounts_loaded"] += 1
    amount_text = raw_amount if raw_amount and not _NUMBER.match(raw_amount) else None
    if amount_text:
        _bump(stats["amount_not_a_number"], amount_text)
    start_docs, term_docs = documents(col("StartDocuments")), documents(col("TerminationDocuments"))
    official, kind = official_url(start_docs)
    if kind == "search_page":
        stats["official_url_search_page"] += 1

    ident = {"occ_charter": charter} if charter else {}
    if on_company:
        parties = [{"role": "respondent", "name": name, "norm": name_key(name), "identifiers": {}}]
        if institution:
            stats["company_rows_with_institution"] += 1
            parties.append({"role": "institution", "name": institution, "norm": name_key(institution),
                            "city": city, "state": state, "identifiers": ident})
        own_city = own_state = None
    else:
        parties = [{"role": "respondent", "name": name, "norm": name_key(name), "city": city, "state": state,
                    "identifiers": ident}]
        own_city, own_state = city, state
    stats["parties_stored"] += len(parties)

    docket = _clean(col("DocketNumber"))
    subjects = [s for s in (_clean(x) for x in col("SubjectMatters").split(";")) if s]
    extra = {"type_code": code, "docket_number": docket, "start_documents": start_docs,
             "termination_documents": term_docs, "termination_as_written": term_raw if term_na else None,
             "subject_matters": subjects,
             "institution": institution if on_company and institution else None,
             "amount_as_written": amount_text,
             "official_url_kind": kind}
    record = {
        "record_type": "enforcement_action",
        "agency": AGENCY,
        "title": name,
        "summary": type_label or code or None,
        "event_date": event,
        "resolved_date": term,
        "status": status,
        "amount_usd": value,
        "amount_kind": (AMOUNT_KIND.get(code, "amount") if value is not None else None),
        "name_as_written": name,
        "addr_state": own_state,
        "addr_city": own_city,
        "addr_postal": None,
        "official_url": official,
        "extra_json": _records.compact_json(extra),
    }
    base = _slug(docket or (start_docs[0] if start_docs else "") or "row")
    digest = hashlib.sha256("|".join(" ".join(p.upper().split()) for p in
                                     (charter or institution, company, start_raw,
                                                    col("StartDocuments"))).encode()).hexdigest()[:8]
    nid = f"{base}-{_slug(code) or 'NA'}-{digest}"
    return record, parties, nid


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({
        "header": [], "columns_missing": [], "rows_read": 0, "rows_loaded": 0, "individual_rows_skipped": 0,
        "rows_skipped": {}, "persons_skipped": {}, "type_counts": {}, "status_counts": {}, "bad_dates": 0,
        "bad_locations": 0, "company_rows_with_institution": 0, "amounts_loaded": 0, "amount_not_a_number": {}, "official_url_search_page": 0, "parties_stored": 0,
        "repeated_keys": 0,
    })
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load organisation rows from paths["occ"] (the EASearch CSV export). ``limit`` caps the
    rows read (and turns off withdrawal). Returns stats."""
    path = Path(paths["occ"])
    when = _now()
    stats = _new_stats()
    log = {}
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log = {}
    partial = log.get("scope") == "partial"
    stats["fetch_form"] = log.get("form")
    stats["fetch_shape"] = log.get("shape")
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        header = [h.strip() for h in next(reader, [])]
        stats["header"] = header
        stats["columns_missing"] = [c for c in EXPECTED if c not in header]
        missing = [c for c in REQUIRED if c not in header]
        if missing:
            raise ValueError(f"{path.name}: required columns {missing} missing; header was {header[:20]}")
        index = {name: i for i, name in enumerate(header)}
        try:
            _records.upsert_source(con, SOURCE)
            capture_id = _records.capture(con, SOURCE_ID, log.get("url") or URL, path, when)
            live_before = _records.live_count(con, SOURCE_ID)
            seen: set[str] = set()
            key_count: Counter = Counter()
            full_rows: set[tuple] = set()
            for row in reader:
                if not row or not any(c.strip() for c in row):
                    continue
                if limit is not None and stats["rows_read"] >= limit:
                    break
                stats["rows_read"] += 1

                def col(name, row=row):
                    i = index.get(name)
                    return row[i].strip() if i is not None and i < len(row) else ""

                built = build_row(col, stats)
                if built is None:
                    continue
                record, parties, nid = built
                full = tuple(_clean(c) for c in row)
                if full in full_rows:
                    _bump(stats["rows_skipped"], "duplicate_row")
                    stats["parties_stored"] -= len(parties)
                    continue
                full_rows.add(full)
                key_count[nid] += 1
                if key_count[nid] > 1:
                    stats["repeated_keys"] += 1
                    nid = f"{nid}-{key_count[nid]}"
                record["record_id"] = f"{SOURCE_ID}:{nid}"
                record["native_id"] = nid
                seen.add(nid)
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["rows_loaded"] += 1
                if stats["rows_loaded"] % COMMIT_EVERY == 0:
                    con.commit()
            if limit is None and not partial:
                _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
            elif partial:
                stats["withdrawal_skipped"] = f"partial list ({log.get('form')})"
            _records.finish(con, SOURCE_ID, when, stats)
            con.commit()
        except BaseException:
            con.rollback()
            raise
    stats["capture_id"] = capture_id
    return stats
