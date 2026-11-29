"""EEOC press releases about a suit, settlement, verdict or consent decree with a named company.

Source: the EEOC newsroom search, ``https://www.eeoc.gov/newsroom/search?keys=&
field_content_category_target_id=All&page=N`` (N from 0), newest first. Seen in the sample
(2026-11-29, page 1): "Displaying 25 - 48 of 7633 results", 24 items a page, pager links up to
``page=318``. Each item is a ``<div class="margin-top-3 views-row">`` holding an
``<article about="/newsroom/<slug>" class="press_release">`` (some paths start
``/index%2ephp/newsroom/``) with the headline in ``field--name-title``, a teaser (the first
paragraphs of the release, cut mid-sentence) in ``field--name-body`` and the date in
``field--name-field-published-date`` ("October 13, 2026"). Items of other classes are skipped.

What ``fetch`` does (``_pagestore.crawl``)
    The head pass (``HEAD_PAGES`` newest pages, every build) and the backfill from where the
    last build stopped, kept in ``$DILIGRAPH_CACHE/eeoc_press/``, within
    ``TIME_BUDGET_SECONDS`` and one request every ``REQUEST_DELAY`` seconds; the page size is
    read from the "Displaying" line. About 60 pages a build, so the 319 pages take about six
    builds. Without a cache directory only the newest pages that fit in the budget are read.

Which releases are kept
    The headline must be about a suit, settlement, verdict, judgment or consent decree
    (``_CASE_WORDS``: sues, lawsuit, suit, to pay, pays, settles, settlement, agrees, verdict,
    jury, consent decree, judgment, court orders, resolve). The company is read from the
    teaser's dateline sentence ("CITY, State — Company Name, a ..., will pay ..."): the text
    after the dash, without a lead "<Place>-based", up to the first verb of the sentence, cut
    at the first comma followed by a lower-case word or "A"/"An"/"The" (", a Florida
    company"); a comma part that is only a legal form stays with its name ("Benson
    Enterprises, Inc."); an all-capitals parenthesis ("(UPS)") is dropped; " and " splits two
    companies when the part before it carries an organisation word ("Renovation Flooring, LLC
    and Payfin Enterprises, LLC"). A sentence that starts with a description ("A large
    healthcare provider ...") names no one. When the dateline gives no name, the headline's
    subject is used (``doj_press.title_orgs``, role defendant only). Every name must pass the
    strict organisation test (``_strictnames.org_reason``: a strong organisation word, not a
    person, not a government body; "Wagner Equipment" or "Call 4 Health" therefore fail);
    names that fail are counted, never stored. A release with no name kept is not stored.

What is stored
    record_id ``eeoc_press:<20 hex of sha256 over the release path>``; record_type
    ``press_release``; agency ``EEOC``; title the headline; event_date the published date;
    status NULL; amount_usd the single dollar figure of the headline when there is exactly one
    party (``doj_press.headline_amount``: a payment word and exactly one figure), amount_kind
    "amount_in_headline"; official_url the release page ``https://www.eeoc.gov/newsroom/<slug>``;
    summary NULL (the teaser is the EEOC's account and is cut mid-sentence); extra_json
    case_kind (suit filed / settlement / verdict / judgment / consent decree, from the
    headline), name_from (dateline / headline), official_url_kind "press_release".
    Role ``defendant``. Charging parties and employees are not named in these releases and
    are never stored.

Idempotency: upserts through ``_records``; nothing is withdrawn.
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime
from pathlib import Path

from ..normalize import name_key
from . import _orgnames, _pagestore, _records, _strictnames, doj_press

SOURCE_ID = "eeoc_press"
AGENCY = "EEOC"
BASE = "https://www.eeoc.gov"
LIST_URL = "https://www.eeoc.gov/newsroom/search"
HEAD_PAGES = 3
TIME_BUDGET_SECONDS = 120
REQUEST_DELAY = 1.5
MAX_PAGES = 400
COMMIT_EVERY = 500

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "EEOC press releases on suits and settlements",
    "publisher": "U.S. Equal Employment Opportunity Commission",
    "home_url": "https://www.eeoc.gov/newsroom",
    "licence": "Public domain (U.S. government work)",
    "access": "html",
    "refresh_cadence": "daily",
    "coverage_note": ("Press releases of the Equal Employment Opportunity Commission announcing a lawsuit, "
                      "settlement, verdict or consent decree, kept when the company can be read from the "
                      "headline or the first sentence. The newsroom is read newest first and filled in over "
                      "several builds. A suit is an allegation, not a finding."),
    "known_gaps": ("Companies named without a legal form or a business word such as Group or Services (for "
                   "example \"Wagner Equipment\"), or described rather than named (\"a pediatric hospital\"), "
                   "are not loaded; neither are other releases (statements, guidance, meetings). Amounts come "
                   "from the headline only, when it states one figure."),
}

_SPACES = re.compile(r"\s+")
_TAGS = re.compile(r"<[^>]+>")
_ROW = re.compile(r'<div class="margin-top-3 views-row">')
_ARTICLE = re.compile(r'<article about="([^"]+)" class="([^"]*)"')
_TITLE = re.compile(r'field--name-title[^>]*>(.*?)</span>', re.S)
_BODY = re.compile(r'field--name-body[^>]*>(.*?)</div>', re.S)
_DATE = re.compile(r'field--name-field-published-date[^>]*>(.*?)</div>', re.S)
_PARA = re.compile(r"<p>(.*?)</p>", re.S)

_CASE_WORDS = re.compile(r"\b(?:sues?|sued|lawsuits?|suits?|to\s+pay|pays?|paid|settles?|settled|settlements?|"
                         r"agrees?|agreed|verdict|jury|consent\s+decree|judgments?|court\s+orders|resolves?)\b", re.I)
_KINDS = (("consent decree", re.compile(r"\bconsent\s+decree\b", re.I)),
          ("verdict", re.compile(r"\b(?:verdict|jury)\b", re.I)),
          ("judgment", re.compile(r"\b(?:judgments?|court\s+orders)\b", re.I)),
          ("settlement", re.compile(r"\b(?:to\s+pay|pays?|paid|settles?|settled|settlements?|agrees?|agreed|resolves?)\b", re.I)),
          ("suit filed", re.compile(r"\b(?:sues?|sued|lawsuits?|suits?)\b", re.I)))
_DASH = re.compile(r"\s+[—–]+\s*|\s+-{1,2}\s+")
_BASED = re.compile(r"^(?:[A-Z][\w.'’]*(?:\s+[A-Z][\w.'’]*)*,\s+)?(?:[A-Z][\w.'’]*\s+)*[A-Z][\w.'’]*-based\s+")
_VERB = re.compile(r"\s(?:will|would|agreed|has|have|had|agrees|agree|violated|violates|reached|is|are|was|were|"
                   r"paid|pays|settled|settles|must|to\s+pay|failed|fails|denied|refused|discriminated|subjected|"
                   r"engaged|unlawfully|illegally|fired|retaliated|allegedly|committed|today|filed|consented|"
                   r"entered|signed|resolved|discharged|terminated|harassed|rejected|declined)\b")
_DESCR_COMMA = re.compile(r",\s+(?=[a-z(\"“]|(?:A|An|The)\s)")
_ACRONYM = re.compile(r"\s*\([A-Z0-9&.\- ]{2,12}\)")
_AND = re.compile(r"\s+and\s+")
_AGENCY_NAME = re.compile(r"\b(?:EEOC|Equal Employment|Commission)\b")
FORM_ONLY = frozenset("INC INCORPORATED LLC LC CORP CORPORATION CO LTD LIMITED PLC LP LLP LLLP PLLC NA SA PC PA "
                      "GMBH".split())


def _text(fragment: str) -> str:
    return _SPACES.sub(" ", html.unescape(_TAGS.sub(" ", fragment or ""))).strip()


def clean_path(about: str) -> str | None:
    path = html.unescape(about or "").strip()
    path = re.sub(r"^/index(?:%2e|\.)php", "", path, flags=re.I)
    return path if path.startswith("/newsroom/") and len(path) > len("/newsroom/") else None


def parse_date(text: str) -> str | None:
    try:
        return datetime.strptime(_SPACES.sub(" ", text or "").strip(), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


def parse_page(page: str) -> list[dict]:
    items = []
    chunks = _ROW.split(page or "")[1:]
    for chunk in chunks:
        art = _ARTICLE.search(chunk)
        if not art or "press_release" not in art.group(2).split():
            continue
        path = clean_path(art.group(1))
        title = _TITLE.search(chunk)
        if not path or not title:
            continue
        body = _BODY.search(chunk)
        paras = [_text(p) for p in _PARA.findall(body.group(1))] if body else []
        date = _DATE.search(chunk)
        items.append({"id": _records.native_id(path), "path": path, "title": _text(title.group(1)),
                      "lead": next((p for p in paras if p), None),
                      "date": parse_date(_text(date.group(1))) if date else None})
    return items


# ---------------------------------------------------------------- names

def _form_only(part: str) -> bool:
    ws = _strictnames.words(part)
    return bool(ws) and all(w in FORM_ONLY for w in ws) and len(ws) <= 3


def dateline_names(lead: str | None) -> list[str]:
    """Company names in the dateline sentence ("CITY, St. — Name, a ..., will pay ...")."""
    if not lead:
        return []
    dash = _DASH.search(lead[:80])
    if not dash or not re.search(r"[A-Z]{3,}", lead[:dash.start()]):
        return []
    rest = lead[dash.end():].strip()
    rest = _BASED.sub("", rest)
    if not rest[:1].isupper() and not rest[:1].isdigit():
        return []
    if re.match(r"^(?:A|An)\s", rest) or re.match(r"^The\s+[a-z]", rest):
        return []
    verb = _VERB.search(rest[:300])
    if not verb:
        return []
    region = rest[:verb.start()]
    cut = _DESCR_COMMA.search(region)
    if cut:
        region = region[:cut.start()]
    region = _ACRONYM.sub("", region).strip(" ,")
    if not region or len(region) > 160:
        return []
    names = []
    for part in _split_and(region):
        parts = [p.strip() for p in part.split(",") if p.strip()]
        name = ""
        for p in parts:
            if not name:
                name = p
            elif _form_only(p):
                name = f"{name}, {p}"
            else:
                break                                   # "Acme, Inc., Widget LLC": first name only
        if name and not _AGENCY_NAME.search(name):
            names.append(name)
    return names


def _split_and(region: str) -> list[str]:
    m = _AND.search(region)
    if not m:
        return [region]
    left, right = region[:m.start()], region[m.end():]
    if not right[:1].isupper():
        return [left]                                   # "Acme Corp. and its affiliate"
    if _orgnames.org_reason(left.rstrip(",")) is None and not _form_only(right):
        return [left.rstrip(",")] + _split_and(right)
    return [region]                                     # "Sunrooms and More Design Center, LLC"


def parties_of(item: dict, stats: dict | None = None) -> tuple[list[dict], str | None]:
    names = dateline_names(item.get("lead"))
    source = "dateline" if names else None
    found = []
    seen = set()

    def judge(name: str) -> bool:
        if _AGENCY_NAME.search(name):
            return False
        reason = _strictnames.org_reason(name)
        if reason:
            if stats is not None:
                bucket = "government_skipped" if reason == "government" else "persons_skipped"
                stats[bucket] += 1
                stats["names_skipped"][reason] = stats["names_skipped"].get(reason, 0) + 1
            return False
        return True

    for name in names:
        key = name_key(name)
        if key and key not in seen and judge(name):
            seen.add(key)
            found.append(name)
    if not found:
        heads = [o["name"] for o in doj_press.title_orgs(item.get("title") or "") if o["role"] == "defendant"]
        for name in heads:
            key = name_key(name)
            if key and key not in seen and judge(name):
                seen.add(key)
                found.append(name)
        source = "headline" if found else None
    return [{"role": "defendant", "name": n, "norm": name_key(n)} for n in found], source


def case_kind(title: str) -> str | None:
    for kind, rx in _KINDS:
        if rx.search(title or ""):
            return kind
    return None


# ---------------------------------------------------------------- fetch

def page_url(page: int, sized: bool = True) -> str:
    return f"{LIST_URL}?keys=&field_content_category_target_id=All&page={page}"


def _keep(item: dict) -> bool:
    return bool(_CASE_WORDS.search(item.get("title") or "")) and bool(parties_of(item)[0])


def fetch(tmp_dir) -> dict[str, Path]:
    return _pagestore.crawl(source_id=SOURCE_ID, out_dir=Path(tmp_dir) / SOURCE_ID, page_url=page_url,
                            parse=parse_page, keep=_keep, head_pages=HEAD_PAGES, budget=TIME_BUDGET_SECONDS,
                            delay=REQUEST_DELAY, max_pages=MAX_PAGES, label="EEOC newsroom")


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def build(item: dict, stats: dict) -> tuple[dict, list[dict]] | None:
    path = clean_path(item.get("path") or "")
    title = _SPACES.sub(" ", item.get("title") or "").strip()
    if not item.get("id") or not path or not title:
        stats["skipped"]["no_id_or_url"] = stats["skipped"].get("no_id_or_url", 0) + 1
        return None
    if not _CASE_WORDS.search(title):
        stats["skipped"]["not_a_case"] = stats["skipped"].get("not_a_case", 0) + 1
        return None
    parties, name_from = parties_of(item, stats)
    if not parties:
        stats["skipped"]["no_organisation"] = stats["skipped"].get("no_organisation", 0) + 1
        return None
    date = item.get("date")
    if not (date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)):
        date = None
        stats["bad_dates"] += 1
    amount = doj_press.headline_amount(title) if len(parties) == 1 else None
    if amount is not None:
        stats["with_amount"] += 1
    stats["names_from"][name_from] = stats["names_from"].get(name_from, 0) + 1
    extra = {"case_kind": case_kind(title), "name_from": name_from, "official_url_kind": "press_release"}
    record = {
        "record_id": f"{SOURCE_ID}:{item['id']}", "native_id": item["id"], "record_type": "press_release",
        "agency": AGENCY, "title": title, "summary": None, "event_date": date, "resolved_date": None,
        "status": None, "amount_usd": amount, "amount_kind": "amount_in_headline" if amount is not None else None,
        "name_as_written": parties[0]["name"], "addr_state": None, "addr_city": None, "addr_postal": None,
        "official_url": BASE + path, "extra_json": _records.compact_json(extra),
    }
    return record, parties


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"pages_read": 0, "items_read": 0, "records_loaded": 0, "duplicates": 0, "skipped": {},
                  "parties_stored": 0, "persons_skipped": 0, "government_skipped": 0, "names_skipped": {},
                  "names_from": {}, "with_amount": 0, "bad_dates": 0, "store_items": 0, "list_total": None,
                  "date_range": None, "fetch_log": None})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load fetched pages (``page_NNNN``) and the store (``store``). Never withdraws."""
    when = _now()
    stats = _new_stats()
    stats["fetch_log"], urls = _pagestore.read_log(paths)
    if stats["fetch_log"]:
        stats["list_total"] = stats["fetch_log"].get("total")
    batches = []
    for key, path in sorted((k, Path(p)) for k, p in paths.items() if k.startswith("page_")):
        seq = int(key.split("_")[1])
        batches.append((urls[seq] if seq < len(urls) and urls[seq] else LIST_URL, path, None))
    if paths.get("store") and Path(paths["store"]).exists():
        items = json.loads(Path(paths["store"]).read_text(encoding="utf-8")).get("items") or []
        stats["store_items"] = len(items)
        batches.append((LIST_URL, Path(paths["store"]), items))
    seen: set[str] = set()
    dates: list[str] = []
    try:
        _records.upsert_source(con, SOURCE)
        for url, path, items in batches:
            if limit is not None and stats["items_read"] >= limit:
                break
            if items is None:
                items = parse_page(path.read_text(encoding="utf-8", errors="replace"))
                stats["pages_read"] += 1
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            for item in items:
                if limit is not None and stats["items_read"] >= limit:
                    break
                if not isinstance(item, dict):
                    continue
                if str(item.get("id")) in seen:
                    stats["duplicates"] += 1
                    continue
                seen.add(str(item.get("id")))
                stats["items_read"] += 1
                built = build(item, stats)
                if built is None:
                    continue
                record, parties = built
                if record["event_date"]:
                    dates.append(record["event_date"])
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["records_loaded"] += 1
                stats["parties_stored"] += len(parties)
                if stats["records_loaded"] % COMMIT_EVERY == 0:
                    con.commit()
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    if dates:
        stats["date_range"] = [min(dates), max(dates)]
    return stats
