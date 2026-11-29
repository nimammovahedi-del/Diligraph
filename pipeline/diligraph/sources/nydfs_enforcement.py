"""New York Department of Financial Services enforcement actions (banking and financial services
list), organisations only.

Source: ``https://www.dfs.ny.gov/industry_guidance/enforcement_actions`` (the sample, fetched
2026-11-28, is titled "Banking, Other Financial Products and Services"): one server-rendered
table, newest first, no pager (121 actions back to 2012). Each ``<tr>`` has three cells:
Action Date (YYYY-MM-DD), Action (a sentence such as "Department of Financial Services Issues
<a href=...>Consent Order to Rocket Mortgage, LLC</a>", sometimes followed by a paragraph
"Satisfaction Date: YYYY-MM-DD") and Category ("Banks and Trusts", "Money Transmitters", ...).
The link opens the action's page or its PDF.

What is stored
    One `record` per action that names at least one organisation (record_type
    ``enforcement_action``, agency ``NYDFS``). Rows without one (general orders, actions against
    individuals only, orders about Covid-19 relief) are counted and not stored.
    - native_id: 20 hex of sha256 over the link path (else over date + action text).
    - title: the action sentence as published, without the satisfaction note; when a name in it
      was left out (an individual), the names part is rebuilt from the stored organisations plus
      "and other respondents", so that no individual's name is stored. event_date: the
      Action Date. status: "Satisfaction Date: YYYY-MM-DD" as the list writes it, else NULL.
    - official_url: the action's link (page or PDF), absolute; the list page when a row has none.
    - extra_json: category, satisfaction_date, respondents_not_listed (count),
      official_url_kind 'action_page' or 'action_pdf' or 'list_page'.

Names
    The names are the part of the action sentence after the first " to ", " with ", " regarding ",
    " against " or " imposed on " that follows the action words ("Issues Consent Order to ...",
    "Enters Into Settlement Agreement with ...", "lifts the Consent Order issued to ... that has
    been ..."), cut at " that ", " on <date>", " (issued", " - " and " over ", then split with
    ``_notices.split_names`` (";", ", and", " and ", d/b/a stays with its name). "New York
    Branch" alone and similar parts are not names. Each name must pass
    ``_strictnames.org_reason``; individuals are never stored (``persons_skipped``), agencies
    and governments are not parties (``government_skipped``). Role ``respondent``.

Withdrawal: an action no longer on a complete list is withdrawn (``_records`` rules, with the
under-half guard).
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from . import _notices, _records

SOURCE_ID = "nydfs_enforcement"
AGENCY = "NYDFS"
BASE_URL = "https://www.dfs.ny.gov/"
LIST_URL = "https://www.dfs.ny.gov/industry_guidance/enforcement_actions"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "NYDFS enforcement actions (banking and financial services)",
    "publisher": "New York State Department of Financial Services",
    "home_url": LIST_URL,
    "licence": "New York State public record",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Enforcement actions of the New York State Department of Financial Services against banks, "
                      "money transmitters, virtual currency firms, lenders, servicers and other regulated "
                      "financial firms (consent orders, settlement agreements, statements of charges and similar), "
                      "one row per action, with the organisations named in the action."),
    "known_gaps": ("Only the banking and financial services list is read; insurance actions published elsewhere "
                   "by the Department are not. Names are read from one sentence; organisations written without a "
                   "legal-form or business word (for example 'Swedbank') are not loaded, and individuals are "
                   "never loaded. Penalty amounts are in the orders only and are not loaded."),
}

_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_LINK = re.compile(r'<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_SATISFIED = re.compile(r"Satisfaction Date:\s*(\d{4}-\d{2}-\d{2})", re.I)
_LEAD = re.compile(r"\b(?:to|with|regarding|against|imposed on)\s+(?:the\s+)?(?=[A-Z0-9])"
                   r"(?!(?:BL|Banking Law|Insurance Law|Financial Services Law|Section|Sections|Article|Part|Covid)\b)")
_FOREIGN_FORM = re.compile(r",\s*(B\.M\.|S\.A\.|S\.p\.A\.|PSC|AG|PLC|N\.V\.)(?=\s|,|$)")
_CUT = re.compile(r"\s+(?:that|which|over|due to|for|in connection with)\s+[a-z]|\s+on\s+(?:[A-Z][a-z]+ \d|\d)|"
                  r"\s*\((?:issued|BNPP\b)|\s+-\s+|\s*,\s*related\s+|\s+a Notice of Hearing|\s+Pursuant to\b")
_NOT_NAME = re.compile(r"^(?:(?:its|the|and|to)\s+)*(?:(?:New York|NY|U\.?S\.?)\s+)?Branch(?:es)?\.?$", re.I)


# ---------------------------------------------------------------- parsing

def parse_page(body: str) -> list[dict]:
    rows = []
    for block in _ROW.findall(body):
        cells = _CELL.findall(block)
        if len(cells) < 2:
            continue
        action = cells[1]
        link = _LINK.search(action)
        satisfied = _SATISFIED.search(_notices.text(action))
        title = _notices.text(_SATISFIED.sub("", action)).strip()
        rows.append({"date": _notices.text(cells[0]), "title": title,
                     "href": link.group(1).strip() if link else None,
                     "link_text": _notices.text(link.group(2)) if link else "",
                     "satisfaction_date": satisfied.group(1) if satisfied else None,
                     "category": _notices.text(cells[2]) if len(cells) > 2 else None})
    return rows


def name_start(title: str) -> int | None:
    m = _LEAD.search(title)
    return m.end() if m else None


def name_text(title: str) -> str | None:
    """The part of the action sentence that holds the names, or None."""
    m = _LEAD.search(title)
    if not m:
        return None
    rest = title[m.end():]
    cut = _CUT.search(rest)
    if cut:
        rest = rest[:cut.start()]
    rest = re.sub(r"^to\s+", "", rest.strip()).strip(" ,;")
    rest = _FOREIGN_FORM.sub(lambda m: " " + m.group(1), rest)      # "Bank Hapoalim, B.M." -> one name
    return rest or None


def names(title: str) -> list[str]:
    text = name_text(title)
    if not text:
        return []
    out = []
    for n in _notices.split_names(text):
        n = re.sub(r"^(?:to|the)\s+(?=[A-Z])", "", n.strip())
        n = re.sub(r",?\s*(?:f/k/a|d/b/a|a/k/a)$", "", n, flags=re.I).strip()
        if n and not _NOT_NAME.match(n):
            out.append(n)
    return out


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    resp = http.fetch(LIST_URL, timeout=60, headers={"Accept": "text/html"})
    if resp.status != 200:
        raise RuntimeError(f"NYDFS list: HTTP {resp.status or 'no answer'}")
    path = out / "enforcement_actions.html"
    path.write_bytes(resp.body)
    return {"list": path}


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _iso(value) -> str | None:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat() if value else None
    except ValueError:
        return None


def build(row: dict, stats: dict):
    ps, left_out = _notices.parties(names(row["title"]), "respondent", stats)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    href = row["href"]
    nid = _records.native_id(urljoin(BASE_URL, href)) if href else _records.native_id(row["date"], row["title"])
    event = _iso(row["date"])
    if event is None:
        stats["bad_dates"] += 1
    if href:
        official = urljoin(BASE_URL, href)
        kind = "action_pdf" if official.lower().endswith(".pdf") else "action_page"
    else:
        official, kind = LIST_URL, "list_page"
    status = f"Satisfaction Date: {row['satisfaction_date']}" if row["satisfaction_date"] else None
    extra = {"category": row["category"], "satisfaction_date": row["satisfaction_date"],
             "respondents_not_listed": left_out or None, "official_url_kind": kind}
    title = row["title"]
    if left_out:
        title = title[:name_start(title)] + "; ".join(p["name"] for p in ps) + " and other respondents"
    rec = _notices.record(record_type="enforcement_action", agency=AGENCY, title=title, event_date=event,
                          status=status, official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    path = Path(paths["list"])
    rows = parse_page(path.read_text(encoding="utf-8", errors="replace"))
    stats = _notices.new_stats(rows_on_list=len(rows))
    if not rows:
        raise RuntimeError("NYDFS: no actions found on the list page")
    return _notices.write_records(con, SOURCE, LIST_URL, path, (build(r, stats) for r in rows), stats,
                                  limit=limit, withdraw=True, when=_now())
