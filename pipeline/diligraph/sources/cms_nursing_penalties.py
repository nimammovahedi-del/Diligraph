"""CMS nursing home penalties (Care Compare "Penalties" dataset, g6vv-u9sr).

One `record` (record_type 'penalty') per penalty row: a civil money penalty ("Fine") or a
denial of payment for new admissions ("Payment Denial") that CMS lists for a
Medicare/Medicaid-certified nursing home. The dataset covers the last three years (CMS's
description: "A list of the fines and payment denials received by nursing homes in the last
three years"); about 15,000 rows (count 15,007 on 2026-11-29).

The source
    * ``INDEX_URL`` (the provider-data metastore, sampled as cms_datasets_index.json): one JSON
      array of datasets; the item with identifier ``g6vv-u9sr`` gives ``distribution[].data.
      downloadURL`` (a CSV, e.g. ".../NH_Penalties_Oct2026.csv") and ``landingPage``. The
      provider dataset ``4pq5-n9py`` gives the providers CSV, read only for each home's
      ``legal_business_name`` and chain.
    * When the index gives no CSV, the datastore API is paged instead
      (``.../datastore/query/g6vv-u9sr/0?limit=<PAGE>&offset=<n>``, sampled with limit=25:
      ``{"results": [...], "count": 15007, "schema": {...}}``).
    Penalty fields (API keys; the CSV headers are the descriptions in ``PENALTY_FIELDS`` and
    are matched by normalised text, so either spelling works): cms_certification_number_ccn,
    provider_name, provider_address, citytown, state, zip_code, penalty_date, penalty_type,
    fine_id, fine_amount, payment_denial_start_date, payment_denial_length_in_days, location,
    processing_date.

Field rules
    native_id     "fine-<fine_id>" for a fine; "pd-<ccn>-<penalty_date>-<start date>" for a
                  payment denial (those rows carry no id). Rows without either are skipped.
    title         "<penalty_type>: <provider_name>". event_date penalty_date. status NULL.
    amount_usd    fine_amount (a number field), amount_kind "fine"; NULL for payment denials.
    official_url  the dataset page (``landingPage``, https://data.cms.gov/provider-data/dataset/
                  g6vv-u9sr): CMS publishes no page per penalty. extra_json["official_url_kind"]
                  = "dataset_page"; extra_json["facility_page_url"] is the home's Care Compare
                  page (``CARE_COMPARE_URL``; pattern not seen in the samples: a GUESS).
    parties       the nursing home (role 'respondent', name as written, street/city/state/zip
                  from the row's own fields, identifiers {"cms_ccn": ...}); plus, when the
                  providers file gives a legal business name with a different name key, that
                  name (role 'respondent', same address and CCN).
Persons: every row is a certified facility, so the organisation-word test is not required
(names such as "MERRY WOOD LODGE" carry none); a name is still skipped when
``_health.registrant_reason`` finds a personal marker or a person-like name
(``persons_skipped``). The record is kept even when its party is skipped.
Withdrawal: none. Rows leave the dataset when they pass the three-year window; that is not a
retraction, so records not seen in a run are kept (``stats["withdrawal_skipped"]``).
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from urllib.parse import urlencode

from .. import http
from ..normalize import name_key
from . import _health, _records

SOURCE_ID = "cms_nursing_penalties"
AGENCY = "CMS"
DATASET_ID = "g6vv-u9sr"
PROVIDERS_ID = "4pq5-n9py"
INDEX_URL = "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items?show-reference-ids=false"
DATASTORE_URL = "https://data.cms.gov/provider-data/api/1/datastore/query/{id}/0"
LANDING_URL = "https://data.cms.gov/provider-data/dataset/" + DATASET_ID
CARE_COMPARE_URL = "https://www.medicare.gov/care-compare/details/nursing-home/{ccn}"   # GUESS
PAGE = 500            # datastore page size (fallback only)
MAX_PAGES = 80        # 40,000 rows: well above the 15,007 of the sample
COMMIT_EVERY = 2000

PENALTY_FIELDS = {
    "cms_certification_number_ccn": "CMS Certification Number (CCN)", "provider_name": "Provider Name",
    "provider_address": "Provider Address", "citytown": "City/Town", "state": "State", "zip_code": "ZIP Code",
    "penalty_date": "Penalty Date", "penalty_type": "Penalty Type", "fine_id": "Fine ID",
    "fine_amount": "Fine Amount", "payment_denial_start_date": "Payment Denial Start Date",
    "payment_denial_length_in_days": "Payment Denial Length in Days", "location": "Location",
    "processing_date": "Processing Date"}
PROVIDER_FIELDS = {"cms_certification_number_ccn": "CMS Certification Number (CCN)",
                   "legal_business_name": "Legal Business Name", "chain_name": "Chain Name",
                   "ownership_type": "Ownership Type"}
REQUIRED = ("cms_certification_number_ccn", "provider_name", "penalty_date", "penalty_type")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "CMS nursing home penalties",
    "publisher": "Centers for Medicare & Medicaid Services",
    "home_url": LANDING_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "monthly",
    "coverage_note": ("Fines (civil money penalties) and payment denials that CMS lists for Medicare- and "
                      "Medicaid-certified nursing homes, one row per penalty, with the home's name and address."),
    "known_gaps": ("CMS lists penalties of the last three years only; older penalties are not in the source. "
                   "Records loaded by earlier builds are kept when they leave that window. The party is the "
                   "facility as CMS names it (and its legal business name when the provider file gives one)."),
}


# ---------------------------------------------------------------- fetch

def dataset_info(index_path: Path, dataset_id: str) -> dict:
    """{'csv': url or None, 'landing': url or None} for a dataset of the metastore index."""
    for item in _iter_index(index_path):
        if not isinstance(item, dict) or item.get("identifier") != dataset_id:
            continue
        csv_url = None
        for dist in item.get("distribution") or []:
            data = dist.get("data") if isinstance(dist, dict) and isinstance(dist.get("data"), dict) else dist
            if isinstance(data, dict):
                url = data.get("downloadURL")
                if isinstance(url, str) and url.startswith("http") and (
                        data.get("mediaType") == "text/csv" or url.lower().endswith(".csv")):
                    csv_url = url
                    break
        return {"csv": csv_url, "landing": item.get("landingPage")}
    return {"csv": None, "landing": None}


def _iter_index(path: Path):
    from ._orgnames import ArrayReader
    return iter(ArrayReader(path))


def page_url(dataset_id: str, offset: int) -> str:
    return DATASTORE_URL.format(id=dataset_id) + "?" + urlencode({"limit": PAGE, "offset": offset})


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir) / SOURCE_ID
    tmp.mkdir(parents=True, exist_ok=True)
    index = tmp / "datasets_index.json"
    http.download(INDEX_URL, index, timeout=180, headers={"Accept": "application/json"})
    out: dict[str, Path] = {"index": index}
    pen = dataset_info(index, DATASET_ID)
    if pen["csv"]:
        dest = tmp / "penalties.csv"
        http.download(pen["csv"], dest, timeout=300)
        out["penalties_csv"] = dest
    else:
        for n in range(MAX_PAGES):
            resp = http.fetch(page_url(DATASET_ID, n * PAGE), timeout=120, headers={"Accept": "application/json"})
            if resp.status != 200:
                raise RuntimeError(f"CMS datastore answered HTTP {resp.status} at offset {n * PAGE}")
            dest = tmp / f"penalties_page_{n:03d}.json"
            dest.write_bytes(resp.body)
            out[f"penalties_page_{n:03d}"] = dest
            body = json.loads(resp.body)
            if len(body.get("results") or []) < PAGE or (n + 1) * PAGE >= int(body.get("count") or 0):
                break
    prov = dataset_info(index, PROVIDERS_ID)
    if prov["csv"]:
        dest = tmp / "providers.csv"
        try:
            http.download(prov["csv"], dest, timeout=300)
            out["providers_csv"] = dest
        except RuntimeError:
            pass                                    # legal business names are optional
    return out


# ---------------------------------------------------------------- reading

def _csv_rows(path: Path, fields: dict[str, str], required=()):
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            return
        cols = _health.header_map(header, fields)
        missing = [k for k in required if k not in cols]
        if missing:
            raise ValueError(f"{path.name}: CSV header lacks {missing}; header was {header[:20]}")
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            yield {k: (row[i] if i < len(row) else "") for k, i in cols.items()}


def _page_rows(path: Path):
    body = json.loads(Path(path).read_text(encoding="utf-8"))
    for row in body.get("results") or []:
        if isinstance(row, dict):
            yield row


def read_providers(path: Path | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not path:
        return out
    for row in _csv_rows(Path(path), PROVIDER_FIELDS, ("cms_certification_number_ccn",)):
        ccn = _health.clean(row.get("cms_certification_number_ccn"))
        if ccn:
            out[ccn] = {k: _health.clean(row.get(k)) for k in ("legal_business_name", "chain_name", "ownership_type")}
    return out


# ---------------------------------------------------------------- one row

def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


def _date(value) -> str | None:
    text = _health.clean(value)
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return m.group(0)
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", text)
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return None


def _amount(value) -> float | None:
    text = _health.clean(value).replace(",", "").replace("$", "")
    try:
        return float(text) if text else None
    except ValueError:
        return None


def build_row(row: dict, providers: dict, landing: str, stats: dict):
    g = {k: _health.clean(row.get(k)) for k in PENALTY_FIELDS}
    ccn, name, ptype = g["cms_certification_number_ccn"], g["provider_name"], g["penalty_type"]
    if not ccn or not name:
        _bump(stats["records_skipped"], "no_provider")
        return None
    pdate = _date(g["penalty_date"])
    if g["penalty_date"] and pdate is None:
        stats["bad_dates"] += 1
    if g["fine_id"]:
        nid = f"fine-{g['fine_id']}"
    elif ptype.lower().startswith("payment denial") and pdate:
        nid = f"pd-{ccn}-{pdate}-{_date(g['payment_denial_start_date']) or 'na'}"
    else:
        _bump(stats["records_skipped"], "no_id")
        return None
    _bump(stats["penalty_types"], ptype or "(blank)")
    is_fine = ptype.lower() == "fine" or bool(g["fine_id"])
    amount = _amount(g["fine_amount"]) if is_fine else None
    if is_fine and g["fine_amount"] and amount is None:
        stats["bad_amounts"] += 1
    state = g["state"].upper() if re.fullmatch(r"[A-Za-z]{2}", g["state"]) else None
    zip5 = g["zip_code"] or None
    base = {"street": g["provider_address"], "city": g["citytown"], "state": state, "postal": zip5,
            "identifiers": {"cms_ccn": ccn}}
    parties = []
    names = [name]
    prov = providers.get(ccn) or {}
    legal = prov.get("legal_business_name")
    if legal and name_key(legal) != name_key(name):
        names.append(legal)
    for n in names:
        reason = _health.registrant_reason(n)
        if reason:
            _bump(stats["persons_skipped"], reason)
            continue
        parties.append(dict(base, role="respondent", name=n, norm=name_key(n)))
    extra = {
        "official_url_kind": "dataset_page",
        "facility_page_url": CARE_COMPARE_URL.format(ccn=ccn),
        "ccn": ccn, "penalty_type": ptype, "fine_id": g["fine_id"],
        "payment_denial_start_date": _date(g["payment_denial_start_date"]),
        "payment_denial_length_in_days": g["payment_denial_length_in_days"],
        "processing_date": _date(g["processing_date"]),
        "legal_business_name": legal, "chain_name": prov.get("chain_name"),
        "ownership_type": prov.get("ownership_type"),
    }
    record = {
        "record_id": f"{SOURCE_ID}:{nid}", "native_id": nid, "record_type": "penalty", "agency": AGENCY,
        "title": f"{ptype or 'Penalty'}: {name}", "summary": None, "event_date": pdate, "resolved_date": None,
        "status": None, "amount_usd": amount, "amount_kind": "fine" if amount is not None else None,
        "name_as_written": name, "addr_state": state, "addr_city": g["citytown"] or None, "addr_postal": zip5,
        "official_url": landing, "extra_json": _records.compact_json(extra),
    }
    return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"files": 0, "rows_read": 0, "records_loaded": 0, "records_skipped": {}, "duplicate_ids": 0,
                  "bad_dates": 0, "bad_amounts": 0, "parties_stored": 0, "persons_skipped": {},
                  "penalty_types": {}, "legal_names_known": 0})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load penalties from ``paths['penalties_csv']`` or the ``penalties_page_*`` files.
    ``paths['providers_csv']`` (optional) adds legal business names; ``paths['index']``
    (optional) gives the dataset page. ``limit`` caps the rows read."""
    when = _now()
    stats = _new_stats()
    try:
        _records.upsert_source(con, SOURCE)
        landing = LANDING_URL
        if paths.get("index"):
            landing = dataset_info(Path(paths["index"]), DATASET_ID)["landing"] or LANDING_URL
        providers = read_providers(paths.get("providers_csv"))
        stats["legal_names_known"] = len(providers)
        if paths.get("penalties_csv"):
            files = [(Path(paths["penalties_csv"]), "csv")]
        else:
            files = [(Path(paths[k]), "page") for k in sorted(paths) if k.startswith("penalties_page_")]
        if not files:
            raise ValueError("no penalties file given")
        seen: set[str] = set()
        stopped = False
        for path, kind in files:
            if stopped:
                break
            url = landing if kind == "csv" else page_url(DATASET_ID, int(re.search(r"(\d+)", path.stem).group(1)) * PAGE)
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            stats["files"] += 1
            rows = _csv_rows(path, PENALTY_FIELDS, REQUIRED) if kind == "csv" else _page_rows(path)
            for row in rows:
                if limit is not None and stats["rows_read"] >= limit:
                    stopped = True
                    break
                stats["rows_read"] += 1
                built = build_row(row, providers, landing, stats)
                if built is None:
                    continue
                record, parties = built
                if record["native_id"] in seen:
                    stats["duplicate_ids"] += 1
                    continue
                seen.add(record["native_id"])
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["records_loaded"] += 1
                stats["parties_stored"] += len(parties)
                if stats["records_loaded"] % COMMIT_EVERY == 0:
                    con.commit()
        stats["withdrawal_skipped"] = "rolling three-year dataset: records that leave it are kept"
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return stats
