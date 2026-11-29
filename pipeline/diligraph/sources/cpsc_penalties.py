"""CPSC civil penalty settlement agreements, from their Federal Register notices.

Source: the Federal Register API (``_routesb.fr_fetch``), agency ``consumer-product-safety-commission``,
term "settlement agreement", type NOTICE: 247 notices on 2026-11-29 (13 pages of 20 in the sample,
3 pages of 100 here). The Commission publishes every settlement it provisionally accepts under the
Consumer Product Safety Act there; cpsc.gov refuses the runners.

Seen in the sample: ``title`` is the company ("Johnson Health Tech"; "Whirlpool Corporation"), or
"Proposed Settlement Agreement, Stipulation, Order and Judgement, etc.; <company>", or "<company>,
Provisional Acceptance of a Settlement Agreement and Order", or "Settlement Agreement With <company>";
``abstract`` "... a provisionally accepted Settlement Agreement with <company>, containing a civil
penalty in the amount of $16,875,000 ..."; other notices matched by the term ("Notice of
Prehearing Conference") are not settlements.

What is stored
    One `record` per settlement notice (record_type ``civil_penalty_settlement``, agency ``CPSC``):
    native_id the document number; title as published; event_date the publication date;
    official_url the notice's ``html_url``. amount_usd stays NULL (the figure is in prose); the
    figure the abstract states after "civil penalty in the amount of" is kept in extra_json as
    ``penalty_stated``. A notice is a settlement when its title or abstract says settlement
    agreement / provisional acceptance / provisionally accept(ed); others are counted and skipped.
    Parties: the company part of the title, split on "and"/";" (``_notices.split_names``), each
    tested as a register field (``_notices`` 'register': a legal form or business word), role
    ``respondent``. Individuals are never stored; CPSC settles with firms.

Withdrawal: a complete fetch is the whole search, so notices no longer in it are withdrawn.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from . import _notices, _records, _routesb

SOURCE_ID = "cpsc_penalties"
AGENCY = "CPSC"
AGENCY_SLUG = "consumer-product-safety-commission"
TERM = "settlement agreement"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "CPSC civil penalty settlements (Federal Register)",
    "publisher": "Office of the Federal Register / U.S. Consumer Product Safety Commission",
    "home_url": "https://www.federalregister.gov/agencies/consumer-product-safety-commission",
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "weekly",
    "coverage_note": ("Settlement agreements the Consumer Product Safety Commission provisionally accepted, mostly civil "
                      "penalties for late reporting of product hazards, as published in the Federal Register since "
                      "1994, one row per notice, with the company named."),
    "known_gaps": ("Read from the Federal Register, not from cpsc.gov. The penalty is stated in the notice text and is "
                   "not loaded as an amount. Companies written without a legal-form or business word are not loaded."),
}

_SETTLEMENT = re.compile(r"settlement agreement|provisional acceptance|provisionally accept", re.I)
_TITLE_FORMS = (
    re.compile(r"^.*?\betc\.?\s*;\s*(?P<names>.+)$", re.I),
    re.compile(r"^(?P<names>.+?),\s*Provisional Acceptance of\b.*$", re.I),
    re.compile(r"^Settlement Agreement (?:With|with)\s+(?P<names>.+)$"),
    re.compile(r"^In the Matter of\s+(?P<names>.+)$", re.I),
)
_PENALTY = re.compile(r"civil penalty in the amount of\s+(\$\s?\d[\d,]*(?:\.\d+)?(?:\s+(?:million|billion)\b)?)", re.I)
_NOT_NAMES = re.compile(r"^(?:Notice|Proposed|Settlement|Provisional|Sunshine|Agency|Meeting)\b", re.I)


def company_text(title: str, abstract: str) -> str | None:
    for form in _TITLE_FORMS:
        m = form.match(title)
        if m:
            return m.group("names").strip(" ;,")
    if _NOT_NAMES.match(title):
        return None
    return title.strip(" ;,") if _SETTLEMENT.search(abstract) else None


def fetch(tmp_dir) -> dict[str, Path]:
    return _routesb.fr_fetch(Path(tmp_dir) / SOURCE_ID, AGENCY_SLUG, TERM, doc_type="NOTICE")


def _now() -> str:
    return _records.now()


def _iso(value) -> str | None:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat() if value else None
    except ValueError:
        return None


def build(item: dict, stats: dict):
    nid = str(item.get("document_number") or "").strip()
    title = _notices.text(item.get("title"))
    abstract = _notices.text(item.get("abstract")) + " " + _notices.text(item.get("excerpts"))
    if not nid:
        _notices.bump(stats["records_skipped"], "no_document_number")
        return None
    if not (_SETTLEMENT.search(title) or _SETTLEMENT.search(abstract)):
        _notices.bump(stats["records_skipped"], "not_a_settlement")
        return None
    names = company_text(title, abstract)
    if not names:
        _notices.bump(stats["records_skipped"], "no_company_in_title")
        return None
    ps, _left = _notices.parties(_notices.split_names(names), "respondent", stats, test="register")
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    event = _iso(item.get("publication_date"))
    if event is None:
        stats["bad_dates"] += 1
    m = _PENALTY.search(abstract)
    extra = {"document_number": nid, "pdf_url": item.get("pdf_url"), "penalty_stated": m.group(1).rstrip(",.") if m else None,
             "official_url_kind": "federal_register_notice"}
    rec = _notices.record(record_type="civil_penalty_settlement", agency=AGENCY, title=title, event_date=event,
                          official_url=item.get("html_url") or f"https://www.federalregister.gov/d/{nid}",
                          name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    results, log = _routesb.fr_results(paths)
    if not results:
        raise RuntimeError("CPSC Federal Register notices: no results to load")
    stats = _notices.new_stats(api_count=log.get("count"), fetch_complete=log.get("complete"))
    first = Path(paths[sorted(k for k in paths if k.startswith("page_"))[0]])
    urls = log.get("urls") or [_routesb.FR_API]
    return _notices.write_records(con, SOURCE, urls[0], first, (build(r, stats) for r in results), stats,
                                  limit=limit, withdraw=bool(log.get("complete")), when=_now())
