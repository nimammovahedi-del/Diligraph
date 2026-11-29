"""DOT aviation consumer protection enforcement orders (consent orders against airlines and
ticket agents).

www.transportation.gov refuses the build runners, so the list
``https://www.transportation.gov/airconsumer/enforcement-orders`` is read from the Internet
Archive's captures (``_routesb.wayback``, 4 s apart; page 0 and the next ``WAYBACK_PAGES - 1``
pages ``?page=N``, stopping at the first page the archive does not hold). The order rows read are kept
in a store between builds (``$DILIGRAPH_CACHE/dot_aviation_orders/``) so the history grows as the
archive captures more pages. regulations.gov (docket DOT-OST) was also checked: its documents
search under agency "DOT-OST" returned nothing.

Seen in the sample (capture of October 2026): a Drupal table, newest first, 10 rows a page, 68
pages. Each row: Title (a link, "KLM Royal Dutch Airlines - Order 2026-10-10", href
"/airconsumer/KLM-Order-2026-10-10") and Date (``<time datetime="2026-10-23T12:00:00Z">``). Many
rows are orders on complaints filed by members of the public ("Complaint of <person> v. United
Airlines, Inc. Order of Dismissal 2026-7-3"): those name a private complainant and dismiss the
complaint, so they are counted (``records_skipped["complaint_order"]``) and never stored.

What is stored
    One `record` per enforcement order "<carrier or agent> - Order <number>" (record_type
    ``consent_order``, agency ``DOT``): native_id the order number ("2026-10-10"); title as
    published; event_date the row date; official_url the order's page on transportation.gov;
    amount NULL (penalties are in the order text). The name before " - Order" is the respondent,
    tested as a register field with airline words added (AIRLINES, AIRWAYS, AVIATION, AIRLINE),
    so "Air France" passes and a person's name does not. extra_json: the archive URL and capture
    date of the list page.

Nothing is withdrawn (the archive shows a moving window).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urljoin

from . import _notices, _orgnames, _records, _routesb, _strictnames

SOURCE_ID = "dot_aviation_orders"
AGENCY = "DOT"
LIST_URL = "https://www.transportation.gov/airconsumer/enforcement-orders"
BASE = "https://www.transportation.gov/"
WAYBACK_PAGES = 15

STORE_ENV = _routesb.ENV_CACHE   # the store lives under $DILIGRAPH_CACHE/<SOURCE_ID>/

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "DOT aviation consumer protection enforcement orders",
    "publisher": "U.S. Department of Transportation, Office of Aviation Consumer Protection",
    "home_url": LIST_URL,
    "licence": "US federal government work (public domain)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Consent orders and other enforcement orders the Department of Transportation issued to airlines "
                      "and ticket agents under aviation consumer protection rules (refunds, delays, disability "
                      "access, advertising), one row per order with the carrier or agent named."),
    "known_gaps": ("transportation.gov refuses automated readers, so the list is read from the Internet Archive's "
                   "captures of it (capture date in each record); orders on pages the archive has not captured are "
                   "missing until it does. Orders dismissing complaints filed by members of the public are not "
                   "loaded. Penalty amounts are in the orders and are not loaded."),
}

_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S)
_LINK = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.S)
_TIME = re.compile(r'<time\b[^>]*\bdatetime="(\d{4}-\d{2}-\d{2})')
_ORDER = re.compile(r"^(?P<name>.+?)\s+[-–—]\s+(?:Consent\s+)?Order\s+(?P<num>\d{4}-\d{1,2}-\d{1,3})\b", re.I)
_NUMBER = re.compile(r"\b(\d{4}-\d{1,2}-\d{1,3})\b")
_COMPLAINT = re.compile(r"^\s*(?:Third[- ]Party\s+)?Complaints?\s+of\b", re.I)
AIR_WORDS = frozenset("AIRLINES AIRLINE AIRWAYS AVIATION AIR AIRLINK AIRTRAN JET".split())


def parse_page(text: str) -> list[dict]:
    start = (text or "").find("<tbody")
    if start < 0:
        return []
    end = text.find("</tbody>", start)
    out = []
    for row in _ROW.findall(text[start:end if end > 0 else None]):
        link = _LINK.search(row)
        if not link:
            continue
        when = _TIME.search(row)
        title = _notices.text(link.group(2))
        num = _NUMBER.search(title)
        href = link.group(1).strip()
        out.append({"id": num.group(1) if num else href, "title": title, "href": href,
                    "date": when.group(1) if when else None})
    return out


def respondent(title: str) -> str | None:
    if _COMPLAINT.match(title):
        return None
    m = _ORDER.match(title)
    return m.group("name").strip(" ,") if m else None


def is_carrier(name: str) -> bool:
    """An airline named without a legal form ("KLM Royal Dutch Airlines", "Azerbaijan Airlines")."""
    words = _strictnames.words(name)
    return (any(w in AIR_WORDS for w in words) and _orgnames.org_reason(name) == "no_organisation_word"
            and _strictnames.org_reason(name) not in ("government", "personal_capacity", "estate_or_trustee"))


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    store = _routesb.Store(SOURCE_ID)
    log = []
    for page in range(WAYBACK_PAGES):
        got = _routesb.wayback(LIST_URL + (f"?page={page}" if page else ""))
        if "error" in got:
            log.append({"page": page, "error": got["error"]})
            if page == 0 and not store.items:
                raise RuntimeError(f"DOT aviation orders: archive capture of the list: {got['error']}")
            break
        rows = parse_page(got["text"])
        log.append({"page": page, "rows": len(rows), "captured": got["captured"]})
        if not rows:
            break
        for r in rows:
            if not respondent(r["title"]):
                continue                   # complaint dismissals name private complainants: not kept
            r.update({"archive_url": got["archive_url"], "captured": got["captured"]})
            store.add(r)
    store.state["last_log"] = log
    store.save()
    paths = {"items": store.dump(out / "items.json")}
    (out / "fetch_log.json").write_text(json.dumps(log, indent=1))
    paths["fetch_log"] = out / "fetch_log.json"
    return paths


def _now() -> str:
    return _records.now()


def build(item: dict, stats: dict):
    title = _notices.text(item.get("title"))
    if _COMPLAINT.match(title):
        _notices.bump(stats["records_skipped"], "complaint_order")
        return None
    name = respondent(title)
    if not name:
        _notices.bump(stats["records_skipped"], "not_an_order_title")
        return None
    if is_carrier(name):
        ps = [{"role": "respondent", "name": name, "norm": _notices.name_key(name)}]
    else:
        ps, _left = _notices.parties([name], "respondent", stats, test="register")
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    num = _ORDER.match(title).group("num")
    if not item.get("date"):
        stats["bad_dates"] += 1
    extra = {"order_number": num, "archive_url": item.get("archive_url"), "archive_captured": item.get("captured"),
             "official_url_kind": "order_page"}
    rec = _notices.record(record_type="consent_order", agency=AGENCY, title=title, event_date=item.get("date"),
                          official_url=urljoin(BASE, item.get("href") or ""), name_as_written=name, extra_json=extra)
    return num, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    items = _routesb.read_items(paths)
    if not items:
        raise RuntimeError("DOT aviation orders: no items to load")
    stats = _notices.new_stats(items_in_store=len(items))
    return _routesb.write_items(con, SOURCE, LIST_URL, Path(paths["items"]), items, build, stats, limit=limit,
                                when=_now())
