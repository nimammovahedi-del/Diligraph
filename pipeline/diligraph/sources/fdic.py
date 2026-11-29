"""FDIC BankFind institutions: every FDIC-insured bank and savings institution, current and
closed, with its holding company.

Source card ``fdic_institutions``. Public domain (U.S. government work).

File
----
The BankFind Suite API ``https://banks.data.fdic.gov/api/institutions`` (about 27,800
institutions, active and inactive), read in pages of ``PAGE_SIZE`` with ``limit``/``offset``
and only the fields in ``FIELDS``. Each page is written to its own JSON file by ``fetch``
(``page_0000.json`` ...); ``load`` reads the pages one at a time. ``fetch`` stops when the
offset reaches the reported total and raises when a page is refused or the total looks wrong
(fewer than ``MIN_TOTAL``). A CSV export of the same API is read too (``.csv`` paths), as
used by the tests.

Mapping
-------
* Bank: entity id ``stable_id("de", "fdic_cert", CERT)``; identifiers ``fdic_cert`` (CERT),
  ``rssd`` (FED_RSSD, the Federal Reserve RSSD id) and ``lei`` when given (all source
  ``fdic_institutions``). ``legal_name`` = NAME; former names PRIORNAME1..n as 'former'
  rows (undated, so the matcher holds a match through them at C); an active bank whose name
  spells out "National Association" also gets an 'as_written' row with "N.A." ("JPMorgan Chase Bank,
  N.A."), whose key drops the form as parties write it. Trade names (TEnnN529: "Chase",
  "Bank of America", "Merrill Lynch") are NOT stored: they are brand names of the group and
  equal the keys of the holding company or of other group companies, so they would only make
  those names ambiguous. HQ = main office CITY, STALP,
  ZIP; ADDRESS is not stored (no column). ``entity_kind`` 'company'. ``status``: ACTIVE 1 ->
  active, else inactive, and every identifier of an inactive bank gets ``valid_to`` =
  ENDEFYMD (resolve reads this to restore 'inactive' when it undoes a merge).
* Holding company (NAMEHCR / RSSDHCR / CITYHCR / STALPHCR, the regulatory top holder): a
  second entity ``stable_id("de", "rssd", RSSDHCR)`` with identifier ``rssd``, and an
  ``ownership_link`` bank -> holding company, ``direct_parent``, confidence 0.9, source
  ``fdic_institutions``, open-ended for an active bank and ended at ENDEFYMD for a closed one
  (families only follows open links, so a closed bank does not join today's family; a closed
  bank without an end date gets no link). ``evidence_url`` is the API query for the CERT. Its
  name and place come from an active bank's row when there is one (else the latest closed
  one). FDIC writes holding company names in capitals with abbreviations and the article at
  the end ("GOLDMAN SACHS GROUP INC THE", "U S BCORP", "PNC FINL SERVICES GROUP INC"):
  ``legal_name`` keeps that text, and the name key is computed from it with the article moved
  to the front and the abbreviations seen in the sample expanded (``HC_ABBREVIATIONS``), so it
  can equal the SEC or GLEIF key of the same company. A holding company with no active bank
  is 'inactive'. A non-US holding company (STALPHCR not a US code) has a NULL HQ state. When
  RSSDHCR is the RSSD of an institution in the file, the link goes to that institution and no
  second entity is made.
* Not followed: ULTCERT/PARCERT (their meaning was not checked against documentation).
"""
from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .. import db, http, normalize
from . import _register as reg

SOURCE_ID = "fdic_institutions"
API_URL = "https://banks.data.fdic.gov/api/institutions"
RECORD_URL = API_URL + "?filters=CERT:{cert}"
PAGE_SIZE = 10000
MIN_TOTAL = 20000
MAX_PAGES = 20
PRIOR_NAMES = 7
FIELDS = ("CERT,NAME,ACTIVE,ADDRESS,CITY,STALP,ZIP,FED_RSSD,LEI,NAMEHCR,RSSDHCR,CITYHCR,STALPHCR,ENDEFYMD,"
          "ESTYMD," + ",".join(f"PRIORNAME{i}" for i in range(1, PRIOR_NAMES + 1)))
LINK_CONFIDENCE = 0.9
HC_ABBREVIATIONS = {"BCORP": "BANCORP", "FINL": "FINANCIAL", "CMTY": "COMMUNITY"}

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FDIC BankFind institutions",
    "publisher": "Federal Deposit Insurance Corporation",
    "home_url": "https://banks.data.fdic.gov/docs/",
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "weekly",
    "coverage_note": ("Every FDIC-insured institution, open and closed: name, prior names, main "
                      "office, FDIC certificate, RSSD id, LEI and its top holding company."),
    "known_gaps": ("Holding company names are FDIC's abbreviated form. Only the top holding company is given, "
                   "not intermediate ones. Closed institutions keep the holding company they had when they "
                   "closed."),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def page_url(offset: int, limit: int = PAGE_SIZE) -> str:
    return f"{API_URL}?fields={FIELDS}&limit={limit}&offset={offset}&sort_by=CERT&sort_order=ASC"


def fetch(tmp_dir) -> dict[str, Path]:
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    offset, total = 0, None
    for n in range(MAX_PAGES):
        resp = http.fetch(page_url(offset), timeout=120, headers={"Accept": "application/json"})
        if resp.status != 200:
            raise RuntimeError(f"FDIC institutions page at offset {offset} answered {resp.status}")
        doc = json.loads(resp.body)
        total = int((doc.get("meta") or {}).get("total") or (doc.get("totals") or {}).get("count") or 0)
        got = len(doc.get("data") or [])
        dest = tmp_dir / f"page_{n:04d}.json"
        dest.write_bytes(resp.body)
        out[f"page_{n:04d}"] = dest
        offset += got
        if got == 0 or offset >= total:
            break
    if total is None or total < MIN_TOTAL or offset < total:
        raise RuntimeError(f"FDIC institutions: read {offset} of {total} institutions")
    return out


# ---------------------------------------------------------------- reading

def _rows(paths: dict):
    """Institution dicts from the page files (JSON API pages or a CSV export), in key order."""
    for key, path in sorted(paths.items()):
        path = Path(path)
        if path.suffix.lower() == ".csv":
            with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
                yield from csv.DictReader(fh)
        else:
            doc = json.loads(path.read_text(encoding="utf-8"))
            for item in doc.get("data") or []:
                yield item.get("data", item) if isinstance(item, dict) else {}


def _s(row: dict, key: str) -> str:
    value = row.get(key)
    return "" if value is None else " ".join(str(value).split())


def _date(value: str) -> str | None:
    """'03/20/2010' -> '2010-03-20'; '12/31/9999' (open) and anything else -> None."""
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", value or "")
    if not m or m.group(3) == "9999":
        return None
    return f"{m.group(3)}-{m.group(1)}-{m.group(2)}"


def _id(value: str) -> str | None:
    value = (value or "").strip()
    if value.endswith(".0"):
        value = value[:-2]
    return value if value.isdigit() and int(value) > 0 else None


_PLACEHOLDER = frozenset({"NULL", "NA", "N/A", "NONE", ""})
_NATIONAL_ASSOCIATION = re.compile(r",?\s+national association\b", re.I)


def hc_key(name: str) -> str:
    """Name key of an FDIC holding company name (see module doc)."""
    text = " ".join(name.split())
    if re.search(r"\s+THE$", text, re.I):
        text = "THE " + re.sub(r"\s+THE$", "", text, flags=re.I)
    text = re.sub(r"\bU S\b", "US", text)
    words = [HC_ABBREVIATIONS.get(w.upper(), w) for w in text.split(" ")]
    return normalize.name_key(" ".join(words))


# ---------------------------------------------------------------- load

_LINK_SQL = """
INSERT INTO ownership_link (child_id, parent_id, link_kind, start_date, end_date, date_precision,
                            source_id, evidence_url, confidence)
VALUES (?,?,'direct_parent',NULL,?,?,?,?,?)
"""


def load(con, paths, *, limit=None) -> dict:
    """Load institutions and holding companies from the page files in ``paths``. ``limit`` caps
    the number of institutions read."""
    now = _now()
    stats = reg.new_stats()
    stats["links"] = Counter()
    try:
        reg.upsert_source(con, SOURCE, now)
        stats["capture_ids"] = {k: reg.capture(con, SOURCE_ID, API_URL, p, now) for k, p in sorted(paths.items())}

        # pass 1: institutions in memory (about 28k small dicts) and holding company facts
        banks, rssd_of_bank = [], {}
        hcs: dict[str, tuple] = {}     # rssd -> (rank, name, city, state)
        hc_active: set[str] = set()
        hc_latest_end: dict[str, str] = {}
        seen_cert = set()
        for row in _rows(paths):
            if limit is not None and stats["rows_read"] >= limit:
                break
            stats["rows_read"] += 1
            cert = _id(_s(row, "CERT"))
            if cert is None:
                reg.skip(stats, "no_cert")
                continue
            if cert in seen_cert:
                reg.skip(stats, "duplicate_cert")
                continue
            seen_cert.add(cert)
            name = _s(row, "NAME")
            if not name or not normalize.name_key(name):
                reg.skip(stats, "no_name")
                continue
            active = _s(row, "ACTIVE") in ("1", "1.0", "True", "true")
            end = None if active else _date(_s(row, "ENDEFYMD"))
            rssd = _id(_s(row, "FED_RSSD"))
            if rssd:
                rssd_of_bank[rssd] = cert
            hc = _id(_s(row, "RSSDHCR"))
            hc_name = _s(row, "NAMEHCR")
            if hc and hc_name and normalize.name_key(hc_name):
                rank = (1 if active else 0, end or "")
                if hc not in hcs or rank > hcs[hc][0]:
                    hcs[hc] = (rank, hc_name, _s(row, "CITYHCR"), _s(row, "STALPHCR"))
                if active:
                    hc_active.add(hc)
                elif end and end > hc_latest_end.get(hc, ""):
                    hc_latest_end[hc] = end
            elif hc or hc_name:
                stats["counts"]["holding_company_incomplete"] += 1
            banks.append((cert, row, active, end, rssd, hc))

        writer = reg.Writer(con, SOURCE_ID, now, stats)
        for cert, row, active, end, rssd, hc in banks:
            name = _s(row, "NAME")
            key = normalize.name_key(name)
            eid = db.stable_id("de", "fdic_cert", cert)
            idents = [("fdic_cert", cert, None, end)]
            if rssd:
                idents.append(("rssd", rssd, None, end))
            lei = _s(row, "LEI").upper()
            if lei:
                if re.fullmatch(r"[A-Z0-9]{18}[0-9]{2}", lei):
                    idents.append(("lei", lei, None, end))
                    stats["counts"]["with_lei"] += 1
                else:
                    reg.skip(stats, "lei_malformed", lei)
            names = [(name, key, "legal")]
            for i in range(1, PRIOR_NAMES + 1):
                prior = _s(row, f"PRIORNAME{i}")
                pkey = normalize.name_key(prior) if prior.upper() not in _PLACEHOLDER else ""
                if pkey and pkey != key:
                    names.append((prior, pkey, "former"))
            short = _NATIONAL_ASSOCIATION.sub(", N.A.", name)
            if active and short != name and normalize.name_key(short) != key:
                names.append((short, normalize.name_key(short), "as_written"))
            if _s(row, "ADDRESS"):
                stats["counts"]["street_not_stored"] += 1
            state = reg.us_state(_s(row, "STALP"))
            entity = (eid, name, key, reg.entity_kind(name, "company"), None, state, _s(row, "CITY") or None,
                      _s(row, "ZIP") or None, None, None, "active" if active else "inactive")
            writer.add(entity, idents, names)
            stats["counts"]["banks_active" if active else "banks_inactive"] += 1

        hc_written = 0
        for rssd, (_rank, hc_name, city, state_raw) in sorted(hcs.items()):
            if rssd in rssd_of_bank:
                stats["counts"]["holding_company_is_an_institution"] += 1
                continue
            key = hc_key(hc_name)
            eid = db.stable_id("de", "rssd", rssd)
            status = "active" if rssd in hc_active else "inactive"
            vt = None if status == "active" else hc_latest_end.get(rssd)
            state = reg.us_state(state_raw)
            if not state:
                stats["counts"]["holding_company_non_us"] += 1
            entity = (eid, hc_name, key, reg.entity_kind(hc_name, "company"), None, state,
                      city or None, None, None, None, status)
            writer.add(entity, [("rssd", rssd, None, vt)], [(hc_name, key, "legal")])
            hc_written += 1
        writer.finish(limit is None, "rssd")
        stats["holding_companies"] = hc_written
        stats["banks"] = len(banks)

        # ownership links: replaced as a whole (as gleif.py does with its links)
        con.execute("DELETE FROM ownership_link WHERE source_id = ?", (SOURCE_ID,))
        links = []
        for cert, row, active, end, rssd, hc in banks:
            if not hc or hc not in hcs:
                continue
            if not active and end is None:
                stats["links"]["closed_without_end_date_skipped"] += 1
                continue
            child = db.stable_id("de", "fdic_cert", cert)
            parent = (db.stable_id("de", "fdic_cert", rssd_of_bank[hc]) if hc in rssd_of_bank
                      else db.stable_id("de", "rssd", hc))
            if parent == child:
                stats["links"]["self_skipped"] += 1
                continue
            links.append((child, parent, end, "day" if end else "unknown", SOURCE_ID,
                          RECORD_URL.format(cert=cert), LINK_CONFIDENCE))
            stats["links"]["open" if end is None else "ended"] += 1
        con.executemany(_LINK_SQL, links)
        if any(stats["changes"].values()):
            con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (now, SOURCE_ID))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return reg.finish_stats(stats)


if __name__ == "__main__":  # PYTHONPATH=pipeline python -m diligraph.sources.fdic DB page_0000.json [...]
    import pprint

    connection = db.connect(sys.argv[1])
    pprint.pprint(load(connection, {Path(p).stem: p for p in sys.argv[2:]}))
