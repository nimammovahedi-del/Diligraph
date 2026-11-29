"""Federal court cases in which the United States or a federal agency sued or charged a company.

Source: the CourtListener search API (RECAP archive of PACER dockets),
``GET https://www.courtlistener.com/api/rest/v4/search/?type=r&order_by=dateFiled desc&q=<lucene>``
with the header ``Authorization: Token <token>``; the token comes from the environment
variable ``COURTLISTENER_TOKEN``. Seen in the samples (2026-11-29): a JSON object with
``count``, ``next`` (a cursor URL), ``results`` (20 per page). Per result: caseName, court_id,
court, court_citation_string, dateFiled, dateTerminated (or null), docketNumber, docket_id,
docket_absolute_url (relative), party (a list of names, no roles), suitNature, cause; attorney,
firm, assignedTo and recap_documents are never read. The same case often appears under two or
three docket_ids (CourtListener holds duplicate dockets for one PACER case), so rows are
de-duplicated by docket_id and then by court + docket number.

The token is a secret. It is sent only in the request header. It never appears in a URL, the
fetch log, the stats, the store, a capture row or an exception message (``_scrub``).

Queries (``QUERIES``, each with its own cursor)
    criminal cases against organisations (docket numbers with ``cr``), and civil cases
    (``cv``) brought by the SEC, FTC, CFPB, CFTC, EEOC and by the United States against a
    name with an organisation word. Only docket numbers ``<office>:<yy>-cr-<n>`` and
    ``-cv-`` are kept; magistrate (mj), search warrant (sw), petty offence (po),
    miscellaneous (mc) and other dockets are counted and dropped, as are sealed cases,
    forfeiture actions against property (in rem), Miller Act and relator (ex rel.) suits,
    cases whose plaintiff is not the agency (for example a company suing the United States),
    and criminal dockets closed on the day they were opened (in the samples these name a bank
    alone, as in garnishment-style filings, not a charge). ``docketNumber:cv`` in the civil
    queries is assumed to work as ``docketNumber:cr`` does in the sampled criminal query.

Limits and the store between builds
    The free CourtListener account allows 5 requests a minute, 50 an hour and 125 a day, and
    is shared with other jobs. ``fetch`` sends at most ``MAX_REQUESTS`` requests, one every
    ``REQUEST_INTERVAL`` seconds, and stops at the first HTTP 429 or other failure, keeping
    everything already stored. With ``DILIGRAPH_CACHE`` set, prepared rows are kept in
    ``$DILIGRAPH_CACHE/court_cases/kept.jsonl`` (only rows that make a record, with party
    names already reduced to organisation names) and ``state.json`` (one cursor per query).
    Each build first reads the newest page of every query (the head pass, continued while a
    page holds nothing already stored, up to ``HEAD_MAX_PAGES``), then pages backwards through
    older filings until the request budget is spent. Paging back asks again with
    ``filed_before=<day after the oldest dateFiled reached>`` (stored ``next`` cursors may
    expire); when such a page brings no older rows, the page's ``next`` link is followed
    within the same build. ``stats["fetch_log"]["queries"]`` says which path each query used.
    Without a token, or after a 429, the store alone is loaded.

What is stored
    One ``record`` per case (court + docket number): record_id ``court_cases:<court>:<docket>``;
    record_type ``court_case_criminal`` or ``court_case_civil``; agency ``DOJ`` for the United
    States, else the plaintiff agency (SEC, FTC, CFPB, CFTC, EEOC); title the case name, court
    and docket number; event_date dateFiled; resolved_date dateTerminated; status ``open`` or
    ``closed`` (closed when CourtListener gives a termination date); no amount; official_url
    the CourtListener docket page (lowest docket_id of the case); summary a fixed note that a
    filed case states allegations, not findings (``CASE_NOTE``).

Party
    The defendant is the text after " v. " in the case name, cut at the first parenthesis,
    semicolon or bracket, cut again after the legal form when an address, phone number or
    e-mail follows it, with "et al." removed. It is stored (role ``defendant``) only when it
    passes ``_strictnames.org_reason`` (dotted forms such as "L.P." read as one word); when the case name names a person or a short form
    ("SEC v. Acme"), a party-list name that extends it ("Acme Holdings LLC") and passes the
    test is used instead. Names that still carry contact details are dropped. A case without
    such a defendant is not stored. Natural persons, attorneys, firms and judges are never
    stored; the party list is used only to confirm the defendant
    (extra_json["defendant_in_party_list"]).
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode, urlparse

from .. import http
from ..normalize import name_key
from . import _records, _strictnames

SOURCE_ID = "court_cases"
API_URL = "https://www.courtlistener.com/api/rest/v4/search/"
SITE_URL = "https://www.courtlistener.com"
TOKEN_ENV = "COURTLISTENER_TOKEN"
SEARCH_TYPE = "r"                  # RECAP dockets; "d" may give one row per docket (not sampled)
ORDER_BY = "dateFiled desc"
DATE_PARAM = "filed_before"        # name used by CourtListener's search form (not seen in a sample)
DATE_FORMAT = "%m/%d/%Y"           # the search form's format
MAX_REQUESTS = 40                  # per build; the account allows 50 an hour, 125 a day, shared
REQUEST_INTERVAL = 13.0            # seconds between requests (5 a minute allowed)
HEAD_MAX_PAGES = 3                 # newest pages per query while a page holds nothing stored
TIME_BUDGET_SECONDS = 660
COMMIT_EVERY = 500
ENV_CACHE = "DILIGRAPH_CACHE"
STORE_KEY = "store"

CASE_NOTE = ("A case filed in federal court, as listed by CourtListener from PACER. A complaint, indictment or "
             "information states allegations; it is not a finding of liability or guilt.")

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "Federal court cases brought by the United States or a federal agency against a company",
    "publisher": "Free Law Project (CourtListener), from PACER federal court dockets",
    "home_url": "https://www.courtlistener.com/",
    "licence": "Court records are public; CourtListener metadata is offered free of known restrictions",
    "access": "api",
    "refresh_cadence": "daily",
    "coverage_note": ("Criminal cases against companies and civil cases brought by the SEC, FTC, CFPB, CFTC, EEOC "
                      "and the United States, as found by CourtListener's search of federal dockets, newest "
                      "filings first and older filings added a little at each build. A filed case is an "
                      "allegation; the docket page shows how it ended."),
    "known_gaps": ("CourtListener holds only the dockets someone has bought from PACER or that court feeds "
                   "reported, so many cases are missing. The request allowance is small, so older years fill in "
                   "slowly. Cases whose defendant is named without an organisation word, cases against "
                   "individuals, sealed cases, forfeiture actions against property and miscellaneous, magistrate "
                   "and petty offence dockets are not loaded. Status is open or closed only."),
}

_ORG_WORDS = "(Inc OR Corp OR Corporation OR LLC OR Ltd OR Company OR LLP OR Bank)"
# key, agency of the query, Lucene query. Each query has its own cursor in state.json.
QUERIES = (
    ("criminal", "DOJ", f"docketNumber:cr AND caseName:{_ORG_WORDS}"),
    ("sec", "SEC", 'caseName:"Securities and Exchange Commission v." AND docketNumber:cv'),
    ("ftc", "FTC", 'caseName:"Federal Trade Commission v." AND docketNumber:cv'),
    ("cfpb", "CFPB", 'caseName:"Consumer Financial Protection Bureau v." AND docketNumber:cv'),
    ("cftc", "CFTC", 'caseName:"Commodity Futures Trading Commission v." AND docketNumber:cv'),
    ("eeoc", "EEOC", 'caseName:"Equal Employment Opportunity Commission v." AND docketNumber:cv'),
    ("us_civil", "DOJ", f'caseName:("United States v." AND {_ORG_WORDS}) AND docketNumber:cv'),
)

_US = r"(?:the\s+)?(?:united\s+states(?:\s+of\s+america)?|u\.?\s?s\.?(?:\s?a\.?)?|usa)"
_US_PREFIX = r"(?:(?:the\s+)?(?:united\s+states|u\.\s?s\.|us)\s+)?"
PLAINTIFFS = (
    ("DOJ", re.compile(rf"^{_US},?$", re.I)),
    ("SEC", re.compile(rf"^{_US_PREFIX}securities\s+(?:and|&)\s+exchange\s+commission$", re.I)),
    ("FTC", re.compile(rf"^{_US_PREFIX}federal\s+trade\s+commission$", re.I)),
    ("CFPB", re.compile(r"^(?:the\s+)?(?:consumer\s+financial\s+protection\s+bureau|bureau\s+of\s+consumer\s+"
                        r"financial\s+protection)$", re.I)),
    ("CFTC", re.compile(rf"^{_US_PREFIX}commodity\s+futures\s+trading\s+commission$", re.I)),
    ("EEOC", re.compile(rf"^{_US_PREFIX}equal\s+employment\s+opportunity\s+commission$", re.I)),
)

_DOCKET = re.compile(r"^\s*((?:\d+:)?\d{2}-([a-z]{2})-\d+)", re.I)
_DOCKET_TYPE = re.compile(r"-([a-z]{1,3})-", re.I)
_VERSUS = re.compile(r"\s+(?:v|vs)\.?\s+", re.I)
_SEALED = re.compile(r"\bSEALED\b(?!\s+AIR\b)|\bUNDER\s+SEAL\b", re.I)
_IN_REM = re.compile(r"\$|\bSEIZED\b|\bCURRENCY\b|\bAPPROXIMATELY\b|\bACCOUNTS?\s+(?:NO|NUMBER|ENDING|HELD|AT)\b|"
                     r"\bREAL\s+PROPERTY\b|\bINFORMATION\s+ASSOCIATED\b|\bSTORED\s+AT\b|\bIN\s+REM\b|"
                     r"\bFUNDS\s+(?:HELD|ON\s+DEPOSIT|IN)\b|\bPREMISES\b", re.I)
_RELATOR = re.compile(r"\bex\.?\s+rel\b|\bfor\s+the\s+use\s+of\b|\bf/u/o\b|\bon\s+behalf\s+of\b", re.I)
_ET_AL = re.compile(r"[,\s]+et\.?\s+al\.?\s*$", re.I)
_LEGAL_FORM = re.compile(r"\b(?:Inc|Incorporated|Corp|Corporation|Co|Company|LLC|L\.L\.C|LLP|L\.L\.P|LP|L\.P|Ltd|"
                         r"Limited|PLC|PLLC|P\.C|N\.A|S\.A|GmbH|N\.V|B\.V)\b\.?", re.I)
_ADDRESS_TAIL = re.compile(r"\d|@|\b(?:street|st|avenue|ave|road|rd|suite|ste|floor|fl|blvd|boulevard|drive|"
                           r"way|highway|hwy|lane|ln|box|parkway|pkwy)\b", re.I)
_CONTACT = re.compile(r"@|https?:|www\.|\(?\b\d{3}\)?[\s.\-]+\d{3}[\s.\-]+\d{4}\b|\b\d{3}-\s?\d{4}\b")
_SPACES = re.compile(r"\s+")


# ---------------------------------------------------------------- names

def clean_name(raw) -> str | None:
    """An organisation-sized name from a case-name side or a party string, or None when it
    carries contact details that cannot be cut away. Never returns the raw text whole when an
    address or contact detail follows the legal form."""
    s = _SPACES.sub(" ", raw if isinstance(raw, str) else "").strip()
    s = re.split(r"[(\[;]", s, maxsplit=1)[0].strip()
    s = _ET_AL.sub("", s).strip(" ,:-")
    if not s:
        return None
    forms = list(_LEGAL_FORM.finditer(s))
    if forms:
        tail = s[forms[-1].end():]
        if tail.strip(" ,.") and _ADDRESS_TAIL.search(tail):
            # an address or contact detail after the name: cut after the first legal form
            # whose tail is address-like ("Uber Technologies Inc. 1455 Market Street ...")
            for m in forms:
                if _ADDRESS_TAIL.search(s[m.end():]):
                    s = s[:m.end()]
                    break
    s = s.strip(" ,;:-")
    if not s or _CONTACT.search(s):
        return None
    return s


def _words(text: str) -> list[str]:
    return _strictnames.words(text)


_DOTTED = re.compile(r"\b((?:[A-Za-z]\.){2,})")


def _reason(name: str) -> str | None:
    if _IN_REM.search(name):
        return "in_rem"
    # "Cvet Topco, L.P.": the dotted form is read as one word, not as initials of a person
    return _strictnames.org_reason(_DOTTED.sub(lambda m: m.group(1).replace(".", ""), name))


def _party_names(items) -> list[str]:
    out, seen = [], set()
    for raw in items if isinstance(items, list) else []:
        name = clean_name(raw)
        if not name or _reason(name) is not None:
            continue
        key = " ".join(_words(name))
        if key not in seen:
            seen.add(key)
            out.append(name)
    return out


def _same(a: str, b: str) -> bool:
    ka, kb = name_key(a), name_key(b)
    return bool(ka) and ka == kb or " ".join(_words(a)) == " ".join(_words(b))


def _extends(short: str, long: str) -> bool:
    ws, wl = _words(short), _words(long)
    return 2 <= len(ws) < len(wl) and wl[:len(ws)] == ws


# ---------------------------------------------------------------- one result

def _count(stats, reason) -> None:
    if stats is not None:
        stats["skipped"][reason] = stats["skipped"].get(reason, 0) + 1


def plaintiff_agency(plaintiff: str) -> str | None:
    p = _SPACES.sub(" ", plaintiff or "").strip(" ,.")
    for agency, rx in PLAINTIFFS:
        if rx.match(p):
            return agency
    return None


def prepare(item, stats: dict | None = None) -> dict | None:
    """The fields of one search result that make a record, with names reduced to the case
    name and organisation names, or None (the reason is counted in ``stats["skipped"]``).
    ``prepare(prepare(x))`` equals ``prepare(x)``: the store holds prepared rows."""
    if not isinstance(item, dict):
        _count(stats, "not_an_object")
        return None
    case_name = _SPACES.sub(" ", str(item.get("caseName") or "")).strip()
    docket_no = str(item.get("docketNumber") or "").strip()
    court_id = str(item.get("court_id") or "").strip()
    m = _DOCKET.match(docket_no)
    if not m or m.group(2).lower() not in ("cr", "cv"):
        t = _DOCKET_TYPE.search(docket_no)
        _count(stats, f"docket_type_{t.group(1).lower()}" if t else "docket_type_other")
        return None
    if not court_id or not item.get("docket_id") or not str(item.get("docket_absolute_url") or "").startswith("/"):
        _count(stats, "no_docket")
        return None
    if _SEALED.search(case_name):
        _count(stats, "sealed")
        return None
    parts = _VERSUS.split(case_name, maxsplit=1)
    if len(parts) != 2:
        _count(stats, "no_versus")
        return None
    plaintiff, defendant_raw = parts[0].strip(" ,"), parts[1].strip()
    if _RELATOR.search(plaintiff) or "miller act" in str(item.get("suitNature") or "").lower():
        _count(stats, "relator_or_miller_act")
        return None
    agency = plaintiff_agency(plaintiff)
    if agency is None:
        _count(stats, "plaintiff_not_agency")
        return None
    if _IN_REM.search(defendant_raw) or "forfeiture" in str(item.get("cause") or "").lower():
        _count(stats, "in_rem")
        return None
    filed, ended = _iso(item.get("dateFiled")), _iso(item.get("dateTerminated"))
    if m.group(2).lower() == "cr" and filed and filed == ended:
        _count(stats, "criminal_closed_on_filing_day")     # garnishment-style dockets, not charges
        return None
    et_al = bool(_ET_AL.search(re.split(r"[(\[;]", defendant_raw, maxsplit=1)[0]))
    shown = clean_name(defendant_raw)              # the case name's defendant as shown in the title
    parties = _party_names(item.get("party"))
    defendant, reason = None, None
    if shown:
        reason = _reason(shown)
        if reason is None:
            defendant = shown
    if defendant is None and shown:
        longer = [p for p in parties if _extends(shown, p)]
        if len(longer) == 1:
            defendant = longer[0]
    if defendant is None:
        if stats is not None:
            if reason == "government":
                stats["government_skipped"] += 1
            elif reason in (None, "no_organisation_word", "person_like", "personal_capacity", "estate_or_trustee"):
                stats["persons_skipped"] += 1
        _count(stats, f"defendant_{reason or 'contact_details'}" if shown else "defendant_contact_details")
        return None
    title_side = shown if shown else defendant
    return {
        "caseName": f"{plaintiff} v. {title_side}{' et al.' if et_al else ''}",
        "agency": agency,
        "defendant": defendant,
        "docketNumber": docket_no,
        "docket_key": m.group(1).lower(),
        "kind": "criminal" if m.group(2).lower() == "cr" else "civil",
        "docket_id": item.get("docket_id"),
        "docket_absolute_url": item.get("docket_absolute_url"),
        "court_id": court_id,
        "court": str(item.get("court") or "").strip(),
        "court_citation_string": str(item.get("court_citation_string") or "").strip(),
        "dateFiled": filed,
        "dateTerminated": ended,
        "suitNature": str(item.get("suitNature") or "").strip(),
        "cause": str(item.get("cause") or "").strip(),
        "party": parties,
    }


def _iso(value) -> str | None:
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


# ---------------------------------------------------------------- fetch

def _scrub(text, token: str | None) -> str:
    text = str(text)
    if token:
        text = text.replace(token, "[token]")
    return re.sub(r"(?i)(token\s+)[A-Za-z0-9]{12,}", r"\1[token]", text)


def search_url(query: str, before: str | None = None) -> str:
    params = {"type": SEARCH_TYPE, "order_by": ORDER_BY, "q": query}
    if before:
        params[DATE_PARAM] = date.fromisoformat(before).strftime(DATE_FORMAT)
    return f"{API_URL}?{urlencode(params)}"


def _safe_next(url) -> str | None:
    """A ``next`` link is followed only when it points at the same search endpoint."""
    if not isinstance(url, str):
        return None
    p = urlparse(url)
    return url if p.scheme == "https" and p.netloc == "www.courtlistener.com" and p.path == urlparse(API_URL).path \
        else None


def _store_dir() -> Path | None:
    root = os.environ.get(ENV_CACHE, "").strip()
    return Path(root) / SOURCE_ID if root else None


def _read_state(store: Path | None) -> dict:
    try:
        state = json.loads((store / "state.json").read_text())
        return state if isinstance(state.get("cursors"), dict) else {"cursors": {}}
    except (OSError, ValueError, AttributeError, TypeError):
        return {"cursors": {}}


def _read_kept(store: Path | None) -> dict:
    kept: dict[str, dict] = {}
    try:
        with open(store / "kept.jsonl", encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                    kept[str(item["docket_id"])] = item
                except (ValueError, KeyError, TypeError):
                    continue
    except (OSError, TypeError):
        pass
    return kept


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _day_after(iso: str) -> str:
    return (date.fromisoformat(iso) + timedelta(days=1)).isoformat()


class _Budget(Exception):
    pass


def fetch(tmp_dir) -> dict[str, Path]:
    """Head pass over every query, then backfill by date until ``MAX_REQUESTS`` is spent.
    Never raises for a 429 or a missing token: what the store holds is returned for loading."""
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    token = os.environ.get(TOKEN_ENV, "").strip()
    store = _store_dir()
    state = _read_state(store)
    cursors = state["cursors"]
    kept = _read_kept(store)
    kept_before = len(kept)
    paths: dict[str, Path] = {}
    log = {"max_requests": MAX_REQUESTS, "search_type": SEARCH_TYPE, "pages": [], "queries": {},
           "stop_reason": "done", "store": bool(store), "requests": 0}
    last = [None]

    def get(url: str) -> dict | None:
        if log["requests"] >= MAX_REQUESTS:
            raise _Budget("request_budget")
        if log["requests"] and time.monotonic() - started > TIME_BUDGET_SECONDS:
            raise _Budget("time_budget")
        if last[0] is not None:
            wait = REQUEST_INTERVAL - (time.monotonic() - last[0])
            if wait > 0:
                _sleep(wait)
        last[0] = time.monotonic()
        log["requests"] += 1
        try:
            resp = http.fetch(url, timeout=60, retries=0,
                              headers={"Authorization": f"Token {token}", "Accept": "application/json"})
        except Exception as err:  # noqa: BLE001 - reported, never with the token
            raise _Budget(_scrub(f"request failed: {type(err).__name__}: {err}", token)[:300]) from None
        if resp.status == 429:
            raise _Budget("rate_limited (HTTP 429)")
        if resp.status != 200:
            raise _Budget(_scrub(f"HTTP {resp.status or 'no answer'}", token))
        try:
            data = json.loads(resp.body.decode("utf-8"))
            results = data["results"]
            if not isinstance(results, list):
                raise TypeError("results is not a list")
        except (UnicodeDecodeError, ValueError, KeyError, TypeError) as err:
            raise _Budget(_scrub(f"not a search page: {err}", token)[:200]) from None
        seq = len(log["pages"])
        path = out / f"page_{seq:04d}.json"
        path.write_bytes(resp.body)
        paths[f"page_{seq:04d}"] = path
        log["pages"].append({"url": url, "results": len(results), "count": data.get("count")})
        return data

    def keep(results, qkey) -> tuple[int, str | None, str | None]:
        """Store prepared rows; returns (rows not stored before, oldest date, newest date)."""
        new, dates = 0, []
        for item in results:
            d = _iso(item.get("dateFiled")) if isinstance(item, dict) else None
            if d:
                dates.append(d)
            if isinstance(item, dict) and str(item.get("docket_id")) not in kept:
                new += 1
            row = prepare(item)
            if row is not None and store:
                row["query"] = qkey
                kept[str(row["docket_id"])] = row
        return new, (min(dates) if dates else None), (max(dates) if dates else None)

    if not token:
        log["stop_reason"] = "no_token"
    else:
        try:
            # head pass: the newest filings of every query
            for qkey, _agency, query in QUERIES:
                cur = cursors.setdefault(qkey, {})
                q = log["queries"].setdefault(qkey, {"head_pages": 0, "date_pages": 0, "next_pages": 0,
                                                     "new_rows": 0, "stop": None})
                prev_newest = cur.get("newest") if store else None   # newest filing seen by earlier builds
                before, prev_oldest = None, None
                for _ in range(HEAD_MAX_PAGES):
                    data = get(search_url(query, before))
                    q["head_pages"] += 1
                    new, oldest, newest = keep(data["results"], qkey)
                    q["new_rows"] += new
                    if newest and (not cur.get("newest") or newest > cur["newest"]):
                        cur["newest"] = newest
                    if oldest and not cur.get("oldest"):
                        cur["oldest"] = oldest
                    if not data["results"]:
                        cur["done"] = True
                        break
                    # go on only while the page is wholly newer than what earlier builds reached
                    if not prev_newest or not oldest or oldest <= prev_newest:
                        break
                    if prev_oldest and oldest >= prev_oldest:
                        break                      # no progress by date: the backfill handles it
                    before, prev_oldest = _day_after(oldest), oldest
            # backfill: each query pages backwards by date, round robin
            active = [qt for qt in QUERIES if not cursors.get(qt[0], {}).get("done")]
            pending_next: dict[str, str] = {}
            while active:
                for qt in list(active):
                    qkey, _agency, query = qt
                    cur = cursors.setdefault(qkey, {})
                    q = log["queries"][qkey]
                    nxt = pending_next.pop(qkey, None)
                    if nxt:
                        data = get(nxt)
                        q["next_pages"] += 1
                    elif cur.get("oldest"):
                        data = get(search_url(query, _day_after(cur["oldest"])))
                        q["date_pages"] += 1
                    else:
                        active.remove(qt)
                        continue
                    new, oldest, newest = keep(data["results"], qkey)
                    q["new_rows"] += new
                    if not nxt and newest and newest > _day_after(cur["oldest"]):
                        q["filed_before_ignored"] = q.get("filed_before_ignored", 0) + 1
                    if not data["results"]:
                        cur["done"] = True
                        q["stop"] = "no_more_rows"
                        active.remove(qt)
                    elif oldest and oldest < cur["oldest"]:
                        cur["oldest"] = oldest
                    else:
                        follow = _safe_next(data.get("next"))
                        if follow:
                            pending_next[qkey] = follow
                            q["fallback_to_next"] = q.get("fallback_to_next", 0) + 1
                        else:
                            cur["done"] = True
                            q["stop"] = "no_older_rows"
                            active.remove(qt)
        except _Budget as stop:
            log["stop_reason"] = str(stop)
    if store:
        store.mkdir(parents=True, exist_ok=True)
        with open(store / "kept.jsonl", "w", encoding="utf-8") as fh:
            for item in kept.values():
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        (store / "state.json").write_text(json.dumps({"cursors": cursors}))
        kept_path = out / f"{STORE_KEY}.json"
        kept_path.write_text(json.dumps({"results": list(kept.values())}, ensure_ascii=False), encoding="utf-8")
        paths[STORE_KEY] = kept_path
        log["kept"] = {"before": kept_before, "after": len(kept)}
        log["cursors"] = cursors
    if not paths and log["stop_reason"] not in ("done", "no_token", "request_budget") \
            and not log["stop_reason"].startswith("rate_limited"):
        raise RuntimeError(f"CourtListener search: {_scrub(log['stop_reason'], token)}")
    log["seconds"] = round(time.monotonic() - started, 1)
    log_path = out / "fetch_log.json"
    log_path.write_text(_scrub(json.dumps(log, indent=1), token))
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _title(row: dict) -> str:
    where = ", ".join(x for x in (row["court_citation_string"], f"No. {row['docketNumber']}") if x)
    return f"{row['caseName']} ({where})"


def _docket_order(row: dict) -> tuple:
    d = str(row["docket_id"])
    return (0, int(d), "") if d.isdigit() else (1, 0, d)


def build(rows: list[dict]) -> tuple[dict, list[dict]]:
    """One record from the prepared rows of one case (same court and docket number)."""
    rows = sorted(rows, key=_docket_order)
    first = rows[0]
    terminated = max((r["dateTerminated"] for r in rows if r.get("dateTerminated")), default=None)
    filed = min((r["dateFiled"] for r in rows if r.get("dateFiled")), default=None)
    native = f"{first['court_id']}:{first['docket_key']}"
    listed = any(any(_same(first["defendant"], p) for p in r.get("party") or []) for r in rows)
    extra = {"court_id": first["court_id"], "court": first["court"], "docket_number": first["docketNumber"],
             "docket_ids": sorted({r["docket_id"] for r in rows}, key=lambda d: _docket_order({"docket_id": d})),
             "suit_nature": first["suitNature"],
             "cause": first["cause"], "defendant_in_party_list": listed, "official_url_kind": "courtlistener_docket",
             "status_basis": "CourtListener dateTerminated"}
    record = {
        "record_id": f"{SOURCE_ID}:{native}", "native_id": native,
        "record_type": f"court_case_{first['kind']}", "agency": first["agency"], "title": _title(first),
        "summary": CASE_NOTE, "event_date": filed, "resolved_date": terminated,
        "status": "closed" if terminated else "open", "amount_usd": None, "amount_kind": None,
        "name_as_written": first["defendant"], "addr_state": None, "addr_city": None, "addr_postal": None,
        "official_url": SITE_URL + first["docket_absolute_url"], "extra_json": _records.compact_json(extra),
    }
    parties = [{"role": "defendant", "name": first["defendant"], "norm": name_key(first["defendant"])}]
    return record, parties


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"pages_read": 0, "pages_bad": 0, "rows_read": 0, "rows_prepared": 0, "store_rows": 0,
                  "duplicate_docket_ids": 0, "duplicate_dockets_same_case": 0, "records_loaded": 0,
                  "records_by_type": {}, "records_by_agency": {}, "parties_stored": 0, "persons_skipped": 0,
                  "government_skipped": 0, "skipped": {}, "date_range": None, "api_counts": {}, "fetch_log": None})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load the fetched pages (``page_NNNN``) and the store (``store``). ``limit`` caps the
    rows read. Never withdraws: the store grows and pages move each build."""
    when = _now()
    stats = _new_stats()
    if paths.get("fetch_log") and Path(paths["fetch_log"]).exists():
        log = json.loads(Path(paths["fetch_log"]).read_text())
        stats["fetch_log"] = {k: log.get(k) for k in ("stop_reason", "seconds", "requests", "max_requests",
                                                      "search_type", "queries", "kept", "cursors")}
        urls = [pg.get("url") for pg in log.get("pages") or []]
    else:
        urls = []
    files = sorted((k, Path(p)) for k, p in paths.items() if k.startswith("page_"))
    if paths.get(STORE_KEY):
        files.append((STORE_KEY, Path(paths[STORE_KEY])))
    cases: dict[str, dict] = {}
    by_docket: set = set()
    dates: list[str] = []
    try:
        _records.upsert_source(con, SOURCE)
        for key, path in files:
            if limit is not None and stats["rows_read"] >= limit:
                break
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                results = data["results"]
            except (OSError, ValueError, KeyError, TypeError):
                stats["pages_bad"] += 1
                continue
            stats["pages_read"] += 1
            if key == STORE_KEY:
                url = API_URL
            else:
                n = int(key.split("_")[1])
                url = urls[n] if n < len(urls) and urls[n] else API_URL
                if data.get("count") is not None:
                    stats["api_counts"][url] = data.get("count")
            capture_id = _records.capture(con, SOURCE_ID, url, path, when)
            for item in results:
                if limit is not None and stats["rows_read"] >= limit:
                    break
                stats["rows_read"] += 1
                if key == STORE_KEY:
                    stats["store_rows"] += 1
                did = item.get("docket_id") if isinstance(item, dict) else None
                if did is not None and did in by_docket:
                    stats["duplicate_docket_ids"] += 1
                    continue
                by_docket.add(did)
                row = prepare(item, stats)
                if row is None:
                    continue
                stats["rows_prepared"] += 1
                case = f"{row['court_id']}:{row['docket_key']}"
                if case in cases:
                    stats["duplicate_dockets_same_case"] += 1
                    cases[case]["rows"].append(row)
                else:
                    cases[case] = {"rows": [row], "capture_id": capture_id}
        for n, (case, entry) in enumerate(sorted(cases.items()), 1):
            record, parties = build(entry["rows"])
            _records.write(con, SOURCE_ID, record, parties, entry["capture_id"], when, stats)
            stats["records_loaded"] += 1
            stats["parties_stored"] += len(parties)
            stats["records_by_type"][record["record_type"]] = stats["records_by_type"].get(record["record_type"], 0) + 1
            stats["records_by_agency"][record["agency"]] = stats["records_by_agency"].get(record["agency"], 0) + 1
            if record["event_date"]:
                dates.append(record["event_date"])
            if n % COMMIT_EVERY == 0:
                con.commit()
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    if dates:
        stats["date_range"] = [min(dates), max(dates)]
    return stats
