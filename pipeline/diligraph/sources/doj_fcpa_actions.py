"""DOJ FCPA related enforcement actions (the Fraud Section's year lists), companies only.

Source: the Criminal Division's FCPA enforcement actions index
``https://www.justice.gov/criminal/criminal-fraud/enforcement-actions`` links one page per
year: ``/criminal/criminal-fraud/case/related-enforcement-actions/<year>`` for 2015 onwards,
``/criminal-fraud/related-enforcement-actions-2014`` and
``/criminal-fraud/related-enforcement-actions-chronological-list-<year>`` for 1977-2013 (the
index sample, fetched 2026-11-29, lists 1977 to 2026). The year links are read from the index
at run time.

What a year page holds (2024 sampled): the page body (``field_body``) is a run of paragraphs,
"Chronological List, 2024" first; each case is a paragraph holding only a link to the case
page ("United States v. Raytheon Company", "U.S. v. McKinsey and Company Africa (PTY) Ltd.",
"In re AAR Corp." for a declination) followed by an indented paragraph of "Label: value"
lines joined by ``<br>``: "Case No: 24-CR-399 (RER)", "District: Eastern District of New
York", "Filed: October 16, 2024", or other dated steps ("Indictment Filed", "Guilty Plea
Entered", "Announced", "Unsealed", "Sentencing: TBD"). 25 cases on the 2024 page; most name
individuals only.

What is stored
    One `record` per case that names at least one company (record_type ``fcpa_case``, agency
    ``DOJ``); a case listed on several year pages is stored once (the newest page read wins).
    - native_id: the case page path without the leading slash, plus "/" and the case number
      (non-alphanumerics -> "-") when one is given (one case page can carry two dockets).
    - title: the caption as published; when a name in it was left out (an individual), the
      names part is rebuilt from the stored companies plus "and other defendants".
    - event_date: the "Filed" date, else the first "... Filed" date, else "Announced", else
      the first date given; ``extra_json.event_date_label`` says which label.
    - status, amount_usd, summary: NULL (the list gives none).
    - official_url: the case page (``extra_json.official_url_kind`` 'case_page').
    - extra_json: case_number, district, alias, dates (label -> ISO date for each dated line), year
      (of the list page), defendants_not_listed.

Names
    The caption without "United States v." / "U.S. v." / "In re" and "et al.", and without an
    alias ("a/k/a ...", "formerly known as ..."; it runs to the end of the caption and goes to
    ``extra_json.alias``), with ", S.A." / ", C.A." style legal forms kept on their name,
    split with ``_notices.split_names``. A
    name is kept when it passes ``_strictnames.org_reason``, or when that test fails only as
    'person_like' or 'no_organisation_word' and the name ends in a foreign legal form written
    as such ("Gunvor S.A.", "Trafigura Beheer B.V.", "Telefónica Venezolana, C.A.", "SAP SE")
    and ``match.person_reason`` does not call the rest a person. Individuals are never stored.
    Role ``defendant``. No address.

Fetch: the index, then each year page with ``PAGE_PAUSE`` seconds between pages, newest year
first. A year page answering 403/404 (or anything but 200) is recorded in the fetch log and
skipped; the fetch fails when the index cannot be read, names no year, or every year page
fails. GUESS: the pre-2015 pages ("chronological-list-<year>", "-2014") were not sampled; they
are read with the same parser, and a page in which it finds no case is recorded as
``no_cases`` in the fetch log. Withdrawal only after a run in which every year page was read.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..match import person_reason
from ..normalize import name_key
from . import _notices, _records, _strictnames

SOURCE_ID = "doj_fcpa_actions"
AGENCY = "DOJ"
BASE_URL = "https://www.justice.gov/"
INDEX_URL = "https://www.justice.gov/criminal/criminal-fraud/enforcement-actions"
PAGE_PAUSE = 1.0
MAX_YEARS = 60

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "DOJ FCPA related enforcement actions",
    "publisher": "US Department of Justice, Criminal Division, Fraud Section",
    "home_url": INDEX_URL,
    "licence": "US federal government work (public domain)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Foreign Corrupt Practices Act and related cases the Justice Department's Fraud Section lists "
                      "by year, with the companies named in the case caption, court, docket number and filing date."),
    "known_gaps": ("Cases against individuals only are not loaded. Names are read from the caption; companies "
                   "written without a legal-form or business word are not loaded. Penalties and resolution types "
                   "are on the case pages only and are not loaded."),
}

_YEAR_LINK = re.compile(r'href="([^"]*related-enforcement-actions[^"]*?((?:19|20)\d\d))"')
_BODY = re.compile(r'<div class="[^"]*\bfield_body\b[^"]*">(.*?)</div>', re.S)
_PARA = re.compile(r"<p\b([^>]*)>(.*?)</p>", re.S)
_LINK_ONLY = re.compile(r'^\s*<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>\s*(?:&nbsp;|\s)*$', re.S)
_BR = re.compile(r"<br\s*/?>", re.I)
_LABEL = re.compile(r"^([A-Za-z][A-Za-z ./'-]{1,60}?)\s*:\s*(.*)$")
_DATE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                   r"\s+(\d{1,2}),?\s+(\d{4})")
_CAPTION = re.compile(r"^\s*(?:United States(?: of America)?|U\.\s?S\.(?: of America)?|USA)\s+v[s]?\.?\s+|"
                      r"^\s*In re:?\s+", re.I)
_ET_AL = re.compile(r",?\s*\bet\.?\s*al\.?\s*$", re.I)
_AKA = re.compile(r",?\s*\b(a/k/a|f/k/a|d/b/a|formerly known as|also known as)\b,?\s*", re.I)
_FORM_AFTER_COMMA = re.compile(r",\s+(?=(?:S\.p\.A|S\.A|N\.V|B\.V|A\.G|S\.E|C\.A|S\.A\.B|S\.R\.L)\.?(?:\s|$|,))")
_KEEP = "\x02"
FOREIGN_FORMS = frozenset("SA BV NV AG SE CA SPA AB ASA OYJ AS GMBH SRL SARL SAS SAB KK LTDA PLC NA".split())


class FetchError(RuntimeError):
    pass


# ---------------------------------------------------------------- parsing

def year_links(index_html: str) -> list[tuple[int, str]]:
    """[(year, absolute url)] from the index, newest first, one url per year (the first link)."""
    out: dict[int, str] = {}
    for href, year in _YEAR_LINK.findall(index_html):
        out.setdefault(int(year), urljoin(BASE_URL, href))
    return sorted(out.items(), reverse=True)


def parse_date(text: str) -> str | None:
    m = _DATE.search(text or "")
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y").date().isoformat()
    except ValueError:
        return None


def _details(fragment: str) -> list[tuple[str, str]]:
    lines = []
    for part in _BR.split(fragment):
        line = _notices.text(part)
        m = _LABEL.match(line)
        if m:
            lines.append((m.group(1).strip(), m.group(2).strip()))
    return lines


def parse_page(body: str) -> list[dict]:
    """The cases of one year page: [{href, title, details: [(label, value)]}]."""
    m = _BODY.search(body)
    region = m.group(1) if m else body
    cases: list[dict] = []
    current = None
    for attrs, inner in _PARA.findall(region):
        link = _LINK_ONLY.match(inner)
        if link and "mailto:" not in link.group(1):
            current = {"href": link.group(1).strip(), "title": _notices.text(link.group(2)), "details": []}
            cases.append(current)
            continue
        if current is not None and "indent" in attrs.lower():
            current["details"].extend(_details(inner))
            continue
        current = None
    return [c for c in cases if c["details"] and c["title"]]


def _foreign_form(name: str) -> bool:
    ws = _strictnames.words(name)
    return len(ws) > 1 and ws[-1].replace(".", "") in FOREIGN_FORMS and (
        "." in name.split()[-1] or ws[-1] in ("SE", "AG", "PLC", "AB", "ASA", "OYJ", "GMBH", "SAS", "SARL"))


def _undotted(name: str) -> str:
    words = name.split()
    return " ".join(words[:-1]) if len(words) > 1 else name


def names(title: str) -> tuple[list[str], str | None]:
    """(names in the caption, alias text). An alias ("a/k/a ...", "formerly known as ...")
    runs to the end of the caption; it is returned apart and not read as a name."""
    text = _ET_AL.sub("", _CAPTION.sub("", title or "")).strip(" ,")
    alias = None
    m = _AKA.search(text)
    if m:
        alias = text[m.start():].strip(" ,")
        text = text[:m.start()].strip(" ,")
    text = _FORM_AFTER_COMMA.sub(_KEEP, text)
    out = []
    for n in _notices.split_names(text):
        n = re.sub(r"\s+", " ", n.replace(_KEEP, ", ")).strip(" ,")
        if n:
            out.append(n)
    return out, alias


def screen(name: str, stats: dict) -> str | None:
    reason = _strictnames.org_reason(name)
    if reason in ("person_like", "no_organisation_word") and _foreign_form(name) \
            and not person_reason(_undotted(name)) and _strictnames.org_reason(_undotted(name)) != "government":
        stats["kept_by_foreign_form"] += 1
        return None
    if reason:
        if reason == "government":
            stats["government_skipped"] += 1
        else:
            stats["persons_skipped"] += 1
        _notices.bump(stats["names_rejected"], reason)
    return reason


def parties(title: str, stats: dict) -> tuple[list[dict], int]:
    """(party dicts, number of names left out)."""
    found, left_out, seen = [], 0, set()
    for n in names(title)[0]:
        if screen(n, stats):
            left_out += 1
            continue
        norm = name_key(n)
        if norm and norm not in seen:
            seen.add(norm)
            found.append({"role": "defendant", "name": n, "norm": norm})
    return found, left_out


def event_date(details: list[tuple[str, str]]) -> tuple[str | None, str | None]:
    dated = [(label, parse_date(value)) for label, value in details]
    dated = [(label, d) for label, d in dated if d]
    for test in (lambda l: l.lower() == "filed", lambda l: l.lower().endswith("filed"),
                 lambda l: l.lower() == "announced", lambda l: True):
        for label, d in dated:
            if test(label):
                return d, label
    return None, None


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    resp = http.fetch(INDEX_URL, timeout=60, headers={"Accept": "text/html"})
    if resp.status != 200:
        raise FetchError(f"DOJ FCPA enforcement actions index: HTTP {resp.status or 'no answer'}")
    index_path = out / "index.html"
    index_path.write_bytes(resp.body)
    years = year_links(resp.body.decode("utf-8", errors="replace"))[:MAX_YEARS]
    if not years:
        raise FetchError("DOJ FCPA enforcement actions index: no year page linked")
    paths: dict[str, Path] = {}
    log = {"years": len(years), "pages": 0, "failed": {}, "no_cases": [], "complete": False}
    for i, (year, url) in enumerate(years):
        if i:
            time.sleep(PAGE_PAUSE)
        page = http.fetch(url, timeout=60, headers={"Accept": "text/html"})
        if page.status != 200:
            log["failed"][str(year)] = page.status or "no answer"
            continue
        if not parse_page(page.body.decode("utf-8", errors="replace")):
            log["no_cases"].append(year)
        path = out / f"year_{year}.html"
        path.write_bytes(page.body)
        paths[f"year_{year}"] = path
        log["pages"] += 1
    if not paths:
        raise FetchError(f"DOJ FCPA enforcement actions: every year page failed ({log['failed']})")
    log["complete"] = not log["failed"]
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    paths["index"] = index_path
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")


def build(case: dict, year: int, stats: dict):
    ps, left_out = parties(case["title"], stats)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    official = urljoin(BASE_URL, case["href"])
    details = case["details"]
    case_no = next((v for label, v in details if label.lower().startswith("case no")), None)
    district = next((v for label, v in details if label.lower() == "district"), None)
    path = re.sub(r"^https?://[^/]+", "", official).strip("/")
    nid = path + (f"/{_slug(case_no)}" if case_no and _slug(case_no) else "")
    event, label = event_date(details)
    if event is None:
        stats["no_date"] += 1
    title = case["title"]
    if left_out:
        lead = _CAPTION.match(title)
        title = (lead.group(0) if lead else "") + "; ".join(p["name"] for p in ps) + " and other defendants"
    dates = {}
    for lab, value in details:
        d = parse_date(value)
        if d and lab not in dates:
            dates[lab] = d
    extra = {"case_number": case_no, "district": district, "alias": names(case["title"])[1], "dates": dates, "year": year,
             "event_date_label": label, "defendants_not_listed": left_out or None, "official_url_kind": "case_page"}
    rec = _notices.record(record_type="fcpa_case", agency=AGENCY, title=title, event_date=event,
                          official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    stats = _notices.new_stats(pages_read=0, no_date=0, kept_by_foreign_form=0)
    log = {}
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log = {}
    pages = sorted(((int(k.split("_")[1]), Path(p)) for k, p in paths.items() if re.fullmatch(r"year_\d{4}", k)),
                   reverse=True)
    if not pages:
        raise RuntimeError("DOJ FCPA actions: no year pages to load")
    stats["years_failed"] = log.get("failed") or {}

    def items():
        for year, path in pages:
            stats["pages_read"] += 1
            for case in parse_page(path.read_text(encoding="utf-8", errors="replace")):
                yield build(case, year, stats)

    complete = bool(log.get("complete"))
    if not complete:
        stats["withdrawal_skipped"] = "not every year page was read" if log else "no fetch log"
    capture = Path(paths["index"]) if paths.get("index") else pages[0][1]
    return _notices.write_records(con, SOURCE, INDEX_URL, capture, items(), stats, limit=limit,
                                  withdraw=complete, when=_now())
