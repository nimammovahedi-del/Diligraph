"""DEA registrant decisions (decisions and orders on controlled-substance registrations) published
in the Federal Register, organisations only.

Source: the Federal Register API (``_routesb.fr_fetch``), agency ``drug-enforcement-administration``,
term "decision and order": 1,386 documents on 2026-11-29 (14 pages of 100). Seen in the route
check: titles of the form "<registrant>; Decision and Order" ("Dave Allen Wright, M.D.; Decision
and Order"). Most registrants are individual practitioners; pharmacies, distributors and
manufacturers are the rest.

What is stored
    Only decisions whose registrant is an organisation. The registrant is the title before the
    first ";" when the rest says Decision / Order / Revocation / Denial / Suspension; it is tested
    as one register field (``_notices`` 'register': it needs a legal form or business word such
    as LLC, Inc., Pharmacy, Pharmaceuticals; "M.D.", "D.O.", "d/b/a" after a personal name and
    first-name-plus-surname names fail; so does a name with a practitioner's credential after a comma,
    "PA-C", "N.P.", "R.Ph.", when the part before it has no organisation word), so a practitioner
    is never stored. Everything else is
    counted (``persons_skipped`` / ``records_skipped``) and not stored.
    One `record` per decision (record_type ``registration_decision``, agency ``DEA``): native_id
    the document number; title as published; event_date the publication date; official_url the
    document's ``html_url``; status, amount NULL. Party role ``respondent``.

Withdrawal: a complete fetch is the whole search, so documents no longer in it are withdrawn.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from . import _notices, _orgnames, _records, _routesb

SOURCE_ID = "dea_decisions"
AGENCY = "DEA"
AGENCY_SLUG = "drug-enforcement-administration"
TERM = "decision and order"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "DEA registrant decisions (Federal Register)",
    "publisher": "Office of the Federal Register / Drug Enforcement Administration",
    "home_url": "https://www.federalregister.gov/agencies/drug-enforcement-administration",
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "weekly",
    "coverage_note": ("Decisions and orders of the DEA Administrator on registrations to handle controlled substances "
                      "(revocations, denials, suspensions and the decisions that keep a registration), as published "
                      "in the Federal Register, kept only when the registrant is a pharmacy, distributor or other "
                      "organisation."),
    "known_gaps": ("Most decisions concern individual practitioners and are never loaded. A pharmacy or company written "
                   "without a legal-form or business word is missed. The outcome is in the decision text, not loaded."),
}

_TITLE = re.compile(r"^(?P<name>[^;]{2,200});\s*(?P<rest>.*\b(?:Decision|Order|Revocation|Denial|Suspension)\b.*)$",
                    re.I)


_CREDENTIAL = re.compile(r",\s*(?:M\.?\s?D|D\.?\s?O|PA-C|P\.?\s?A|N\.?\s?P|A\.?P\.?R\.?N|R\.?\s?N|D\.?D\.?S|D\.?M\.?D|"
                         r"D\.?P\.?M|D\.?V\.?M|D\.?C|O\.?D|Pharm\.?\s?D|R\.?\s?Ph|Ph\.?\s?D|CRNP|FNP(?:-[A-Z]+)?|"
                         r"M\.?B\.?B\.?S|Pharmacist|Physician|Nurse)\b\.?", re.I)


def person_with_credential(name: str) -> bool:
    """"Robert Smith, PA-C" / "Jane Doe, N.P.": a practitioner with a credential after a comma,
    when the part before that comma has no organisation word of its own."""
    m = _CREDENTIAL.search(name)
    return bool(m) and _orgnames.org_reason(name[:m.start()]) is not None


def registrant(title: str) -> str | None:
    m = _TITLE.match(title or "")
    return m.group("name").strip(" ,") if m else None


def fetch(tmp_dir) -> dict[str, Path]:
    return _routesb.fr_fetch(Path(tmp_dir) / SOURCE_ID, AGENCY_SLUG, TERM)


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
    if not nid:
        _notices.bump(stats["records_skipped"], "no_document_number")
        return None
    name = registrant(title)
    if not name:
        _notices.bump(stats["records_skipped"], "no_registrant_in_title")
        return None
    if person_with_credential(name):
        stats["persons_skipped"] += 1
        _notices.bump(stats["names_rejected"], "practitioner_credential")
        ps = []
    else:
        ps, _left = _notices.parties([name], "respondent", stats, test="register")
    if not ps:
        _notices.bump(stats["records_skipped"], "registrant_not_an_organisation")
        return None
    event = _iso(item.get("publication_date"))
    if event is None:
        stats["bad_dates"] += 1
    extra = {"document_number": nid, "document_type": item.get("type"), "pdf_url": item.get("pdf_url"),
             "official_url_kind": "federal_register_notice"}
    rec = _notices.record(record_type="registration_decision", agency=AGENCY, title=title, event_date=event,
                          official_url=item.get("html_url") or f"https://www.federalregister.gov/d/{nid}",
                          name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    results, log = _routesb.fr_results(paths)
    if not results:
        raise RuntimeError("DEA Federal Register decisions: no results to load")
    stats = _notices.new_stats(api_count=log.get("count"), fetch_complete=log.get("complete"))
    first = Path(paths[sorted(k for k in paths if k.startswith("page_"))[0]])
    urls = log.get("urls") or [_routesb.FR_API]
    return _notices.write_records(con, SOURCE, urls[0], first, (build(r, stats) for r in results), stats,
                                  limit=limit, withdraw=bool(log.get("complete")), when=_now())
