"""Shared helpers of the "routes-b" collectors (sources that refuse the build runners on their
main sites and are read through an alternate route found in the 2026-11-29 route check).

- ``Store``: items kept between builds under ``$DILIGRAPH_CACHE/<source_id>/`` (``kept.jsonl``
  keyed by item id, plus ``state.json``). Without the env var the store lives only for the run.
- ``wayback``: one polite read of the Internet Archive's raw capture of an official page
  (``https://web.archive.org/web/2026id_/<url>``: the capture nearest to 2026, original bytes, no
  banner). At least ``WAYBACK_DELAY`` seconds between two reads; gzip bodies (Wayback replays the
  original Content-Encoding) are unpacked. Returns the text plus the archive URL and capture date,
  which collectors keep in extra_json: the official URL of a record is always the agency's own.
- ``fr_fetch``: Federal Register API search pages (``/api/v1/documents.json``) for one agency
  and term, all pages up to the API's 2,000-result window (each search used here matches fewer).
- ``rss_items``: the <item> elements of an RSS 2.0 feed as dicts (regular expressions, so a
  feed cut short or with a stray entity still yields the items before the fault).
- ``headline_parties``: organisations a press headline names as the settling, sued or ordered
  party (``doj_press.title_orgs`` finds the names; the role test here is for headlines whose
  subject is the agency or attorney general: "Attorney General X Secures $5M from Acme Inc.").
- ``write_items``: the shared load loop (``_notices.write_records``) over built items.
"""
from __future__ import annotations

import gzip
import html
import json
import os
import re
import time
import zlib
from pathlib import Path
from urllib.parse import urlencode

from .. import http
from ..normalize import name_key
from . import _notices

ENV_CACHE = "DILIGRAPH_CACHE"
WAYBACK_PREFIX = "https://web.archive.org/web/2026id_/"
WAYBACK_DELAY = 4.0
FR_API = "https://www.federalregister.gov/api/v1/documents.json"

_last_wayback = [0.0]


# ---------------------------------------------------------------- store

class Store:
    """Items kept between builds, keyed by ``item["id"]``."""

    def __init__(self, source_id: str):
        root = os.environ.get(ENV_CACHE, "").strip()
        self.dir = Path(root) / source_id if root else None
        self.items: dict[str, dict] = {}
        self.state: dict = {}
        if self.dir:
            try:
                with open(self.dir / "kept.jsonl", encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            item = json.loads(line)
                            self.items[str(item["id"])] = item
                        except (ValueError, KeyError, TypeError):
                            continue
            except OSError:
                pass
            try:
                state = json.loads((self.dir / "state.json").read_text())
                self.state = state if isinstance(state, dict) else {}
            except (OSError, ValueError):
                self.state = {}
        self.before = len(self.items)

    def add(self, item: dict, *, keep_first: tuple[str, ...] = ()) -> None:
        """Add or refresh an item; fields named in ``keep_first`` keep their first value."""
        key = str(item["id"])
        old = self.items.get(key)
        if old:
            for f in keep_first:
                if old.get(f):
                    item[f] = old[f]
        self.items[key] = item

    def save(self) -> None:
        if not self.dir:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "kept.jsonl.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            for item in self.items.values():
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        tmp.replace(self.dir / "kept.jsonl")
        (self.dir / "state.json").write_text(json.dumps(self.state))

    def dump(self, path: Path) -> Path:
        path.write_text(json.dumps({"items": list(self.items.values())}, ensure_ascii=False), encoding="utf-8")
        return path


def read_items(paths: dict, key: str = "items") -> list[dict]:
    p = paths.get(key)
    if not p or not Path(p).exists():
        return []
    doc = json.loads(Path(p).read_text(encoding="utf-8"))
    return [i for i in (doc.get("items") or []) if isinstance(i, dict)]


# ---------------------------------------------------------------- bodies

def decode(body: bytes) -> str:
    """Text of a response body; gzip (whole or cut short) is unpacked first."""
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError, zlib.error):
            body = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body)
    return body.decode("utf-8", "replace")


_WB_TS = re.compile(r"web\.archive\.org/web/(\d{8,14})")


def wayback(url: str, *, timeout: float = 90) -> dict:
    """{"text", "archive_url", "captured" (YYYY-MM-DD)} or {"error"} for an official ``url``."""
    wait = WAYBACK_DELAY - (time.monotonic() - _last_wayback[0])
    if _last_wayback[0] and wait > 0:
        time.sleep(wait)
    _last_wayback[0] = time.monotonic()
    resp = http.fetch(WAYBACK_PREFIX + url, timeout=timeout, retries=1)
    if resp.status != 200:
        return {"error": f"HTTP {resp.status or 'no answer'}"}
    m = _WB_TS.search(resp.url or "")
    ts = m.group(1) if m else None
    return {"text": decode(resp.body), "archive_url": (resp.url or WAYBACK_PREFIX + url).replace("id_/", "/", 1),
            "captured": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}" if ts else None}


# ---------------------------------------------------------------- Federal Register

def fr_url(agency_slug: str, term: str, page: int, *, doc_type: str | None = None, per_page: int = 100) -> str:
    query = [("conditions[agencies][]", agency_slug), ("conditions[term]", term)]
    if doc_type:
        query.append(("conditions[type][]", doc_type))
    query += [("order", "newest"), ("page", str(page)), ("per_page", str(per_page))]
    return FR_API + "?" + urlencode(query)


def fr_fetch(out: Path, agency_slug: str, term: str, *, doc_type: str | None = None, per_page: int = 100,
             max_pages: int = 20) -> dict[str, Path]:
    """Every result page of one search (``page_NNN.json``) and ``fetch_log``. Page 1 failing
    raises; a later failure ends the run marked incomplete."""
    out.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    log = {"complete": True, "pages": 0, "count": None, "urls": []}
    page, last = 1, 1
    while page <= min(last, max_pages):
        url = fr_url(agency_slug, term, page, doc_type=doc_type, per_page=per_page)
        resp = http.fetch(url, timeout=60, headers={"Accept": "application/json"})
        problem = None if resp.status == 200 else f"HTTP {resp.status or 'no answer'}"
        doc = None
        if not problem:
            try:
                doc = json.loads(resp.body.decode("utf-8"))
                if not isinstance(doc, dict):
                    problem = "not a JSON object"
            except (UnicodeDecodeError, ValueError):
                problem = "not JSON"
        if problem:
            if page == 1:
                raise RuntimeError(f"Federal Register search {agency_slug} / {term}: {problem}")
            log.update({"complete": False, "problem": f"page {page}: {problem}"})
            break
        path = out / f"page_{page:03d}.json"
        path.write_bytes(resp.body)
        paths[f"page_{page:03d}"] = path
        log["urls"].append(url)
        log["pages"] += 1
        if page == 1:
            log["count"] = doc.get("count")
            last = int(doc.get("total_pages") or 1)
        if not doc.get("results"):
            break
        page += 1
    if last > max_pages:
        log["complete"] = False
        log["problem"] = f"capped at {max_pages} pages of {last}"
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1))
    paths["fetch_log"] = log_path
    return paths


def fr_results(paths: dict) -> tuple[list[dict], dict]:
    """(results of every page, fetch log)."""
    log = {}
    if paths.get("fetch_log") and Path(paths["fetch_log"]).exists():
        log = json.loads(Path(paths["fetch_log"]).read_text())
    out = []
    for key in sorted(k for k in paths if k.startswith("page_")):
        doc = json.loads(Path(paths[key]).read_text(encoding="utf-8"))
        out += [r for r in doc.get("results") or [] if isinstance(r, dict)]
    return out, log


# ---------------------------------------------------------------- RSS

_ITEM = re.compile(r"<item\b[^>]*>(.*?)</item>", re.S | re.I)
_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)


def _tag(block: str, name: str) -> str | None:
    m = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", block, re.S | re.I)
    if not m:
        return None
    value = _CDATA.sub(lambda c: c.group(1), m.group(1))
    return html.unescape(value).strip()


def rss_items(text: str) -> list[dict]:
    """[{title, link, guid, pubDate, description, categories}] in feed order."""
    out = []
    for block in _ITEM.findall(text or ""):
        cats = [html.unescape(_CDATA.sub(lambda c: c.group(1), c)).strip()
                for c in re.findall(r"<category\b[^>]*>(.*?)</category>", block, re.S | re.I)]
        out.append({"title": _notices.text(_tag(block, "title")), "link": (_tag(block, "link") or "").strip(),
                    "guid": (_tag(block, "guid") or "").strip(), "pubDate": _tag(block, "pubDate"),
                    "description": _notices.text(_tag(block, "description")), "categories": cats})
    return out


def channel_date(text: str) -> str | None:
    """The feed's lastBuildDate (else pubDate) as YYYY-MM-DD."""
    head = (text or "").split("<item", 1)[0]
    return rfc822_date(_tag(head, "lastBuildDate") or _tag(head, "pubDate"))


_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def rfc822_date(value: str | None) -> str | None:
    """"Sun, 29 Nov 2026 21:25:11 GMT" (or an ISO date) -> "2026-11-29"."""
    value = (value or "").strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    if m:
        return "-".join(m.groups())
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?\s+(\d{4})", value)
    if m and m.group(2).lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    return None


def long_date(value: str | None) -> str | None:
    """"October 8, 2026" / "Nov 23 2026" -> "2026-10-08"."""
    m = re.search(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", value or "")
    if m and m.group(1).lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    return rfc822_date(value)


# ---------------------------------------------------------------- headlines

# Words just before a name that make it the party acted against ("... Against Acme Inc.").
_CUE_BEFORE = re.compile(r"\b(?:against|sues|sued|suing|charges|charged|indicts|stops|halts|bans|blocks|shuts\s+down|"
                         r"fines|fined|penalizes|cites|orders|ordered|v\.?|vs\.?|versus)\s+(?:the\s+)?$", re.I)
# "... from Acme Inc." only after a recovery verb, "... with Acme Inc." only after a settlement word.
_FROM = re.compile(r"\b(?:secures?|secured|recovers?|recovered|wins?|won|obtains?|obtained|collects?|"
                   r"collected|million|billion|\$[\d.,]+[kmb]?)\b.*\bfrom\s+(?:the\s+)?$", re.I)
_WITH = re.compile(r"\b(?:settlements?|settles?|settled|agreements?|resolution|resolves?|resolved|deal|"
                   r"consent\s+decree|assurance)\b.*\bwith\s+(?:the\s+)?$", re.I)
_LEAD_SUBJECT = re.compile(r"^\s*(?:the\s+)?$", re.I)


def headline_parties(title: str, stats: dict | None = None) -> list[str]:
    """Names of organisations a headline names as the party settled with, sued, charged or
    ordered; every other organisation in it (an employer, a partner) is left out."""
    from . import doj_press   # a collector module: imported here, not at load time of this helper

    title = (title or "").replace("­", "")
    found = []
    for org in doj_press.title_orgs(title, stats):
        at = title.find(org["name"])
        before = title[:at] if at >= 0 else ""
        if org["why"] == "headline_subject" and _LEAD_SUBJECT.match(before):
            found.append(org["name"])                 # "Acme Inc. to Pay $5 Million ..."
        elif _CUE_BEFORE.search(before) or _FROM.search(before) or _WITH.search(before):
            found.append(org["name"])
        elif stats is not None:
            _notices.bump(stats.setdefault("names_not_party", {}), org["why"])
    out, seen = [], set()
    for n in found:
        k = name_key(n)
        if k and k not in seen:
            seen.add(k)
            out.append(n)
    return out


# ---------------------------------------------------------------- load

def write_items(con, source: dict, capture_url: str, capture_path: Path, items, build, stats: dict, *,
                limit: int | None = None, when: str) -> dict:
    """``build(item, stats)`` -> (native_id, record, parties) or None, through ``_notices``."""
    return _notices.write_records(con, source, capture_url, capture_path, (build(i, stats) for i in items), stats,
                                  limit=limit, withdraw=False, when=when)
