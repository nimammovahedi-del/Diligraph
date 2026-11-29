"""Wikidata labels and aliases of listed companies, as extra names of the SEC entity with the
same CIK (so a record or headline that says "Lowe's" or "Office Depot" finds the filer).

Source card ``wikidata_brands``. Wikidata data is CC0. Writes only ``entity_name`` rows
(name_kind 'trading', source ``wikidata_brands``) on EXISTING SEC entities; it never creates an
entity or an identifier and never decides a match.

Query
-----
SPARQL at ``ENDPOINT``: items with an SEC CIK (P5531) and a stock exchange (P414, listed),
that are not humans (P31 Q5), with their English label and English aliases (``QUERY``, one
row per item and CIK, aliases joined with "|", as in the sample). One query over all items may
time out, so ``fetch`` pages by CIK range (``CIK_RANGES``, the CIK read as a number); a range
that fails is split in two (``MAX_SPLITS`` deep), and the whole fetch is capped at
``MAX_REQUESTS`` requests. Any range that still fails raises (the collector is optional; the
rows of the last good run stay). Requests carry the generic client name only (``USER_AGENT``),
never a contact address.

Screening (each skip counted in ``stats["skipped"]``)
-----------------------------------------------------
For each name (label, then aliases):
  * ``label_is_an_item_id`` (no English label: "Q483551"), ``too_short`` (key under 3
    characters), ``non_latin``;
  * ``qualifier_in_parentheses`` ("INTUIT INC. (Mountain View, CA)", "RealTime (computer tool)");
  * ``web_address`` ("Alibaba.com");
  * ``ticker_symbol``: written in capitals as one token of at most 5 characters ("DAL", "EMRSN"),
    or equal to any ticker held in the database;
  * ``ends_in_legal_form``: ends in INC, CORP, COMPANY, LLC, LTD, GROUP, HOLDINGS ...
    (``normalize.LEGAL_FORMS``). Such an alias is a legal name, and Wikidata lists the legal
    names of predecessors, subsidiaries and spun-off companies as aliases ("E.I. DuPont de
    Nemours Company" on today's DuPont, "Tyco Capital Corporation" on CIT); the filer's own
    legal names come from EDGAR;
  * ``generic_single_word``: one word in ``match.GENERIC`` or ``COMMON_WORDS`` ("Delta",
    "Target");
  * ``person_<reason>``: ``_register.trading_reason`` (titles, initials, "first name + surname",
    estates);
  * ``unrelated_to_own_names``: shares no significant word (``match.name_profile``) and no
    4-letter start (spaces removed) with the SEC entity's legal or former names or the Wikidata
    label ("Tar-zhay" on Target, "Infogrames" on Atari, "City Bank of New York" on Citigroup);
  * ``shared_by_several_ciks``: the same key on items of more than one CIK (an item with two
    CIKs shares all its names);
  * ``already_a_name``: the key is already a name of that entity (any kind, any source).
Items whose CIK no SEC entity carries are counted (``cik_not_in_edgar``).

How the matcher uses these rows (match.py, rule:v8)
---------------------------------------------------
A 'trading' row is a current name. On its own it gives C for a single word, B for 2+
significant words, A only with address or identifier corroboration; and ``_restrict_aliases``
ignores the alias unless no other canonical group carries the same key (spaces ignored) and the
entity's group has a ticker.

Writing
-------
On a full run the source's rows are replaced as a difference (rows no longer wanted deleted,
new ones inserted, changed spellings updated); a run with ``limit`` only adds and updates. A run
in which no item's CIK is held by an SEC entity (EDGAR not loaded) raises and changes nothing.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.parse
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .. import config, db, http, match, normalize
from . import _register as reg

SOURCE_ID = "wikidata_brands"
ENDPOINT = "https://query.wikidata.org/sparql"
USER_AGENT = f"{config.CLIENT_NAME} (public enforcement records site; standard library HTTP client)"
QUERY = """SELECT ?c ?cik ?label (GROUP_CONCAT(DISTINCT ?alt; separator="|") AS ?alts) WHERE {{
  ?c wdt:P5531 ?cik ; wdt:P414 ?ex .
  FILTER(xsd:integer(?cik) >= {lo} && xsd:integer(?cik) < {hi})
  FILTER NOT EXISTS {{ ?c wdt:P31 wd:Q5 }}
  OPTIONAL {{ ?c rdfs:label ?label . FILTER(LANG(?label) = "en") }}
  OPTIONAL {{ ?c skos:altLabel ?alt . FILTER(LANG(?alt) = "en") }}
}} GROUP BY ?c ?cik ?label"""
# CIKs run from 1 to about 2.1 million; 100,000-wide ranges and one open range above.
CIK_RANGES = tuple((lo, lo + 100_000) for lo in range(0, 2_500_000, 100_000)) + ((2_500_000, 10_000_000_000),)
MAX_SPLITS = 2
MAX_REQUESTS = 60
TIMEOUT = 90
MIN_ROWS = 1000

COMMON_WORDS = frozenset("""
ACE ALPHA APEX APPLE ARROW ATLAS BEACON BLUE CHASE CIRCLE CREST DELTA DIAMOND DISCOVERY DOVE EAGLE
ECHO EDGE ELEMENT EMPIRE EVEREST FIDELITY FOCUS FRONTIER FUSION GALAXY GAP GENESIS GLOBE GOLD GOLDEN
GUARDIAN HARMONY HARBOR HERITAGE HORIZON HUB IMPACT INSIGHT JUPITER KEY LEGACY LIBERTY LION MAGNA
MATRIX MERIDIAN METRO MOMENTUM NEXUS NOVA OASIS OMEGA ORBIT ORACLE PATRIOT PEAK PHOENIX PILOT
PINNACLE PIONEER PLANET PRIME PROGRESSIVE PRUDENTIAL QUEST RADIUS RELIANCE SAFEWAY SATURN SENTINEL
SHELL SIGNAL SPRINT STAR STERLING SUMMIT SUN SUNRISE TARGET TITAN TOTAL TRAVELERS TRINITY TRIUMPH
UNION UNITY VALUE VANGUARD VECTOR VERTEX VICTORY VISION VISTA VOYAGER ZENITH
""".split())

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "Wikidata labels and aliases of listed companies",
    "publisher": "Wikimedia Foundation (Wikidata community)",
    "home_url": "https://www.wikidata.org/wiki/Property:P5531",
    "licence": "CC0 1.0",
    "access": "api",
    "refresh_cadence": "weekly",
    "coverage_note": ("English names and aliases of listed companies that Wikidata links to an SEC CIK, "
                      "added as trading names of the SEC filer with that CIK."),
    "known_gaps": ("Community-edited. Aliases that are tickers, legal names, single common words, shared "
                   "by several companies or unrelated to the filer's own names are left out on purpose. "
                   "Companies without a CIK or a stock exchange on Wikidata are absent."),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def query_url(lo: int, hi: int) -> str:
    return ENDPOINT + "?" + urllib.parse.urlencode({"format": "json", "query": QUERY.format(lo=lo, hi=hi)})


def fetch(tmp_dir) -> dict[str, Path]:
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    todo = [(lo, hi, 0) for lo, hi in CIK_RANGES]
    requests, rows = 0, 0
    while todo:
        lo, hi, depth = todo.pop(0)
        if requests >= MAX_REQUESTS:
            raise RuntimeError(f"Wikidata: request cap {MAX_REQUESTS} reached with {len(todo) + 1} CIK ranges left")
        requests += 1
        resp = http.fetch(query_url(lo, hi), timeout=TIMEOUT, retries=1,
                          headers={"User-Agent": USER_AGENT, "Accept": "application/sparql-results+json"})
        doc = None
        if resp.status == 200:
            try:
                doc = json.loads(resp.body)
            except ValueError:
                doc = None
        if doc is None:
            if depth < MAX_SPLITS and hi - lo > 1 and hi < 10_000_000_000:
                mid = (lo + hi) // 2
                todo[:0] = [(lo, mid, depth + 1), (mid, hi, depth + 1)]
                continue
            raise RuntimeError(f"Wikidata: CIK range {lo}-{hi} answered {resp.status}")
        dest = tmp_dir / f"cik_{lo:010d}.json"
        dest.write_bytes(resp.body)
        out[f"cik_{lo:010d}"] = dest
        rows += len((doc.get("results") or {}).get("bindings") or [])
        time.sleep(1)                     # one query a second at most, well under the service limits
    if rows < MIN_ROWS:
        raise RuntimeError(f"Wikidata: only {rows} items with a CIK")
    return out


# ---------------------------------------------------------------- reading and screening

def _val(b: dict, *names: str) -> str:
    for n in names:
        v = (b.get(n) or {}).get("value")
        if v:
            return str(v)
    return ""


def _cik(value: str) -> str | None:
    digits = value.strip()
    return f"{int(digits):010d}" if digits.isdigit() and 0 < int(digits) < 10**10 else None


def items(paths: dict) -> dict[str, dict]:
    """{item id: {"ciks": set, "label": str, "aliases": [str]}} from the result files. Reads
    both result shapes: one row per alias (``alt``) or aliases joined with "|" (``alts``)."""
    out: dict[str, dict] = {}
    for _key, path in sorted(paths.items()):
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        for b in (doc.get("results") or {}).get("bindings") or []:
            qid = _val(b, "c").rsplit("/", 1)[-1]
            cik = _cik(_val(b, "cik"))
            if not qid or not cik:
                continue
            it = out.setdefault(qid, {"ciks": set(), "label": "", "aliases": []})
            it["ciks"].add(cik)
            it["label"] = it["label"] or _val(b, "label", "cLabel")
            alts = _val(b, "alts").split("|") + [_val(b, "alt")]
            for a in alts:
                a = " ".join(a.split())
                if a and a not in it["aliases"]:
                    it["aliases"].append(a)
    return out


_TICKER_LIKE = re.compile(r"[A-Z0-9.&\-]{1,5}")
_WEB = re.compile(r"\.(?:com|net|org|io|co|cn|de|uk)\b", re.I)
_SIG = re.compile(r"[A-Z0-9]+")


def _compact(text: str) -> str:
    return "".join(_SIG.findall(text.upper()))


def related(key: str, own_keys) -> bool:
    """True when the alias key shares a significant word or a 4-letter start with an own key."""
    sig = set(match.name_profile(key)[1])
    ck = key.replace(" ", "")
    for other in own_keys:
        if sig & set(match.name_profile(other)[1]):
            return True
        oc = other.replace(" ", "")
        if len(ck) >= 4 and len(oc) >= 4 and ck[:4] == oc[:4]:
            return True
    return False


def screen(name: str, tickers: set) -> str | None:
    """None when ``name`` passes the per-name tests (see module doc), else the skip reason."""
    key = normalize.name_key(name)
    if len(key.replace(" ", "")) < 3:
        return "too_short"
    if match.non_latin(name):
        return "non_latin"
    if "(" in name or ")" in name:
        return "qualifier_in_parentheses"
    if _WEB.search(name):
        return "web_address"
    if (_TICKER_LIKE.fullmatch(name.strip()) and name.strip() == name.strip().upper()) or _compact(name) in tickers:
        return "ticker_symbol"
    tokens = normalize._tokens(name)
    if tokens and tokens[-1] in normalize.LEGAL_FORMS:
        return "ends_in_legal_form"
    words = key.split()
    if len(words) == 1 and (words[0] in match.GENERIC or words[0] in COMMON_WORDS):
        return "generic_single_word"
    why = reg.trading_reason(name)
    if why:
        return why if why.startswith("person") else f"person_{why}"
    return None


# ---------------------------------------------------------------- load

def load(con, paths, *, limit=None) -> dict:
    """Add the screened names to SEC entities. ``limit`` caps the number of items read."""
    now = _now()
    stats = reg.new_stats()
    stats["items"] = 0
    try:
        reg.upsert_source(con, SOURCE, now)
        stats["capture_ids"] = {k: reg.capture(con, SOURCE_ID, ENDPOINT, p, now) for k, p in sorted(paths.items())}
        found = items(paths)
        if limit is not None:
            found = dict(list(sorted(found.items()))[:limit])
        stats["items"] = len(found)
        sec_of = {v: e for v, e in con.execute(
            "SELECT value, entity_id FROM entity_identifier WHERE scheme = 'cik' AND source_id = 'sec_edgar'")}
        tickers = {_compact(r[0]) for r in con.execute(
            "SELECT DISTINCT value FROM entity_identifier WHERE scheme = 'ticker'")}

        # per (entity, name) after the per-name tests; keys counted per CIK for the sharing test
        wanted: list[tuple] = []                  # (entity_id, cik, name, key)
        ciks_of_key: dict[str, set] = defaultdict(set)
        for qid, it in sorted(found.items()):
            names = []
            label = " ".join(it["label"].split())
            if re.fullmatch(r"Q\d+", label):
                reg.skip(stats, "label_is_an_item_id")
                label = ""
            if label:
                names.append(label)
            names += [a for a in it["aliases"] if a != label]
            for cik in sorted(it["ciks"]):
                eid = sec_of.get(cik)
                if eid is None:
                    stats["counts"]["cik_not_in_edgar"] += 1
                    continue
                stats["counts"]["items_on_an_sec_entity"] += 1
                existing = {r[0] for r in con.execute(
                    "SELECT name_norm FROM entity_name WHERE entity_id = ? AND source_id <> ?", (eid, SOURCE_ID))}
                own_ref = {r[0] for r in con.execute(
                    "SELECT name_norm FROM entity_name WHERE entity_id = ? AND source_id <> ? "
                    "AND name_kind IN ('legal', 'former')", (eid, SOURCE_ID))}
                own_ref |= {normalize.name_key(label)} if label else set()
                for nm in names:
                    stats["rows_read"] += 1
                    key = normalize.name_key(nm)
                    if key in existing:
                        reg.skip(stats, "already_a_name")
                        continue
                    why = screen(nm, tickers)
                    if why is None and not related(key, own_ref - {key}):
                        why = "unrelated_to_own_names"
                    if why:
                        reg.skip(stats, why, nm)
                        continue
                    ciks_of_key[key].add(cik)
                    wanted.append((eid, cik, nm, key))
            for cik in it["ciks"]:
                for nm in names:
                    if screen(nm, tickers) is None:
                        ciks_of_key[normalize.name_key(nm)].add(cik)

        if found and not stats["counts"]["items_on_an_sec_entity"]:
            # EDGAR not loaded (or failed): keep the names of the last good run instead of removing them
            raise RuntimeError("Wikidata: no item's CIK is held by an SEC entity; EDGAR entities missing?")
        desired: dict[tuple, str] = {}
        for eid, cik, nm, key in wanted:
            if len(ciks_of_key[key]) > 1:
                reg.skip(stats, "shared_by_several_ciks", nm)
                continue
            if (eid, key) in desired:
                continue
            desired[(eid, key)] = nm
        changes = stats["changes"]
        con.execute("DROP TABLE IF EXISTS temp.wd_want")
        con.execute("CREATE TEMP TABLE wd_want (entity_id TEXT, name_norm TEXT, name TEXT, PRIMARY KEY (entity_id, name_norm))")
        con.executemany("INSERT INTO temp.wd_want VALUES (?,?,?)", ((e, k, n) for (e, k), n in sorted(desired.items())))
        if limit is None:
            changes["names_removed"] += max(con.execute("""
                DELETE FROM entity_name WHERE source_id = ? AND (entity_id, name_norm) NOT IN
                  (SELECT entity_id, name_norm FROM temp.wd_want)""", (SOURCE_ID,)).rowcount, 0)
        changes["names_written"] += max(con.execute("""
            INSERT INTO entity_name (entity_id, name, name_norm, name_kind, valid_from, valid_to, source_id)
            SELECT entity_id, name, name_norm, 'trading', NULL, NULL, ? FROM temp.wd_want WHERE true
            ON CONFLICT(entity_id, name_norm, name_kind) DO UPDATE SET name = excluded.name
            WHERE entity_name.source_id = excluded.source_id AND entity_name.name IS NOT excluded.name""",
            (SOURCE_ID,)).rowcount, 0)
        con.execute("DROP TABLE temp.wd_want")
        stats["names_by_kind"]["trading"] = len(desired)
        stats["entities"] = len({e for e, _k in desired})
        if any(changes.values()):
            con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (now, SOURCE_ID))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    out = reg.finish_stats(stats)
    for k in ("entities_written", "identifiers_written", "identifiers_removed"):
        out["changes"].pop(k, None)
    return out


if __name__ == "__main__":  # PYTHONPATH=pipeline python -m diligraph.sources.wikidata_brands DB cik_*.json
    import pprint

    connection = db.connect(sys.argv[1])
    pprint.pprint(load(connection, {Path(p).stem: p for p in sys.argv[2:]}))
