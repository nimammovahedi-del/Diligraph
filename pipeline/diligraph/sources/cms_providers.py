"""CMS Provider Data: Medicare-certified hospitals and nursing homes as a register.

Source card ``cms_providers``. Public domain (U.S. government work). Only ``entity``,
``entity_name`` and ``entity_identifier`` rows; no records, no ownership links.

Datasets
--------
* ``xubh-q36u`` "Hospital General Information" (about 5,400 hospitals): facility_id (the CMS
  Certification Number), facility_name, address, citytown, state, zip_code, hospital_type,
  hospital_ownership.
* ``4pq5-n9py`` nursing homes "Provider Information" (about 14,700): cms_certification_number_ccn,
  provider_name, legal_business_name, citytown, state, zip_code, ownership_type, chain_name ...

Files
-----
``fetch`` reads the CMS metastore index (``INDEX_URL``) and downloads each dataset's CSV
(``distribution[].data.downloadURL`` with media type text/csv; the file name changes every
release, e.g. ``NH_ProviderInfo_Oct2026.csv``, so it is never hard-coded). When the index cannot
be read or has no CSV for a dataset, the dataset is read from the datastore API instead, in pages
of ``PAGE_SIZE`` (``/datastore/query/<id>/0?limit=&offset=``; the JSON sample has ``results`` and
``count``), and raises when the pages do not add up to ``count``. Both datasets are required.

CSV column names: the datastore API names columns by a slug of the column title
("City/Town" -> ``citytown``, "CMS Certification Number (CCN)" ->
``cms_certification_number_ccn``). The CSV headers are taken to be those titles (the
``description`` of each field in the datastore schema); ``load`` slugs every CSV header the
same way (``slug``) and raises when a required column is missing. GUESS: the CSV headers were
not seen in a sample, only the JSON field names and their descriptions.

Mapping
-------
* Entity id ``stable_id("de", "ccn", CCN)``; identifier ``ccn`` (6 characters, digits and
  capital letters), source ``cms_providers``. One entity per certified facility.
* Hospital: ``legal_name`` = facility_name (the dataset has no legal business name).
  ``entity_kind`` from hospital_ownership: "Government - ...", "Tribal", "Veterans Health
  Administration", "Department of Defense" -> 'government'; "Voluntary non-profit - ..." ->
  'nonprofit'; else 'company' ('government' when the name reads as a public body).
* Nursing home: ``legal_name`` = legal_business_name (the licensed operator, "ARRINGTON VALLEY
  HEALTHCARE, INC."), and provider_name (the name on the door, "THE HEALTHCARE CENTER OF
  EASTVIEW") as a 'trading' row when its key differs. No legal business name: provider_name is
  the legal name. ``entity_kind`` from ownership_type ("Government - ..." -> 'government',
  "Non profit - ..." -> 'nonprofit', else 'company').
* HQ = citytown, state (US codes only), zip_code as written; the street is not stored.
* ``status`` 'active' (both datasets list currently certified providers).
* chain_name / chain_id (CMS "affiliated entity": common ownership OR management) are counted,
  not linked: a managed facility is not owned by the chain, so it is no ``direct_parent``.

Natural persons
---------------
Nursing homes can be run by a natural person. A legal business name that is not clearly an
organisation (``_register.person_reason``) skips the whole facility (``operator_not_an_organisation``),
whatever its provider_name. A provider name that fails ``_register.trading_reason`` is not
stored (``trading_name_not_an_organisation``). The Ownership dataset (``y2hd-n93e``: owner_name,
owner_type "Individual" ..., roles, percentages) is NOT read: it names owners without an
identifier or address, so organisation owners could only be joined by name across the country,
and the sample rows are all individuals (the wording for organisation owners was not seen).
"""
from __future__ import annotations

import csv
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from .. import db, http, normalize
from . import _register as reg

csv.field_size_limit(1 << 24)

SOURCE_ID = "cms_providers"
BASE = "https://data.cms.gov/provider-data"
INDEX_URL = BASE + "/api/1/metastore/schemas/dataset/items?show-reference-ids=false"
DATASTORE_URL = BASE + "/api/1/datastore/query/{id}/0?limit={limit}&offset={offset}&count=true&results=true&schema=false&keys=true"
DATASET_PAGE = BASE + "/dataset/{id}"
DATASETS = {"hospitals": "xubh-q36u", "nursing_homes": "4pq5-n9py"}
PAGE_SIZE = 1000          # GUESS: the datastore's largest page was not checked; 1000 is below the usual cap
MAX_PAGES = 40
MIN_ROWS = {"hospitals": 3000, "nursing_homes": 10000}

COLUMNS = {
    "hospitals": {"ccn": "facility_id", "name": "facility_name", "city": "citytown", "state": "state",
                  "zip": "zip_code", "ownership": "hospital_ownership", "type": "hospital_type"},
    "nursing_homes": {"ccn": "cms_certification_number_ccn", "name": "provider_name",
                      "legal": "legal_business_name", "city": "citytown", "state": "state", "zip": "zip_code",
                      "ownership": "ownership_type", "chain": "chain_id"},
}
REQUIRED = ("ccn", "name", "city", "state", "zip")
_CCN = re.compile(r"[0-9A-Z]{6}")
_GOVERNMENT_OWNERS = ("GOVERNMENT", "TRIBAL", "VETERANS HEALTH ADMINISTRATION", "DEPARTMENT OF DEFENSE")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "CMS Provider Data: hospitals and nursing homes",
    "publisher": "Centers for Medicare & Medicaid Services",
    "home_url": BASE + "/",
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "monthly",
    "coverage_note": ("Medicare-certified hospitals (Hospital General Information) and nursing homes "
                      "(Provider Information): facility name, the nursing home operator's legal business "
                      "name, city, state, ZIP and CMS Certification Number."),
    "known_gaps": ("Hospitals are listed under the facility name only, without the operator's legal name. "
                   "Owners are not read. Nursing homes whose operator is not clearly an organisation are "
                   "left out on purpose."),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slug(title: str) -> str:
    """Datastore column name of a column title: 'City/Town' -> 'citytown'."""
    text = re.sub(r"[^a-z0-9 _]", "", (title or "").strip().lower())
    return re.sub(r"\s+", "_", text).strip("_")


def csv_urls(index: list) -> dict[str, str]:
    """{dataset id: CSV download URL} from the metastore index (a list of DCAT datasets)."""
    out: dict[str, str] = {}
    for item in index if isinstance(index, list) else []:
        ident = (item or {}).get("identifier")
        for dist in item.get("distribution") or []:
            data = dist.get("data", dist) if isinstance(dist, dict) else {}
            url = data.get("downloadURL") or ""
            if ident and url and ("csv" in (data.get("mediaType") or "") or url.lower().endswith(".csv")):
                out.setdefault(ident, url)
    return out


def fetch(tmp_dir) -> dict[str, Path]:
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    urls: dict[str, str] = {}
    resp = http.fetch(INDEX_URL, timeout=120, headers={"Accept": "application/json"})
    if resp.status == 200:
        try:
            urls = csv_urls(json.loads(resp.body))
        except ValueError:
            urls = {}
    out: dict[str, Path] = {}
    for key, ident in DATASETS.items():
        if ident in urls:
            dest = tmp_dir / f"{key}.csv"
            http.download(urls[ident], dest, timeout=300, retries=2)
            out[key] = dest
            continue
        out.update(_fetch_pages(tmp_dir, key, ident))
    return out


def _fetch_pages(tmp_dir: Path, key: str, ident: str) -> dict[str, Path]:
    out: dict[str, Path] = {}
    offset, total = 0, None
    for n in range(MAX_PAGES):
        url = DATASTORE_URL.format(id=ident, limit=PAGE_SIZE, offset=offset)
        resp = http.fetch(url, timeout=120, headers={"Accept": "application/json"})
        if resp.status != 200:
            raise RuntimeError(f"CMS {ident} page at offset {offset} answered {resp.status}")
        doc = json.loads(resp.body)
        total = int(doc.get("count") or 0)
        got = len(doc.get("results") or [])
        dest = tmp_dir / f"{key}_{n:04d}.json"
        dest.write_bytes(resp.body)
        out[f"{key}_{n:04d}"] = dest
        offset += got
        if got == 0 or offset >= total:
            break
    if not total or total < MIN_ROWS[key] or offset < total:
        raise RuntimeError(f"CMS {ident}: read {offset} of {total} rows")
    return out


# ---------------------------------------------------------------- reading

def _dataset(key: str) -> str:
    return "hospitals" if key.startswith("hospitals") else "nursing_homes"


def _rows(path: Path):
    """Row dicts with datastore column names, from a CSV download or a datastore JSON page."""
    if path.suffix.lower() == ".csv":
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
            reader = csv.reader(fh)
            header = [slug(h) for h in next(reader, [])]
            yield header
            for values in reader:
                yield dict(zip(header, values))
    else:
        doc = json.loads(path.read_text(encoding="utf-8"))
        results = doc.get("results") or []
        yield list(results[0]) if results else list((doc.get("query") or {}).get("properties") or [])
        yield from results


def _kind(ownership: str, name: str) -> str:
    own = (ownership or "").upper()
    if own.startswith(_GOVERNMENT_OWNERS):
        return "government"
    if own.startswith(("VOLUNTARY NON-PROFIT", "NON PROFIT", "NON-PROFIT")):
        return reg.entity_kind(name, "nonprofit")
    return reg.entity_kind(name, "company")


def prepare(dataset: str, row: dict, stats: dict) -> tuple | None:
    col = COLUMNS[dataset]
    g = lambda k: reg.text(row.get(col[k])) if col.get(k) else ""  # noqa: E731
    ccn = g("ccn").upper()
    if not _CCN.fullmatch(ccn):
        reg.skip(stats, "ccn_malformed", ccn)
        return None
    facility = g("name")
    legal = g("legal") if dataset == "nursing_homes" else ""
    if legal:
        why = reg.person_reason(legal)
        if why:
            reg.skip(stats, "operator_not_an_organisation")
            return None
        name = legal
    else:
        name = facility
        if not name:
            reg.skip(stats, "no_name")
            return None
        why = reg.person_reason(name)
        if why:
            reg.skip(stats, why)
            return None
    key = normalize.name_key(name)
    if not key:
        reg.skip(stats, "name_empty_key", name)
        return None
    names = [(name, key, "legal")]
    if legal and facility:
        fkey = normalize.name_key(facility)
        if fkey and fkey != key:
            if reg.trading_reason(facility):
                reg.skip(stats, "trading_name_not_an_organisation")
            else:
                names.append((facility, fkey, "trading"))
                stats["counts"]["with_facility_name"] += 1
    state = reg.us_state(g("state"))
    if not state:
        stats["counts"]["no_us_hq_state"] += 1
    if g("chain"):
        stats["counts"]["in_a_chain_not_linked"] += 1
    stats["counts"][f"{dataset}_kept"] += 1
    stats["kept_by_ownership"][g("ownership") or "blank"] += 1
    entity = (db.stable_id("de", "ccn", ccn), name, key, _kind(g("ownership"), name), None, state,
              g("city") or None, g("zip") or None, None, None, "active")
    return ccn, entity, [("ccn", ccn, None, None)], names


def load(con, paths, *, limit=None) -> dict:
    """Load facilities from the files in ``paths`` (keys 'hospitals...' / 'nursing_homes...').
    ``limit`` caps the number of data rows read over all files."""
    from collections import Counter

    now = _now()
    stats = reg.new_stats()
    stats["kept_by_ownership"] = Counter()
    stats["files"] = {}
    seen: set[str] = set()
    try:
        reg.upsert_source(con, SOURCE, now)
        stats["capture_ids"] = {k: reg.capture(con, SOURCE_ID, DATASET_PAGE.format(id=DATASETS[_dataset(k)]), p, now)
                                for k, p in sorted(paths.items())}
        writer = reg.Writer(con, SOURCE_ID, now, stats)
        for key, path in sorted(paths.items()):
            dataset = _dataset(key)
            rows = _rows(Path(path))
            header = next(rows, [])
            missing = [COLUMNS[dataset][c] for c in REQUIRED if COLUMNS[dataset][c] not in header]
            if missing:
                raise ValueError(f"{Path(path).name}: columns missing: {', '.join(missing)}")
            n = 0
            for row in rows:
                if limit is not None and stats["rows_read"] >= limit:
                    break
                stats["rows_read"] += 1
                n += 1
                prepared = prepare(dataset, row, stats)
                if prepared is None:
                    continue
                ccn, entity, idents, names = prepared
                if ccn in seen:
                    reg.skip(stats, "duplicate_ccn")
                    continue
                seen.add(ccn)
                writer.add(entity, idents, names)
            stats["files"][key] = n
        writer.finish(limit is None, "ccn")
        if any(stats["changes"].values()):
            con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (now, SOURCE_ID))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return reg.finish_stats(stats)


if __name__ == "__main__":  # PYTHONPATH=pipeline python -m diligraph.sources.cms_providers DB hospitals.csv ...
    import pprint

    connection = db.connect(sys.argv[1])
    pprint.pprint(load(connection, {Path(p).stem: p for p in sys.argv[2:]}))
