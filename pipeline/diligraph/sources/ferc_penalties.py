"""FERC civil penalty actions (orders approving stipulations and consent agreements, orders
assessing civil penalties), organisations only.

www.ferc.gov refuses the build runners, so the Commission's year pages
``https://www.ferc.gov/civil-penalties/all-civil-penalty-actions-<YEAR>`` (2007 to this year, as
listed in the pages' own menu) are read from the Internet Archive's captures
(``_routesb.wayback``, 4 s apart, at most ``MAX_REQUESTS`` a build). Rows are kept in a store between
builds (``$DILIGRAPH_CACHE/ferc_penalties/``): the current and previous year are read every build,
an older year only until it has been read once.

Seen in the samples (2025: 11 rows, 2026: 7 rows, captures of 2026): one table with three
columns, "Subject(s) of Investigation and Order" ("Cordova Energy Company LLC, Docket No.
IN25-8-000, Order Approving Stipulation and Consent Agreement, <a href=cms.ferc.gov/media/...>192
FERC ¶ 61,205</a> (Sept. 3, 2025)", sometimes "Prior Commission Activity: ..." after it, or
several subjects separated by ";"), "Sanctions, including Civil Penalties, Disgorgement, and
Compliance Measures" ("Civil penalty of $370,000; disgorgement of $1,964,436 ...") and
"Description of Findings of Violations" (prose, not stored).

What is stored
    One `record` per row that names an organisation (record_type ``civil_penalty_action``, agency
    ``FERC``): native_id the docket number(s) plus order date; title the subject cell up to the
    order citation (rebuilt from the stored names plus "and others" when an individual is named);
    event_date the order date in the subject cell; official_url the first order link in the row
    (the Commission's own document on cms.ferc.gov), else the ferc.gov year page; summary the
    sanctions cell (cut at 500 characters). amount_usd: the civil penalty when the sanctions cell
    states exactly one "civil penalty (or penalties) of / in the amount of / in the sum of $N"
    (amount_kind "civil penalty"); disgorgement and restitution are not added. extra_json: docket
    numbers, citation, year page, archive URL and capture date.
    Parties: the subjects (text before ", Docket No."; parentheticals dropped; split on ";" and
    ``_notices.split_names``), each passing ``_strictnames.org_reason`` (individual traders are
    never stored; a city utility counts as government). Role ``respondent``.

Nothing is withdrawn (the archive copy may lag the Commission's page).
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from . import _notices, _records, _routesb, _strictnames

SOURCE_ID = "ferc_penalties"
AGENCY = "FERC"
FIRST_YEAR = 2007
YEAR_URL = "https://www.ferc.gov/civil-penalties/all-civil-penalty-actions-{year}"
HOME_URL = "https://www.ferc.gov/enforcement-legal/enforcement/civil-penalties"
MAX_REQUESTS = 22
STORE_ENV = _routesb.ENV_CACHE   # the store lives under $DILIGRAPH_CACHE/<SOURCE_ID>/

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FERC civil penalty actions",
    "publisher": "Federal Energy Regulatory Commission",
    "home_url": HOME_URL,
    "licence": "US federal government work (public domain)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Civil penalty actions of the Federal Energy Regulatory Commission since 2007, mostly orders "
                      "approving stipulation and consent agreements with energy companies (market manipulation, "
                      "reliability standards, tariff violations), one row per action with the companies named and "
                      "the civil penalty."),
    "known_gaps": ("ferc.gov refuses automated readers, so the year pages are read from the Internet Archive's captures "
                   "(capture date in each record); a year the archive has not captured is missing. Individuals named in "
                   "an action are not loaded. Disgorgement and restitution are not added to the amount."),
}

_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S)
_HREF = re.compile(r'<a\b[^>]*\bhref="([^"]+)"', re.S)
_DOCKET = re.compile(r"\b((?:IN|EL|ER|P|RM|EB)\d{0,2}[-‑]\d+[-‑]\d{3})\b")
_DATE = re.compile(r"\(([A-Z][a-z]{2,8})\.?\s+(\d{1,2}),\s+(\d{4})\)")
_CITATION = re.compile(r"\d{2,3}\s+FERC\s+¶\s+\d{2},\d{3}")
_SUBJECT_END = re.compile(r",?\s*(?:Docket Nos?\.|Prior Commission Activity|Order (?:Approving|Assessing|to Show)\b).*$",
                          re.S)
_PAREN = re.compile(r"\s*\([^)]*\)")
_PENALTY = re.compile(r"civil penalt(?:y|ies)\s+(?:of|in the amount of|in the sum of)\s+\$\s?(\d[\d,]*(?:\.\d+)?)", re.I)
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def parse_page(text: str) -> list[dict]:
    start = (text or "").find("<table")
    if start < 0:
        return []
    out = []
    for row in _ROW.findall(text[start:text.find("</table>", start)]):
        cells = _CELL.findall(row)
        if len(cells) < 2:
            continue
        link = _HREF.search(cells[0])
        out.append({"subject": _notices.text(cells[0]), "sanctions": _notices.text(cells[1]),
                    "order_url": link.group(1).strip() if link else None})
    return out


def subject_names(subject: str) -> list[str]:
    text = _PAREN.sub("", _SUBJECT_END.sub("", subject or "")).strip(" ,;")
    out = []
    for part in text.split(";"):
        out += [n for n in _notices.split_names(part.strip()) if n]
    return out


def order_date(subject: str) -> str | None:
    m = _DATE.search(subject or "")
    if not m or m.group(1)[:3].lower() not in _MONTHS:
        return None
    try:
        return date(int(m.group(3)), _MONTHS[m.group(1)[:3].lower()], int(m.group(2))).isoformat()
    except ValueError:
        return None


def penalty(sanctions: str) -> float | None:
    found = _PENALTY.findall(sanctions or "")
    if len(found) != 1:
        return None
    try:
        return float(found[0].replace(",", ""))
    except ValueError:
        return None


def item_id(row: dict) -> str:
    dockets = sorted(set(d.replace("‑", "-") for d in _DOCKET.findall(row["subject"])))
    when = order_date(row["subject"]) or ""
    return "|".join(dockets) + "@" + when if dockets else _records.native_id(row["subject"])


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    store = _routesb.Store(SOURCE_ID)
    done = set(store.state.get("years_read") or [])
    this_year = date.today().year
    years = [y for y in range(this_year, FIRST_YEAR - 1, -1) if y >= this_year - 1 or y not in done]
    log = []
    for n, year in enumerate(years):
        if n >= MAX_REQUESTS:
            log.append({"stopped": "request_cap"})
            break
        url = YEAR_URL.format(year=year)
        got = _routesb.wayback(url)
        if "error" in got:
            log.append({"year": year, "error": got["error"]})
            continue
        rows = parse_page(got["text"])
        log.append({"year": year, "rows": len(rows), "captured": got["captured"]})
        if not rows:
            continue
        done.add(year)
        for r in rows:
            r = keepable(r)
            if r is None:
                continue                    # nothing but individuals or public bodies: not kept
            r.update({"id": item_id(r), "year": year, "year_url": url, "archive_url": got["archive_url"],
                      "captured": got["captured"]})
            store.add(r)
    if not store.items:
        raise RuntimeError(f"FERC civil penalties: no year page could be read ({log[:3]})")
    store.state["years_read"] = sorted(done)
    store.state["last_log"] = log
    store.save()
    paths = {"items": store.dump(out / "items.json")}
    (out / "fetch_log.json").write_text(json.dumps(log, indent=1))
    paths["fetch_log"] = out / "fetch_log.json"
    return paths


def keepable(row: dict) -> dict | None:
    """The row as kept in the store, or None when it names no organisation. When it names an
    individual too, the subject is rewritten from the organisations (keeping docket, citation and
    date) and the sanctions text, which may name the individual, is dropped, so that no
    individual's name is kept."""
    names = subject_names(row["subject"])
    orgs = [n for n in names if _strictnames.org_reason(n) is None]
    if not orgs:
        return None
    if len(orgs) < len(names):
        subject = row["subject"]
        dockets = ", ".join(sorted(set(d.replace("‑", "-") for d in _DOCKET.findall(subject))))
        cite = _CITATION.search(subject)
        when = _DATE.search(subject)
        row = dict(row, sanctions="", persons_left_out=len(names) - len(orgs),
                   subject="; ".join(orgs) + " and others" + (f", Docket No. {dockets}" if dockets else "")
                   + (f", {cite.group(0)}" if cite else "") + (f" {when.group(0)}" if when else ""))
    return row


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def build(item: dict, stats: dict):
    subject = item.get("subject") or ""
    ps, left_out = _notices.parties([n for n in subject_names(subject) if n != "others"], "respondent", stats)
    left_out = left_out or item.get("persons_left_out") or 0
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    event = order_date(subject)
    if event is None:
        stats["bad_dates"] += 1
    cite = _CITATION.search(subject)
    title = subject[:cite.end()] if cite else subject
    amount = penalty(item.get("sanctions"))
    url = item.get("order_url") or ""
    official = url if url.startswith(("https://cms.ferc.gov/", "https://www.ferc.gov/", "https://elibrary.ferc.gov/")) \
        else item.get("year_url") or HOME_URL
    extra = {"dockets": sorted(set(d.replace("‑", "-") for d in _DOCKET.findall(subject))),
             "citation": cite.group(0) if cite else None, "year_page": item.get("year_url"),
             "archive_url": item.get("archive_url"), "archive_captured": item.get("captured"),
             "subjects_not_listed": left_out or None,
             "official_url_kind": "order_document" if official == url else "year_page"}
    rec = _notices.record(record_type="civil_penalty_action", agency=AGENCY, title=title,
                          summary=(item.get("sanctions") or "")[:500] or None, event_date=event,
                          amount_usd=amount, amount_kind="civil penalty" if amount is not None else None,
                          official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return item["id"], rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    items = _routesb.read_items(paths)
    if not items:
        raise RuntimeError("FERC civil penalties: no items to load")
    stats = _notices.new_stats(items_in_store=len(items))
    return _routesb.write_items(con, SOURCE, HOME_URL, Path(paths["items"]), items, build, stats, limit=limit,
                                when=_now())
