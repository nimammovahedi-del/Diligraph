"""Justice Department press releases whose headline names an organisation.

Source: the justice.gov press release API, ``/api/v1/press_releases.json``. Seen in the
samples (2026-11-28): ``metadata.resultset`` {count, pagesize, page}, ``results[]`` sorted
newest first with ``sort=date&direction=DESC``; ``pagesize=50``; ``page=N`` counts from 0;
``fields=title,date,url,uuid,component,topic,number`` works and cuts a page from about
260 KB to about 28 KB, so that is the call made here. Per release: ``uuid``; ``title``
(HTML entities such as ``&amp;`` and ``&#039;`` left in, sometimes padded with spaces);
``date`` a Unix timestamp as a string (noon UTC in the samples); ``url`` the release's own
page; ``number`` the press release number or ""; ``component`` a list of {uuid, name};
``topic`` a list of {uuid, name} or the empty string "".

Scope
    The API holds about 276,700 releases, nearly all about individuals. ``fetch`` reads the
    newest ``MAX_PAGES`` pages (50 releases each: about 5,000 releases). At the volume in the
    samples (about 100 releases per weekday) that is roughly the last 10 to 14 weeks; the
    date range actually covered is in ``stats["date_range"]``. A page takes about 2-3 s
    (the API reports 1.5-2.3 s of execution time, plus ``http`` pacing of 0.5 s per host),
    so the cap is about 5 minutes; ``TIME_BUDGET_SECONDS`` stops earlier if the API is slow.
    Paging stops at the first page that is not HTTP 200 / not JSON / empty (page 0 failing
    raises). What happened is written to ``fetch_log.json`` and copied into the stats.

What is stored
    Only releases whose TITLE names at least one organisation (``title_orgs``). Everything
    else is counted (``releases_without_org``) and not stored. One `record` per such release:
    record_id ``doj_press:<uuid>``; record_type ``press_release``; agency ``DOJ``; title the
    headline as published (entities decoded, spaces collapsed; a headline can also name a
    person, as published by DOJ); event_date the ``date`` as a UTC date; status NULL;
    amount_usd NULL (no amounts are parsed from headlines); official_url the release's
    ``url``; summary NULL; extra_json {components, topics, press_release_number,
    org_roles}.

Organisation names in titles (``title_orgs``), conservative by design
    A candidate ends in an organisation word (``END_WORDS``: Inc., Corp., Corporation, Co.,
    Company, LLC, L.L.C., LLP, L.P., Ltd., Limited, PLC, PLLC, N.A., S.A., GmbH, Bank, Bancorp,
    Holdings; all in ``match.ORG_MARKERS``) that is capitalised and ends the capitalised run
    (the next word is lower case, punctuation, the end, or a headline word such as
    "Agrees"/"to"/"CEO"; "Bank Fraud" is therefore not a name). From there it extends left
    over capitalised words, "&", and the connectors "of"/"de"/"the" inside a name, and stops
    at headline words (``STOP_WORDS``: verbs, prepositions, roles such as Owner/CEO, "Former",
    "-Based"). ", Inc." style suffixes after a comma stay with their name. The candidate is
    then dropped (counted in ``candidates_rejected``) when it has no distinctive word (every
    word other than the organisation word is generic, a state name or a headline word:
    "Texas Company", "Logistics Company"), when a word-type ending (Company, Bank, Bancorp,
    Holdings) has fewer than two words before it, or when ``_strictnames.org_reason`` rejects
    it: government bodies, courts and DOJ components are not parties
    (``government_skipped``); persons are never stored (``persons_skipped``).

Party role
    ``defendant`` when the organisation is the subject of the headline (no verb before it,
    as in "Acme Corp. Agrees to Pay ...") or follows "Against", "Sues", "Charges", "Indicts",
    "With" (a settlement with) and the like; otherwise ``mentioned`` (for example the
    employer in "Former Acme Inc. Employee Sentenced", or a company robbed or defrauded), so
    that matching, which reads only defendant/respondent parties, does not treat a victim as
    the subject. The role and reason of each party are in extra_json["org_roles"].

Idempotency
    Upserts through ``_records``. The window moves every build, so releases that fall out of
    it are NOT withdrawn (no withdrawal is ever run for this source).
"""
from __future__ import annotations

import html
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from .. import http
from ..normalize import name_key
from . import _strictnames, _records

SOURCE_ID = "doj_press"
API_URL = "https://www.justice.gov/api/v1/press_releases.json"
FIELDS = "title,date,url,uuid,component,topic,number"
PAGE_SIZE = 50
MAX_PAGES = 330
TIME_BUDGET_SECONDS = 720
COMMIT_EVERY = 500

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "Justice Department press releases naming an organisation",
    "publisher": "U.S. Department of Justice",
    "home_url": "https://www.justice.gov/news",
    "licence": "Public domain (U.S. government work)",
    "access": "api",
    "refresh_cadence": "daily",
    "coverage_note": (f"The newest {MAX_PAGES * PAGE_SIZE:,} press releases of the Justice Department and the U.S. "
                      "Attorneys' offices at each build (roughly the last three months), kept only when the "
                      "headline names a company or other organisation. A press release reports what DOJ "
                      "announced (a charge, plea, verdict, settlement or other step), not a final finding."),
    "known_gaps": ("Older releases are not read. Organisation names are taken from headlines only, "
                   "conservatively: a company named without a legal-form word or a word such as Bank, or "
                   "described rather than named (\"a Houston company\"), is missed. Organisations that are only "
                   "mentioned in a headline (for example an employer or a victim) are kept with the role "
                   "'mentioned' and are not matched. Individuals are never stored as parties."),
}

# ---------------------------------------------------------------- title parsing

# Final words of an organisation name (upper case, dots removed). All are in ORG_MARKERS.
FORM_ENDS = frozenset("INC INCORPORATED CORP CORPORATION CO LLC LLP LP LLLP LTD LIMITED PLC PLLC NA SA GMBH".split())
WORD_ENDS = frozenset("COMPANY BANK BANCORP HOLDINGS".split())
END_WORDS = FORM_ENDS | WORD_ENDS
DOTTED_ONLY = frozenset(("NA", "SA"))      # only as N.A. / S.A., never "Na" / "SA"
COMMA_SUFFIXES = FORM_ENDS
CONNECTORS = frozenset("of de del la du the van von".split())

VERBS = frozenset("""
agrees agree agreed pays pay paid settles settle settled pleads plead pleaded pled sentenced charged indicted
convicted ordered fined admits admit admitted enters enter entered resolves resolve resolved files file filed
sues sue sued announces announce announced reaches reach reached obtains obtain obtained secures secure secured
recovers recover recovered accused arrested found guilty acquitted barred banned debarred excluded
fraudulently defrauding defrauded defraud robbing robbed rob stealing stole steal embezzling embezzled
targeting targeted impersonating hacking hacked extorting extorted bribing bribed kicking cheating
receives receive received awarded awards award joins join returns return seeks seek sought faces face
named names charges indicts indictment conviction settlement agreement complaint lawsuit suit plea verdict
robs steals stole defrauds scams scammed bribes threatens threatened attacks attacked assaults assaulted kills
killed murders sells sold buys bought smuggles smuggled exports exported imports imported ships shipped uses used
operates operated runs ran owns owned
must will to be is are was were has have had
""".split())
PERSON_NOUNS = frozenset("""
man men woman women resident residents felon felons couple doctor doctors physician
physicians nurse nurses pharmacist pharmacists lawyer lawyers teen teens juvenile defendant defendants inmate
inmates alien aliens father son mother daughter husband wife individual individuals
person persons pastor dentist chiropractor
""".split())
SUBJECT_CUES = frozenset("""
against sues sue sued charges charged indicts indicted with fines fined convicts convicted orders ordered
bars barred debars debarred enjoins enjoined
""".split())
ROLE_NOUNS = frozenset("""
owner owners ceo cfo coo cto executive executives exec president vice founder founders cofounder co-founder
officer officers employee employees manager managers director directors chairman chairwoman chair worker
workers contractor salesman saleswoman agent agents partner accountant engineer trader traders broker
brokers representative representatives official officials leader leaders member members boss head
subsidiary subsidiaries affiliate affiliates unit units customer customers client clients investor investors
shareholder shareholders account accounts branch teller tellers
""".split())
DESCRIPTORS = frozenset("""
former ex onetime one-time two three four five six seven eight nine ten its their his her a an and or but
for from by in on at into over under after before during between involving including regarding concerning
about across among amid as than that this these those who which whose while when where because if not no
v vs versus local area based
""".split())
STOP_WORDS = VERBS | ROLE_NOUNS | DESCRIPTORS | SUBJECT_CUES | PERSON_NOUNS
STATE_NAMES = frozenset("""
ALABAMA ALASKA ARIZONA ARKANSAS CALIFORNIA COLORADO CONNECTICUT DELAWARE FLORIDA GEORGIA HAWAII IDAHO ILLINOIS
INDIANA IOWA KANSAS KENTUCKY LOUISIANA MAINE MARYLAND MASSACHUSETTS MICHIGAN MINNESOTA MISSISSIPPI MISSOURI
MONTANA NEBRASKA NEVADA HAMPSHIRE JERSEY MEXICO YORK CAROLINA DAKOTA OHIO OKLAHOMA OREGON PENNSYLVANIA RHODE
ISLAND TENNESSEE TEXAS UTAH VERMONT VIRGINIA WASHINGTON WISCONSIN WYOMING COLUMBIA PUERTO RICO GUAM
CHINESE MEXICAN CANADIAN INDIAN RUSSIAN IRANIAN SWISS GERMAN BRITISH JAPANESE KOREAN FOREIGN DOMESTIC
LOCAL AREA REGIONAL MAJOR LARGE SMALL PRIVATE PUBLIC FAMILY OWNED BASED
""".split())

_TOKEN = re.compile(r"&|[^\W_][\w.'’+\-]*", re.UNICODE)
_SPACES = re.compile(r"\s+")


def clean_title(raw) -> str:
    return _SPACES.sub(" ", html.unescape(raw if isinstance(raw, str) else "")).strip()


def _norm(tok: str) -> str:
    t = tok.strip(".").replace("’", "'")
    if t.lower().endswith("'s"):
        t = t[:-2]
    return t.replace(".", "").upper()


def _is_cap(tok: str) -> bool:
    return tok[:1].isupper() or tok[:1].isdigit()


def _possessive(tok: str) -> bool:
    return tok.replace("’", "'").lower().rstrip(".").endswith("'s")


def _is_end(tok: str) -> bool:
    if not _is_cap(tok):
        return False
    n = _norm(tok)
    if n not in END_WORDS:
        return False
    if n in DOTTED_ONLY and tok.count(".") < 2:
        return False
    if n == "CO" and not tok.rstrip("'s’").endswith("."):
        return False                       # "Co." only; "CO" may be Colorado
    return True


def _stop(tok: str) -> bool:
    low = tok.lower().strip(".").replace("’", "'")
    if low in STOP_WORDS:
        return True
    return low.endswith("-based") or low.endswith("-area") or low.startswith("ex-")


def title_orgs(title: str, stats: dict | None = None) -> list[dict]:
    """Organisation names in a headline: [{"name", "role", "why"}], conservative."""
    toks = [(m.group(0), m.start(), m.end()) for m in _TOKEN.finditer(title)]
    spans = []
    for i, (tok, _s, end) in enumerate(toks):
        if not _is_end(tok):
            continue
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        gap_after = title[end:nxt[1]] if nxt else ""
        if nxt and not gap_after.strip() and not _possessive(tok) and _is_cap(nxt[0]) and not _stop(nxt[0]) \
                and nxt[0] != "&" and not _is_end(nxt[0]):
            continue                       # "Bank Fraud": the capitalised run goes on
        if nxt and not gap_after.strip() and _is_end(nxt[0]):
            continue                       # "Holdings Inc.": end at the later word
        j = i
        while j > 0:
            prev, _ps, pend = toks[j - 1]
            gap = title[pend:toks[j][1]]
            if gap.strip() == "," and _norm(toks[j][0]) in COMMA_SUFFIXES and j == i:
                j -= 1                     # "Acme, Inc."
                continue
            if gap.strip():
                break
            if prev == "&" or (prev.lower() in CONNECTORS and j - 1 > 0 and _is_cap(toks[j - 2][0])):
                j -= 1
                continue
            if not _is_cap(prev) or _stop(prev) or _possessive(prev):
                break
            j -= 1
        while j < i and (toks[j][0] == "&" or toks[j][0].lower() in CONNECTORS):
            j += 1
        spans.append((j, i))
    # keep only spans not contained in another
    spans = [s for s in spans if not any(o != s and o[0] <= s[0] and s[1] <= o[1] for o in spans)]
    found, seen = [], set()
    for j, i in spans:
        name = title[toks[j][1]:toks[i][2]]
        name = trim_name(re.sub(r"['’]s$", "", name).strip())
        reason = _reject(toks, j, i, name)
        if reason:
            if stats is not None:
                if reason == "government":
                    stats["government_skipped"] += 1
                elif reason in ("no_organisation_word", "person_like", "personal_capacity", "estate_or_trustee"):
                    stats["persons_skipped"] += 1
                stats["candidates_rejected"][reason] = stats["candidates_rejected"].get(reason, 0) + 1
            continue
        key = name_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        role, why = _role(toks, j, i)
        if title.lower().startswith(("statement ", "readout ")):
            role, why = "mentioned", "statement_headline"      # a closing statement is not a case
        found.append({"name": name, "role": role, "why": why})
    return found


# A headline subject with no legal form ("Walmart Agrees to Pay ...") is kept only when it is,
# word for word, the name of a listed company already in the database, and the verb is one a
# settlement headline uses. Nothing else about the release is stored for other subjects.
_SUBJECT = re.compile(r"^(.{2,80}?)\s+(?:agrees?\s+to|to\s+pay|pays|will\s+pay|settles?|to\s+settle|resolves?|to\s+resolve)\b",
                      re.IGNORECASE)
KIND_WORDS = frozenset("""
supplier provider company manufacturer distributor contractor maker firm chain operator organization retailer
insurer giant producer developer seller dealer wholesaler subcontractor conglomerate
""".split())
_LEADS = re.compile(r"^(?:(?:proposed\s+)?(?:acquisition|merger|purchase|sale|investigation)\s+of|subsidiary\s+of)\s+",
                    re.IGNORECASE)


def trim_name(name: str) -> str:
    """Drop a lead-in that is not part of the name: "HVAC Supplier Johnson Controls Inc."
    -> "Johnson Controls Inc."; "Merger of Seismic Software Inc." -> "Seismic Software Inc."."""
    name = _LEADS.sub("", name).strip()
    words = name.split()
    for k in range(len(words) - 2, -1, -1):
        if words[k].lower().strip(",.") in KIND_WORDS:
            rest = " ".join(words[k + 1:])
            if len(name_key(rest).split()) >= 1 and _strictnames.org_reason(rest) is None:
                return rest
            break
    return name


def known_subject(title: str, known: set | frozenset) -> str | None:
    """The headline's subject when it is a listed company's name, else None."""
    m = _SUBJECT.match(title)
    if not m or not known:
        return None
    words = m.group(1).strip(" ,").split()
    if not words or len(words) > 8:
        return None
    options = [words]
    for k, w in enumerate(words[:-1]):
        if w.lower().strip(",.") in KIND_WORDS:
            options.append(words[k + 1:])
    for opt in options:
        name = " ".join(opt)
        key = name_key(name)
        if key in known and (len(key) >= 3) and all(_is_cap(t) or t == "&" for t in opt):
            return name
    return None


def known_company_keys(con) -> frozenset:
    """Name keys of entities that carry a stock ticker (legal and former names)."""
    try:
        rows = con.execute("""SELECT DISTINCT n.name_norm FROM entity_name n
                              JOIN entity_identifier i ON i.entity_id = n.entity_id AND i.scheme = 'ticker'
                              WHERE n.name_kind IN ('legal', 'former')""").fetchall()
    except Exception:
        return frozenset()
    return frozenset(r[0] for r in rows if r[0])


def _reject(toks, j, i, name) -> str | None:
    body = [_norm(t[0]) for t in toks[j:i] if t[0] != "&" and t[0].lower() not in CONNECTORS]
    end = _norm(toks[i][0])
    distinctive = [w for w in body if w not in _strictnames.ORG_MARKERS and w not in STATE_NAMES
                   and w.lower() not in STOP_WORDS and w not in _GENERIC_EXTRA]
    if not distinctive:
        return "no_distinctive_word"
    if end in WORD_ENDS and len(body) < 2:
        return "too_short_for_word_ending"
    return _strictnames.org_reason(name)


_GENERIC_EXTRA = frozenset("THE AND OF DE US USA U S".split())


def _role(toks, j, i) -> tuple[str, str]:
    nxt = toks[i + 1][0].lower().strip(".") if i + 1 < len(toks) else ""
    if nxt in ROLE_NOUNS or _possessive(toks[i][0]):
        return "mentioned", "followed_by_role_word"
    k = j - 1
    while k >= 0 and toks[k][0].lower() in ("the", "a", "an", "its"):
        k -= 1
    before = toks[k][0].lower().strip(".") if k >= 0 else ""
    if before in ("former", "ex") or before in ROLE_NOUNS or (before == "of" and k > 0
                                                               and toks[k - 1][0].lower() in ROLE_NOUNS):
        return "mentioned", "preceded_by_role_word"
    if before in SUBJECT_CUES:
        return "defendant", f"after_{before}"
    if not any(t[0].lower().strip(".") in VERBS for t in toks[:j]):
        return "defendant", "headline_subject"
    return "mentioned", "after_verb"


# ---------------------------------------------------------------- fetch

# The feed is mostly cases against individuals, so the newest pages alone hold few company
# names. The API can filter on words in the headline (``parameters[title]``), which reaches
# company releases across the whole archive. Each query is paged newest first.
LATEST_PAGES = 10
TITLE_QUERIES = ("Inc.", "Inc", "Corp", "Corporation", "LLC", "Corp.", "Co.", "Ltd.", "LLP", "L.P.", "Holdings",
                 "agrees to pay", "agree to pay", "Company", "Bank", "to pay", "settle", "settles")
PAGES_PER_QUERY = 60


def page_url(page: int, title: str | None = None) -> str:
    params = {"pagesize": PAGE_SIZE}
    if page:
        params["page"] = page
    params.update({"sort": "date", "direction": "DESC"})
    if title:
        params["parameters[title]"] = title
    params["fields"] = FIELDS
    return f"{API_URL}?{urlencode(params, safe=',[]')}"


def _get_page(url: str) -> tuple[bytes | None, int, str | None]:
    resp = http.fetch(url, timeout=60, headers={"Accept": "application/json"})
    if resp.status != 200:
        return None, 0, f"HTTP {resp.status or 'no answer'}"
    try:
        n = len(json.loads(resp.body.decode("utf-8")).get("results") or [])
    except (UnicodeDecodeError, ValueError, AttributeError) as err:
        return None, 0, f"not JSON: {err}"[:200]
    return resp.body, n, None


ENV_CACHE = "DILIGRAPH_CACHE"       # set by the build: a directory kept between builds
HEAD_PAGES = 2                      # with a store: newest pages of each headline search, every build
STORE_KEY = "page_9999"             # the releases kept from earlier builds, read like one more page


def _store_dir() -> Path | None:
    root = os.environ.get(ENV_CACHE, "").strip()
    return Path(root) / SOURCE_ID if root else None


def _worth_keeping(item) -> bool:
    """A release goes into the store only when its headline may name a company."""
    if not isinstance(item, dict) or not item.get("uuid"):
        return False
    title = clean_title(item.get("title"))
    return bool(_SUBJECT.match(title) or title_orgs(title))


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
                    kept[item["uuid"]] = item
                except (ValueError, KeyError, TypeError):
                    continue
    except (OSError, TypeError):
        pass
    return kept


def fetch(tmp_dir) -> dict[str, Path]:
    """Without a store: the newest pages, then each headline search from its first page.
    With a store (``DILIGRAPH_CACHE``): the newest pages and the head of each search, then each
    search is continued from where the last build stopped, so the archive fills in over builds.
    Releases whose headline may name a company are kept in the store and read again each build."""
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    store = _store_dir()
    state = _read_state(store)
    cursors = state["cursors"]
    kept = _read_kept(store)
    kept_before = len(kept)
    paths: dict[str, Path] = {}
    log = {"max_pages": MAX_PAGES, "page_size": PAGE_SIZE, "pages": [], "queries": {}, "stop_reason": "done",
           "store": bool(store)}
    seq = 0
    plans = [(None, 0, LATEST_PAGES)]
    if store:
        plans += [(q, 0, HEAD_PAGES) for q in TITLE_QUERIES]
        plans += [(q, max(int(cursors.get(q) or 0), HEAD_PAGES), None) for q in TITLE_QUERIES
                  if cursors.get(q) != "done"]
    else:
        plans += [(q, 0, PAGES_PER_QUERY) for q in TITLE_QUERIES]
    for title, first, cap in plans:
        deep = cap is None
        label = (title or "(newest)") + (" (continued)" if deep else "")
        why = "page_cap"
        got = 0
        page = first
        while cap is None or page < first + cap:
            if seq >= MAX_PAGES:
                why = log["stop_reason"] = "page_cap"
                break
            if seq and time.monotonic() - started > TIME_BUDGET_SECONDS:
                why = log["stop_reason"] = "time_budget"
                break
            url = page_url(page, title)
            body, n, problem = _get_page(url)
            if problem:
                if seq == 0:
                    raise RuntimeError(f"DOJ press release API page 0: {problem}")
                why = f"page {page}: {problem}"
                break
            path = out / f"page_{seq:04d}.json"
            path.write_bytes(body)
            paths[f"page_{seq:04d}"] = path
            log["pages"].append({"page": page, "title": title, "url": url, "results": n})
            if store:
                for item in json.loads(body.decode("utf-8")).get("results") or []:
                    if _worth_keeping(item):
                        kept[item["uuid"]] = {k: item.get(k) for k in FIELDS.split(",")}
            seq += 1
            got += 1
            page += 1
            if deep:
                cursors[title] = page
            if n < PAGE_SIZE:
                why = "short_page"
                if deep:
                    cursors[title] = "done"
                break
        log["queries"][label] = {"pages": got, "stop": why, **({"from_page": first} if deep else {})}
        if log["stop_reason"] != "done":
            break
        if title is None and not TITLE_QUERIES:
            log["stop_reason"] = why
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
    log["seconds"] = round(time.monotonic() - started, 1)
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1))
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def event_date(value) -> str | None:
    try:
        ts = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()


def _names(items) -> list[str]:
    if not isinstance(items, list):
        return []
    return [clean_title(x.get("name")) for x in items if isinstance(x, dict) and x.get("name")]


_MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?(million|billion|thousand|m|b|k)?\b(\+)?", re.IGNORECASE)
_PAY_WORDS = re.compile(r"\b(?:pays?|paid|settles?|settlement|penalty|penalties|fined?|forfeits?|restitution|resolves?)\b",
                        re.IGNORECASE)
_SCALE = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "billion": 1e9, "b": 1e9}


def headline_amount(title: str) -> float | None:
    """The dollar figure of a settlement headline, when it states exactly one ("Agrees to Pay
    $5 Million"). None for two or more figures, or a headline with no payment word."""
    if not _PAY_WORDS.search(title):
        return None
    found = _MONEY.findall(title)
    if len(found) != 1:
        return None
    number, scale, _plus = found[0]
    try:
        value = float(number.replace(",", "")) * _SCALE.get(scale.lower(), 1.0)
    except ValueError:
        return None
    return value if 1_000 <= value <= 100e9 else None


def build(item: dict, stats: dict, known=frozenset()) -> tuple[dict, list[dict]] | None:
    uuid = (item.get("uuid") or "").strip()
    url = (item.get("url") or "").strip()
    title = clean_title(item.get("title"))
    if not uuid:
        stats["skipped"]["no_uuid"] = stats["skipped"].get("no_uuid", 0) + 1
        return None
    if not url.startswith("https://www.justice.gov/"):
        stats["skipped"]["no_url"] = stats["skipped"].get("no_url", 0) + 1
        return None
    orgs = title_orgs(title, stats)
    if not any(o["role"] == "defendant" for o in orgs):
        subject = known_subject(title, known)
        if subject and name_key(subject) not in {name_key(o["name"]) for o in orgs}:
            orgs.insert(0, {"name": subject, "role": "defendant", "why": "listed_company_subject"})
            stats["listed_company_subjects"] += 1
    if not orgs:
        stats["releases_without_org"] += 1
        return None
    date = event_date(item.get("date"))
    if date is None:
        stats["bad_dates"] += 1
    # a figure is kept only when a company is the subject, so it is that company's payment
    amount = headline_amount(title) if orgs[0]["role"] == "defendant" and \
        sum(o["role"] == "defendant" for o in orgs) == 1 else None
    if amount is not None:
        stats["with_amount"] += 1
    extra = {"components": _names(item.get("component")), "topics": _names(item.get("topic")),
             "press_release_number": (item.get("number") or "").strip(),
             "org_roles": [{"name": o["name"], "role": o["role"], "why": o["why"]} for o in orgs]}
    record = {
        "record_id": f"{SOURCE_ID}:{uuid}", "native_id": uuid, "record_type": "press_release", "agency": "DOJ",
        "title": title, "summary": None, "event_date": date, "resolved_date": None, "status": None,
        "amount_usd": amount, "amount_kind": "amount_in_headline" if amount is not None else None,
        "name_as_written": orgs[0]["name"], "addr_state": None,
        "addr_city": None, "addr_postal": None, "official_url": url, "extra_json": _records.compact_json(extra),
    }
    parties = [{"role": o["role"], "name": o["name"], "norm": name_key(o["name"])} for o in orgs]
    return record, parties


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"pages_read": 0, "pages_bad": 0, "releases_read": 0, "records_loaded": 0,
                  "releases_without_org": 0, "duplicates": 0, "skipped": {}, "parties_stored": 0,
                  "parties_by_role": {}, "persons_skipped": 0, "government_skipped": 0,
                  "candidates_rejected": {}, "bad_dates": 0, "listed_company_subjects": 0, "with_amount": 0,
                  "same_matter_duplicates": 0, "known_company_keys": 0, "date_range": None, "api_count": None,
                  "fetch_log": None})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load the fetched pages (keys ``page_NNNN``; ``fetch_log`` optional). ``limit`` caps
    the releases read. Never withdraws (the window moves each build)."""
    when = _now()
    stats = _new_stats()
    pages = sorted((k, Path(p)) for k, p in paths.items() if k.startswith("page_"))
    if paths.get("fetch_log") and Path(paths["fetch_log"]).exists():
        log = json.loads(Path(paths["fetch_log"]).read_text())
        stats["fetch_log"] = {k: log.get(k) for k in ("stop_reason", "seconds", "max_pages")}
        stats["fetch_log"]["pages_fetched"] = len(log.get("pages") or [])
        stats["fetch_log"]["queries"] = log.get("queries")
        stats["fetch_log"]["kept"] = log.get("kept")
        stats["fetch_log"]["cursors"] = log.get("cursors")
        urls = [pg.get("url") for pg in log.get("pages") or []]
    else:
        urls = []
    seen: set[str] = set()
    dates: list[str] = []
    known = known_company_keys(con)
    stats["known_company_keys"] = len(known)
    matters: set[tuple] = set()
    try:
        _records.upsert_source(con, SOURCE)
        for key, path in pages:
            if limit is not None and stats["releases_read"] >= limit:
                break
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                results = data["results"]
            except (ValueError, KeyError, TypeError):
                stats["pages_bad"] += 1
                continue
            stats["pages_read"] += 1
            if stats["api_count"] is None:
                stats["api_count"] = ((data.get("metadata") or {}).get("resultset") or {}).get("count")
            page_no = int(key.split("_")[1])
            capture_id = _records.capture(con, SOURCE_ID, API_URL if key == STORE_KEY else urls[page_no]
                                           if page_no < len(urls) and urls[page_no] else page_url(page_no), path, when)
            for item in results:
                if limit is not None and stats["releases_read"] >= limit:
                    break
                if not isinstance(item, dict):
                    continue
                stats["releases_read"] += 1
                d = event_date(item.get("date"))
                if d:
                    dates.append(d)
                built = build(item, stats, known)
                if built is None:
                    continue
                record, parties = built
                if record["native_id"] in seen:
                    stats["duplicates"] += 1
                    continue
                seen.add(record["native_id"])
                # Main Justice and a US Attorney's office often publish the same matter twice.
                matter = (record["event_date"], tuple(sorted(p["norm"] for p in parties if p["role"] == "defendant")))
                if matter[0] and matter[1]:
                    if matter in matters:
                        stats["same_matter_duplicates"] += 1
                        continue
                    matters.add(matter)
                _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
                stats["records_loaded"] += 1
                stats["parties_stored"] += len(parties)
                for p in parties:
                    stats["parties_by_role"][p["role"]] = stats["parties_by_role"].get(p["role"], 0) + 1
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
