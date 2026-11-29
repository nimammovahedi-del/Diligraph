"""OFCCP conciliation agreements (the Labor Department's FOIA library list), organisations only.

Source: ``https://www.dol.gov/agencies/ofccp/foia/library/conciliation-agreements``. The sample
(fetched 2026-11-29) holds 14 tables, one per fiscal year (FY 2019 to FY 2025) and kind,
each under an ``<h2>`` "FY <year> Financial Conciliation Agreements" or "FY <year>
Non-Financial Conciliation Agreements" (the hidden ``<caption>`` is wrong for one table, so the
heading is read, not the caption). Each row is "Company | MM/YY": a ``<th>`` with a link to the
redacted agreement PDF (two link to an OALJ decision) and a ``<td>`` with the month. 965 rows,
about 25 of them the same PDF listed under two tables.

What is stored
    One `record` per agreement (record_type ``conciliation_agreement``, agency ``OFCCP``). A
    conciliation agreement resolves findings from a compliance review of a federal contractor.
    - native_id: 20 hex of sha256 over the PDF path (lower case) and the cleaned company name;
      a PDF listed in two tables is one record, the headings it is listed under are in
      extra_json.listed_under.
    - title: "Conciliation agreement: <company as written>". event_date: the first day of the
      month the row gives (the list states month and year only; extra_json.date_note says so).
      status NULL, amount NULL (the list says only whether the agreement is financial).
    - summary: the neutral sentence above. official_url: the agreement PDF.
    - extra_json: agreement_kind 'financial' / 'non-financial', fiscal_year, month_as_listed,
      listed_under, name_note (a suffix such as "(Houston)" or "- Miami" that was cut from the
      party name), official_url_kind 'agreement_pdf' / 'oalj_decision' / 'list_page'.

Names
    The company cell holds one name. ``name_as_written`` keeps it as written; the party name is
    cleaned of a trailing location or unit suffix: "Avis Budget Group, Inc. - Miami" ->
    "Avis Budget Group, Inc.", "CyraCom International, Inc. (Houston)" -> "CyraCom
    International, Inc." (a dash suffix is cut only when the part before it is an organisation
    on its own and the suffix is not one: "Intercontinental Exchange – ICE Data Services, Inc."
    stays whole). The party must pass the register test of ``_notices.screen`` (one name per
    field); a row whose name fails is counted and not stored, so individuals are never stored.
    Role ``respondent``. No address.

Withdrawal: an agreement no longer on a complete list is withdrawn (``_records`` rules).
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from . import _notices, _orgnames, _records

SOURCE_ID = "ofccp_conciliation"
AGENCY = "OFCCP"
BASE_URL = "https://www.dol.gov/"
LIST_URL = "https://www.dol.gov/agencies/ofccp/foia/library/conciliation-agreements"
SUMMARY = ("A conciliation agreement resolves findings from a compliance review of a federal contractor "
           "by the Office of Federal Contract Compliance Programs.")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "OFCCP conciliation agreements",
    "publisher": "US Department of Labor, Office of Federal Contract Compliance Programs",
    "home_url": LIST_URL,
    "licence": "US federal government work (public domain)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Conciliation agreements between OFCCP and federal contractors, published in the agency's FOIA "
                      "library by fiscal year since FY 2019, one row per agreement, marked financial or "
                      "non-financial. An agreement resolves findings from a compliance review."),
    "known_gaps": ("The list gives month and year only; the date is the first day of that month. Amounts are in "
                   "the agreements only. Names without a legal-form or business word are not loaded."),
}

_TABLE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.S)
_HEADING = re.compile(r"<h[23]\b[^>]*>(.*?)</h[23]>", re.S)
_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", re.S)
_HREF = re.compile(r'<a\b[^>]*?\bhref="([^"]+)"', re.S)
_FIRST_LINK = re.compile(r"<a\b[^>]*>(.*?)</a>", re.S)
_MONTH = re.compile(r"^(\d{1,2})/(\d{2})$")
_KIND = re.compile(r"FY\s*(\d{4})\s+(Non-Financial|Financial)", re.I)
_PAREN_END = re.compile(r"\s*\(([^()]*)\)\s*$")
_ADDENDUM = re.compile(r"\s+and\s+Addendum\b.*$", re.I)
_DASH = re.compile(r"\s+[-–—]\s+")


# ---------------------------------------------------------------- parsing

def parse_page(body: str) -> list[dict]:
    rows = []
    for table in _TABLE.finditer(body):
        heads = _HEADING.findall(body, 0, table.start())
        heading = _notices.text(heads[-1]) if heads else ""
        kind = _KIND.search(heading)
        for block in _ROW.findall(table.group(1)):
            cells = _CELL.findall(block)
            if len(cells) != 2:
                continue
            href = _HREF.search(cells[0])
            if not href:
                continue
            name = re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", _notices.text(cells[0])))
            rows.append({"name": name, "month": _notices.text(cells[1]),
                         "href": "".join(href.group(1).split()), "heading": heading,
                         "fiscal_year": int(kind.group(1)) if kind else None,
                         "kind": kind.group(2).lower() if kind else None})
    return rows


def clean_name(name: str) -> tuple[str, str | None]:
    """(party name, suffix cut off or None)."""
    name = " ".join((name or "").split())
    notes = []
    addendum = _ADDENDUM.search(name)
    if addendum:
        notes.append(addendum.group(0).strip())
        name = name[:addendum.start()]
    m = _PAREN_END.search(name)
    if m and m.start() > 0:
        notes.append(f"({m.group(1)})")
        name = name[:m.start()].strip()
    parts = _DASH.split(name, maxsplit=1)
    if len(parts) == 2:
        head, tail = parts
        if _orgnames.org_reason(head) is None and _orgnames.org_reason(tail) is not None:
            notes.insert(0, tail)
            name = head.strip()
    name = name.strip(" ,")
    return name, ("; ".join(notes) or None)


def month_date(value: str | None) -> str | None:
    m = _MONTH.match((value or "").strip())
    if not m or not 1 <= int(m.group(1)) <= 12:
        return None
    return date(2000 + int(m.group(2)), int(m.group(1)), 1).isoformat()


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    resp = http.fetch(LIST_URL, timeout=60, headers={"Accept": "text/html"})
    if resp.status != 200:
        raise RuntimeError(f"OFCCP conciliation agreements: HTTP {resp.status or 'no answer'}")
    path = out / "conciliation_agreements.html"
    path.write_bytes(resp.body)
    return {"list": path}


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _grouped(rows: list[dict]) -> list[tuple[str, dict, list[str]]]:
    """[(native_id, first row, headings)] in list order, one per agreement."""
    out: dict[str, tuple[dict, list[str]]] = {}
    for row in rows:
        party, _note = clean_name(row["name"])
        nid = _records.native_id(row["href"].lower(), party.upper())
        if nid in out:
            if row["heading"] not in out[nid][1]:
                out[nid][1].append(row["heading"])
        else:
            out[nid] = (row, [row["heading"]])
    return [(nid, row, heads) for nid, (row, heads) in out.items()]


def build(nid: str, row: dict, headings: list[str], stats: dict):
    party, note = clean_name(row["name"])
    ps, _left = _notices.parties([party], "respondent", stats, test="register")
    if not ps:
        _notices.bump(stats["records_skipped"], "not_an_organisation")
        return None
    event = month_date(row["month"])
    if event is None:
        stats["bad_dates"] += 1
    official = urljoin(BASE_URL, row["href"])
    kind = "oalj_decision" if "oalj.dol.gov" in official.lower() else "agreement_pdf"
    extra = {"agreement_kind": row["kind"], "fiscal_year": row["fiscal_year"], "month_as_listed": row["month"],
             "date_note": "The list gives month and year only; the date is the first day of that month.",
             "listed_under": headings, "name_note": note, "official_url_kind": kind}
    rec = _notices.record(record_type="conciliation_agreement", agency=AGENCY,
                          title=f"Conciliation agreement: {row['name']}", summary=SUMMARY, event_date=event,
                          official_url=official, name_as_written=row["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    path = Path(paths["list"])
    rows = parse_page(path.read_text(encoding="utf-8", errors="replace"))
    stats = _notices.new_stats(rows_on_list=len(rows))
    if not rows:
        raise RuntimeError("OFCCP: no agreements found on the list page")
    groups = _grouped(rows)
    stats["listed_twice"] = len(rows) - len(groups)
    return _notices.write_records(con, SOURCE, LIST_URL, path, (build(*g, stats) for g in groups), stats,
                                  limit=limit, withdraw=True, when=_now())
