"""UK Financial Conduct Authority fines (the FCA's yearly fines tables), organisations only.

Source: one page per year, ``https://www.fca.org.uk/news/news-stories/<YYYY>-fines``. The
sample (2025, fetched 2026-11-28) links the pages of 2013 to 2024 under "previous years"
with the same pattern. Each page has one ``<table>`` with the header "Firm or individual
fined | Date | Amount | Reason"; Date is D/MM/YYYY or DD/MM/YYYY, Amount is written
"£44,078,500" or "Court fine: £922", and the name cell links the Final Notice PDF
(``/publication/final-notices/...pdf``) or the press release.

What is stored
    One `record` per row whose name is an organisation (record_type ``fine``, agency
    ``UK FCA``); rows naming individuals are counted (``persons_skipped``) and not stored.
    - native_id: 20 hex of sha256 over (name, date, amount text).
    - title: "<name>: FCA fine of <amount text>" (for example "Monzo Bank Limited: FCA fine of
      £21,091,300"). event_date: the row's date. status NULL.
    - amount_usd: always NULL (the amounts are in pounds). The amount is kept in extra_json:
      amount_gbp (the number), amount_text (as written), amount_kind "fine" or "court fine".
    - summary: the Reason cell, the FCA's own short text, unless it uses a word that points to
      an individual (Mr, Ms, his, her, individual, CEO, director ...), then NULL.
    - official_url: the row's link (Final Notice or press release), absolute; the year page
      when the row has none. extra_json: year_page, official_url_kind 'final_notice' /
      'press_release' / 'year_page'.

Names
    The name cell holds one name. It is kept when ``_strictnames.org_reason`` passes, or when
    its only failing is the absence of a strong organisation word and it ends in a UK
    organisation word of ``UK_ORG_ENDS`` (BUILDING SOCIETY, SOCIETY, plc ...) and
    ``match.person_reason`` does not read it as a person. Role ``respondent``. No address.

Fetch: the year pages from ``FIRST_YEAR`` to this year (about 14 requests); a missing year
(HTTP 404, for example the current year before its first fine) is skipped. Withdrawal after
a complete run (every year page read).
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..match import person_reason
from ..normalize import name_key
from . import _notices, _records, _strictnames

SOURCE_ID = "uk_fca_fines"
AGENCY = "UK FCA"
BASE_URL = "https://www.fca.org.uk/"
YEAR_URL = "https://www.fca.org.uk/news/news-stories/{year}-fines"
FIRST_YEAR = 2013
UK_ORG_ENDS = ("BUILDING SOCIETY", "SOCIETY", "PLC", "LIMITED", "LLP")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "UK FCA fines",
    "publisher": "Financial Conduct Authority (United Kingdom)",
    "home_url": YEAR_URL.format(year=2025),
    "licence": "Open Government Licence v3.0",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Fines published by the UK Financial Conduct Authority in its yearly fines tables, from "
                      "2013, one row per fine imposed on a firm, with the amount in pounds as published. Court "
                      "fines after FCA prosecutions are listed by the FCA too and are marked as such."),
    "known_gaps": ("Fines on individuals are not loaded. Firms named without a legal-form or business word are "
                   "not loaded. Amounts are in pounds sterling and are not converted. Other FCA outcomes "
                   "(public censures, prohibitions, cancellations) are not in these tables."),
}

_TABLE = re.compile(r"<table[^>]*>(.*?)</table>", re.S)
_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<t([dh])[^>]*>(.*?)</t[dh]>", re.S)
_LINK = re.compile(r'<a href="([^"]+)"', re.S)
_AMOUNT = re.compile(r"£\s*([\d,]+(?:\.\d+)?)")
_PERSON_HINTS = re.compile(r"\b(?:Mr|Ms|Mrs|Miss|Dr|he|she|his|her|him|himself|herself|individuals?|CEO|chief|"
                           r"director|directors|trader|adviser|advisor|employee|pleaded|convicted|sentenced)\b\.?",
                           re.I)


# ---------------------------------------------------------------- parsing

def parse_page(body: str) -> list[dict]:
    rows = []
    for table in _TABLE.findall(body):
        header = None
        for block in _ROW.findall(table):
            cells = _CELL.findall(block)
            if not cells:
                continue
            if all(kind == "h" for kind, _ in cells):
                header = [_notices.text(c).lower() for _, c in cells]
                continue
            if not header or not ("firm" in header[0] or "individual" in header[0]):
                continue
            values = [c for _, c in cells]
            if len(values) < 3:
                continue
            link = _LINK.search(values[0])
            rows.append({"name": _notices.text(values[0]), "date": _notices.text(values[1]),
                         "amount": _notices.text(values[2]),
                         "reason": _notices.text(values[3]) if len(values) > 3 else None,
                         "href": link.group(1).strip() if link else None})
    return rows


def uk_date(value: str | None) -> str | None:
    try:
        return datetime.strptime((value or "").strip(), "%d/%m/%Y").date().isoformat()
    except ValueError:
        return None


def amount(value: str | None) -> tuple[float | None, str]:
    text = value or ""
    m = _AMOUNT.search(text)
    kind = "court fine" if text.lower().startswith("court fine") else "fine"
    if not m or len(_AMOUNT.findall(text)) != 1:
        return None, kind
    number = float(m.group(1).replace(",", ""))
    return (int(number) if number.is_integer() else number), kind


def org_reason(name: str) -> str | None:
    reason = _strictnames.org_reason(name)
    if reason != "no_organisation_word":
        return reason
    words = " ".join(_strictnames.words(name))
    if any(words.endswith(end) for end in UK_ORG_ENDS) and not person_reason(name):
        return None
    return reason


# ---------------------------------------------------------------- fetch

def _years() -> list[int]:
    return list(range(date.today().year, FIRST_YEAR - 1, -1))


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    log = {"years": {}, "complete": True}
    for year in _years():
        url = YEAR_URL.format(year=year)
        resp = http.fetch(url, timeout=60, headers={"Accept": "text/html"})
        if resp.status == 404:
            log["years"][str(year)] = "not published"
            continue
        if resp.status != 200:
            log["years"][str(year)] = f"HTTP {resp.status or 'no answer'}"
            log["complete"] = False
            continue
        path = out / f"fines_{year}.html"
        path.write_bytes(resp.body)
        paths[f"fines_{year}"] = path
        log["years"][str(year)] = "read"
    if not paths:
        raise RuntimeError("FCA fines: no year page could be read")
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def build(row: dict, year_url: str, stats: dict):
    name = row["name"]
    reason = org_reason(name) if name else "empty_name"
    if reason:
        if reason == "government":
            stats["government_skipped"] += 1
        else:
            stats["persons_skipped"] += 1
        _notices.bump(stats["names_rejected"], reason)
        _notices.bump(stats["records_skipped"], "not_an_organisation")
        return None
    event = uk_date(row["date"])
    if event is None:
        stats["bad_dates"] += 1
    gbp, kind = amount(row["amount"])
    href = row["href"]
    if href:
        official = urljoin(BASE_URL, href)
        url_kind = "final_notice" if "/final-notices/" in official else "press_release"
    else:
        official, url_kind = year_url, "year_page"
    summary = row["reason"] or None
    if summary and _PERSON_HINTS.search(summary):
        stats["summaries_dropped"] += 1
        summary = None
    extra = {"amount_gbp": gbp, "amount_text": row["amount"], "amount_kind": kind, "year_page": year_url,
             "official_url_kind": url_kind}
    title = f"{name}: FCA {kind} of {row['amount'].split(':', 1)[-1].strip()}" if row["amount"] else name
    rec = _notices.record(record_type="fine", agency=AGENCY, title=title, summary=summary, event_date=event,
                          official_url=official, name_as_written=name, extra_json=extra)
    party = [{"role": "respondent", "name": name, "norm": name_key(name)}]
    return _records.native_id(name, row["date"], row["amount"]), rec, party


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    stats = _notices.new_stats(pages_read=0, summaries_dropped=0, years=None)
    log = {}
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
            stats["years"] = log.get("years")
        except (OSError, ValueError):
            log = {}
    pages = [Path(p) for k, p in sorted(paths.items(), reverse=True) if re.fullmatch(r"fines_\d{4}", k)]
    if not pages:
        raise RuntimeError("FCA fines: no year pages to load")

    def items():
        for path in pages:
            stats["pages_read"] += 1
            year_url = YEAR_URL.format(year=path.stem.split("_")[1])
            for row in parse_page(path.read_text(encoding="utf-8", errors="replace")):
                yield build(row, year_url, stats)

    complete = bool(log.get("complete"))
    if not complete:
        stats["withdrawal_skipped"] = "not every year page was read"
    return _notices.write_records(con, SOURCE, YEAR_URL.format(year=pages[0].stem.split("_")[1]), pages[0],
                                  items(), stats, limit=limit, withdraw=complete, when=_now())
