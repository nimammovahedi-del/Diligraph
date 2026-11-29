"""FCC enforcement documents (notices of apparent liability, forfeiture orders, consent decrees,
citations) that name a company.

www.fcc.gov refuses the build runners, so two other routes are read, and what they give is kept
in a store between builds (``_routesb.Store``, ``$DILIGRAPH_CACHE/fcc_enforcement/``) so that the
history grows build by build:

1. The FCC's own EDOCS RSS feeds on api2.fcc.gov (``FEEDS``): Enforcement Bureau releases,
   notices of apparent liability, and orders of every bureau (only orders whose title or
   description reads as enforcement are kept, ``_ENFORCEMENT``). Seen in the samples: a few
   ``<item>``s each ("recent releases"), with ``title`` ("In the Matter of TeleTarget LLC dba
   Investorfuel"), ``description``, ``link`` ``https://www.fcc.gov/edoc/<id>`` and ``guid`` the
   id; no item date, so event_date is the feed's ``lastBuildDate`` on the build that first saw
   the item (``date_kind`` 'first_seen_in_feed', within a day or so of release).
2. The Internet Archive's capture of the Enforcement Bureau's orders list
   (``https://www.fcc.gov/enforcement/orders``, 25 documents a page, newest first, ``?page=N``):
   per document ``edoc__release-dt`` ("October 8, 2026"), ``edoc__doctype`` ("NAL", "Order",
   "Notice of Violation", "Citation", "Consent Decree") and a headline linking to
   ``/document/<slug>``. Page 0 and the next ``WAYBACK_PAGES - 1`` pages are asked each build,
   4 s apart (``_routesb.wayback``); a page the archive does not hold ends the run. The
   archive URL and capture date go into extra_json.

The EDOCS search API (``api-prod.fcc.gov/.../edocspublic/documents``) answered 500 to the
parameters tried in the route check (parameter names were guessed), so it is not used.

What is stored
    One `record` per document whose headline names an organisation as its subject: "In the
    Matter of <names>" (", Licensee of Station ..." and the like cut off; names split with
    ``_notices.split_names``), "<name>; <City>, <State>" (one party), the name after "Fines",
    "Cites", "Against", "Settles With" and the like, else the organisation ``doj_press.title_orgs`` finds as the subject
    ("EB Fines Fikaxo Technology Inc. $25,000 ..."). Every name must pass
    ``_strictnames.org_reason``; individuals (amateur and pirate radio operators, often) are
    never stored. Party role ``respondent``. record_type from the document type
    (``notice_of_apparent_liability``, ``forfeiture_order``, ``consent_decree``, ``citation``,
    ``notice_of_violation``, ``enforcement_order``, else ``enforcement_document``); agency
    ``FCC``; official_url the FCC's own document page; amount NULL. A feed item and an archived
    list entry with the same headline within 14 days are one document (the list entry is kept).

Nothing is withdrawn: both routes show a moving window.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..normalize import name_key
from . import _notices, _records, _routesb, _strictnames

SOURCE_ID = "fcc_enforcement"
AGENCY = "FCC"
EDOCS_RSS = "https://api2.fcc.gov/api/exp/v1.0.0/edocspublic/rss"
FEEDS = {"eb": f"{EDOCS_RSS}/bureaus/EB", "nal": f"{EDOCS_RSS}/docTypes/NAL", "order": f"{EDOCS_RSS}/docTypes/Order"}
ORDERS_URL = "https://www.fcc.gov/enforcement/orders"
WAYBACK_PAGES = 12

STORE_ENV = _routesb.ENV_CACHE   # the store lives under $DILIGRAPH_CACHE/<SOURCE_ID>/

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FCC enforcement documents naming a company",
    "publisher": "Federal Communications Commission",
    "home_url": ORDERS_URL,
    "licence": "US federal government work (public domain)",
    "access": "rss",
    "refresh_cadence": "daily",
    "coverage_note": ("Notices of apparent liability (proposed fines), forfeiture orders, consent decrees, citations and "
                      "other Enforcement Bureau documents whose headline names a company, collected since late 2026 "
                      "from the FCC's EDOCS feeds and from archived copies of its enforcement orders list. A notice "
                      "of apparent liability proposes a fine; it is not a final finding."),
    "known_gaps": ("www.fcc.gov refuses automated readers, so the list is read from the FCC's EDOCS RSS feeds (recent "
                   "releases only, collected build by build) and from the Internet Archive's captures of the orders "
                   "list (dated in extra_json); older documents the archive does not hold are missing. Feed items "
                   "carry no date: their date is the day the feed first listed them. Companies named only in the "
                   "document text, or without a legal-form word in the headline, are missed; individuals are never "
                   "loaded. Amounts are not loaded."),
}

_ENFORCEMENT = re.compile(r"forfeiture|consent decree|apparent liability|\bNAL\b|penalt|\bfine[sd]?\b|admonish|"
                          r"citation|enforcement bureau|\bEB\b|notice of violation|cease and desist|robocall", re.I)
_MATTER = re.compile(r"^\s*In the Matters? of\s+(?:the\s+)?", re.I)
_CUT = re.compile(r",?\s+(?:Licensee|Licensees|Permittee|Permittees|Applicant|Applicants|Owner|Operator|Former Licensee|"
                  r"Holder|Registrant|Petitioner)\b.*$|,?\s+(?:File|Acct|Account|FRN|EB File|NAL/Acct)\.?\s+No\b.*$|"
                  r"\s+Application for\b.*$", re.I)
_ET_AL = re.compile(r",?\s*\bet\.?\s*al\.?(?=\s|,|$)", re.I)
DOC_TYPES = {"NAL": "notice_of_apparent_liability", "NOTICE OF APPARENT LIABILITY": "notice_of_apparent_liability",
             "FORFEITURE ORDER": "forfeiture_order", "CONSENT DECREE": "consent_decree", "CITATION": "citation",
             "NOTICE OF VIOLATION": "notice_of_violation", "ORDER": "enforcement_order",
             "ORDER ON REVIEW": "enforcement_order", "MEMORANDUM OPINION AND ORDER": "enforcement_order"}


# ---------------------------------------------------------------- parsing

_ARTICLE = re.compile(r"<article\b[^>]*\bedoc\b[^>]*>(.*?)</article>", re.S)
_RELEASE = re.compile(r'class="edoc__release-dt"[^>]*>(.*?)</div>', re.S)
_DOCTYPE = re.compile(r'class="edoc__doctype"[^>]*>.*?class="field__item"[^>]*>(.*?)</div>', re.S)
_HEADLINE = re.compile(r'class="headline-title"[^>]*>\s*<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.S)


def parse_orders_page(text: str) -> list[dict]:
    """Documents on one orders-list page: {id, title, date, doctype, url}."""
    out = []
    for block in _ARTICLE.findall(text or ""):
        head = _HEADLINE.search(block)
        if not head:
            continue
        href = head.group(1).strip()
        url = urljoin("https://www.fcc.gov/", href)
        when = _RELEASE.search(block)
        kind = _DOCTYPE.search(block)
        out.append({"id": "doc:" + href.rstrip("/").rsplit("/", 1)[-1], "title": _notices.text(head.group(2)),
                    "date": _routesb.long_date(_notices.text(when.group(1))) if when else None,
                    "date_kind": "release", "doctype": _notices.text(kind.group(1)) if kind else None,
                    "url": url, "via": "orders_list_archive"})
    return out


def feed_entries(feed: str, text: str) -> list[dict]:
    seen_on = _routesb.channel_date(text)
    out = []
    for it in _routesb.rss_items(text):
        guid = it["guid"] or it["link"].rstrip("/").rsplit("/", 1)[-1]
        if not guid:
            continue
        if feed == "order" and not (_ENFORCEMENT.search(it["title"]) or _ENFORCEMENT.search(it["description"])):
            continue
        out.append({"id": "edoc:" + guid, "title": it["title"], "description": it["description"][:500],
                    "date": seen_on, "date_kind": "first_seen_in_feed", "doctype": "NAL" if feed == "nal" else None,
                    "url": it["link"] or f"https://www.fcc.gov/edoc/{guid}", "via": f"edocs_rss_{feed}"})
    return out


_PLACE_FORM = re.compile(r"^(?P<name>[^;]{2,200});\s*[A-Z][A-Za-z .'-]+,\s*[A-Z][A-Za-z .]+$")
_SUBJECT = re.compile(r"\b(?:Fines|Fined|Cites|Admonishes|Warns|Settles With|Settlement With|Consent Decree With|"
                      r"Against)\s+(?P<name>.+?)(?=\s+(?:\$|for|on|over|in|to|after|regarding)\b|\s*$)")


def headline_names(title: str) -> list[str]:
    """Names a headline gives as the document's subject (see the module text)."""
    title = title or ""
    m = _MATTER.match(title)
    if m:
        text = _ET_AL.sub("", _CUT.sub("", title[m.end():])).strip(" ,;")
        return [n for n in _notices.split_names(text) if n]
    m = _PLACE_FORM.match(title)
    if m:                                  # "1745 Realty NY LLC; Brooklyn, New York": one party
        return [m.group("name").strip(" ,")]
    text = _CUT.sub("", title).strip(" ,;")
    m = _SUBJECT.search(text)
    if m and _strictnames.org_reason(m.group("name")) is None:
        return [m.group("name").strip(" ,")]
    from . import doj_press   # a collector module: imported here
    return [o["name"] for o in doj_press.title_orgs(text) if o["role"] == "defendant"]


def worth_keeping(item: dict) -> bool:
    """Only items whose headline names an organisation go into the store (no person's name is kept)."""
    return any(_strictnames.org_reason(n) is None for n in headline_names(item.get("title") or ""))


def doc_kind(item: dict) -> str:
    kind = (item.get("doctype") or "").strip().upper()
    if kind in DOC_TYPES:
        return DOC_TYPES[kind]
    words = f"{item.get('title') or ''} {item.get('description') or ''}".lower()
    for needle, value in (("apparent liability", "notice_of_apparent_liability"), ("forfeiture order", "forfeiture_order"),
                          ("consent decree", "consent_decree"), ("citation", "citation"),
                          ("notice of violation", "notice_of_violation")):
        if needle in words:
            return value
    return "enforcement_document"


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    store = _routesb.Store(SOURCE_ID)
    log = {"feeds": {}, "wayback": []}
    paths: dict[str, Path] = {}
    for feed, url in FEEDS.items():
        resp = http.fetch(url, timeout=60, headers={"Accept": "application/rss+xml, application/xml"})
        if resp.status != 200:
            log["feeds"][feed] = f"HTTP {resp.status or 'no answer'}"
            continue
        text = _routesb.decode(resp.body)
        (out / f"feed_{feed}.xml").write_text(text, encoding="utf-8")
        paths[f"feed_{feed}"] = out / f"feed_{feed}.xml"
        entries = feed_entries(feed, text)
        for e in entries:
            if worth_keeping(e):
                store.add(e, keep_first=("date",))
        log["feeds"][feed] = len(entries)
    for page in range(WAYBACK_PAGES):
        got = _routesb.wayback(ORDERS_URL + (f"?page={page}" if page else ""))
        if "error" in got:
            log["wayback"].append({"page": page, "error": got["error"]})
            break
        items = parse_orders_page(got["text"])
        log["wayback"].append({"page": page, "items": len(items), "captured": got["captured"]})
        if not items:
            break
        for it in items:
            if not worth_keeping(it):
                continue
            it.update({"archive_url": got["archive_url"], "captured": got["captured"]})
            store.add(it)
    if not store.items:
        raise RuntimeError(f"FCC enforcement: no feed and no archived list answered ({log})")
    store.state["last_log"] = log
    store.save()
    paths["items"] = store.dump(out / "items.json")
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1))
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _days(a: str | None, b: str | None) -> int | None:
    try:
        return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)
    except (TypeError, ValueError):
        return None


def merge(items: list[dict]) -> tuple[list[dict], int]:
    """Drop a feed item when an archived list entry has the same headline within 14 days."""
    listed: dict[str, list[dict]] = {}
    for it in items:
        if it.get("via") == "orders_list_archive":
            listed.setdefault(name_key(it.get("title") or ""), []).append(it)
    out, dropped = [], 0
    for it in items:
        if it.get("via") != "orders_list_archive":
            twins = listed.get(name_key(it.get("title") or ""), [])
            twin = next((t for t in twins if (_days(t.get("date"), it.get("date")) or 99) <= 14), None)
            if twin is not None:
                twin.setdefault("edoc_url", it.get("url"))
                dropped += 1
                continue
        out.append(it)
    return out, dropped


def build(item: dict, stats: dict):
    title = _notices.text(item.get("title"))
    ps, left_out = _notices.parties(headline_names(title), "respondent", stats)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    url = item.get("url") or ""
    if not url.startswith("https://www.fcc.gov/"):
        _notices.bump(stats["records_skipped"], "no_fcc_url")
        return None
    if item.get("date") is None:
        stats["bad_dates"] += 1
    if left_out and _MATTER.match(title):
        title = _MATTER.match(title).group(0) + "; ".join(p["name"] for p in ps) + " and others"
    extra = {"document_type": item.get("doctype"), "date_kind": item.get("date_kind"), "via": item.get("via"),
             "edoc_url": item.get("edoc_url"), "archive_url": item.get("archive_url"),
             "archive_captured": item.get("captured"), "feed_description": item.get("description"),
             "respondents_not_listed": left_out or None, "official_url_kind": "fcc_document_page"}
    rec = _notices.record(record_type=doc_kind(item), agency=AGENCY, title=title, event_date=item.get("date"),
                          official_url=url, name_as_written=ps[0]["name"], extra_json=extra)
    return item["id"], rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    items = _routesb.read_items(paths)
    if not items:
        raise RuntimeError("FCC enforcement: no items to load")
    items, merged = merge(items)
    stats = _notices.new_stats(items_in_store=len(items) + merged, feed_items_merged=merged)
    return _routesb.write_items(con, SOURCE, ORDERS_URL, Path(paths["items"]), items, build, stats,
                                limit=limit, when=_now())
