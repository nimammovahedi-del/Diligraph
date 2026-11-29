"""HHS-OIG civil monetary penalties, exclusions and corporate integrity agreements.

Two lists on oig.hhs.gov, both server-rendered HTML pages of 20 cards:

1. Enforcement actions of type "CMP and Affirmative Exclusions"
   (``CMP_URL`` = /fraud/enforcement/?type=cmp-and-affirmative-exclusions, then &page=N;
   45 pages on 2026-11-29, about 900 actions). Each card: a link to the action's own page,
   its headline (e.g. "Access Home Care Solutions Agreed to Pay $375,000 for Allegedly
   Violating the Civil Monetary Penalties Law ..."), a date ("Oct. 14, 2026") and tags.
   record_type 'civil_monetary_penalty', except a headline that says the party was excluded
   and not that it agreed to pay, which is 'exclusion' (e.g. "Vana Hospice Was Excluded for 20
   Years": OIG lists those in the same CMP list).
2. Corporate integrity agreements (``CIA_URL``, which redirects to the Browse CIAs list;
   pages ``?page=N`` resolved against the final URL; 17 pages, 334 agreements). Each card: a
   link to the agreement's page, the party names as written, "City, ST", the agreement type
   (Corporate Integrity Agreement, Integrity Agreement, Heightened Scrutiny, ...) and a status
   with its date ("Effective Nov 05, 2026", "Closed ...", "Suspended ...", "Refused ...").
   record_type 'corporate_integrity_agreement'.

Field rules
    native_id     "cmp:<slug>" / "cia:<slug>" (the last path part of the record's own page).
    official_url  that page (https://oig.hhs.gov/...). title the headline (CMP) or
                  "<agreement type>: <names>" (CIA). event_date the card's date (for a CIA:
                  the date of the status shown). status NULL (CMP) or the CIA status word.
    amount_usd    NULL: amounts appear only inside headlines, never as a field.
    summary       NULL. extra_json: tags (CMP), agreement_type, location (CIA), names_skipped
                  count.
    parties       one 'respondent' per organisation named. CMP headlines: the names before
                  the verb ("Agreed to", "Was", "Were", ...); CIA cards: the names in the link.
                  Both are cut with ``_health.split_names`` (commas, semicolons, " and ") and
                  kept only when they pass ``_orgnames.org_reason`` (an organisation word such
                  as HOSPITAL, SERVICES, LLC is required; personal markers such as MD, Dr.
                  are refused). For a CIA the card's city and state are stored on each party.
Persons: CMP headlines name physicians and owners very often ("Steven Murphy, MD", "Rolando
Montoya Torres"); any name that fails the organisation test is skipped and counted in
``persons_skipped``. The record is still stored (with no party when none is an organisation).
"""
from __future__ import annotations

import html
import re
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlparse

from .. import http
from ..normalize import name_key
from . import _health, _orgnames, _records

SOURCE_ID = "hhs_oig_enforcement"
AGENCY = "HHS-OIG"
BASE = "https://oig.hhs.gov"
CMP_URL = BASE + "/fraud/enforcement/?type=cmp-and-affirmative-exclusions"
CIA_URL = BASE + "/compliance/corporate-integrity-agreements/cia-documents.asp"
MAX_CMP_PAGES = 80        # 45 in the sample
MAX_CIA_PAGES = 40        # 17 in the sample
MIN_CARDS = 1             # a page with fewer cards ends the list

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "HHS-OIG civil monetary penalties and integrity agreements",
    "publisher": "U.S. Department of Health and Human Services, Office of Inspector General",
    "home_url": BASE + "/fraud/enforcement/",
    "licence": "Public domain (U.S. government work)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("HHS-OIG's list of civil monetary penalty and affirmative exclusion actions, and its list "
                      "of corporate integrity agreements, one row per action or agreement, with the organisations "
                      "each names."),
    "known_gaps": ("Parties come from headlines and agreement titles; individuals are never loaded and some "
                   "organisations written without a company word are missed. Amounts are not loaded (they are "
                   "only stated in headlines). An integrity agreement is an agreement with OIG, usually made "
                   "alongside a settlement; most CMP actions are settlements that state no finding of liability."),
}


# ---------------------------------------------------------------- fetch

def cmp_page_url(n: int) -> str:
    return CMP_URL if n == 1 else f"{CMP_URL}&page={n}"


def last_page(text: str) -> int:
    nums = [int(n) for n in re.findall(r"[?&]page=(\d+)", text)]
    return max(nums) if nums else 1


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir) / SOURCE_ID
    tmp.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}

    def get(url: str):
        resp = http.fetch(url, timeout=90, headers={"Accept": "text/html"})
        if resp.status != 200:
            raise RuntimeError(f"HHS-OIG answered HTTP {resp.status} for {url}")
        return resp

    # CMP list
    n, last = 1, 1
    while n <= min(last, MAX_CMP_PAGES):
        resp = get(cmp_page_url(n))
        text = resp.body.decode("utf-8", "replace")
        dest = tmp / f"cmp_page_{n:03d}.html"
        dest.write_bytes(resp.body)
        out[f"cmp_page_{n:03d}"] = dest
        if len(cmp_cards(text)) < MIN_CARDS:
            break
        last = max(last, last_page(text))
        n += 1
    # CIA list
    first = get(CIA_URL)
    base = first.url or CIA_URL
    text = first.body.decode("utf-8", "replace")
    (tmp / "cia_page_001.html").write_bytes(first.body)
    out["cia_page_001"] = tmp / "cia_page_001.html"
    last = min(last_page(text), MAX_CIA_PAGES)
    for n in range(2, last + 1):
        resp = get(urljoin(base, f"?page={n}"))
        dest = tmp / f"cia_page_{n:03d}.html"
        dest.write_bytes(resp.body)
        out[f"cia_page_{n:03d}"] = dest
        if len(cia_cards(resp.body.decode("utf-8", "replace"))) < MIN_CARDS:
            break
    return out


# ---------------------------------------------------------------- parsing

_CARD = re.compile(r'<li class="usa-card\b.*?</header>', re.S)
_LINK = re.compile(r'<h2 class="usa-card__heading[^"]*">\s*<a\b[^>]*?href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_TAG = re.compile(r'<li class="[^"]*usa-tag[^"]*">(.*?)</li>', re.S)
_CMP_DATE = re.compile(r'padding-right-105">([^<]*)</span>')
_META = re.compile(r'<div class="pep-metadata[^"]*"[^>]*>(.*?)</div>', re.S)
_SPAN = re.compile(r"<span>(.*?)</span>", re.S)
_MONTHS = {m: i for i, ms in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1) for m in [ms]}


def _text(fragment: str) -> str:
    return _health.clean(html.unescape(re.sub(r"<[^>]+>", " ", fragment or "")))


def parse_date(text: str) -> str | None:
    """'Oct. 14, 2026', 'July 24, 2026', 'Sept. 3, 2025', 'Nov 05, 2026' -> ISO date."""
    m = re.search(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),\s*(\d{4})\b", text or "")
    if not m:
        return None
    month = _MONTHS.get(m.group(1)[:3].lower())
    try:
        return date(int(m.group(3)), month, int(m.group(2))).isoformat() if month else None
    except ValueError:
        return None


def cmp_cards(text: str) -> list[dict]:
    out = []
    for card in _CARD.findall(text):
        link = _LINK.search(card)
        if not link:
            continue
        d = _CMP_DATE.search(card)
        out.append({"href": link.group(1).strip(), "title": _text(link.group(2)),
                    "date_text": _text(d.group(1)) if d else "",
                    "tags": [_text(t) for t in _TAG.findall(card)]})
    return out


def cia_cards(text: str) -> list[dict]:
    out = []
    for card in _CARD.findall(text):
        link = _LINK.search(card)
        if not link:
            continue
        meta = _META.search(card)
        spans = [_text(s) for s in _SPAN.findall(meta.group(1))] if meta else []
        location = spans[0] if len(spans) >= 3 else ""
        agreement = spans[1] if len(spans) >= 3 else (spans[0] if spans else "")
        status_text = spans[-1] if spans else ""
        sm = re.match(r"^([A-Za-z][A-Za-z ]*?)\s+[A-Za-z]{3,9}\.?\s+\d{1,2},\s*\d{4}$", status_text)
        out.append({"href": link.group(1).strip(), "names": _text(link.group(2)), "location": location,
                    "agreement_type": agreement, "status": sm.group(1) if sm else (status_text or None),
                    "date_text": status_text})
    return out


# Words that end the list of names at the start of a CMP headline.
_VERB = re.compile(
    r"\s+(?:Agreed|Agree|Agrees|Was|Were|Is|Are|Has|Have|Had|Paid|Pays|Pay|Entered|Enters|Settled|Settles|"
    r"Resolved|Resolves|Must|Will|Received|Receives|Admitted|Excluded|To\s+Pay)\b")


def headline_names(title: str) -> list[str]:
    m = _VERB.search(title or "")
    if not m:
        return []
    return _health.split_names(title[:m.start()])


def cmp_type(title: str) -> str:
    t = (title or "").lower()
    if "exclu" in t and not re.search(r"\bpa(?:y|id)\b|penalt", t):
        return "exclusion"
    return "civil_monetary_penalty"


def _slug(href: str) -> str:
    parts = [p for p in urlparse(href).path.split("/") if p]
    return parts[-1] if parts else ""


# ---------------------------------------------------------------- rows

def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


def _parties(names: list[str], test, stats: dict, city=None, state=None) -> list[dict]:
    parties, seen = [], set()
    for name in names:
        reason = test(name)
        if reason:
            _bump(stats["persons_skipped"], reason)
            continue
        key = name_key(name) or name.casefold()
        if key in seen:
            continue
        seen.add(key)
        parties.append({"role": "respondent", "name": name, "norm": name_key(name), "city": city, "state": state})
    return parties


def build_cmp(card: dict, stats: dict):
    slug = _slug(card["href"])
    if not slug or not card["title"]:
        _bump(stats["records_skipped"], "no_link")
        return None
    event = parse_date(card["date_text"])
    if event is None:
        stats["bad_dates"] += 1
    names = headline_names(card["title"])
    if not names:
        stats["headline_without_names"] += 1
    parties = _parties(names, _orgnames.org_reason, stats)
    rtype = cmp_type(card["title"])
    _bump(stats["record_types"], rtype)
    record = {
        "record_id": f"{SOURCE_ID}:cmp:{slug}", "native_id": f"cmp:{slug}", "record_type": rtype,
        "agency": AGENCY, "title": card["title"], "summary": None, "event_date": event, "resolved_date": None,
        "status": None, "amount_usd": None, "amount_kind": None,
        "name_as_written": parties[0]["name"] if parties else card["title"],
        "addr_state": None, "addr_city": None, "addr_postal": None,
        "official_url": urljoin(BASE + "/", card["href"]),
        "extra_json": _records.compact_json({"list": "cmp_and_affirmative_exclusions", "tags": card["tags"],
                                             "names_skipped": len(names) - len(parties)}),
    }
    return record, parties


def build_cia(card: dict, stats: dict):
    slug = _slug(card["href"])
    if not slug or not card["names"]:
        _bump(stats["records_skipped"], "no_link")
        return None
    event = parse_date(card["date_text"])
    if card["date_text"] and event is None:
        stats["bad_dates"] += 1
    city = state = None
    m = re.match(r"^([^,]+),\s*([A-Z]{2})$", card["location"] or "")
    if m:
        city, state = m.group(1).strip(), _orgnames.state_code(m.group(2))
    names = _health.split_names(card["names"])
    parties = _parties(names, _orgnames.org_reason, stats, city, state)
    _bump(stats["record_types"], "corporate_integrity_agreement")
    title = f"{card['agreement_type'] or 'Integrity agreement'}: {card['names']}"
    record = {
        "record_id": f"{SOURCE_ID}:cia:{slug}", "native_id": f"cia:{slug}",
        "record_type": "corporate_integrity_agreement", "agency": AGENCY, "title": title, "summary": None,
        "event_date": event, "resolved_date": None, "status": card["status"], "amount_usd": None,
        "amount_kind": None, "name_as_written": parties[0]["name"] if parties else card["names"],
        "addr_state": state, "addr_city": city, "addr_postal": None,
        "official_url": urljoin(BASE + "/", card["href"]),
        "extra_json": _records.compact_json({"list": "corporate_integrity_agreements",
                                             "agreement_type": card["agreement_type"],
                                             "location": card["location"], "status_text": card["date_text"],
                                             "names_skipped": len(names) - len(parties)}),
    }
    return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"files": 0, "cards_read": 0, "records_loaded": 0, "records_skipped": {}, "duplicate_ids": 0,
                  "bad_dates": 0, "parties_stored": 0, "persons_skipped": {}, "record_types": {},
                  "headline_without_names": 0, "empty_pages": []})
    return stats


def _page_url(key: str) -> str:
    n = int(re.search(r"(\d+)$", key).group(1))
    return cmp_page_url(n) if key.startswith("cmp") else (CIA_URL if n == 1 else f"{CIA_URL}?page={n}")


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load the saved pages (keys 'cmp_page_NNN' and 'cia_page_NNN'). ``limit`` caps the
    cards read (and turns off withdrawal)."""
    when = _now()
    stats = _new_stats()
    try:
        _records.upsert_source(con, SOURCE)
        live_before = _records.live_count(con, SOURCE_ID)
        seen: set[str] = set()
        stopped = False
        lists = set()
        for key in sorted(paths):
            if stopped:
                break
            kind = "cmp" if key.startswith("cmp") else "cia" if key.startswith("cia") else None
            if kind is None:
                continue
            path = Path(paths[key])
            text = path.read_text(encoding="utf-8", errors="replace")
            cards = cmp_cards(text) if kind == "cmp" else cia_cards(text)
            if not cards:
                stats["empty_pages"].append(key)
                continue
            lists.add(kind)
            capture_id = _records.capture(con, SOURCE_ID, _page_url(key), path, when)
            stats["files"] += 1
            for card in cards:
                if limit is not None and stats["cards_read"] >= limit:
                    stopped = True
                    break
                stats["cards_read"] += 1
                built = build_cmp(card, stats) if kind == "cmp" else build_cia(card, stats)
                if built is None:
                    continue
                record, parties = built
                if record["native_id"] in seen:
                    stats["duplicate_ids"] += 1
                    continue
                seen.add(record["native_id"])
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["records_loaded"] += 1
                stats["parties_stored"] += len(parties)
        if limit is None and lists == {"cmp", "cia"}:
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        elif limit is None:
            stats["withdrawal_skipped"] = f"lists read: {sorted(lists)}; nothing withdrawn"
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return stats
