"""FDA recall enforcement reports (drugs, devices, food), from the openFDA bulk files.

One `record` (record_type 'recall') per recall number (e.g. "D-0176-2027"): a product recall
that FDA classified and published in its weekly Enforcement Report. The recalling firm is the
party (role 'respondent'), with its street, city, state and postal code from the report's
own fields. A recall is usually started by the firm itself; it is not a penalty.

The source
    The openFDA API refuses deep paging (``skip=20000`` answers 404 NOT_FOUND, sampled as
    openfda_drug_skip.json), so ``fetch`` reads ``https://api.fda.gov/download.json`` and
    downloads the enforcement partition of each category: on 2026-11-27 one zip each,
    drug 3.9 MB (18,194 recalls), food 5.7 MB (29,634), device 91.7 MB (40,625). Each zip
    holds one JSON file ``{"meta": {...}, "results": [...]}``; the results array is streamed
    from the zip, never read whole. Fields used (as in the API samples): recall_number,
    event_id, status, classification, product_type, recalling_firm, address_1, address_2,
    city, state, postal_code, country, voluntary_mandated, initial_firm_notification,
    distribution_pattern, product_description, product_quantity, reason_for_recall,
    code_info, recall_initiation_date, center_classification_date, report_date,
    termination_date (YYYYMMDD).

Scope: recalls whose ``report_date`` (the Enforcement Report that published them) is on or
after ``FLOOR_DATE`` (2016-01-01), all classes (I, II, III). From the API totals that is
roughly 55-65% of the 88,453 recalls in the bulk files (reports since 2012); the floor keeps
the load near 50,000 records and matches the CPSC collector's ten-year floor.

Field rules
    native_id     recall_number. title "<classification> recall <recall_number>: <product
                  description, cut at 140 characters>". summary reason_for_recall.
    event_date    recall_initiation_date; extra report_date, center_classification_date,
                  termination_date. status the source's ``status`` (Ongoing, Completed,
                  Terminated). amount_usd NULL.
    official_url  the openFDA query for that recall:
                  ``https://api.fda.gov/<category>/enforcement.json?search=recall_number:"<n>"``
                  (the ``search=field:"value"`` form is openFDA's documented syntax, not seen
                  in the samples: a GUESS). FDA publishes no stable page per recall number.
                  extra_json["official_url_kind"] = "api_query".
    parties       recalling_firm (role 'respondent'), addr street = address_1 + address_2,
                  city, postal; state only for a US two-letter code; country in extra_json.
Persons: a firm name is stored only when it passes ``_orgnames.org_reason`` (an organisation
word is required, as in the FDA warning letter collector); others are counted in
``persons_skipped`` and the recall is still stored.
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import quote

from .. import http
from ..normalize import name_key
from . import _health, _orgnames, _records

SOURCE_ID = "openfda_enforcement"
AGENCY = "FDA"
DOWNLOAD_INDEX = "https://api.fda.gov/download.json"
CATEGORIES = ("drug", "device", "food")
DEFAULT_FILES = {c: f"https://download.open.fda.gov/{c}/enforcement/{c}-enforcement-0001-of-0001.json.zip"
                 for c in CATEGORIES}
FLOOR_DATE = "20160101"
TITLE_CHARS = 140
COMMIT_EVERY = 2000

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FDA recall enforcement reports",
    "publisher": "U.S. Food and Drug Administration (openFDA)",
    "home_url": "https://open.fda.gov/apis/drug/enforcement/",
    "licence": "Public domain (U.S. government work), openFDA terms",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": (f"Drug, device and food recalls in FDA's weekly Enforcement Reports from "
                      f"{FLOOR_DATE[:4]} on, one row per recall number, with the recalling firm and its address."),
    "known_gaps": (f"Recalls reported before {FLOOR_DATE[:4]} are not loaded. Firm names without a company word "
                   "are not loaded as parties. A recall is usually started by the firm; it is not a penalty. "
                   "openFDA data are not validated by FDA for clinical use."),
}


# ---------------------------------------------------------------- fetch

def partition_urls(index: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    results = index.get("results") if isinstance(index, dict) else None
    for cat in CATEGORIES:
        parts = (((results or {}).get(cat) or {}).get("enforcement") or {}).get("partitions") or []
        urls = [p["file"] for p in parts if isinstance(p, dict) and str(p.get("file", "")).startswith("https://")]
        out[cat] = urls or [DEFAULT_FILES[cat]]
    return out


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir) / SOURCE_ID
    tmp.mkdir(parents=True, exist_ok=True)
    index_path = tmp / "download.json"
    try:
        http.download(DOWNLOAD_INDEX, index_path, timeout=120, headers={"Accept": "application/json"})
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (RuntimeError, ValueError):
        index = {}
    out: dict[str, Path] = {}
    for cat, urls in partition_urls(index).items():
        for i, url in enumerate(urls):
            dest = tmp / f"{cat}_enforcement_{i + 1:04d}.json.zip"
            http.download(url, dest, timeout=600)
            out[f"{cat}_{i + 1:04d}"] = dest
    return out


def official_url(category: str, recall_number: str) -> str:
    return (f"https://api.fda.gov/{category}/enforcement.json?search="
            + quote(f'recall_number:"{recall_number}"', safe=':'))


# ---------------------------------------------------------------- reading

def iter_file(path: Path):
    """Recalls of one bulk file: a .zip holding one JSON file, or a plain .json."""
    path = Path(path)
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            members = [n for n in zf.namelist() if n.lower().endswith(".json")]
            if not members:
                raise ValueError(f"{path.name}: no JSON member in the zip")
            for member in members:
                with zf.open(member) as raw:
                    yield from _health.iter_json_results(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"))
    else:
        with open(path, encoding="utf-8", errors="replace") as fh:
            yield from _health.iter_json_results(fh)


def category_of(path: Path) -> str:
    for cat in CATEGORIES:
        if Path(path).name.startswith(cat):
            return cat
    raise ValueError(f"{Path(path).name}: file name does not start with one of {CATEGORIES}")


# ---------------------------------------------------------------- one recall

def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


def _date(value) -> str | None:
    text = _health.clean(value)
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", text)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def build_row(item: dict, category: str, stats: dict):
    g = {k: _health.clean(v) for k, v in item.items() if isinstance(v, (str, int, float))}
    nid = g.get("recall_number", "")
    if not nid:
        _bump(stats["records_skipped"], "no_recall_number")
        return None
    report = g.get("report_date", "")
    if not re.fullmatch(r"\d{8}", report):
        stats["bad_dates"] += 1
    elif report < FLOOR_DATE:
        _bump(stats["records_skipped"], "before_floor")
        return None
    event = _date(g.get("recall_initiation_date"))
    if g.get("recall_initiation_date") and event is None:
        stats["bad_dates"] += 1
    classification = g.get("classification", "")
    _bump(stats["classifications"], classification or "(blank)")
    country = g.get("country", "")
    us = country.upper() in ("", "UNITED STATES", "USA", "US")
    state = _orgnames.state_code(g.get("state")) if us else None
    street = ", ".join(p for p in (g.get("address_1", ""), g.get("address_2", "")) if p)
    firm = g.get("recalling_firm", "")
    parties = []
    if firm:
        reason = _orgnames.org_reason(firm)
        if reason:
            _bump(stats["persons_skipped"], reason)
        else:
            parties.append({"role": "respondent", "name": firm, "norm": name_key(firm), "street": street,
                            "city": g.get("city"), "state": state, "postal": g.get("postal_code")})
    else:
        stats["no_firm"] += 1
    desc = g.get("product_description", "")
    short = desc if len(desc) <= TITLE_CHARS else desc[:TITLE_CHARS].rsplit(" ", 1)[0] + " ..."
    title = f"{classification + ' recall' if classification else 'Recall'} {nid}" + (f": {short}" if short else "")
    extra = {
        "official_url_kind": "api_query", "category": category, "event_id": g.get("event_id"),
        "classification": classification, "product_type": g.get("product_type"),
        "voluntary_mandated": g.get("voluntary_mandated"),
        "initial_firm_notification": g.get("initial_firm_notification"),
        "distribution_pattern": g.get("distribution_pattern"), "product_description": desc,
        "product_quantity": g.get("product_quantity"), "code_info": (g.get("code_info") or "")[:1000],
        "report_date": _date(report), "center_classification_date": _date(g.get("center_classification_date")),
        "termination_date": _date(g.get("termination_date")), "country": country,
        "firm_state_as_written": g.get("state") if not state else None,
    }
    record = {
        "record_id": f"{SOURCE_ID}:{nid}", "native_id": nid, "record_type": "recall", "agency": AGENCY,
        "title": title, "summary": g.get("reason_for_recall") or None, "event_date": event,
        "resolved_date": None, "status": g.get("status") or None, "amount_usd": None, "amount_kind": None,
        "name_as_written": firm or title, "addr_state": state, "addr_city": g.get("city") or None,
        "addr_postal": g.get("postal_code") or None, "official_url": official_url(category, nid),
        "extra_json": _records.compact_json(extra),
    }
    return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"files": 0, "items_read": 0, "records_loaded": 0, "records_skipped": {}, "duplicate_ids": 0,
                  "not_objects": 0, "bad_dates": 0, "parties_stored": 0, "persons_skipped": {}, "no_firm": 0,
                  "classifications": {}, "by_category": {}})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load recalls from the bulk files in ``paths`` (keys sorted; the file name says the
    category). ``limit`` caps the recalls read (and turns off withdrawal)."""
    when = _now()
    stats = _new_stats()
    try:
        _records.upsert_source(con, SOURCE)
        live_before = _records.live_count(con, SOURCE_ID)
        seen: set[str] = set()
        stopped = False
        for key in sorted(paths):
            if stopped:
                break
            path = Path(paths[key])
            cat = category_of(path)
            capture_id = _records.capture(con, SOURCE_ID, DEFAULT_FILES[cat], path, when)
            stats["files"] += 1
            for item in iter_file(path):
                if limit is not None and stats["items_read"] >= limit:
                    stopped = True
                    break
                stats["items_read"] += 1
                if not isinstance(item, dict):
                    stats["not_objects"] += 1
                    continue
                built = build_row(item, cat, stats)
                if built is None:
                    continue
                record, parties = built
                if record["native_id"] in seen:
                    stats["duplicate_ids"] += 1
                    continue
                seen.add(record["native_id"])
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                _bump(stats["by_category"], cat)
                stats["records_loaded"] += 1
                stats["parties_stored"] += len(parties)
                if stats["records_loaded"] % COMMIT_EVERY == 0:
                    con.commit()
        cats = {category_of(Path(p)) for p in paths.values()}
        if limit is None and cats == set(CATEGORIES):
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        elif limit is None:
            stats["withdrawal_skipped"] = f"only {sorted(cats)} given; nothing withdrawn"
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return stats
