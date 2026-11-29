"""SEC FCPA cases (the SEC's list of its Foreign Corrupt Practices Act enforcement actions),
companies only.

Source: ``https://www.sec.gov/enforce/sec-enforcement-actions-fcpa-cases``. The sample
(fetched 2026-11-29) lists the actions by calendar year: ``<h2>2024</h2>`` then accordion
buttons "2023" .. "2010" (the last section also holds the actions from 1978 to 2009), each a
``<ul>`` of ``<li>``. Recent items read "<a href=press release>Name</a> - sentence.
(MM/DD/YY) <a>SEC Order</a>"; the separator is " - ", " – ", " -- " or a comma; older items
read "Name – MM/DD/YY [Administrative Proceeding]". About half the items name individuals.

What is stored
    One `record` per item that names a company (record_type ``fcpa_case``, agency ``SEC``).
    Items about individuals only are counted (``records_skipped["no_organisation_named"]``).
    These cases are often also in ``sec_enforcement`` (litigation releases and administrative
    proceedings): this is a separate source with its own record type and nothing is merged.
    - native_id: 20 hex of sha256 over (first link, name part, date).
    - title: "SEC FCPA case: <name part>" (rebuilt from the stored companies plus "and
      others" when an individual was left out). The sentence itself is not stored (it often
      names individuals).
    - event_date: the first date written in the item (MM/DD/YY or MM/DD/YYYY; two-digit years
      above 50 are 19xx). status NULL.
    - amount_usd: the dollar figure of the sentence when it states exactly one together with a
      payment word (``doj_press.headline_amount``), else NULL; amount_kind 'payment'. Such a
      figure may be approximate ("more than") or include other agencies' shares.
    - official_url: the item's first link (press release, litigation release or order) on
      sec.gov, else the list page. extra_json: year_section, official_url_kind.

Names
    The name part (the link text, or the text before the separator) without parentheses
    ("(Innospec)", "(UIC)", case numbers), split at "/" and with ``_notices.split_names``.
    Names with a person word ("former", "executives", "employee", "partner", ...) or starting
    with a number word ("Seven Oil Services ...") are dropped. A name is kept when it passes
    ``_strictnames.org_reason``; a single name that fails only for want of an organisation word
    ("Ericsson", "Barclays") is kept when the sentence calls it a company at once ("The
    multinational telecommunications company agreed ...", "SEC charged the Ohio-based
    manufacturer ...") with no person word before that, and ``match.person_reason`` and the
    first-name test do not call it a person. A "/" group with any name left out is dropped
    whole ("Walid Hatoum / PBSJ Corporation" is a case against the individual). Role
    ``respondent``.

Fetch: one page through ``http.fetch``, which sends the User-Agent with contact that sec.gov
requires (from the environment, as for ``sec_enforcement``).
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..match import FIRST_NAMES, person_reason
from ..normalize import name_key
from . import _notices, _records, _strictnames
from .doj_press import headline_amount

SOURCE_ID = "sec_fcpa_cases"
AGENCY = "SEC"
BASE_URL = "https://www.sec.gov/"
LIST_URL = "https://www.sec.gov/enforce/sec-enforcement-actions-fcpa-cases"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "SEC FCPA cases",
    "publisher": "US Securities and Exchange Commission",
    "home_url": LIST_URL,
    "licence": "US federal government work (public domain)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("The SEC's list of its enforcement actions under the Foreign Corrupt Practices Act, by "
                      "calendar year from 1978, one row per listed action that names a company."),
    "known_gaps": ("Actions against individuals are not loaded. A company named without a legal-form word is "
                   "loaded only when the SEC's sentence calls it a company. The amount is loaded only when the "
                   "sentence states a single dollar figure; it may be approximate. Many of these actions are also "
                   "in the SEC litigation releases and administrative proceedings source."),
}

_YEAR = re.compile(r">\s*((?:19|20)\d\d)\s*</(?:h2|button)>")
_ITEM = re.compile(r"<li\b[^>]*>(.*?)</li>", re.S)
_LEAD_LINK = re.compile(r"^\s*(?:<(?!a\b)[^>]+>\s*)*<a\b([^>]*)>(.*?)</a>", re.S)
_HREF = re.compile(r'href="([^"]+)"')
_DASH_SEP = re.compile(r"\s+(?:--|–|—|-)\s+|\s*(?:--|–|—)\s*")
_DATE = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?![\d/])")
_PAREN = re.compile(r"\s*\([^()]*\)")
_PERSON_WORD = re.compile(r"\b(?:former|executives?|employees?|officials?|officers?|partner|CEO|CFO|individuals?|"
                          r"chairman|president|manager|director)\b", re.I)
_NUMBER_WORD = re.compile(r"^(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s", re.I)
_COMPANY_CUE = re.compile(
    r"\b(?:the|this|a|an)\s+(?:[\w.,'’-]+\s+){0,7}?(?:company|companies|firm|bank|provider|manufacturer|conglomerate|"
    r"carrier|issuer|insurer|brewery|airline|producer|supplier|processor|group|corporation|contractor|"
    r"retailer|business|maker)\b"
    r"(?!\s+(?:executive|employee|officer|official|manager|director|chairman|president|consultant|agent)s?\b)", re.I)
_COMPANY_START = re.compile(
    r"^(?:[\w.,'’-]+\s+){0,5}?(?:company|firm|bank|provider|manufacturer|conglomerate|carrier|insurer|producer|"
    r"supplier|group|corporation|contractor|retailer|business|maker)\b"
    r"(?!\s+(?:executive|employee|officer|official|manager|director|chairman|president|consultant|agent)s?\b)", re.I)
FOREIGN_FORMS = frozenset("AG SE PLC NV SA SPA AB ASA OYJ".split())
_AMP = " \x04 "
_KEEP = "\x02"
_FORM_AFTER_COMMA = re.compile(r",\s+(?=(?:S\.p\.A|S\.A|N\.V|B\.V|A\.G|S\.E)\.?(?:\s|$))")
# "Smith & Wesson": the words before " & " back to the start, a comma or " and "
_SHORT_AMP = re.compile(r"((?:^|(?<=, )|(?<= and ))[^,&]*?)\s+&\s+")
_PERSON_CUE = re.compile(r"\b(?:he|his|him|himself|she|her|herself|former|executive|executives|employee|individual|"
                         r"national|chairman|CEO|CFO|officer|broker|director|manager|consultant)\b", re.I)


# ---------------------------------------------------------------- parsing

def _region(body: str) -> tuple[str, int]:
    first = _YEAR.search(body)
    if not first:
        return "", 0
    end = len(body)
    for marker in ("usa-footer", "<footer"):
        i = body.find(marker, first.start())
        if i > 0:
            end = min(end, i)
    return body[:end], first.start()


def parse_page(body: str) -> list[dict]:
    region, start = _region(body)
    if not region:
        return []
    years = [(m.start(), m.group(1)) for m in _YEAR.finditer(region)]
    items = []
    for m in _ITEM.finditer(region, start):
        year = [y for pos, y in years if pos < m.start()]
        if not year:
            continue
        li = m.group(1)
        text = _notices.text(li)
        lead = _LEAD_LINK.match(li)
        if lead:
            name = _notices.text(lead.group(2))
            rest = _notices.text(li[lead.end():])
            more = re.match(r"^(?:&|and)\s+(.+?)\s+(?:--|–|—|-)\s+", rest)
            if more:
                name, rest = f"{name} {rest[:more.end(1)]}", rest[more.end():]
        else:
            sep = _DASH_SEP.search(text)
            if not sep:
                continue
            name, rest = text[:sep.start()], text[sep.end():]
        href = _HREF.search(li)
        dates = _DATE.findall(text)
        items.append({"year": year[-1], "name": name.strip(" ,"), "rest": re.sub(r"^[\s,–—-]+", "", rest),
                      "href": href.group(1).strip() if href else None,
                      "date": "/".join(dates[0]) if dates else None})
    return items


def us_date(value: str | None) -> str | None:
    m = _DATE.fullmatch(value or "")
    if not m:
        return None
    month, day, year = (int(x) for x in m.groups())
    if len(m.group(3)) == 2:
        year += 1900 if year > 50 else 2000
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def described_as_company(rest: str) -> bool:
    """The sentence calls the subject a company before it names any person."""
    head = " ".join((rest or "").split()[:25])
    cue = _COMPANY_CUE.search(head) or _COMPANY_START.match(head)
    if not cue:
        return False
    return not _PERSON_CUE.search(head[:cue.end()])


def _looks_like_first_name(name: str) -> bool:
    ws = _strictnames.words(name)
    return bool(ws) and ws[0] in FIRST_NAMES


def _foreign_form(name: str) -> bool:
    ws = _strictnames.words(name)
    return bool(_strictnames._DOTTED_FORM.search(_strictnames.upper_ascii(name))) or (
        len(ws) > 1 and ws[-1] in FOREIGN_FORMS) or name.rstrip().endswith("A/S")


def _plain_ampersand(name: str) -> bool:
    """'Smith & Wesson', 'Johnson & Johnson': short words on both sides, neither a person."""
    sides = [s.strip() for s in name.split("&")]
    return all(s and len(s.split()) <= 2 and not person_reason(s) and not _looks_like_first_name(s)
               for s in sides)


def _reason(n: str, single: bool, rest: str, stats: dict) -> str | None:
    if _PERSON_WORD.search(n) or _NUMBER_WORD.match(n):
        return "person_word"
    reason = _strictnames.org_reason(n)
    if reason in ("person_like", "no_organisation_word") and _foreign_form(n):
        return None                       # "Petróleo Brasileiro S.A.", "Novo Nordisk A/S"
    if reason == "no_organisation_word" and single and len(n.split()) <= 4 \
            and not re.search(r"\band\b", n, re.I) and ("&" not in n or _plain_ampersand(n)) \
            and not person_reason(n) and not _looks_like_first_name(n) and described_as_company(rest):
        stats["kept_by_description"] += 1
        return None
    return reason


def names(item: dict, stats: dict) -> tuple[list[str], int]:
    """(company names, number of names left out)."""
    part = _PAREN.sub("", item["name"]).strip(" ,")
    if _NUMBER_WORD.match(part):
        return [], 1                      # "Seven Oil Services and Freight Forwarding Companies"
    pieces = [part]
    m = re.search(r"\s*/\s*", part)
    if m and (m.group(0).strip() != m.group(0) or _strictnames.org_reason(part[:m.start()]) is None):
        pieces = [p.strip() for p in re.split(r"\s*/\s*", part) if p.strip()]       # not "Quad/Graphics, Inc."
    found = []
    for piece in pieces:
        piece = _FORM_AFTER_COMMA.sub(_KEEP, piece)
        piece = _SHORT_AMP.sub(lambda m: m.group(1) + _AMP if _plain_ampersand(m.group(1) + " & x") else m.group(0),
                               piece)
        found.extend(n.replace(_AMP, " & ").replace(_KEEP, ", ")
                     for n in _notices.split_names(piece) if n)
    single = len(found) == 1
    kept, left_out = [], 0
    for n in found:
        reason = _reason(n, single, item["rest"], stats)
        if reason:
            left_out += 1
            _notices.bump(stats["names_rejected"], reason)
            if reason == "government":
                stats["government_skipped"] += 1
            else:
                stats["persons_skipped"] += 1
        else:
            kept.append(n)
    if left_out and len(pieces) > 1:
        return [], left_out               # "Walid Hatoum / PBSJ Corporation": a case against the individual
    return kept, left_out


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    resp = http.fetch(LIST_URL, timeout=60, headers={"Accept": "text/html"})
    if resp.status != 200:
        raise RuntimeError(f"SEC FCPA cases: HTTP {resp.status or 'no answer'}")
    path = out / "fcpa_cases.html"
    path.write_bytes(resp.body)
    return {"list": path}


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def build(item: dict, stats: dict):
    found, left_out = names(item, stats)
    ps, seen = [], set()
    for n in found:
        norm = name_key(n)
        if norm and norm not in seen:
            seen.add(norm)
            ps.append({"role": "respondent", "name": n, "norm": norm})
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    href = item["href"]
    official = urljoin(BASE_URL, href) if href else LIST_URL
    if not official.startswith(BASE_URL):
        official = LIST_URL
    event = us_date(item["date"])
    if event is None:
        stats["bad_dates"] += 1
    name_part = item["name"] if not left_out else "; ".join(p["name"] for p in ps) + " and others"
    amount = headline_amount(item["rest"]) if item["rest"] else None
    if official == LIST_URL:
        kind = "list_page"
    elif "/litigation/admin/" in official or "/files/litigation/" in official:
        kind = "order"
    elif "/litigation" in official:
        kind = "litigation_release"
    else:
        kind = "press_release"
    extra = {"year_section": item["year"], "names_left_out": left_out or None, "official_url_kind": kind,
             "amount_note": ("the single dollar figure in the SEC's one-line summary; it may be approximate or "
                             "include other agencies' shares") if amount else None}
    rec = _notices.record(record_type="fcpa_case", agency=AGENCY, title=f"SEC FCPA case: {name_part}",
                          event_date=event, amount_usd=amount, amount_kind="payment" if amount else None,
                          official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return _records.native_id(href or "", item["name"], item["date"] or ""), rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    path = Path(paths["list"])
    items = parse_page(path.read_text(encoding="utf-8", errors="replace"))
    stats = _notices.new_stats(items_on_list=len(items), kept_by_description=0)
    if not items:
        raise RuntimeError("SEC FCPA cases: no items found on the list page")
    return _notices.write_records(con, SOURCE, LIST_URL, path, (build(i, stats) for i in items), stats,
                                  limit=limit, withdraw=True, when=_now())
