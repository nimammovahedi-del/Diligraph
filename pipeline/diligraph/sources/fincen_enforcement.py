"""FinCEN enforcement actions (the Financial Crimes Enforcement Network's list of civil money
penalties and consent orders), organisations only.

Source: ``https://www.fincen.gov/news/enforcement-actions/``. The sample (fetched 2026-11-29)
is one server-rendered table, newest first, with all 120 actions back to 1999 and no pager.
Each ``<tr>`` has four cells: Enforcement Action (a link to the order PDF whose text is
"In the Matter of <names>", a few without that lead), Date (``<time datetime=...>`` plus
MM/DD/YYYY), Matter Number ("2026-03", older ones "MSB99-012", "CAS-99-003") and Financial
Institution ("Depository Institutions", "Casinos", ..., several joined by commas, sometimes
empty). The page writes attributes without quotes (``href=/system/files/...``).

What is stored
    One `record` per action that names at least one organisation (record_type
    ``enforcement_action``, agency ``FinCEN``). Actions against individuals only are counted
    (``records_skipped["no_organisation_named"]``) and not stored.
    - native_id: 20 hex of sha256 over the absolute PDF URL (matter numbers repeat: HSBC
      2012-02 is listed twice, once per institution type).
    - title: the link text as published; when a name in it was left out (an individual), the
      names part is rebuilt from the stored organisations plus "and other respondents", so
      that no individual's name is stored. event_date: the Date. status NULL, amount NULL
      (the amounts are in the orders only).
    - official_url: the order PDF. extra_json: matter_number, financial_institution,
      respondents_not_listed (count), official_url_kind 'order_pdf' (or 'list_page').

Names
    The title without "In the Matter of (the)", "[UPDATED ...]", "Attachment A: ..." and
    "et al.", with a trailing place (", San Juan, Puerto Rico", ", Pennsylvania",
    "Inc. Biloxi") cut off, split with ``_notices.split_names``. Kept together: ", National
    Association", ", a California Corporation", dotted forms after a comma (", S.L.A."), and
    " and " inside a d/b/a clause ("d/b/a Binance and Binance.com"). "New York Branch" alone is
    not a name. Each name must pass ``_strictnames.org_reason``; individuals are never stored
    ("In the Matter of Thomas E. Haider" is skipped; "Lee's Snack Shop, Inc. and Hong Ki Yi"
    keeps the company only). Role ``respondent``. No address.

Withdrawal: an action no longer on a complete list is withdrawn (``_records`` rules, with the
under-half guard).
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from . import _notices, _orgnames, _records, _strictnames

SOURCE_ID = "fincen_enforcement"
AGENCY = "FinCEN"
BASE_URL = "https://www.fincen.gov/"
LIST_URL = "https://www.fincen.gov/news/enforcement-actions/"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FinCEN enforcement actions",
    "publisher": "Financial Crimes Enforcement Network (US Department of the Treasury)",
    "home_url": LIST_URL,
    "licence": "US federal government work (public domain)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Civil money penalty assessments and consent orders that FinCEN issued under the Bank Secrecy "
                      "Act to banks, money services businesses, casinos, securities firms and other financial "
                      "institutions since 1999, one row per action, with the organisations named in its title."),
    "known_gaps": ("Names are read from the action's title; organisations written without a legal-form or business "
                   "word (for example 'Eurobank' or 'Frosty Food Mart') are not loaded, and individuals are never "
                   "loaded. Penalty amounts are in the orders only and are not loaded."),
}

_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S)
_HREF = re.compile(r"""<a\b[^>]*?\bhref=(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.S)
_TIME = re.compile(r"""<time\b[^>]*?\bdatetime=["']?(\d{4}-\d{2}-\d{2})""")

_LEAD = re.compile(r"^\s*In the Matter of\s+(?:the\s+)?", re.I)
_UPDATED = re.compile(r"\s*\[[^\]]*\]")
_ATTACHMENT = re.compile(r"\s+Attachment [A-Z]:.*$", re.S)
_ET_AL = re.compile(r",?\s*\bet\.?\s*al\.?(?=\s|,|$)", re.I)
_KEEP = "\x02"                           # stands for ", " that must not split a name
_NATIONAL = re.compile(r",\s+(?=National Association\b)")
_STATE_CORP = re.compile(r",\s+(?=an?\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s+(?:Corporation|Company|corporation)\b)")
_DOTTED = re.compile(r",\s+(?=(?:[A-Z]\.){2,}(?:\s|$))")
_DBA_AND = re.compile(r"(\b(?:d/b/a/?|dba)\s+[^,]*?)\s+and\s+", re.I)
_AND_KEPT = "\x03"
_TRAILING_WORD = re.compile(r"(\b(?:Inc|Corp|LLC|Ltd)\.?)\s+[A-Z][a-z]+$")
_NOT_NAME = re.compile(r"^(?:(?:its|the|and)\s+)*(?:(?:New York|NY|U\.?S\.?)\s+)?Branch(?:es)?\.?$", re.I)


# ---------------------------------------------------------------- parsing

def parse_page(body: str) -> list[dict]:
    start = body.find("<tbody")
    end = body.find("</table>", start)
    if start < 0:
        return []
    rows = []
    for block in _ROW.findall(body[start:end if end > 0 else None]):
        cells = _CELL.findall(block)
        if len(cells) < 2:
            continue
        link = _HREF.search(cells[0])
        when = _TIME.search(cells[1])
        rows.append({"title": _notices.text(cells[0]),
                     "href": next((g for g in link.groups() if g), "").strip() if link else None,
                     "date": when.group(1) if when else _notices.text(cells[1]),
                     "matter_number": _notices.text(cells[2]) if len(cells) > 2 else None,
                     "institution": _notices.text(cells[3]) if len(cells) > 3 else None})
    return rows


def _is_place(text: str) -> bool:
    return bool(_orgnames.state_code(text.strip(" ,.")))


def _strip_place(text: str) -> str:
    """Cut a trailing ', <City>, <State>' or ', <State>' (and 'Inc. Biloxi')."""
    parts = text.split(", ")
    if len(parts) >= 2 and _is_place(parts[-1]):
        parts.pop()
        if len(parts) >= 2 and len(parts[-1].split()) <= 3 and not parts[-1].endswith(".") \
                and _strictnames.org_reason(parts[-1]) == "no_organisation_word":
            parts.pop()                   # the city before the state
        text = ", ".join(parts)
    return _TRAILING_WORD.sub(r"\1", text)


def names(title: str) -> list[str]:
    text = _LEAD.sub("", title or "")
    text = _ATTACHMENT.sub("", _UPDATED.sub("", text))
    text = _ET_AL.sub("", text).strip(" ,")
    text = _strip_place(text)
    text = _NATIONAL.sub(_KEEP, text)
    text = _STATE_CORP.sub(_KEEP, text)
    text = _DOTTED.sub(_KEEP, text)
    text = _DBA_AND.sub(lambda m: m.group(1) + _AND_KEPT, text)
    out = []
    for n in _notices.split_names(text):
        n = n.replace(_KEEP, ", ").replace(_AND_KEPT, " and ").strip(" ,")
        n = re.sub(r"^the\s+(?=[A-Z])", "", n)
        if not n or _NOT_NAME.match(n):
            continue
        # "King Mail & Wireless Inc.", "Deprez's Quality Jewelry and Loans, Inc.": one company cut in
        # two at "&"/"and". Both halves are dropped (neither half is a name, nor a person).
        prev = out[-1] if out else None
        if prev and _is_fragment(n) and _strictnames.org_reason(prev) == "no_organisation_word" \
                and re.search(re.escape(prev) + r"\s+(?:and|&)\s+" + re.escape(n), text.replace(_KEEP, ", ")):
            out.pop()
            continue
        out.append(n)
    return out


_FORMS = frozenset("INC INCORPORATED CORP CORPORATION LLC LTD LIMITED CO COMPANY LP".split())


def _is_fragment(name: str) -> bool:
    """A legal form with at most one word in front of it ("Loans, Inc.", "Wireless Inc.")."""
    ws = _strictnames.words(name)
    return bool(ws) and ws[-1] in _FORMS and len([w for w in ws if w not in _FORMS]) <= 1


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    resp = http.fetch(LIST_URL, timeout=60, headers={"Accept": "text/html"})
    if resp.status != 200:
        raise RuntimeError(f"FinCEN list: HTTP {resp.status or 'no answer'}")
    path = out / "enforcement_actions.html"
    path.write_bytes(resp.body)
    return {"list": path}


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def us_date(value: str | None) -> str | None:
    value = (value or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def build(row: dict, stats: dict):
    ps, left_out = _notices.parties(names(row["title"]), "respondent", stats)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    href = row["href"]
    official = urljoin(BASE_URL, href) if href else LIST_URL
    nid = _records.native_id(official) if href else _records.native_id(row["date"], row["title"])
    event = us_date(row["date"])
    if event is None:
        stats["bad_dates"] += 1
    title = row["title"]
    if left_out:
        lead = _LEAD.match(title)
        title = (lead.group(0) if lead else "") + "; ".join(p["name"] for p in ps) + " and other respondents"
    extra = {"matter_number": row["matter_number"] or None, "financial_institution": row["institution"] or None,
             "respondents_not_listed": left_out or None,
             "official_url_kind": "order_pdf" if href else "list_page"}
    rec = _notices.record(record_type="enforcement_action", agency=AGENCY, title=title, event_date=event,
                          official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    path = Path(paths["list"])
    rows = parse_page(path.read_text(encoding="utf-8", errors="replace"))
    stats = _notices.new_stats(rows_on_list=len(rows))
    if not rows:
        raise RuntimeError("FinCEN: no actions found on the list page")
    return _notices.write_records(con, SOURCE, LIST_URL, path, (build(r, stats) for r in rows), stats,
                                  limit=limit, withdraw=True, when=_now())

