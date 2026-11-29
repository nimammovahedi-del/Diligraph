"""PHMSA pipeline safety enforcement cases, by operator.

Source: the data behind PHMSA's enforcement data site (a Gatsby site on primis.phmsa.dot.gov):
``/enforcement-data/page-data/cases/closed/page-data.json``, one JSON document of about 2.5 MB
(Last-Modified 2026-11-03 when checked) holding ``result.data.postgres.sc_cases``, a list of
cases. The old pages (``/comm/reports/enforce/...``) refuse the runners; this file answered.

What the sample shows (the first 400 bytes only; the route check did not save the file): per case
``enforceId`` (number), ``caseType`` ("NOPV"), ``caseStatus`` ("OPEN"), ``openedDt`` and
``closedDt`` (YYYY-MM-DD or null), ``cpfNum`` ("32026022NOPV"), ``operatorId`` (PHMSA operator
id), ``operatorName`` ("ENLINK PROCESSING SERVICES, LLC"), ``region`` ("Central"),
``openedYear``, ``closedYear``, ``finalOrderDt``, then a field starting "conse" where the sample
ends. The list holds open cases too (the first one is OPEN), so ``status`` is the case's own
status. This collector is built defensively from that head: fields after ``finalOrderDt`` are not
known, so every other plain field of a case is copied into extra_json as it came, and a penalty
is read only from a field whose name says it is the assessed (or final) penalty (``_amount``,
a GUESS at the names; with no such field the amount stays NULL). ``fetch`` fails when the file
has no ``sc_cases`` list, so a change of shape shows up in the build report.

What is stored
    One `record` per case (record_type ``pipeline_enforcement_case``, agency ``PHMSA``):
    native_id the CPF number (else ``enforceId``); title "<case type> <CPF number>: <operator>";
    event_date ``openedDt``; resolved_date ``closedDt``; status ``caseStatus``; official_url the
    enforcement data site's case list (the site has no per-case address that the sample shows;
    extra_json says ``official_url_kind`` 'list_page' and carries the CPF number to look it up).
    One party per case: the operator (role ``respondent``, identifier ``phmsa_operator_id``),
    when it passes the organisation test for a register field (``_notices`` 'register': legal
    forms and business words such as PIPELINE, GAS, ENERGY); cities, counties and other public
    bodies are counted as government and a case with no organisation is not stored.

Withdrawal: a complete file is the whole list, so cases no longer in it are withdrawn
(``_records`` rules with the under-half guard).
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import http
from . import _notices, _records

SOURCE_ID = "phmsa_enforcement"
AGENCY = "PHMSA"
DATA_URL = "https://primis.phmsa.dot.gov/enforcement-data/page-data/cases/closed/page-data.json"
LIST_PAGE = "https://primis.phmsa.dot.gov/enforcement-data/cases/closed"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "PHMSA pipeline safety enforcement cases",
    "publisher": "Pipeline and Hazardous Materials Safety Administration (US Department of Transportation)",
    "home_url": "https://primis.phmsa.dot.gov/enforcement-data/",
    "licence": "US federal government work (public domain)",
    "access": "json",
    "refresh_cadence": "weekly",
    "coverage_note": ("Enforcement cases of PHMSA's Office of Pipeline Safety against pipeline operators (notices of "
                      "probable violation, notices of amendment, warning letters, corrective action and safety "
                      "orders), open and closed, one row per case with the operator. A notice of probable violation "
                      "states what PHMSA alleges; the final order, when there is one, decides it."),
    "known_gaps": ("Read from the data file behind PHMSA's enforcement data site, not from the case pages, so each row "
                   "links to the case list rather than to the case itself. Penalty amounts are loaded only when the "
                   "file names a field as the assessed penalty. Hazardous materials (non-pipeline) cases are not in "
                   "this file. Operators that are cities or other public bodies are not loaded as parties."),
}

CASE_TYPES = {"NOPV": "Notice of probable violation", "NOA": "Notice of amendment", "WL": "Warning letter",
              "CAO": "Corrective action order", "SO": "Safety order", "NOPSO": "Notice of proposed safety order",
              "NOPVCO": "Notice of probable violation and compliance order"}
KNOWN = ("enforceId", "caseType", "caseStatus", "openedDt", "closedDt", "cpfNum", "operatorId", "operatorName",
         "region", "openedYear", "closedYear")


# ---------------------------------------------------------------- fetch

def cases_of(doc) -> list | None:
    try:
        cases = doc["result"]["data"]["postgres"]["sc_cases"]
    except (KeyError, TypeError):
        return None
    return cases if isinstance(cases, list) else None


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    resp = http.fetch(DATA_URL, timeout=120, headers={"Accept": "application/json"})
    if resp.status != 200:
        raise RuntimeError(f"PHMSA enforcement data: HTTP {resp.status or 'no answer'}")
    try:
        doc = json.loads(resp.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        raise RuntimeError(f"PHMSA enforcement data: not JSON ({err})"[:200]) from None
    if not cases_of(doc):
        raise RuntimeError("PHMSA enforcement data: no result.data.postgres.sc_cases list")
    path = out / "cases.json"
    path.write_bytes(resp.body)
    return {"cases": path}


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _iso(value) -> str | None:
    v = str(value or "")[:10]
    return v if len(v) == 10 and v[4] == "-" and v[7] == "-" and v.replace("-", "").isdigit() else None


def _amount(case: dict) -> tuple[float | None, str | None]:
    """The assessed penalty when one field name says so (GUESS: the sample ends before any)."""
    hits = []
    for key, value in case.items():
        low = key.lower()
        if "penalt" in low and ("assess" in low or "final" in low or "collect" in low) and "propos" not in low:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                hits.append((key, float(value)))
            elif isinstance(value, str) and value.replace(".", "", 1).isdigit():
                hits.append((key, float(value)))
    if len(hits) != 1:
        return None, None
    return hits[0][1], "assessed penalty" if "assess" in hits[0][0].lower() else "final penalty"


def build(case, stats: dict):
    if not isinstance(case, dict):
        _notices.bump(stats["records_skipped"], "not_an_object")
        return None
    cpf = str(case.get("cpfNum") or "").strip()
    nid = cpf or (f"enforce-{case['enforceId']}" if case.get("enforceId") is not None else "")
    if not nid:
        _notices.bump(stats["records_skipped"], "no_case_number")
        return None
    name = " ".join(str(case.get("operatorName") or "").split())
    op_id = case.get("operatorId")
    fields = {"identifiers": {"phmsa_operator_id": str(op_id)}} if op_id not in (None, "") else None
    ps, _left = _notices.parties([name], "respondent", stats, test="register", fields=fields)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    ctype = str(case.get("caseType") or "").strip()
    _notices.bump(stats["case_types"], ctype or "(none)")
    label = CASE_TYPES.get(ctype.upper(), ctype or "Enforcement case")
    event = _iso(case.get("openedDt"))
    if event is None:
        stats["bad_dates"] += 1
    amount, kind = _amount(case)
    extra = {k: v for k, v in case.items() if k not in ("operatorName",) and isinstance(v, (str, int, float))
             and not isinstance(v, bool)}
    extra.update({"case_type_label": label, "official_url_kind": "list_page"})
    rec = _notices.record(record_type="pipeline_enforcement_case", agency=AGENCY, title=f"{label} {cpf or nid}: {name}",
                          event_date=event, resolved_date=_iso(case.get("closedDt")),
                          status=(str(case.get("caseStatus")).strip() or None) if case.get("caseStatus") else None,
                          amount_usd=amount, amount_kind=kind, official_url=LIST_PAGE, name_as_written=name,
                          extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    path = Path(paths["cases"])
    cases = cases_of(json.loads(path.read_text(encoding="utf-8")))
    if not cases:
        raise RuntimeError("PHMSA enforcement data: no cases in the file")
    stats = _notices.new_stats(cases_in_file=len(cases), case_types={})
    return _notices.write_records(con, SOURCE, DATA_URL, path, (build(c, stats) for c in cases), stats,
                                  limit=limit, withdraw=True, when=_now())
