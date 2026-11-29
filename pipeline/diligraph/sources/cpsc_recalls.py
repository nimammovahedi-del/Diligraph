"""CPSC product recalls, from the SaferProducts.gov recalls API.

One `record` (record_type 'recall') per recall, with the firms the recall names as
manufacturer, importer, distributor or (named) retailer as its `record_party` rows, the
role kept in ``record_party.role``. A recall is a safety notice published by CPSC with the
firm; it is not a penalty, and nothing here says otherwise.

The source
    ``https://www.saferproducts.gov/RestWebServices/Recall?format=json&RecallDateStart=<date>
    &RecallDateEnd=<date>``: one JSON array of recalls. Sample (RecallDateStart=2026-09-01,
    fetched 2026-11-28): 121 recalls, 375 KB. Fields used: ``RecallID`` (int), ``RecallNumber``
    (e.g. "27096"), ``RecallDate`` ("2026-11-19T00:00:00"), ``LastPublishDate``, ``Title``,
    ``URL`` (the recall page on cpsc.gov), ``ConsumerContact``, ``Products[]`` {Name, Type,
    NumberOfUnits}, ``Hazards[]`` {Name}, ``RemedyOptions[]`` {Option}, ``Injuries[]`` {Name},
    ``ManufacturerCountries[]`` {Country}, ``Inconjunctions[]`` {URL} (Health Canada notices),
    and the firm lists ``Manufacturers[]``, ``Importers[]``, ``Distributors[]``,
    ``Retailers[]``, each {Name, CompanyID}. A firm ``Name`` is free text such as
    "Fidlock GmbH, of Hannover, Germany" or "Zhongshan ... Co., Ltd., dba Kidsview, of China".

Which firms become parties (and why)
    * Manufacturers, importers and distributors: always (organisations only). These are the
      firms that put the product on the US market; CPSC names the recalling firm among them.
    * Retailers: an entry is a party only when it names a firm ("<firm>, of <place>"). Most
      Retailers entries are a sales description ("Sold At: Target ... from May 2025 through
      ... for about $35") listing shops that merely sold the product: those are never parties
      (the text is kept in extra_json["sold_at"]). In the sample, a named retailer entry is
      the online seller that is itself the recalling firm (no importer or distributor is
      listed for it) in 22 of 23 cases (the other, 27074, also lists an importer).
    * One party per firm: a firm named in two roles keeps the first in the order
      manufacturer, importer, distributor, retailer (``duplicate_firm_roles``).
    * The place after ", of" is cut from the name (it is not part of the firm's name) and kept
      in extra_json["parties"][i]["location"]; addr_* stay NULL, because the API gives the
      place inside the name text, not as fields. When no place is recognised the name is kept
      whole (``location_not_split``).
    * Natural persons: a firm name that does not pass ``_orgnames.org_reason`` (organisation
      word required) is skipped and counted in ``persons_skipped``; the recall is still stored.

Field rules
    native_id      ``RecallNumber`` (falls back to "id-<RecallID>" when empty).
    title          ``Title``. event_date ``RecallDate`` (date part). status NULL.
    official_url   ``URL``; a recall without one is skipped (``no_url``).
    summary        NULL (the API's texts are long product and hazard descriptions).
    amount_usd     NULL. agency "CPSC".
    extra_json     recall_id, last_publish_date, products (name, type, units), hazards,
                   remedy_options, injuries, manufacturer_countries, sold_at, consumer_contact,
                   in_conjunction_urls, parties (name, role, location as written).

Scope: recalls dated from ``FLOOR_YEAR``-01-01 to the end of the current year, one request
per calendar year (``RecallDateStart`` / ``RecallDateEnd``). From the sample (121 recalls in
three months, ~3 KB each) that is roughly 300-400 recalls and 1-1.5 MB a year: about
3,500-4,500 recalls in 11 requests. CPSC's recalls since 1973 are not all loaded; the
floor keeps the fetch small and covers the last ten years.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from .. import http
from ..normalize import name_key
from . import _orgnames, _records

SOURCE_ID = "cpsc_recalls"
AGENCY = "CPSC"
API_URL = "https://www.saferproducts.gov/RestWebServices/Recall"
FLOOR_YEAR = 2000
COMMIT_EVERY = 1000
ROLE_FIELDS = (("Manufacturers", "manufacturer"), ("Importers", "importer"), ("Distributors", "distributor"),
               ("Retailers", "retailer"))

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "CPSC product recalls",
    "publisher": "U.S. Consumer Product Safety Commission",
    "home_url": "https://www.cpsc.gov/Recalls",
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "weekly",
    "coverage_note": (f"Consumer product recalls CPSC announced from {FLOOR_YEAR} on, one row per recall, with "
                      "the manufacturers, importers, distributors and named retailers each recall lists."),
    "known_gaps": (f"Recalls before {FLOOR_YEAR} are not loaded. Shops that only sold a recalled product are "
                   "not listed as parties. Firm names come from free text; individuals are not loaded. A "
                   "recall is a safety notice, usually announced jointly with the firm; it is not a penalty."),
}


def year_url(year: int) -> str:
    return f"{API_URL}?" + urlencode({"format": "json", "RecallDateStart": f"{year}-01-01",
                                       "RecallDateEnd": f"{year}-12-31"})


def years(today: date | None = None) -> list[int]:
    today = today or date.today()
    return list(range(FLOOR_YEAR, today.year + 1))


def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir)
    out = {}
    for y in years():
        dest = tmp / f"cpsc_recalls_{y}.json"
        http.download(year_url(y), dest, timeout=180, headers={"Accept": "application/json"})
        out[f"recalls_{y}"] = dest
    return out


# ---------------------------------------------------------------- firm names

_SPACES = re.compile(r"\s+")
_OF = re.compile(r"(,?)\s+of\s+", re.I)
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_SALES = re.compile(rf"^(?:sold|online)\b|\$|\bnationwide\b|\b(?:{_MONTHS})\b\s*\d{{4}}|\bfrom\s+\d{{4}}\b", re.I)
COUNTRIES = frozenset(c.upper() for c in """China|Hong Kong|Taiwan|Japan|Korea|South Korea|Vietnam|Viet Nam|
India|Thailand|Malaysia|Indonesia|Philippines|Singapore|Cambodia|Bangladesh|Pakistan|Sri Lanka|Canada|Mexico|
Germany|France|Italy|Spain|Portugal|Netherlands|Belgium|Denmark|Sweden|Norway|Finland|Poland|Austria|
Switzerland|Czech Republic|Ireland|United Kingdom|England|Scotland|UK|Israel|Turkey|Turkiye|Australia|
New Zealand|Brazil|Colombia|Chile|Argentina|USA|U.S.A.|United States|South Africa|Egypt|Lithuania|Latvia|
Estonia|Slovenia|Slovakia|Hungary|Romania|Greece|Ukraine""".replace("\n", "").split("|"))


def is_sales_text(name: str) -> bool:
    return "\n" in name or bool(_SALES.search(name))


def _place_ok(tail: str, after_comma: bool) -> bool:
    words = tail.split()
    if not words or len(words) > 7:
        return False
    segments = [s.strip() for s in tail.split(",") if s.strip()]
    last = segments[-1].upper() if segments else ""
    if last in COUNTRIES or _orgnames.state_code(last):
        return True
    # ", of <City>, <Region>" with the region misspelt or cut ("New Jerse"): accept after a comma
    return after_comma and 1 <= len(segments) <= 3 and all(s[:1].isupper() for s in segments)


def split_firm(raw: str) -> tuple[str, str | None]:
    """'Fidlock GmbH, of Hannover, Germany' -> ('Fidlock GmbH', 'Hannover, Germany').
    The first ', of <place>' (comma before 'of') whose place looks like one is cut ("..., of
    City of Industry, California"); failing that, the last ' of <place>' whose place is a
    known country or US state ("Co., Ltd. of China"), so "Bank of America, N.A., of Charlotte,
    North Carolina" keeps "Bank of America, N.A.". Else the name is kept whole."""
    name = _SPACES.sub(" ", raw or "").strip().rstrip(".").strip()
    matches = list(_OF.finditer(name))
    ordered = [m for m in matches if m.group(1)] + [m for m in reversed(matches) if not m.group(1)]
    for m in ordered:
        tail = name[m.end():].strip().rstrip(".")
        if _place_ok(tail, after_comma=bool(m.group(1))):
            return name[:m.start()].strip().rstrip(",").strip(), tail
    # "Sanven Technology Ltd., Rancho Cucamonga, California"
    m = re.match(r"^(.*?),\s*([A-Z][\w .'-]+),\s*([A-Z][\w .'-]+)$", name)
    if m and _orgnames.state_code(m.group(3)) and _orgnames.org_reason(m.group(1)) is None:
        return m.group(1).strip(), f"{m.group(2).strip()}, {m.group(3).strip()}"
    return name, None


# ---------------------------------------------------------------- one recall

def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


def _list(item: dict, key: str) -> list:
    v = item.get(key)
    return v if isinstance(v, list) else []


def _texts(item: dict, key: str, field: str) -> list[str]:
    out = []
    for x in _list(item, key):
        if isinstance(x, dict) and isinstance(x.get(field), str) and x[field].strip():
            out.append(_SPACES.sub(" ", x[field]).strip())
    return out


def build_row(item: dict, stats: dict) -> tuple[dict, list[dict]] | None:
    number = str(item.get("RecallNumber") or "").strip()
    rid = item.get("RecallID")
    nid = number or (f"id-{rid}" if rid not in (None, "") else "")
    if not nid:
        _bump(stats["records_skipped"], "no_id")
        return None
    url = str(item.get("URL") or "").strip()
    if not url.startswith("http"):
        _bump(stats["records_skipped"], "no_url")
        return None
    raw_date = str(item.get("RecallDate") or "")
    event = raw_date[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", raw_date) else None
    if event is None:
        stats["bad_dates"] += 1
    title = _SPACES.sub(" ", str(item.get("Title") or "")).strip() or f"CPSC recall {nid}"

    parties: list[dict] = []
    party_extra: list[dict] = []
    seen_names: set[str] = set()
    sold_at: list[str] = []
    for field, role in ROLE_FIELDS:
        for entry in _list(item, field):
            raw = entry.get("Name") if isinstance(entry, dict) else None
            if not isinstance(raw, str) or not raw.strip():
                continue
            if role == "retailer" and is_sales_text(raw):
                sold_at.append(_SPACES.sub(" ", raw).strip())
                stats["retailer_sales_texts"] += 1
                continue
            name, place = split_firm(raw)
            if place is None:
                stats["location_not_split"] += 1
            if role == "retailer" and place is None:
                # a retailer entry with no "of <place>" is read as a list of shops, not a firm
                sold_at.append(_SPACES.sub(" ", raw).strip())
                stats["retailer_sales_texts"] += 1
                continue
            reason = _orgnames.org_reason(name)
            if reason:
                _bump(stats["persons_skipped"], reason)
                continue
            key = name_key(name) or name.casefold()
            if key in seen_names:
                stats["duplicate_firm_roles"] += 1
                continue
            seen_names.add(key)
            _bump(stats["party_roles"], role)
            company_id = str(entry.get("CompanyID") or "").strip()
            parties.append({"role": role, "name": name, "norm": name_key(name),
                            "identifiers": {"cpsc_company_id": company_id} if company_id else {}})
            party_extra.append({"name": name, "role": role, "location": place})
    if not parties:
        stats["recalls_without_party"] += 1

    products = []
    for p in _list(item, "Products"):
        if isinstance(p, dict):
            products.append({k.lower(): _SPACES.sub(" ", str(p.get(k) or "")).strip()
                             for k in ("Name", "Type", "NumberOfUnits")})
    extra = {
        "recall_id": rid,
        "last_publish_date": str(item.get("LastPublishDate") or "")[:10] or None,
        "products": products,
        "hazards": _texts(item, "Hazards", "Name"),
        "remedy_options": _texts(item, "RemedyOptions", "Option"),
        "injuries": _texts(item, "Injuries", "Name"),
        "manufacturer_countries": _texts(item, "ManufacturerCountries", "Country"),
        "sold_at": sold_at,
        "consumer_contact": _SPACES.sub(" ", str(item.get("ConsumerContact") or "")).strip(),
        "in_conjunction_urls": _texts(item, "Inconjunctions", "URL"),
        "parties": party_extra,
    }
    record = {
        "record_id": f"{SOURCE_ID}:{nid}",
        "native_id": nid,
        "record_type": "recall",
        "agency": AGENCY,
        "title": title,
        "summary": None,
        "event_date": event,
        "resolved_date": None,
        "status": None,
        "amount_usd": None,
        "amount_kind": None,
        "name_as_written": parties[0]["name"] if parties else title,
        "addr_state": None,
        "addr_city": None,
        "addr_postal": None,
        "official_url": url,
        "extra_json": _records.compact_json(extra),
    }
    return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"files": 0, "files_incomplete": [], "items_read": 0, "records_loaded": 0, "records_skipped": {},
                  "duplicate_ids": 0, "not_objects": 0, "bad_dates": 0, "parties_stored": 0, "party_roles": {},
                  "persons_skipped": {}, "retailer_sales_texts": 0, "location_not_split": 0,
                  "duplicate_firm_roles": 0, "recalls_without_party": 0})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load recalls from the yearly files in ``paths`` (any keys; read in key order).
    ``limit`` caps the recalls read (and turns off withdrawal). Returns stats."""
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
            m = re.search(r"(\d{4})", path.name)
            url = year_url(int(m.group(1))) if m else API_URL
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            stats["files"] += 1
            reader = _orgnames.ArrayReader(path)
            for item in reader:
                if limit is not None and stats["items_read"] >= limit:
                    stopped = True
                    break
                stats["items_read"] += 1
                if not isinstance(item, dict):
                    stats["not_objects"] += 1
                    continue
                built = build_row(item, stats)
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
            if not stopped and not reader.complete:
                stats["files_incomplete"].append(path.name)
        if limit is None and not stats["files_incomplete"]:
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        elif limit is None:
            stats["withdrawal_skipped"] = f"incomplete files {stats['files_incomplete']}; nothing withdrawn"
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return stats
