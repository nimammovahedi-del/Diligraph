"""MSHA assessed violations, one summary record per mine and violator.

Files: the Mine Safety and Health Administration open government data sets
``https://arlweb.msha.gov/OpenGovernmentData/DataSets/<Name>.zip``, each a zip holding one
pipe-delimited ``<Name>.txt``. Two are read:

* ``AssessedViolations.zip`` (about 110 MB zipped, 1.3 GB unzipped, about 3.05 million rows):
  one row per violation that MSHA assessed a penalty for.
* ``Mines.zip`` (about 7 MB zipped, about 92,000 rows): one row per mine, with its state,
  nearest town and current operator and controller.

What the files look like (first 80 lines of each, fetched 2026-11-28)
    Header on line 1, ``|`` between fields, every non-empty text value in double quotes,
    numbers in AssessedViolations quoted too ("55.00"), empty values written as nothing.
    Plain ASCII, CRLF line ends, no doubled quotes or embedded pipes seen. Dates are
    MM/DD/YYYY; VIOLATOR_START_DT uses 07/06/1776 for "unknown". AssessedViolations has 58
    columns, among them MINE_ID, VIOLATOR_ID ("L15681"), VIOLATOR_NAME, VIOLATOR_TYPE_CD
    ("Operator" in the sample; Violations.txt also shows "Contractor" in the same-named
    column), COAL_METAL_IND, SIG_SUB_IND (Y/N), CITATION_TYPE_CD (Citation / Order),
    ASSESS_CASE_STATUS_CD ("Closed"), ISSUE_DT, PROPOSED_PENALTY_AMT, CURRENT_ASSESSMENT_AMT,
    PAID_PROPOSED_PENALTY_AMT. The sample rows run in event order (2000-2001), so they say
    nothing about how many violations a mine and violator have over the whole file. Mines
    has 59 columns, among them MINE_ID, CURRENT_MINE_NAME, STATE, NEAREST_TOWN,
    FIPS_CNTY_NM, CURRENT_OPERATOR_ID (same "L....." form as VIOLATOR_ID),
    CURRENT_CONTROLLER_ID / _NAME / _BEGIN_DT. Bytes that are not UTF-8 are read as cp1252
    (counted in ``lines_cp1252``).

Representation
    Three million violations are not stored one by one. ``load`` streams the txt member out
    of the zip (never unpacked to disk, never held in memory) and adds each row into a dict
    keyed by (MINE_ID, VIOLATOR_ID). Only pairs at or above the floor are stored:
    ``MIN_VIOLATIONS`` assessed violations or ``MIN_PROPOSED_USD`` in proposed penalties
    (either). The rest are counted (``pairs_below_floor``). Volume is unknown (the sample
    rows are in event order); by the count rule alone there can be at most 3.05M / 20, about
    150,000 records, and far fewer in practice because most violations sit at large mines.

    Not read: Violations.zip (121 MB; it repeats the violations, assessed or not, with the
    controller at the time, but doubling the download was not worth it) and
    ControllerOperatorHistory.zip (its OPERATOR_ID is numeric, "0050000", while VIOLATOR_ID
    is "L15681", so the two cannot be joined from what the samples show).

    record_type 'assessed_violation_summary' (a new summary type; ``export.SUMMARY_TYPES``
    must list it, or the site shows the row like a single action). agency 'MSHA'.
    native_id ``<MINE_ID>-<VIOLATOR_ID>``. title "<violator>, assessed violations at <mine>
    (mine <id>)" ("... at mine <id>" when the mine is not in Mines). summary: a sentence
    saying it is a summary of MSHA's data, not a single enforcement action, then the
    counts, dates and dollar totals as computed from the file.
    event_date the latest ISSUE_DT of the pair (the summary covers up to that date), status
    NULL. amount_usd the sum of PROPOSED_PENALTY_AMT (amount_kind 'proposed_penalty_total');
    current assessments and amounts paid (penalty only, interest left out) are in the
    summary and extra_json. addr_state / addr_city: the mine's STATE and NEAREST_TOWN from
    Mines (the mine's location, not the operator's address). official_url: MSHA's Mine Data
    Retrieval System, where a mine is looked up by its ID (no per-mine URL is used);
    extra_json["official_url_kind"] is "search_landing_page".

Parties
    'respondent': the violator (operator or contractor), named as on its latest row, with
    the mine's state and nearest town and {"msha_violator_id": ...}. 'controller': the
    mine's current controller from Mines, only when the violator is the mine's current
    operator and the controller's begin date is on or before the pair's first violation
    (so it controlled the operator for the whole period summarised), and the name is not
    the operator's own. Violator types other than ``VIOLATOR_TYPES`` are not loaded
    (``violator_types_skipped``).

Natural persons are never stored (``person_reason``): sole proprietors operate many small
mines and controllers are mostly persons. A name is skipped when it says it is named in a
personal capacity, carries "et al", names an estate or trustee, or when the part before any
d/b/a carries no organisation word (``match.ORG_MARKERS``). A violator so skipped drops the
whole record (its title would name it); a controller so skipped is just left out. Both are
counted in ``persons_skipped`` by reason; the names are not kept anywhere.

Idempotency and disappearance: as ``_records``.
"""
from __future__ import annotations

import csv
import re
import sys
import unicodedata
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .. import http
from ..match import ORG_MARKERS
from ..normalize import _DBA, name_key
from . import _records

SOURCE_ID = "msha_assessed"
AGENCY = "MSHA"
RECORD_TYPE = "assessed_violation_summary"
BASE_URL = "https://arlweb.msha.gov/OpenGovernmentData/DataSets/"
ASSESSED_URL = BASE_URL + "AssessedViolations.zip"
MINES_URL = BASE_URL + "Mines.zip"
DATASET_PAGE = "https://arlweb.msha.gov/OpenGovernmentData/OGIMSHA.asp"
SEARCH_URL = "https://www.msha.gov/data-and-reports/mine-data-retrieval-system"

# Floor: a pair is stored when it has at least MIN_VIOLATIONS assessed violations or at least
# MIN_PROPOSED_USD in proposed penalties.
MIN_VIOLATIONS = 20
MIN_PROPOSED_USD = 20_000
VIOLATOR_TYPES = frozenset(("Operator", "Contractor"))
PERSON_TYPE_WORDS = ("AGENT", "INDIVIDUAL", "PERSON")
COMMIT_EVERY = 5000
DOWNLOAD_TIMEOUT = 300

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "MSHA assessed violations, per mine and violator summaries",
    "publisher": "U.S. Department of Labor, Mine Safety and Health Administration",
    "home_url": DATASET_PAGE,
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": (f"Violations MSHA assessed a civil penalty for, summarised per mine and violator (mine "
                      f"operator or contractor): counts, significant and substantial counts, first and last "
                      f"issue dates, proposed, current and paid penalty totals. Only pairs with at least "
                      f"{MIN_VIOLATIONS} assessed violations or ${MIN_PROPOSED_USD:,} in proposed penalties."),
    "known_gaps": ("Summaries computed here from MSHA's assessed violations file, not single enforcement "
                   "actions. Smaller mine and violator pairs are left out. Violators and controllers that may be "
                   "natural persons (sole proprietors) are not loaded. The controller shown is the mine's current "
                   "controller, only when it already controlled the operator at the first violation summarised. "
                   "Amounts paid exclude interest. MSHA has no page per mine and violator; the link opens the "
                   "Mine Data Retrieval System, where the mine can be looked up by its ID."),
}

ASSESSED_REQUIRED = ("MINE_ID", "VIOLATOR_ID", "VIOLATOR_NAME", "VIOLATOR_TYPE_CD", "ISSUE_DT",
                     "PROPOSED_PENALTY_AMT")
ASSESSED_OPTIONAL = ("VIOLATION_NO", "COAL_METAL_IND", "SIG_SUB_IND", "CITATION_TYPE_CD", "ASSESS_CASE_STATUS_CD",
                     "CURRENT_ASSESSMENT_AMT", "PAID_PROPOSED_PENALTY_AMT")
MINES_REQUIRED = ("MINE_ID",)
MINES_OPTIONAL = ("CURRENT_MINE_NAME", "COAL_METAL_IND", "CURRENT_MINE_TYPE", "CURRENT_MINE_STATUS", "STATE",
                  "FIPS_CNTY_NM", "NEAREST_TOWN", "CURRENT_OPERATOR_ID", "CURRENT_CONTROLLER_ID",
                  "CURRENT_CONTROLLER_NAME", "CURRENT_CONTROLLER_BEGIN_DT")

_SPACES = re.compile(r"\s+")
_WORD = re.compile(r"[A-Z0-9]+")
_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_STATE = re.compile(r"^[A-Z]{2}$")
_CAPACITY = re.compile(r"\b(?:INDIVIDUALLY|AS AN OFFICER|AS OFFICER|AS A DIRECTOR|AS AN OWNER|AS OWNER|"
                       r"AS A MEMBER|AS MANAGER|AS A MANAGER)\b")
_ET_AL = re.compile(r"\bET AL\b")
_ESTATE = re.compile(r"\b(?:ESTATE OF|TRUSTEE|TRUSTEES|ET UX|ET VIR)\b")
MIN_YEAR = 1970

csv.field_size_limit(min(sys.maxsize, 1 << 30))


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir)
    mines = tmp / "Mines.zip"
    assessed = tmp / "AssessedViolations.zip"
    http.download(MINES_URL, mines, timeout=DOWNLOAD_TIMEOUT)
    http.download(ASSESSED_URL, assessed, timeout=DOWNLOAD_TIMEOUT)
    return {"mines": mines, "assessed": assessed}


# ---------------------------------------------------------------- reading

def _decode(raw: bytes, stats: dict) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        stats["lines_cp1252"] += 1
        return raw.decode("cp1252", errors="replace")


def _member(zf: zipfile.ZipFile, path: Path) -> str:
    names = [n for n in zf.namelist() if n.lower().endswith(".txt")]
    if len(names) != 1:
        raise ValueError(f"{path.name}: expected one .txt member, found {zf.namelist()[:10]}")
    return names[0]


def rows(path: Path, stats: dict, prefix: str, required: tuple, optional: tuple):
    """Yield (row, index) for the pipe-delimited member of the zip at ``path``, streamed.
    ``index`` maps column names to positions. Fills ``<prefix>_header`` / ``_columns_missing``."""
    with zipfile.ZipFile(path) as zf:
        name = _member(zf, path)
        stats[f"{prefix}_member"] = name
        with zf.open(name) as raw:
            lines = (_decode(b, stats) for b in raw)
            reader = csv.reader(lines, delimiter="|", quotechar='"')
            header = [h.strip().lstrip("﻿").upper() for h in next(reader, [])]
            stats[f"{prefix}_header_columns"] = len(header)
            missing = [c for c in required if c not in header]
            if missing:
                raise ValueError(f"{path.name}: required columns {missing} missing; header was {header[:40]}")
            stats[f"{prefix}_columns_missing"] = [c for c in optional if c not in header]
            index = {h: i for i, h in enumerate(header)}
            for row in reader:
                if not row or (len(row) == 1 and not row[0].strip()):
                    continue
                if len(row) != len(header):
                    stats[f"{prefix}_rows_wrong_width"] += 1
                yield row, index


def _cell(row: list, index: dict, name: str) -> str:
    i = index.get(name)
    return _SPACES.sub(" ", row[i]).strip() if i is not None and i < len(row) else ""


def parse_date(value: str) -> str | None:
    """'02/27/2001' -> '2001-02-27'; blank, placeholder years before 1970 or bad -> None."""
    m = _DATE.match((value or "").strip())
    if not m:
        return None
    month, day, year = (int(x) for x in m.groups())
    if year < MIN_YEAR:
        return None
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def cents(value: str) -> int | None:
    """'55.00' -> 5500; blank -> None; raises ValueError on other text."""
    value = (value or "").strip().replace(",", "").replace("$", "")
    if not value:
        return None
    try:
        return int((Decimal(value) * 100).to_integral_value())
    except InvalidOperation:
        raise ValueError(value) from None


def _upper_ascii(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).upper()


def person_reason(name: str) -> str | None:
    """Why a name is treated as a natural person (and skipped), or None for an organisation.
    Conservative: an organisation needs a marker word before any d/b/a."""
    upper = _upper_ascii(name)
    plain = " ".join(_WORD.findall(upper.replace("'", "")))
    if not plain:
        return "empty_name"
    if _CAPACITY.search(plain):
        return "personal_capacity"
    if _ET_AL.search(plain):
        return "et_al"
    base = _DBA.sub("", upper).strip()
    words = _WORD.findall(base.replace("'", ""))
    if not words or not any(w in ORG_MARKERS for w in words):
        return "no_organisation_word"
    if _ESTATE.search(" ".join(words)):
        return "estate_or_trustee"
    return None


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


# ---------------------------------------------------------------- mines

def read_mines(path: Path, stats: dict) -> dict[str, dict]:
    mines: dict[str, dict] = {}
    for row, index in rows(path, stats, "mines", MINES_REQUIRED, MINES_OPTIONAL):
        stats["mines_rows_read"] += 1
        mine_id = _cell(row, index, "MINE_ID")
        if not mine_id:
            continue
        if mine_id in mines:
            stats["mines_duplicate_id"] += 1
            continue
        state = _cell(row, index, "STATE").upper()
        if state and not _STATE.match(state):
            _bump(stats["state_other_shape"], state)
            state = ""
        mines[mine_id] = {
            "name": _cell(row, index, "CURRENT_MINE_NAME"),
            "coal_metal": _cell(row, index, "COAL_METAL_IND"),
            "type": _cell(row, index, "CURRENT_MINE_TYPE"),
            "status": _cell(row, index, "CURRENT_MINE_STATUS"),
            "state": state,
            "county": _cell(row, index, "FIPS_CNTY_NM"),
            "town": _cell(row, index, "NEAREST_TOWN"),
            "operator_id": _cell(row, index, "CURRENT_OPERATOR_ID"),
            "controller_id": _cell(row, index, "CURRENT_CONTROLLER_ID"),
            "controller_name": _cell(row, index, "CURRENT_CONTROLLER_NAME"),
            "controller_begin": parse_date(_cell(row, index, "CURRENT_CONTROLLER_BEGIN_DT")),
        }
    return mines


# ---------------------------------------------------------------- aggregation

class Pair:
    """What the assessed violation rows of one mine and violator add up to."""
    __slots__ = ("mine_id", "violator_id", "name", "name_date", "names", "types", "coal_metal", "count",
                 "first", "last", "undated", "proposed", "current", "paid", "ss", "ss_blank", "orders",
                 "case_statuses")

    def __init__(self, mine_id: str, violator_id: str):
        self.mine_id, self.violator_id = mine_id, violator_id
        self.name, self.name_date, self.names = "", "", None
        self.types: dict[str, int] = {}
        self.coal_metal = ""
        self.count = self.undated = self.ss = self.ss_blank = self.orders = 0
        self.first = self.last = None
        self.proposed = self.current = self.paid = 0
        self.case_statuses: dict[str, int] = {}

    def add(self, row, index, stats: dict) -> None:
        self.count += 1
        name = _cell(row, index, "VIOLATOR_NAME")
        issued = parse_date(_cell(row, index, "ISSUE_DT"))
        if issued is None:
            self.undated += 1
            stats["bad_dates"] += 1
        else:
            if self.first is None or issued < self.first:
                self.first = issued
            if self.last is None or issued > self.last:
                self.last = issued
        if name:
            if self.names is None and self.name and name != self.name:
                self.names = {self.name}
            if self.names is not None and len(self.names) < 20:
                self.names.add(name)
            if not self.name or (issued or "") >= self.name_date:
                self.name, self.name_date = name, issued or ""
        _bump(self.types, _cell(row, index, "VIOLATOR_TYPE_CD") or "(blank)")
        self.coal_metal = self.coal_metal or _cell(row, index, "COAL_METAL_IND")
        ss = _cell(row, index, "SIG_SUB_IND").upper()
        if ss == "Y":
            self.ss += 1
        elif ss != "N":
            self.ss_blank += 1
        if _cell(row, index, "CITATION_TYPE_CD").upper() == "ORDER":
            self.orders += 1
        _bump(self.case_statuses, _cell(row, index, "ASSESS_CASE_STATUS_CD") or "(blank)")
        for col, attr in (("PROPOSED_PENALTY_AMT", "proposed"), ("CURRENT_ASSESSMENT_AMT", "current"),
                          ("PAID_PROPOSED_PENALTY_AMT", "paid")):
            try:
                value = cents(_cell(row, index, col))
            except ValueError:
                stats["bad_amounts"][col] = stats["bad_amounts"].get(col, 0) + 1
                continue
            if value is not None:
                setattr(self, attr, getattr(self, attr) + value)

    def above_floor(self) -> bool:
        return self.count >= MIN_VIOLATIONS or self.proposed >= MIN_PROPOSED_USD * 100

    def violator_type(self) -> str:
        return max(sorted(self.types), key=lambda t: self.types[t])


def _usd(c: int) -> str:
    return f"${c // 100:,}" if c % 100 == 0 else f"${c / 100:,.2f}"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def summary_text(p: Pair, vtype: str, mine: dict | None) -> str:
    where = f"mine ID {p.mine_id}"
    if mine and mine.get("name"):
        where = f"{mine['name']} (mine ID {p.mine_id})"
    place = ", ".join(x for x in ((mine or {}).get("town"), (mine or {}).get("state")) if x)
    if place:
        where += f", {place}"
    parts = ["Summary of MSHA's assessed violations data for one mine and violator, not a single enforcement "
             "action; figures computed from MSHA's file."]
    span = ""
    if p.first and p.last:
        span = f" issued {p.first}" if p.first == p.last else f" issued from {p.first} to {p.last}"
    parts.append(f"{_plural(p.count, 'assessed violation', 'assessed violations')}{span} to {p.name} "
                 f"({vtype.lower()}) at {where}.")
    if p.undated:
        parts.append(f"{_plural(p.undated, 'violation has', 'violations have')} no usable issue date.")
    ss = f"Significant and substantial: {p.ss:,} of {p.count:,}"
    parts.append(ss + (f" ({p.ss_blank:,} not marked)." if p.ss_blank else "."))
    if p.orders:
        parts.append(f"{_plural(p.orders, 'is an order', 'are orders')} (citation type Order).")
    parts.append(f"Proposed penalties {_usd(p.proposed)}; current assessments {_usd(p.current)}; "
                 f"penalties paid {_usd(p.paid)} (interest not included).")
    return " ".join(parts)


def build(p: Pair, mine: dict | None, stats: dict) -> tuple[dict, list[dict]] | None:
    vtype = p.violator_type()
    if vtype not in VIOLATOR_TYPES:
        _bump(stats["violator_types_skipped"], vtype)
        if any(w in vtype.upper() for w in PERSON_TYPE_WORDS):
            _bump(stats["persons_skipped"], "violator_type")
        return None
    reason = person_reason(p.name)
    if reason:
        _bump(stats["persons_skipped"], reason)
        return None
    if mine is None:
        stats["mines_not_found"] += 1
    mine = mine or {}
    state, town = mine.get("state") or None, mine.get("town") or None
    parties = [{"role": "respondent", "name": p.name, "norm": name_key(p.name), "city": town, "state": state,
                "identifiers": {"msha_violator_id": p.violator_id}}]
    controller = None
    cname = mine.get("controller_name") or ""
    if (cname and mine.get("operator_id") == p.violator_id and mine.get("controller_begin")
            and p.first and mine["controller_begin"] <= p.first
            and name_key(cname) != name_key(p.name)):
        creason = person_reason(cname)
        if creason:
            _bump(stats["persons_skipped"], "controller_" + creason)
        else:
            controller = cname
            ident = {"msha_controller_id": mine["controller_id"]} if mine.get("controller_id") else {}
            parties.append({"role": "controller", "name": cname, "norm": name_key(cname), "identifiers": ident})
            stats["controllers_stored"] += 1
    mine_label = mine.get("name") or ""
    title = (f"{p.name}, assessed violations at {mine_label} (mine {p.mine_id})" if mine_label
             else f"{p.name}, assessed violations at mine {p.mine_id}")
    nid = f"{p.mine_id}-{p.violator_id}"
    extra = {
        "mine_id": p.mine_id, "violator_id": p.violator_id, "violator_type": vtype,
        "violator_types": p.types if len(p.types) > 1 else None,
        "violator_names": sorted(p.names) if p.names else None,
        "mine_name": mine_label, "mine_county": mine.get("county"), "mine_type": mine.get("type"),
        "mine_status": mine.get("status"), "coal_metal": p.coal_metal or mine.get("coal_metal"),
        "mine_in_mines_file": bool(mine) or None,
        "assessed_violations": p.count, "first_issue_date": p.first, "last_issue_date": p.last,
        "undated_violations": p.undated, "significant_substantial": p.ss, "sig_sub_not_marked": p.ss_blank,
        "orders": p.orders, "case_statuses": p.case_statuses,
        "proposed_penalty_total_usd": p.proposed / 100, "current_assessment_total_usd": p.current / 100,
        "paid_penalty_total_usd": p.paid / 100,
        "controller_name": controller, "controller_id": mine.get("controller_id") if controller else None,
        "controller_since": mine.get("controller_begin") if controller else None,
        "floor": f">= {MIN_VIOLATIONS} assessed violations or >= ${MIN_PROPOSED_USD:,} proposed",
        "dataset_url": ASSESSED_URL, "official_url_kind": "search_landing_page",
    }
    record = {
        "record_id": f"{SOURCE_ID}:{nid}",
        "native_id": nid,
        "record_type": RECORD_TYPE,
        "agency": AGENCY,
        "title": title,
        "summary": summary_text(p, vtype, mine),
        "event_date": p.last,
        "resolved_date": None,
        "status": None,
        "amount_usd": p.proposed / 100,
        "amount_kind": "proposed_penalty_total",
        "name_as_written": p.name,
        "addr_state": state,
        "addr_city": town,
        "addr_postal": None,
        "official_url": SEARCH_URL,
        "extra_json": _records.compact_json(extra),
    }
    stats["parties_stored"] += len(parties)
    return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({
        "mines_rows_read": 0, "mines_duplicate_id": 0, "mines_rows_wrong_width": 0, "mines_columns_missing": [],
        "assessed_rows_read": 0, "assessed_rows_wrong_width": 0, "assessed_columns_missing": [],
        "rows_skipped": {}, "lines_cp1252": 0, "bad_dates": 0, "bad_amounts": {}, "pairs": 0,
        "pairs_below_floor": 0, "pairs_above_floor": 0, "records_loaded": 0, "violator_types_seen": {},
        "violator_types_skipped": {}, "persons_skipped": {}, "mines_not_found": 0, "controllers_stored": 0,
        "parties_stored": 0, "state_other_shape": {},
        "floor": {"min_violations": MIN_VIOLATIONS, "min_proposed_usd": MIN_PROPOSED_USD},
    })
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load mine and violator summaries from paths["assessed"] (AssessedViolations.zip) and
    paths["mines"] (Mines.zip). ``limit`` caps the assessed rows read (and turns off
    withdrawal). Returns stats."""
    assessed, mines_path = Path(paths["assessed"]), Path(paths["mines"])
    when = _now()
    stats = _new_stats()
    mines = read_mines(mines_path, stats)

    pairs: dict[tuple[str, str], Pair] = {}
    source_rows = rows(assessed, stats, "assessed", ASSESSED_REQUIRED, ASSESSED_OPTIONAL)
    for row, index in source_rows:
        if limit is not None and stats["assessed_rows_read"] >= limit:
            source_rows.close()
            break
        stats["assessed_rows_read"] += 1
        mine_id, violator_id = _cell(row, index, "MINE_ID"), _cell(row, index, "VIOLATOR_ID")
        if not mine_id or not violator_id:
            _bump(stats["rows_skipped"], "no_mine_or_violator_id")
            continue
        _bump(stats["violator_types_seen"], _cell(row, index, "VIOLATOR_TYPE_CD") or "(blank)")
        key = (mine_id, violator_id)
        pair = pairs.get(key)
        if pair is None:
            pair = pairs[key] = Pair(mine_id, violator_id)
        pair.add(row, index, stats)
    stats["pairs"] = len(pairs)

    try:
        _records.upsert_source(con, SOURCE)
        capture_id = _records.capture(con, SOURCE_ID, ASSESSED_URL, assessed, when)
        live_before = _records.live_count(con, SOURCE_ID)
        seen: set[str] = set()
        for key in sorted(pairs):
            pair = pairs[key]
            if not pair.above_floor():
                stats["pairs_below_floor"] += 1
                continue
            stats["pairs_above_floor"] += 1
            built = build(pair, mines.get(pair.mine_id), stats)
            if built is None:
                continue
            record, parties = built
            seen.add(record["native_id"])
            _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
            stats["records_loaded"] += 1
            if stats["records_loaded"] % COMMIT_EVERY == 0:
                con.commit()
        if limit is None:
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    stats["capture_id"] = capture_id
    return stats
