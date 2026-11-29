"""CFTC enforcement actions (the Commission's enforcement actions list), organisations only.

Source: ``https://www.cftc.gov/LawRegulation/EnforcementActions/index.htm``, a server-rendered
Drupal table, 10 actions a page, newest first, pages ``?page=0`` .. ``?page=<last>`` (the pager
of the sample, fetched 2026-11-28, links ``?page=1`` .. and "Last" ``?page=261``). Each row
(``<tr>``) holds ``<time datetime="YYYY-MM-DDThh:mm:ssZ">``, the press release link
(``/PressRoom/PressReleases/<number>``, text = the headline) and a ``<ul>`` of the action's
documents, whose link texts name the case: "Complaint, CFTC v. Backward Hat Capital Fund LP,
et al.", "Consent Order: Solerti-Coto and Global Financial Institution LLC", "Administrative
Order: <name>". The press release list and its RSS feed (also sampled) carry the headline only,
so they are not used.

What is stored
    One `record` per row whose documents name at least one organisation (record_type
    ``enforcement_action``, agency ``CFTC``); rows without one (whistleblower awards, actions
    against individuals only) are counted and not stored.
    - native_id: the press release number ("9328-26"), else 20 hex of sha256 over the link.
    - title: the press release headline as published (a headline can name a person, as the
      CFTC published it). event_date: the row's date. status, amount_usd, summary: NULL.
    - official_url: the press release page ``https://www.cftc.gov/PressRoom/PressReleases/<n>``
      (the first document's URL when a row has no press release link).
    - extra_json: release_number, documents (label and URL of each document that named a stored
      organisation; the URL only when the document names no individual, since document file
      names can carry a surname), documents_total,
      respondents_not_listed (count), official_url_kind 'press_release'.

Names
    From each document title: the text after "CFTC v." (or "U.S. Commodity Futures Trading
    Commission v."), else after "In the Matter of", else after the first ": ". A title cut
    with "…" loses its last name. Names are split with ``_notices.split_names`` and
    kept only when ``_strictnames.org_reason`` passes; individuals are never stored
    (``persons_skipped``). Role ``defendant`` for a "CFTC v." court case, else ``respondent``.

Scope and the store between builds
    Without a store, ``fetch`` reads the newest ``MAX_PAGES`` pages within
    ``TIME_BUDGET_SECONDS`` (about 2,000 actions, back to roughly 2012). With ``DILIGRAPH_CACHE``
    set, it reads the newest ``HEAD_PAGES`` pages every build and then continues the archive
    from where the last build stopped; every page read is kept in the store and loaded again,
    so the whole list (about 2,600 actions back to 1995) is covered after two builds. Pages
    shift as new actions are added, so a stored page can repeat an action of another page
    (deduplicated on native_id), never lose one. Nothing is ever withdrawn.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from . import _notices, _records, _strictnames

SOURCE_ID = "cftc_enforcement"
AGENCY = "CFTC"
BASE_URL = "https://www.cftc.gov/"
LIST_URL = "https://www.cftc.gov/LawRegulation/EnforcementActions/index.htm"
MAX_PAGES = 300                    # the list had 262 pages on 2026-11-28
HEAD_PAGES = 5
TIME_BUDGET_SECONDS = 240

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "CFTC enforcement actions",
    "publisher": "Commodity Futures Trading Commission",
    "home_url": LIST_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Enforcement actions listed by the Commodity Futures Trading Commission (complaints filed in "
                      "court, administrative orders, consent orders and judgments), one row per action, with the "
                      "organisations named in the titles of its documents. A complaint is an allegation; the "
                      "action's documents say how it was resolved."),
    "known_gaps": ("Names are read from document titles only; an action whose documents name no organisation "
                   "with a legal-form or business word is not loaded, and individuals are never loaded. Long "
                   "defendant lists are cut at 'et al.'. Amounts are in the press releases only and are not "
                   "loaded. Without the build store only the newest pages are read."),
}

_ROW = re.compile(r"<tr>(.*?)</tr>", re.S)
_TIME = re.compile(r'<time datetime="([^"]+)"')
_FIRST_LINK = re.compile(r'<td[^>]*views-field-title[^>]*>\s*<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_DOC = re.compile(r'<li>\s*<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_LAST = re.compile(r'href="\?page=(\d+)"[^>]*rel="last"|rel="last"[^>]*href="\?page=(\d+)"')
_PAGE_LINK = re.compile(r'href="\?page=(\d+)"')
_RELEASE = re.compile(r"/PressRoom/PressReleases/([0-9A-Za-z-]+)")
_VERSUS = re.compile(r"\b(?:CFTC|U\.?\s?S\.? Commodity Futures Trading Commission|Commodity Futures Trading "
                     r"Commission)\s+v[s]?\.\s+(.+)$", re.I)
_MATTER = re.compile(r"\bIn the Matter of\s+(.+)$", re.I)


# ---------------------------------------------------------------- parsing

def parse_page(body: str) -> dict:
    rows = []
    for block in _ROW.findall(body):
        link = _FIRST_LINK.search(block)
        if not link:
            continue
        t = _TIME.search(block)
        docs = [{"url": h.strip(), "label": _notices.text(x)} for h, x in _DOC.findall(block)]
        rows.append({"date": t.group(1)[:10] if t else None, "href": link.group(1).strip(),
                     "title": _notices.text(link.group(2)), "documents": docs})
    last = None
    for a, b in _LAST.findall(body):
        last = int(a or b)
    if last is None:
        nums = [int(n) for n in _PAGE_LINK.findall(body)]
        last = max(nums) if nums else 0
    return {"rows": rows, "last_page": last}


def document_names(label: str) -> tuple[list[str], str, str]:
    """(names, role, document type) from one document title."""
    label = label.strip()
    truncated = label.endswith(("…", "..."))
    m = _VERSUS.search(label)
    if m:
        kind, role, names = label[:m.start()].strip(" ,:"), "defendant", m.group(1)
    else:
        m = _MATTER.search(label)
        if m:
            kind, role, names = label[:m.start()].strip(" ,:"), "respondent", m.group(1)
        elif ":" in label:
            kind, names = label.split(":", 1)
            role = "respondent"
        else:
            return [], "respondent", label
    names = names.rstrip("….").strip() if truncated else names
    found = _notices.split_names(names)
    if truncated and found:
        found = found[:-1]
    return found, role, kind.strip()


def release_number(href: str) -> str | None:
    m = _RELEASE.search(href or "")
    return m.group(1) if m else None


# ---------------------------------------------------------------- fetch

def page_url(page: int) -> str:
    return f"{LIST_URL}?page={page}"


def _get(url: str) -> bytes:
    resp = http.fetch(url, timeout=60, headers={"Accept": "text/html"})
    if resp.status != 200:
        raise RuntimeError(f"CFTC list {url}: HTTP {resp.status or 'no answer'}")
    return resp.body


def _read_state(store: Path | None) -> dict:
    try:
        state = json.loads((store / "state.json").read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    store = _notices.store_dir(SOURCE_ID)
    state = _read_state(store)
    paths: dict[str, Path] = {}
    log = {"pages": [], "store": bool(store), "stop_reason": "done"}

    def get(page: int) -> dict | None:
        url = page_url(page)
        try:
            body = _get(url)
        except RuntimeError as err:
            if page == 0:
                raise
            log["stop_reason"] = str(err)[:200]
            return None
        name = f"page_{page:04d}"
        (out / f"{name}.html").write_bytes(body)
        paths[name] = out / f"{name}.html"
        parsed = parse_page(body.decode("utf-8", errors="replace"))
        log["pages"].append({"page": page, "rows": len(parsed["rows"])})
        if store:
            (store / "pages").mkdir(parents=True, exist_ok=True)
            (store / "pages" / f"{name}.html").write_bytes(body)
        return parsed

    first = get(0)
    last = min(first["last_page"], MAX_PAGES - 1)
    log["last_page"] = first["last_page"]
    if store:
        plan = list(range(1, min(HEAD_PAGES, last + 1)))
        cursor = state.get("next_page")
        if cursor != "done":
            plan += list(range(max(int(cursor or HEAD_PAGES), HEAD_PAGES), last + 1))
    else:
        plan = list(range(1, last + 1))
    next_page = None
    for page in plan:
        if time.monotonic() - started > TIME_BUDGET_SECONDS:
            log["stop_reason"] = "time_budget"
            next_page = page
            break
        parsed = get(page)
        if parsed is None:
            next_page = page
            break
        if not parsed["rows"]:
            break
    if store:
        if next_page is not None:
            state["next_page"] = next_page
        elif state.get("next_page") != "done":
            state.update(next_page="done", completed_at=_records.now())   # later builds read the head only
        (store / "state.json").write_text(json.dumps(state), encoding="utf-8")
        for path in sorted((store / "pages").glob("page_*.html")):
            if path.stem not in paths:
                paths[path.stem] = path
    log["seconds"] = round(time.monotonic() - started, 1)
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _iso(value) -> str | None:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat() if value else None
    except ValueError:
        return None


def build(row: dict, stats: dict):
    names, roles, used_docs = [], {}, []
    for doc in row["documents"]:
        found, role, kind = document_names(doc["label"])
        verdicts = [_strictnames.org_reason(n) for n in found]
        if any(v is None for v in verdicts):
            # The URL only when every name of the document is an organisation (file names can
            # carry an individual's surname).
            clean = all(v is None or v == "government" for v in verdicts)
            used_docs.append({"type": kind or None, "url": urljoin(BASE_URL, doc["url"]) if clean else None})
        for n in found:
            names.append(n)
            roles.setdefault(n, role)
    stats["documents_read"] += len(row["documents"])
    # Count each distinct name once per row.
    distinct = list(dict.fromkeys(names))
    ps, left_out = [], 0
    for n in distinct:
        got, lo = _notices.parties([n], roles[n], stats)
        left_out += lo
        if got and all(p["norm"] != got[0]["norm"] for p in ps):
            ps.extend(got)
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    href = row["href"]
    number = release_number(href)
    nid = number or _records.native_id(href)
    event = _iso(row["date"])
    if event is None:
        stats["bad_dates"] += 1
    official = urljoin(BASE_URL, href) if href else urljoin(BASE_URL, row["documents"][0]["url"])
    extra = {"release_number": number, "documents": used_docs, "documents_total": len(row["documents"]),
             "respondents_not_listed": left_out or None, "official_url_kind": "press_release"}
    rec = _notices.record(record_type="enforcement_action", agency=AGENCY, title=row["title"], event_date=event,
                          official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return nid, rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    stats = _notices.new_stats(pages_read=0, documents_read=0, fetch=None)
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
            stats["fetch"] = {k: log.get(k) for k in ("last_page", "stop_reason", "store", "seconds")}
        except (OSError, ValueError):
            pass
    pages = [Path(p) for k, p in sorted(paths.items()) if re.fullmatch(r"page_\d{4}", k)]
    if not pages:
        raise RuntimeError("CFTC: no pages to load")

    def items():
        for path in pages:
            stats["pages_read"] += 1
            for row in parse_page(path.read_text(encoding="utf-8", errors="replace"))["rows"]:
                yield build(row, stats)

    return _notices.write_records(con, SOURCE, page_url(int(pages[0].stem.split("_")[1])), pages[0], items(),
                                  stats, limit=limit, withdraw=False, when=_now())
