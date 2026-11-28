"""Federal Reserve Board enforcement actions (the Board's own CSV), banking organisations only.

One `record` (record_type 'enforcement_action') per row of
``https://www.federalreserve.gov/supervisionreg/files/enforcementactions.csv`` that names a
banking organisation, with each organisation named in the row as a `record_party`
(role 'respondent').

What the file is (from a full copy fetched 2026-11-28, 2,900 rows, 458 KB)
    Header: Effective Date, Termination Date, Individual, Individual Affiliation, Banking
    Organization, Action, URL, Name, Note (UTF-8 with a BOM). Dates are YYYY-MM-DD; Termination
    Date is empty while the action is in force (1,669 rows). A row names either an individual
    (Individual + Individual Affiliation; 1,337 rows) or a banking organisation (1,563 rows);
    no row in the copy names both. URL is relative (``/newsevents/...``), absolute
    (``https://www.federalreserve.gov/...``) or ``DNE`` (528 rows, all before 2004: no document
    online). Name says what the URL opens ("Press Release", "Letter (PDF)", "Notice (PDF)",
    "Order (PDF)"). Note is almost always empty; it may hold an HTML link.

What is loaded, and what never is
    Rows with Individual filled are skipped whole (``individual_rows_skipped``), even if a
    banking organisation were also given: Individual and Individual Affiliation are never read
    into a record, and the row's URL (often a letter named after the person) is not stored.
    Rows with neither are skipped (``rows_skipped["no_organisation"]``). The Action of an
    organisation row may name a person ("Civil Money Penalty $17,500 (collectively with
    <name>)"): the words after "collectively with" are removed before the Action is stored
    anywhere, leaving "(collectively)" (``action_names_removed``).

How a Banking Organization cell naming several organisations is split (``split_orgs``)
    The Board writes "<name>, <city>, <state or country>", several of them joined by ";",
    ", and" or " and ". The cell is first split on ";". Each piece is then read comma by comma:
      * an organisation ends at a place (a US state name or USPS code, D.C., or a country in
        ``COUNTRIES``) that is not followed by another place ("New York, New York" is city +
        state; the first "New York" does not end the organisation);
      * "<place> and <next name>" inside one comma part ends the organisation at the place;
      * "<...legal form> and <next name>" (INC, LLC, CORP, CORPORATION, CO, COMPANY, LTD, LIMITED,
        PLC, AG, SA, NA, LP, LLP, BANCORP, BANCSHARES, MHC; ``SPLIT_FORMS``) ends it after the form;
      * a comma part that ends in such a form, after a part that ends in one, starts a new
        organisation ("Princeton Capital Holdings LLC, Princeton Capital LLC, and ...").
    " and " anywhere else is kept inside the name ("Wayne Bank and Trust Company",
    "Industrial and Commercial Bank of China"). The place and the part before it (the city)
    are taken off the name: party addr_state is the 2-letter code when the place is a US
    state, addr_city the city then; a foreign place goes to neither (it is in the title). A
    leading "both of " on a city is dropped. Cells the Board wrote without commas
    ("JPMORGAN CHASE & CO. New York, New York") keep the city in the name: matching then
    fails for that party, it never matches wrongly. Each split name goes through
    ``match.person_reason`` (with dotted forms such as S.A. or S.p.A read as one word) and is
    skipped (``persons_skipped``) when it reads like a person. The column holds banking
    organisations only, so this is a second guard, not the main one.
    The same name twice in one cell gives one party.

Field rules
    native_id      20 hex of sha256 over Effective Date, Banking Organization, Action and URL
                   (upper case, spaces collapsed), plus "-<n>" for the n-th row (n >= 2) with
                   the same four values but a different Termination Date or Note (two JPMorgan
                   orders of 2013-01-14 differ only there). A row repeating an earlier row in
                   every column is skipped (``rows_skipped["duplicate_row"]``). Termination
                   Date is not in the key, so a termination updates the record.
    title          the Banking Organization cell as written (spaces collapsed).
    summary        the Action as written (after the name removal above), e.g. "Written
                   Agreement"; it is the Board's own label for the action.
    event_date     Effective Date; resolved_date Termination Date (bad values -> NULL,
                   ``bad_dates``).
    status         "Terminated <YYYY-MM-DD>" when Termination Date is given, else NULL (the
                   file has no word for an action in force).
    amount_usd     only when the Action says "Civil Money Penalty" and holds exactly one
                   dollar figure ("$5,000", "5,000", "$3 million", "$54.75 million");
                   amount_kind 'penalty'. Two figures ("$30,780 & $73,175") -> NULL
                   (``amount_ambiguous``). A "(collectively ...)" penalty is the joint amount;
                   extra_json says ``amount_collective``.
    official_url   URL made absolute against https://www.federalreserve.gov/; for ``DNE`` or
                   an empty URL the Board's enforcement actions page ``SEARCH_URL``
                   (extra_json["official_url_kind"] "search_page"; otherwise "document").
    extra_json     action, document_kind (Name), note (tags stripped; links made absolute in
                   note_links), url_as_written when it was DNE, official_url_kind,
                   amount_collective, organisations (count).

Idempotency and disappearance: as ``_records`` (upserts; parties replaced with their record;
after a full run, rows gone from the file get withdrawn_at; a run that saw under half of the
live records withdraws nothing).
"""
from __future__ import annotations

import csv
import html
import re
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..match import US_STATES, person_reason
from ..normalize import name_key
from . import _records

SOURCE_ID = "frb_enforcement"
AGENCY = "FRB"
URL = "https://www.federalreserve.gov/supervisionreg/files/enforcementactions.csv"
BASE_URL = "https://www.federalreserve.gov/"
SEARCH_URL = "https://www.federalreserve.gov/supervisionreg/enforcementactions.htm"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "Federal Reserve Board enforcement actions",
    "publisher": "Board of Governors of the Federal Reserve System",
    "home_url": SEARCH_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": ("Formal enforcement actions the Federal Reserve Board publishes against banking "
                      "organisations (written agreements, cease and desist orders, civil money penalties, "
                      "prompt corrective action directives and others), from the Board's full CSV. Actions "
                      "against individuals are not loaded."),
    "known_gaps": ("Actions before 2004 often have no document online and link to the Board's search page. "
                   "Organisation names, cities and states are read from one text cell; a cell the Board wrote "
                   "without commas keeps its city in the name. An action in force carries no status word."),
}

EXPECTED = ("Effective Date", "Termination Date", "Individual", "Individual Affiliation", "Banking Organization",
            "Action", "URL", "Name", "Note")
REQUIRED = ("Effective Date", "Banking Organization", "Action", "URL")
COMMIT_EVERY = 1000

STATE_NAMES = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR", "CALIFORNIA": "CA", "COLORADO": "CO",
    "CONNECTICUT": "CT", "DELAWARE": "DE", "DISTRICT OF COLUMBIA": "DC", "FLORIDA": "FL", "GEORGIA": "GA",
    "HAWAII": "HI", "IDAHO": "ID", "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS",
    "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD", "MASSACHUSETTS": "MA",
    "MICHIGAN": "MI", "MINNESOTA": "MN", "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT",
    "NEBRASKA": "NE", "NEVADA": "NV", "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM",
    "NEW YORK": "NY", "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK",
    "OREGON": "OR", "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC", "SOUTH DAKOTA": "SD",
    "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT", "VERMONT": "VT", "VIRGINIA": "VA", "WASHINGTON": "WA",
    "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY", "PUERTO RICO": "PR", "GUAM": "GU",
    "VIRGIN ISLANDS": "VI", "U.S. VIRGIN ISLANDS": "VI", "D.C.": "DC", "D. C.": "DC", "WASHINGTON D.C.": "DC",
    "WASHINGTON, D.C.": "DC",
}
COUNTRIES = frozenset("""
FRANCE|GERMANY|SWITZERLAND|MEXICO|SCOTLAND|ISRAEL|CAYMAN ISLANDS|TAIWAN|ENGLAND|BRITISH VIRGIN ISLANDS|
NETHERLANDS ANTILLES|INDONESIA|IRAN|LUXEMBOURG|GREECE|CANADA|PEOPLE'S REPUBLIC OF CHINA|PEOPLES REPUBLIC OF CHINA|
PEOPLE’S REPUBLIC OF CHINA|CHINA|UNITED ARAB EMIRATES|SPAIN|JAPAN|KOREA|SOUTH KOREA|REPUBLIC OF KOREA|PAKISTAN|
UNITED KINGDOM|NETHERLANDS|THE NETHERLANDS|ITALY|AUSTRIA|BELGIUM|IRELAND|PORTUGAL|BRAZIL|ARGENTINA|VENEZUELA|
COLOMBIA|CHILE|PERU|INDIA|JORDAN|LEBANON|EGYPT|SAUDI ARABIA|KUWAIT|BAHRAIN|QATAR|TURKEY|CYPRUS|SWEDEN|NORWAY|
DENMARK|FINLAND|AUSTRALIA|SINGAPORE|HONG KONG|THAILAND|PHILIPPINES|MALAYSIA|BAHAMAS|BERMUDA|PANAMA|URUGUAY|
ECUADOR|DOMINICAN REPUBLIC|GUATEMALA|HONDURAS|EL SALVADOR|COSTA RICA|NICARAGUA|BOLIVIA|PARAGUAY|RUSSIA|POLAND|
HUNGARY|JAMAICA|NIGERIA|SOUTH AFRICA|WALES|NORTHERN IRELAND|ICELAND|LIECHTENSTEIN|MONACO|ANDORRA|MALTA|
CHANNEL ISLANDS|JERSEY|GUERNSEY|ISLE OF MAN|NEW ZEALAND|VIETNAM|BANGLADESH|SRI LANKA|YUGOSLAVIA|SLOVENIA|
VANUATU|REPUBLIC OF VANUATU|ONTARIO|QUEBEC|BRITISH COLUMBIA|ALBERTA|NOVA SCOTIA
""".replace("\n", "").split("|"))
SPLIT_FORMS = frozenset("INC INCORPORATED LLC CORP CORPORATION CO COMPANY LTD LIMITED PLC AG SA NA LP LLP BANCORP "
                        "BANCORPORATION BANCSHARES BANKSHARES MHC SPA FSB".split())
_SPACES = re.compile(r"\s+")
_WORDS = re.compile(r"[A-Za-z0-9]+")
_AND_INSIDE = re.compile(r"\s+and\s+", re.I)
_LEAD_AND = re.compile(r"^(?:and|&)\s+", re.I)
_BOTH_OF = re.compile(r"^(?:both|all) of\s+", re.I)
_COLLECTIVELY = re.compile(r"\(\s*collectively\s+with\b[^)]*\)", re.I)
_CMP = re.compile(r"civil money penalty", re.I)
_AMOUNT = re.compile(r"(\$\s*)?(\d[\d,]*(?:\.\d+)?)(\s*million\b)?", re.I)
_DOTTED_FORM = re.compile(r"\b(?:[A-Za-z]\.)+[A-Za-z]\b\.?")
_TAGS = re.compile(r"<[^>]+>")
_HREF = re.compile(r"""href\s*=\s*['"]([^'"]+)['"]""", re.I)


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    dest = Path(tmp_dir) / "enforcementactions.csv"
    http.download(URL, dest, timeout=120)
    return {"frb": dest}


# ---------------------------------------------------------------- helpers

def _clean(value: str | None) -> str:
    return _SPACES.sub(" ", value or "").strip()


def parse_date(value: str | None) -> str | None:
    value = (value or "").strip()
    try:
        return date.fromisoformat(value).isoformat() if value else None
    except ValueError:
        return None


def _place_key(token: str) -> str:
    return _clean(token).rstrip(".").upper() if not _clean(token).upper().endswith("D.C.") else _clean(token).upper()


def place_of(token: str) -> tuple[str, str | None] | None:
    """('us', 'NY') for a US state name or code, ('foreign', None) for a country, else None."""
    key = _place_key(token)
    if key in STATE_NAMES:
        return "us", STATE_NAMES[key]
    if key in US_STATES:
        return "us", key
    if key in COUNTRIES:
        return "foreign", None
    return None


def _last_word(text: str) -> str:
    words = _WORDS.findall(text.replace(".", ""))
    return words[-1].upper() if words else ""


def _ends_in_form(text: str) -> bool:
    return _last_word(text) in SPLIT_FORMS


def _starts_with_place(token: str) -> bool:
    """True for "New York" and for "New York and <next name>"."""
    token = _LEAD_AND.sub("", token.strip())
    return bool(place_of(token) or place_of(_AND_INSIDE.split(token, 1)[0]))


def _bank_and_company(left: str, right: str) -> bool:
    """'Pitcairn Private Bank and Pitcairn Bancorp, Inc.': a name ending in BANK, then a name
    ending in a legal form that does not start with TRUST or SAVINGS ('Bank and Trust Company')."""
    words = _WORDS.findall(right.replace(".", ""))
    return _last_word(left) == "BANK" and len(words) >= 2 and _ends_in_form(right) \
        and words[0].upper() not in ("TRUST", "SAVINGS")


def _make_org(parts: list[str]) -> dict | None:
    parts = [p for p in (x.strip() for x in parts) if p]
    if not parts:
        return None
    city = state = None
    place = place_of(parts[-1]) if len(parts) >= 2 else None
    if place:
        kind, code = place
        parts = parts[:-1]
        if len(parts) >= 2:
            city_raw = _BOTH_OF.sub("", parts[-1]).strip()
            parts = parts[:-1]
            if kind == "us":
                city, state = city_raw, code
        elif kind == "us":
            state = code
    name = ", ".join(parts).strip().rstrip(",").strip()
    return {"name": name, "city": city, "state": state, "located": place is not None} if name else None


def split_orgs(cell: str) -> list[dict]:
    """The organisations of one Banking Organization cell: [{name, city, state, located}]."""
    out: list[dict] = []
    for piece in re.split(r"\s*;\s*", _clean(cell)):
        piece = _LEAD_AND.sub("", piece.strip())
        if not piece:
            continue
        tokens = [t.strip() for t in piece.split(",")]
        current: list[str] = []

        def close():
            org = _make_org(current)
            if org:
                out.append(org)
            current.clear()

        def starts_new(tok: str) -> bool:
            """A comma part ending in a legal form, after a part ending in one, is a new name."""
            words = _WORDS.findall(tok.replace(".", ""))
            return bool(current) and _ends_in_form(current[-1]) and _ends_in_form(tok) and len(words) >= 2 \
                and words[0].upper() not in SPLIT_FORMS and not place_of(tok) and not place_of(current[-1])

        i = 0
        while i < len(tokens):
            tok = tokens[i]
            nxt = tokens[i + 1] if i + 1 < len(tokens) else None
            if not tok:
                i += 1
                continue
            led = bool(_LEAD_AND.match(tok))
            tok = _LEAD_AND.sub("", tok).strip()
            if current and led:
                close()
            # "<place> and <next name>" or "<... legal form> and <next name>" inside one part
            m = None
            for cand in _AND_INSIDE.finditer(tok):
                left, right = tok[:cand.start()].strip(), tok[cand.end():].strip()
                if (current and place_of(left)) or _ends_in_form(left) or _bank_and_company(left, right):
                    m = cand
                    break
            if m:
                left, right = tok[:m.start()].strip(), tok[m.end():].strip()
                if starts_new(left):
                    close()
                current.append(left)
                close()
                tokens[i] = right
                continue
            if starts_new(tok):
                close()
            current.append(tok)
            if len(current) >= 2 and place_of(tok) and not (nxt and _starts_with_place(nxt)):
                close()
            i += 1
        close()
    seen, unique = set(), []
    for org in out:
        key = name_key(org["name"]) or org["name"].upper()
        if key not in seen:
            seen.add(key)
            unique.append(org)
    return unique


def clean_action(action: str) -> tuple[str, bool]:
    """The Action with any '(collectively with <name>)' reduced to '(collectively)'."""
    cleaned, n = _COLLECTIVELY.subn("(collectively)", _clean(action))
    return _clean(cleaned), bool(n)


def penalty_amount(action: str) -> tuple[float | None, str]:
    """(amount, why) for a 'Civil Money Penalty' Action holding exactly one dollar figure."""
    m = _CMP.search(action or "")
    if not m:
        return None, "no_penalty"
    figures = []
    for a in _AMOUNT.finditer(action[m.end():]):
        dollar, number, million = a.group(1), a.group(2), a.group(3)
        digits = number.replace(",", "")
        if not dollar and not million and "," not in number:
            continue                       # a bare small number is not read as an amount
        try:
            value = float(digits)
        except ValueError:
            continue
        figures.append(value * 1_000_000 if million else value)
    if not figures:
        return None, "no_figure"
    if len(figures) > 1:
        return None, "ambiguous"
    return figures[0], "ok"


def official_url(raw: str) -> tuple[str, str]:
    raw = (raw or "").strip()
    if not raw or raw.upper() == "DNE":
        return SEARCH_URL, "search_page"
    return urljoin(BASE_URL, raw), "document"


def _note(raw: str) -> tuple[str | None, list[str]]:
    if not (raw or "").strip():
        return None, []
    links = [urljoin(BASE_URL, h) for h in _HREF.findall(raw)]
    text = _clean(html.unescape(_TAGS.sub("", raw)))
    return text or None, links


def _undot(name: str) -> str:
    """'BNP Paribas S.A.' -> 'BNP Paribas SA', 'UniCredit, S.p.A' -> 'UniCredit, SpA', so the
    person test reads a dotted legal form as one word (only for the test; names are stored
    as written)."""
    return _DOTTED_FORM.sub(lambda m: m.group(0).replace(".", ""), name)


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


# ---------------------------------------------------------------- one row

def build_row(col, stats: dict) -> tuple[dict, list[dict]] | None:
    if col("Individual"):
        stats["individual_rows_skipped"] += 1
        return None
    cell = _clean(col("Banking Organization"))
    if not cell:
        _bump(stats["rows_skipped"], "no_organisation")
        return None
    raw_action = col("Action")
    action, removed = clean_action(raw_action)
    if removed:
        stats["action_names_removed"] += 1
    _bump(stats["action_counts"], action if not _CMP.search(action) else "Civil Money Penalty (any)")

    effective_raw = col("Effective Date")
    event = parse_date(effective_raw)
    term_raw = col("Termination Date")
    term = parse_date(term_raw)
    if event is None:
        stats["bad_dates"] += 1
    if term_raw and term is None:
        stats["bad_dates"] += 1
    if term:
        stats["terminated"] += 1

    amount, why = penalty_amount(action)
    if why == "ok":
        stats["amounts_parsed"] += 1
    elif why == "ambiguous":
        stats["amount_ambiguous"] += 1
    elif why == "no_figure":
        stats["penalty_without_figure"] += 1

    url_raw = col("URL")
    official, kind = official_url(url_raw)
    if kind == "search_page":
        stats["official_url_search_page"] += 1
    note, note_links = _note(col("Note"))

    orgs = split_orgs(cell)
    parties = []
    for org in orgs:
        reason = person_reason(_undot(org["name"]))
        if reason:
            _bump(stats["persons_skipped"], reason)
            continue
        if not org["located"]:
            stats["parties_without_location"] += 1
        parties.append({"role": "respondent", "name": org["name"], "norm": name_key(org["name"]),
                        "city": org["city"], "state": org["state"]})
    if len(orgs) > 1:
        stats["rows_with_several_organisations"] += 1
    stats["parties_stored"] += len(parties)

    extra = {"action": action, "document_kind": col("Name"), "note": note, "note_links": note_links,
             "url_as_written": url_raw if kind == "search_page" else None, "official_url_kind": kind,
             "amount_collective": True if amount is not None and "collectively" in action.lower() else None,
             "organisations": len(parties) if len(parties) > 1 else None}
    first = parties[0] if parties else None
    record = {
        "record_type": "enforcement_action",
        "agency": AGENCY,
        "title": cell,
        "summary": action or None,
        "event_date": event,
        "resolved_date": term,
        "status": f"Terminated {term}" if term else None,
        "amount_usd": amount,
        "amount_kind": "penalty" if amount is not None else None,
        "name_as_written": first["name"] if first else cell,
        "addr_state": first["state"] if first else None,
        "addr_city": first["city"] if first else None,
        "addr_postal": None,
        "official_url": official,
        "extra_json": _records.compact_json(extra),
    }
    key = (effective_raw, cell, action, url_raw)
    return record, parties, key


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({
        "header": [], "columns_missing": [], "rows_read": 0, "rows_loaded": 0, "individual_rows_skipped": 0,
        "rows_skipped": {}, "action_names_removed": 0, "action_counts": {}, "bad_dates": 0, "terminated": 0,
        "amounts_parsed": 0, "amount_ambiguous": 0, "penalty_without_figure": 0, "official_url_search_page": 0,
        "rows_with_several_organisations": 0, "parties_stored": 0, "parties_without_location": 0,
        "persons_skipped": {}, "records_without_party": 0, "repeated_keys": 0,
    })
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load organisation rows from paths["frb"] (enforcementactions.csv). ``limit`` caps the
    rows read (and turns off withdrawal). Returns stats."""
    path = Path(paths["frb"])
    when = _now()
    stats = _new_stats()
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
            capture_id = _records.capture(con, SOURCE_ID, URL, path, when)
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
                record, parties, key = built
                full = tuple(_clean(c) for c in row)
                if full in full_rows:
                    _bump(stats["rows_skipped"], "duplicate_row")
                    stats["parties_stored"] -= len(parties)
                    continue
                full_rows.add(full)
                key_count[key] += 1
                n = key_count[key]
                nid = _records.native_id(*key) + (f"-{n}" if n > 1 else "")
                if n > 1:
                    stats["repeated_keys"] += 1
                record["record_id"] = f"{SOURCE_ID}:{nid}"
                record["native_id"] = nid
                if not parties:
                    stats["records_without_party"] += 1
                seen.add(nid)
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
    stats["action_counts"] = dict(Counter(stats["action_counts"]).most_common(40))
    return stats
