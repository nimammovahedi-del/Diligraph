"""State attorneys general press releases that name a company settled with or sued: California,
Pennsylvania, Ohio, New York, Washington and Texas.

Sources (each answered the build runners; read directly, one request each a build):
    CA  ``https://oag.ca.gov/news/feed`` (RSS, 10 newest, description = release text)
    PA  ``https://www.attorneygeneral.gov/feed/`` (RSS, 10 newest)
    OH  ``https://www.ohioattorneygeneral.gov/Media/News-Releases`` (``<div class="ohio-news">``: h2
        link, ``news-summary``, ``news-date`` m/d/Y; 10 a page)
    NY  ``https://ag.ny.gov/press-releases?keys=settlement`` (``views-row``: ``<time datetime>``, title
        link; no summary)
    WA  ``https://www.atg.wa.gov/news/news-releases`` (``views-row``: time, title link, field-summary)
    TX  ``https://www.texasattorneygeneral.gov/news/releases`` (h4 link with soft hyphens, ``<p>``
        summary, ``<p class="meta">`` "October 23, 2026 | Press Release")
The listings hold only the newest releases, so what was kept is stored between builds
(``$DILIGRAPH_CACHE/state_ag_press/``), keyed by release URL.

Which releases are kept
    Only a release whose headline matches a settlement or suit pattern and names the company:
    "settlement/agreement with X", "sues X", "lawsuit/suit/judgment/complaint against X", "X to pay",
    "X agrees", "holding X accountable". When the headline has such a cue but no name ("Secures $36 Million Settlement
    Holding Healthcare Provider Accountable"), the same patterns are tried on the first sentences
    of the summary ("... a settlement with Acima Digital and its parent company, Acima Holdings").
    X is a run of capitalised words (with "&", "of", legal forms after a comma); a generic noun
    ("Company", "Provider") followed by a name is dropped ("Big Pharma Company Gilead" -> "Gilead"),
    and a run that ends in one is not used ("Rent-to-Own Company"). Every name must pass
    ``_strictnames.org_reason``, or else not look like a person under ``_dolapi.person_reason`` (the
    person filter of the employer collectors: two or three plain words are treated as a person) and
    not be a public body. When unsure, nothing is kept. The matcher decides which companies are known.

What is stored
    Store and database hold only kept releases, and for each only: state, headline, URL, date, the
    company names and the amount stated in the headline; never the release text. When a candidate
    in the headline was left out as a possible person ("Sues OpenAI and CEO Sam Altman"), the
    headline is replaced by "<ST> Attorney General action naming <companies> and others".
    `record` (record_type ``state_ag_action``, agency "<ST> AG"): native_id 20 hex of the URL,
    title the headline, event_date the release date, official_url the release on the state's site,
    amount NULL (an amount in a headline is often a multistate total: kept as extra_json
    ``amount_stated``). Parties: role ``defendant`` (settled with or sued).

Nothing is withdrawn (listings roll over).
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..normalize import name_key
from . import _dolapi, _notices, _records, _routesb, _strictnames

SOURCE_ID = "state_ag_press"
STORE_ENV = _routesb.ENV_CACHE   # the store lives under $DILIGRAPH_CACHE/<SOURCE_ID>/

STATES = {
    "CA": ("rss", "https://oag.ca.gov/news/feed"),
    "PA": ("rss", "https://www.attorneygeneral.gov/feed/"),
    "OH": ("oh", "https://www.ohioattorneygeneral.gov/Media/News-Releases"),
    "NY": ("ny", "https://ag.ny.gov/press-releases?keys=settlement"),
    "WA": ("wa", "https://www.atg.wa.gov/news/news-releases"),
    "TX": ("tx", "https://www.texasattorneygeneral.gov/news/releases"),
}
STATE_NAMES = {"CA": "California", "PA": "Pennsylvania", "OH": "Ohio", "NY": "New York", "WA": "Washington",
               "TX": "Texas"}

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "State attorneys general settlements and suits against companies (press releases)",
    "publisher": "Offices of the Attorneys General of California, Pennsylvania, Ohio, New York, Washington and Texas",
    "home_url": STATES["CA"][1],
    "licence": "Public records of the states (no licence stated)",
    "access": "html",
    "refresh_cadence": "daily",
    "coverage_note": ("Press releases of six state attorneys general that announce a settlement with, or a suit or "
                      "judgment against, a named company, read from each office's newest releases and kept between "
                      "builds; one row per release, with the companies the headline names."),
    "known_gaps": ("Only releases whose headline (or, for an unnamed party, its first sentences) names the company in "
                   "a settlement or suit pattern; companies named by description only, individuals and public bodies "
                   "are not loaded. Starts with the releases listed when the collector was first run; amounts are "
                   "as stated in the headline and often multistate totals."),
}

# ---------------------------------------------------------------- listings


def _iso(y, m, d) -> str | None:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except (TypeError, ValueError):
        return None


def parse_listing(kind: str, text: str, base: str) -> list[dict]:
    """[{title, url, date, summary}] in page order."""
    text = text or ""
    out = []
    if kind == "rss":
        for it in _routesb.rss_items(text):
            out.append({"title": it["title"], "url": it["link"], "date": _routesb.rfc822_date(it["pubDate"]),
                        "summary": it["description"]})
    elif kind == "oh":
        for block in re.findall(r'<div class="ohio-news">(.*?)(?=<div class="ohio-news">|</main>|$)', text, re.S):
            a = re.search(r'<h2\b[^>]*>\s*<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not a:
                continue
            s = re.search(r'<div class="news-summary">(.*?)</div>', block, re.S)
            d = re.search(r'<div class="news-date">\s*(\d{1,2})/(\d{1,2})/(\d{4})', block)
            out.append({"title": _notices.text(a.group(2)), "url": urljoin(base, a.group(1).strip()),
                        "date": _iso(d.group(3), d.group(1), d.group(2)) if d else None,
                        "summary": _notices.text(s.group(1)) if s else ""})
    elif kind in ("ny", "wa"):
        for block in re.split(r'<div class="views-row">', text)[1:]:
            t = re.search(r'<time datetime="(\d{4})-(\d{2})-(\d{2})', block)
            a = re.search(r'views-field-title.*?<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not a:
                continue
            s = re.search(r'views-field-field-summary"><div class="field-content">(.*?)</div>', block, re.S)
            out.append({"title": _notices.text(a.group(2)), "url": urljoin(base, a.group(1).strip()),
                        "date": _iso(*t.groups()) if t else None, "summary": _notices.text(s.group(1)) if s else ""})
    elif kind == "tx":
        for block in re.findall(r"<h4\b[^>]*>\s*<a\b.*?(?=<h4\b|$)", text, re.S):
            a = re.search(r'<a\b[^>]*href="(/news/releases/[^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not a:
                continue
            s = re.search(r'<p class="m-b-0">(.*?)</p>', block, re.S)
            d = re.search(r'<p class="meta[^"]*">\s*([A-Z][a-z]+)\s+(\d{1,2}),\s+(\d{4})', block)
            out.append({"title": _notices.text(a.group(2)), "url": urljoin(base, a.group(1).strip()),
                        "date": _routesb.long_date(" ".join(d.groups())) if d else None,
                        "summary": _notices.text(s.group(1)) if s else ""})
    return [o for o in out if o["title"] and o["url"].startswith("https://")]


# ---------------------------------------------------------------- names

_W = r"(?:[A-Z0-9][\w.'’&-]*|&)"                        # a capitalised word (or "&")
_NAME = (rf"{_W}(?:(?:\s+(?:of|de|the|and|&)\s+|\s+){_W})*"
         r"(?:,?\s+(?:Inc\.?|LLC|L\.L\.C\.|LLP|L\.P\.|Corp\.?|Co\.|Ltd\.?|N\.A\.|PLC))?")
_STOPWORDS = {"For", "To", "Over", "In", "On", "At", "After", "From", "With", "By", "As", "Who", "That", "Which",
              "Its", "Their", "His", "Her", "Following", "Amid", "Against", "And", "Of", "The", "Into", "About",
              "Nation’s", "Nation's", "State’s", "State's", "Multistate", "Settlement", "Lawsuit", "Suit",
              "Judgment", "Agreement", "Attorney", "General", "AG", "Two", "Three", "Four", "Five", "Several",
              "Largest", "Biggest", "Major", "Former", "Notorious", "Alleged", "Unlicensed"}
_GENERIC = {"Company", "Companies", "Firm", "Firms", "Provider", "Providers", "Retailer", "Retailers", "Lender",
            "Lenders", "Landlord", "Landlords", "Distributor", "Distributors", "Operator", "Operators",
            "Manufacturer", "Manufacturers", "Maker", "Makers", "Giant", "Platform", "App", "Chain", "Business",
            "Businesses", "Dealer", "Dealers", "Scammers", "Owner", "Owners", "CEO", "Executive", "Founder",
            "Contractor", "Contractors", "Developer", "Clinic", "Shop", "Shops", "Stores", "Pharma"}
_LEGAL = re.compile(r"(?:Inc\.?|LLC|L\.L\.C\.|LLP|L\.P\.|Corp\.?|Corporation|Co\.|Ltd\.?|N\.A\.|PLC)$")
_PATTERNS = [   # the cue words in any case, the name capitalised
    re.compile(rf"\b(?i:settlements?|agreements?|settles|settled|deal|resolution)\s+(?i:with)\s+({_NAME})"),
    re.compile(rf"\b(?i:sues|sued|suing|(?:law)?suit\s+against|judgment\s+against|complaint\s+against|"
               rf"action\s+against|charges\s+against)\s+({_NAME})"),
    re.compile(rf"\b(?i:holding|holds)\s+({_NAME})(?:\s*\([^)]*\))?\s+(?i:accountable)"),
    re.compile(rf"(?:^|[.;:—–]\s+|\b(?i:company|firm|provider|retailer|lender)\s+)({_NAME})(?:\s*\([^)]*\))?,?\s+"
               rf"(?i:to\s+pay|will\s+pay|agreed\s+to\s+pay|agrees?\b|must\s+pay|pays\b)"),
]
_SPLIT = re.compile(r"\s+and\s+|,\s+(?!(?:Inc|LLC|L\.L\.C|LLP|L\.P|Corp|Co\.|Ltd|N\.A|PLC)\b)")
_CUE = re.compile(r"\b(?:settle|settlement|agreement|sues|sued|lawsuit|suit\b|judgment|to pay|will pay|agrees?\b|"
                  r"restitution|consent|penalt)", re.I)
_DATELINE = re.compile(r"^.*?\b[A-Z][A-Z .]{2,}\s+[—–-]+\s+", re.S)
_AMOUNT = re.compile(r"\$\s?\d[\d,.]*(?:\s*(?:Million|Billion|Thousand|[MBK])\b)?", re.I)


def _clean(run: str) -> str | None:
    """The company name in a matched run, or None when the run is not usable."""
    words = run.split()
    while words and words[0] in ("The", "the"):
        words = words[1:]
    if not words or words[0] in _STOPWORDS or words[0][0].islower() or words[0] == "&":
        return None                                     # "Sues Over Forced Labor ...": no name after the cue
    for i, w in enumerate(words):                       # cut at a stop word that is not part of the name
        if i and w in _STOPWORDS and w not in ("And", "Of", "The", "&"):
            words = words[:i]
            break
    gen = [i for i, w in enumerate(words) if w.strip(",") in _GENERIC]
    if gen and gen[-1] < len(words) - 1:
        words = words[gen[-1] + 1:]                     # "Big Pharma Company Gilead" -> "Gilead"
    while words and words[-1].lower() in ("and", "of", "the", "&"):
        words = words[:-1]
    name = " ".join(words).strip(" ,;:")
    if not name or (words[-1].strip(",") in _GENERIC and not _LEGAL.search(name)):
        return None
    return name


def name_reason(name: str) -> str | None:
    strict = _strictnames.org_reason(name)
    if strict is None:
        return None
    if strict in ("government", "personal_capacity", "estate_or_trustee", "empty_name"):
        return strict
    return _dolapi.person_reason(name)


def candidates(text: str) -> list[str]:
    out = []
    for pat in _PATTERNS:
        for m in pat.finditer(text or ""):
            first = re.sub(r"^(?:The|the)\s+", "", m.group(1)).split()[:1]
            if not first or first[0] in _STOPWORDS:
                continue                                # "Sues Over Forced Labor and ...": not a name
            for piece in _SPLIT.split(m.group(1)):
                name = _clean(piece)
                if name and all(name_key(name) != name_key(o) for o in out):
                    out.append(name)
    return out


def _lead(summary: str) -> str:
    body = _DATELINE.sub("", summary or "", count=1) if " — " in (summary or "")[:300] or " – " in \
        (summary or "")[:300] else (summary or "")
    return " ".join(re.split(r"(?<=[a-z0-9)])\.\s+", body)[:2])[:600]


def release_parties(item: dict, stats: dict) -> tuple[list[str], int, str]:
    """(company names, possible persons left out, where found: 'headline'/'summary'/'')."""
    title = (item.get("title") or "").replace("­", "")
    found, where = candidates(title), "headline"
    if not found and _CUE.search(title) and item.get("summary"):
        found, where = candidates(_lead(item["summary"])), "summary"
    if not found:
        return [], 0, ""
    kept, left_out = [], 0
    for n in found:
        reason = name_reason(n)
        if reason:
            if reason != "government":
                left_out += 1
            stats["government_skipped" if reason == "government" else "persons_skipped"] += 1
            _notices.bump(stats["names_rejected"], reason)
            continue
        kept.append(n)
    return kept, left_out, where


def keep(state: str, item: dict, stats: dict) -> dict | None:
    """The release as stored (no release text), or None when it names no company."""
    names, left_out, where = release_parties(item, stats)
    if not names:
        return None
    title = item["title"].replace("­", "")
    if left_out and where == "headline":
        title = f"{state} Attorney General action naming {'; '.join(names)} and others"
    amounts = _AMOUNT.findall(item["title"])
    return {"id": item["url"], "state": state, "title": title, "url": item["url"], "date": item.get("date"),
            "names": names, "found_in": where, "persons_left_out": left_out or None,
            "amount_stated": amounts[0].strip() if len(amounts) == 1 else None}


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    store = _routesb.Store(SOURCE_ID)
    stats = _notices.new_stats()
    log, answered = [], 0
    for state, (kind, url) in STATES.items():
        resp = http.fetch(url, timeout=60, headers={"Accept": "application/rss+xml, text/html;q=0.9"})
        if resp.status != 200:
            log.append({"state": state, "status": resp.status})
            continue
        answered += 1
        items = parse_listing(kind, _routesb.decode(resp.body), url)
        kept = 0
        for it in items:
            row = keep(state, it, stats)
            if row:
                store.add(row)
                kept += 1
        log.append({"state": state, "releases": len(items), "kept": kept})
    if not answered:
        raise RuntimeError(f"State AG press releases: no office answered ({log})")
    store.state["last_log"] = log
    store.save()
    return {"items": store.dump(out / "items.json")}


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def build(item: dict, stats: dict):
    ps = _parties(item.get("names") or [], stats)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    state = item.get("state") or ""
    if not item.get("date"):
        stats["bad_dates"] += 1
    extra = {"state": state, "amount_stated": item.get("amount_stated"), "found_in": item.get("found_in"),
             "subjects_not_listed": item.get("persons_left_out")}
    rec = _notices.record(record_type="state_ag_action", agency=f"{state} AG", title=item.get("title"),
                          event_date=item.get("date"), official_url=item.get("url"), name_as_written=ps[0]["name"],
                          extra_json=extra)
    return _records.native_id(item["url"]), rec, ps


def _parties(names, stats) -> list[dict]:
    out = []
    for n in names:
        if name_reason(n):                       # re-checked at load: the filter may have been tightened
            stats["persons_skipped"] += 1
            continue
        k = name_key(n)
        if k and all(k != p["norm"] for p in out):
            out.append({"role": "defendant", "name": n, "norm": k})
    return out


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    items = _routesb.read_items(paths)
    if not items:
        raise RuntimeError("State AG press releases: nothing kept yet")
    stats = _notices.new_stats(items_in_store=len(items))
    return _routesb.write_items(con, SOURCE, SOURCE["home_url"], Path(paths["items"]), items, build, stats,
                                limit=limit, when=_now())
