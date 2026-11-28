"""GLEIF golden copy: Legal Entity Identifiers (LEI level 1) and relationship records
(LEI level 2, "who owns whom").

Two source cards: ``gleif_lei`` (entities, names, LEI identifiers, successor links) and
``gleif_rr`` (consolidation and branch links). Both files are CC0.

Files
-----
* lei2 golden copy: one zip holding one CSV, 338 columns, ~3.5M rows, ~5 GB unzipped.
* rr golden copy: one zip holding one CSV, 54 columns, ~0.5M rows.

Scope and memory
----------------
``scope="all"`` loads every LEI record. ``scope="us_related"`` (default) loads an entity
when its legal address country or headquarters country is US, or its legal jurisdiction
starts with ``US``, OR when it is connected by any relationship record (either direction,
any relationship type, transitively) to an entity that is loaded. The closure is computed
in bounded memory, with ONE pass over the 5 GB lei2 file:

1. Read rr (small) and build the relationship graph as an adjacency map of LEI strings
   (only rows whose two node id types are LEI). Memory is proportional to rr, not lei2.
2. Single pass over lei2. A US row is written to the database straight away. A non-US
   row whose LEI is a node of the graph is prepared (entity row + names) and spilled to
   an anonymous temporary file, one JSON line each; every other row is dropped as soon
   as its three location columns have been looked at.
3. Breadth-first search from the US graph nodes, stepping only through nodes that exist
   in lei2, gives the set of non-US LEIs to keep.
4. Re-read the spill file (bounded by graph size) and write the kept rows.
5. Read rr a second time and write ``ownership_link`` rows whose two ends were loaded.

In memory at peak: the graph, the set of loaded LEIs, and the (small) list of successor
pairs. No full rows are held for the 3.5M records. ``EXPAND_TYPES`` narrows which
relationship types are followed during expansion: ownership and branch links by default
(``None`` = every type, including fund management).

Mapping decisions (see the module tests for each)
-------------------------------------------------
* ``entity_kind``: FUND -> fund; RESIDENT_GOVERNMENT_ENTITY and INTERNATIONAL_ORGANIZATION
  -> government; GENERAL, BRANCH, SOLE_PROPRIETOR -> company (the schema has no branch kind;
  branches are visible through ``branch_of`` links); empty or unknown -> unknown.
* ``status``: Entity.EntityStatus ACTIVE -> active, anything else (INACTIVE, the literal
  string NULL used on DUPLICATE registrations, blank) -> inactive.
* Successors: ``merged_into`` is set to the first successor LEI that is also loaded, and a
  ``successor_of`` link is written with child = the predecessor (the record carrying the
  successor field) and parent = the successor, source ``gleif_lei``. A DUPLICATE
  registration names the surviving LEI as its successor, so duplicates fold into it.
* Registrations with status ANNULLED (issued in error) are skipped, in both files.
* ``hq_state``: for a US headquarters the two letters after ``US-``; for other countries
  the full ISO 3166-2 code (``NG-LA``) so it can never collide with a US state code.
* Relationship dates come from the period whose type is RELATIONSHIP_PERIOD (the column
  order of periods varies between rows). A relationship whose status is not ACTIVE, or
  whose record registration is RETIRED or DUPLICATE (the record no longer stands), gets
  an end date: the relationship period end, else the record's Registration.LastUpdateDate.
* ``confidence`` grades the relationship record's own registration: 0.95 normally
  (PUBLISHED, transfers, pending states); 0.7 for LAPSED when Registration.NextRenewalDate
  is at most ``STALE_LAPSE_DAYS`` before the load date; 0.3 (``STALE_CONFIDENCE``) for a
  LAPSED record overdue longer than that, or with no renewal date. Stale links are stored
  open-ended (GLEIF still lists them as ACTIVE) but families does not follow them: a
  record nobody has confirmed for years can name a wrong parent (Union Carbide, renewal
  due 2020, still names Prudential as direct and ultimate parent).
* Direction: GLEIF writes ``StartNode <RelationshipType> EndNode`` ("A IS_DIRECTLY_
  CONSOLIDATED_BY B"), so child = start node, parent = end node.
* Only the ``lei`` identifier is stored. The file also carries registration-authority ids
  (Entity.RegistrationAuthority.*), whose meaning depends on the authority code.
* ``limit`` caps the number of lei2 data rows read; rr is always read in full.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sys
import tempfile
import zipfile
from collections import Counter, deque
from datetime import date, datetime, timezone
from pathlib import Path

from .. import db, http, normalize

csv.field_size_limit(1 << 30)

LEI_INDEX_URL = "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/lei2/latest"
RR_INDEX_URL = "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/rr/latest"
RECORD_URL = "https://search.gleif.org/#/record/{lei}"

SOURCES = [
    {
        "source_id": "gleif_lei",
        "name": "GLEIF LEI records (golden copy, level 1)",
        "publisher": "Global Legal Entity Identifier Foundation",
        "home_url": "https://www.gleif.org/en/lei-data/gleif-golden-copy",
        "licence": "CC0 1.0",
        "access": "bulk",
        "refresh_cadence": "daily",
        "coverage_note": "Legal entities that hold an LEI: legal name, other and former names, "
                         "addresses, jurisdiction, category, status, successor entities.",
        "known_gaps": "Only entities that applied for an LEI; many private US companies have none. "
                      "Lapsed registrations may carry stale data.",
    },
    {
        "source_id": "gleif_rr",
        "name": "GLEIF relationship records (golden copy, level 2)",
        "publisher": "Global Legal Entity Identifier Foundation",
        "home_url": "https://www.gleif.org/en/lei-data/gleif-golden-copy",
        "licence": "CC0 1.0",
        "access": "bulk",
        "refresh_cadence": "daily",
        "coverage_note": "Direct and ultimate accounting-consolidation parents and international "
                         "branch head offices, as reported by the child entity.",
        "known_gaps": "Parents are reported only when they hold an LEI and the child reports them; "
                      "entities that declare an exception (no parent reported) are in a separate file "
                      "not loaded here.",
    },
]
SOURCE = SOURCES[0]

LINK_KINDS = {
    "IS_DIRECTLY_CONSOLIDATED_BY": "direct_parent",
    "IS_ULTIMATELY_CONSOLIDATED_BY": "ultimate_parent",
    "IS_INTERNATIONAL_BRANCH_OF": "branch_of",
}
# Expansion follows ownership and branch links only. Fund-management links are left
# out on purpose: one US manager would otherwise pull in every foreign fund it runs,
# none of which gets an ownership link. Set to None to follow every type.
EXPAND_TYPES: set[str] | None = {
    "IS_DIRECTLY_CONSOLIDATED_BY", "IS_ULTIMATELY_CONSOLIDATED_BY", "IS_INTERNATIONAL_BRANCH_OF",
}
SKIP_REGISTRATION = {"ANNULLED"}
# rr record registrations that no longer stand: the link is written as ended
ENDED_REGISTRATION = {"RETIRED", "DUPLICATE"}
STALE_LAPSE_DAYS = 365
LINK_CONFIDENCE = 0.95
LAPSED_CONFIDENCE = 0.7
STALE_CONFIDENCE = 0.3

ENTITY_KINDS = {
    "FUND": "fund",
    "GENERAL": "company",
    "BRANCH": "company",
    "SOLE_PROPRIETOR": "company",
    "RESIDENT_GOVERNMENT_ENTITY": "government",
    "INTERNATIONAL_ORGANIZATION": "government",
}
NAME_KINDS = {
    "PREVIOUS_LEGAL_NAME": "former",
    "TRADING_OR_OPERATING_NAME": "trading",
    "ALTERNATIVE_LANGUAGE_LEGAL_NAME": "legal",
    "PREFERRED_ASCII_TRANSLITERATED_LEGAL_NAME": "legal",
    "AUTO_ASCII_TRANSLITERATED_LEGAL_NAME": "legal",
}
BATCH = 5000

_OTHER_NAME = re.compile(r"^Entity\.(?:Transliterated)?OtherEntityNames\.(?:Transliterated)?OtherEntityName\.\d+$")
_SUCCESSOR = re.compile(r"^Entity\.SuccessorEntity\.\d+\.SuccessorLEI$")
_PERIOD_TYPE = re.compile(r"^Relationship\.Period\.(\d+)\.periodType$")


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    """Download the latest lei2 and rr golden-copy CSV zips. Network only happens here."""
    tmp_dir = Path(tmp_dir)
    out: dict[str, Path] = {}
    for key, index_url in (("lei2", LEI_INDEX_URL), ("rr", RR_INDEX_URL)):
        resp = http.fetch(index_url)
        if resp.status != 200:
            raise RuntimeError(f"GLEIF index {index_url} answered {resp.status}")
        url = json.loads(resp.body)["data"]["full_file"]["csv"]["url"]
        dest = tmp_dir / f"gleif_{key}.zip"
        http.download(url, dest)
        out[key] = dest
    return out


# ---------------------------------------------------------------- reading

def _open_csv(path):
    """Yield (member_name, csv.reader) for a zip holding one CSV, or a bare CSV file.
    Streams; never reads the file into memory."""
    path = Path(path)
    if zipfile.is_zipfile(path):
        archive = zipfile.ZipFile(path)
        members = [i for i in archive.infolist() if i.filename.lower().endswith(".csv")]
        if not members:
            raise ValueError(f"no CSV inside {path}")
        raw = archive.open(members[0])
        name = members[0].filename
        handle = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
        closers = (handle, archive)
    else:
        handle = open(path, encoding="utf-8-sig", newline="")
        name = path.name
        closers = (handle,)
    return name, csv.reader(handle), closers


class _Cols:
    """Column lookup by header name that tolerates short rows and absent columns."""

    def __init__(self, header: list[str]):
        self.header = header
        self.pos = {name: i for i, name in enumerate(header)}

    def getter(self, name: str):
        i = self.pos.get(name)
        if i is None:
            return lambda row: ""
        return lambda row: row[i].strip() if i < len(row) else ""


def _date(value: str) -> str | None:
    """'2021-12-31T01:00:00+01:00' -> '2021-12-31' (the date as the source wrote it)."""
    value = (value or "").strip()
    if len(value) >= 10 and value[4] == "-" and value[7] == "-":
        return value[:10]
    return None


def _close(closers) -> None:
    for c in closers:
        c.close()


def _read_graph(rr_path) -> dict[str, list[str]]:
    name, reader, closers = _open_csv(rr_path)
    try:
        cols = _Cols(next(reader, []))
        s_id, s_type = cols.getter("Relationship.StartNode.NodeID"), cols.getter("Relationship.StartNode.NodeIDType")
        e_id, e_type = cols.getter("Relationship.EndNode.NodeID"), cols.getter("Relationship.EndNode.NodeIDType")
        r_type = cols.getter("Relationship.RelationshipType")
        reg = cols.getter("Registration.RegistrationStatus")
        graph: dict[str, list[str]] = {}
        intern = sys.intern
        for row in reader:
            if s_type(row) != "LEI" or e_type(row) != "LEI":
                continue
            if reg(row) in SKIP_REGISTRATION:
                continue
            if EXPAND_TYPES is not None and r_type(row) not in EXPAND_TYPES:
                continue
            a, b = intern(s_id(row)), intern(e_id(row))
            if not a or not b or a == b:
                continue
            graph.setdefault(a, []).append(b)
            graph.setdefault(b, []).append(a)
        return graph
    finally:
        _close(closers)


# ---------------------------------------------------------------- writing

_ENTITY_SQL = """
INSERT INTO entity (entity_id, legal_name, name_norm, entity_kind, jurisdiction, hq_state, hq_city,
                    hq_postal, status, merged_into, created_at, updated_at)
VALUES (?,?,?,?,?,?,?,?,?,NULL,?,?)
ON CONFLICT(entity_id) DO UPDATE SET
  legal_name=excluded.legal_name, name_norm=excluded.name_norm, entity_kind=excluded.entity_kind,
  jurisdiction=excluded.jurisdiction, hq_state=excluded.hq_state, hq_city=excluded.hq_city,
  hq_postal=excluded.hq_postal, status=excluded.status, merged_into=NULL, updated_at=excluded.updated_at
"""
_IDENT_SQL = """
INSERT INTO entity_identifier (scheme, value, entity_id, source_id, valid_from, valid_to)
VALUES ('lei', ?, ?, 'gleif_lei', ?, NULL)
ON CONFLICT(scheme, value, entity_id) DO UPDATE SET source_id=excluded.source_id, valid_from=excluded.valid_from
"""
_NAME_SQL = """
INSERT INTO entity_name (entity_id, name, name_norm, name_kind, valid_from, valid_to, source_id)
VALUES (?,?,?,?,NULL,NULL,'gleif_lei')
ON CONFLICT(entity_id, name_norm, name_kind) DO UPDATE SET name=excluded.name, source_id=excluded.source_id
"""
_LINK_SQL = """
INSERT INTO ownership_link (child_id, parent_id, link_kind, start_date, end_date, date_precision,
                            source_id, evidence_url, confidence)
VALUES (?,?,?,?,?,?,?,?,?)
"""


def link_confidence(registration_status: str, next_renewal: str | None, as_of: str) -> float:
    """Confidence of an rr link from its record's registration (see module notes)."""
    if registration_status != "LAPSED":
        return LINK_CONFIDENCE
    if not next_renewal:
        return STALE_CONFIDENCE
    try:
        overdue = (date.fromisoformat(as_of) - date.fromisoformat(next_renewal)).days
    except ValueError:
        return STALE_CONFIDENCE
    return LAPSED_CONFIDENCE if overdue <= STALE_LAPSE_DAYS else STALE_CONFIDENCE


class _Writer:
    def __init__(self, con, now: str):
        self.con, self.now = con, now
        self.entities: list[tuple] = []
        self.idents: list[tuple] = []
        self.names: list[tuple] = []
        self.counts = Counter()

    def add(self, prepared: dict) -> None:
        e = prepared["entity"]
        self.entities.append((*e, self.now, self.now))
        self.idents.append((prepared["lei"], e[0], prepared["registered"]))
        self.names.extend(prepared["names"])
        self.counts["entities"] += 1
        self.counts["identifiers"] += 1
        self.counts["names"] += len(prepared["names"])
        for kind in prepared["name_kinds"]:
            self.counts[f"names_{kind}"] += 1
        if len(self.entities) >= BATCH:
            self.flush()

    def flush(self) -> None:
        if self.entities:
            self.con.executemany(_ENTITY_SQL, self.entities)
            self.con.executemany(_IDENT_SQL, self.idents)
            self.con.executemany(_NAME_SQL, self.names)
        self.entities, self.idents, self.names = [], [], []


def _hq_state(region: str, country: str) -> str | None:
    if not region:
        return None
    if country == "US" and region.startswith("US-") and len(region) == 5:
        return region[3:]
    return region


def load(con, paths, *, limit=None, scope="us_related", as_of: str | None = None) -> dict:
    """Load LEI entities, names and identifiers from paths['lei2'] and ownership links
    from paths['rr']. Each path may be the golden-copy zip or a bare CSV. ``as_of``
    (YYYY-MM-DD, default today UTC) is the date lapsed relationship records are aged at."""
    if scope not in ("us_related", "all"):
        raise ValueError(f"unknown scope {scope!r}")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    as_of = as_of or now[:10]
    skipped: Counter = Counter()   # rows or values not written, by reason
    info: Counter = Counter()      # rows written with a fallback, by reason
    stats: dict = {"scope": scope}

    if con.isolation_level is None and not con.in_transaction:
        con.execute("BEGIN")
    with con:  # one transaction: all upserts, plus the delete + re-insert of our links
        con.executemany(
            "INSERT INTO source (source_id, name, publisher, home_url, licence, access, refresh_cadence,"
            " coverage_note, known_gaps, last_fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id) DO UPDATE SET name=excluded.name, publisher=excluded.publisher,"
            " home_url=excluded.home_url, licence=excluded.licence, access=excluded.access,"
            " refresh_cadence=excluded.refresh_cadence, coverage_note=excluded.coverage_note,"
            " known_gaps=excluded.known_gaps, last_fetched_at=excluded.last_fetched_at",
            [(s["source_id"], s["name"], s["publisher"], s["home_url"], s["licence"], s["access"],
              s["refresh_cadence"], s["coverage_note"], s["known_gaps"], now) for s in SOURCES])

        graph = _read_graph(paths["rr"]) if scope == "us_related" else {}
        writer = _Writer(con, now)
        loaded: set[str] = set()
        successors: list[tuple[str, list[str], str | None]] = []
        seeds: list[str] = []
        spill = tempfile.TemporaryFile("w+", encoding="utf-8") if scope == "us_related" else None
        spilled: set[str] = set()

        member, reader, closers = _open_csv(paths["lei2"])
        try:
            cols = _Cols(next(reader, []))
            g = cols.getter
            lei_c, name_c = g("LEI"), g("Entity.LegalName")
            la_country, hq_country, jur = (g("Entity.LegalAddress.Country"),
                                           g("Entity.HeadquartersAddress.Country"), g("Entity.LegalJurisdiction"))
            hq_region, hq_city, hq_postal = (g("Entity.HeadquartersAddress.Region"),
                                             g("Entity.HeadquartersAddress.City"),
                                             g("Entity.HeadquartersAddress.PostalCode"))
            category, status_c = g("Entity.EntityCategory"), g("Entity.EntityStatus")
            reg_status, reg_date = g("Registration.RegistrationStatus"), g("Registration.InitialRegistrationDate")
            expiry = g("Entity.EntityExpirationDate")
            other_names = [(g(c), g(c + ".type")) for c in cols.header if _OTHER_NAME.match(c)]
            succ_cols = [g(c) for c in cols.header if _SUCCESSOR.match(c)]

            def prepare(row, lei) -> dict | None:
                legal = name_c(row)
                if not legal:
                    skipped["lei_no_legal_name"] += 1
                    return None
                key = normalize.name_key(legal)
                entity_id = db.stable_id("de", "lei", lei)
                cat = category(row)
                kind = ENTITY_KINDS.get(cat, "unknown")
                if cat and cat not in ENTITY_KINDS:
                    info[f"unknown_category:{cat}"] += 1
                hq_c = hq_country(row)
                entity = (entity_id, legal, key, kind, jur(row) or None, _hq_state(hq_region(row), hq_c),
                          hq_city(row) or None, hq_postal(row) or None,
                          "active" if status_c(row) == "ACTIVE" else "inactive")
                names, kinds, seen = [], [], set()
                for text, kind_name in [(legal, "legal")] + [
                        (n(row), NAME_KINDS.get(t(row), "as_written")) for n, t in other_names]:
                    if not text:
                        continue
                    nkey = normalize.name_key(text)
                    if not nkey:
                        skipped["name_empty_key"] += 1
                        continue
                    if (nkey, kind_name) in seen:
                        continue
                    seen.add((nkey, kind_name))
                    names.append((entity_id, text, nkey, kind_name))
                    kinds.append(kind_name)
                succ = [s for s in (c(row) for c in succ_cols) if s and s != lei]
                return {"lei": lei, "entity": entity, "names": names, "name_kinds": kinds,
                        "registered": _date(reg_date(row)), "succ": succ, "expiry": _date(expiry(row))}

            def accept(prep: dict) -> None:
                writer.add(prep)
                loaded.add(prep["lei"])
                if prep["succ"]:
                    successors.append((prep["lei"], prep["succ"], prep["expiry"]))

            rows = 0
            for row in reader:
                if limit is not None and rows >= limit:
                    break
                rows += 1
                lei = lei_c(row)
                if not lei:
                    skipped["lei_no_lei"] += 1
                    continue
                if reg_status(row) in SKIP_REGISTRATION:
                    skipped["lei_annulled"] += 1
                    continue
                if lei in loaded or lei in spilled:
                    skipped["lei_duplicate_row"] += 1
                    continue
                if scope == "all":
                    prep = prepare(row, lei)
                    if prep:
                        accept(prep)
                    continue
                is_us = la_country(row) == "US" or hq_country(row) == "US" or jur(row).startswith("US")
                if is_us:
                    prep = prepare(row, lei)
                    if prep:
                        accept(prep)
                        if lei in graph:
                            seeds.append(lei)
                elif lei in graph:
                    prep = prepare(row, lei)
                    if prep:
                        spill.write(json.dumps(prep) + "\n")
                        spilled.add(sys.intern(lei))
                else:
                    skipped["lei_out_of_scope"] += 1
            stats["lei2_rows_read"] = rows
            stats["lei2_member"] = member
        finally:
            _close(closers)

        if scope == "us_related":
            keep: set[str] = set()
            queue = deque(seeds)
            visited = set(seeds)
            while queue:
                node = queue.popleft()
                for nb in graph.get(node, ()):
                    if nb in visited:
                        continue
                    visited.add(nb)
                    if nb in spilled:
                        keep.add(nb)
                        queue.append(nb)
            del visited
            stats["lei_us_direct"] = len(loaded)
            stats["lei_kept_by_relationship"] = len(keep)
            spill.seek(0)
            for line in spill:
                prep = json.loads(line)
                if prep["lei"] in keep:
                    accept(prep)
                else:
                    skipped["lei_out_of_scope"] += 1
            spill.close()
            del graph, spilled, keep
        writer.flush()

        # ---- successors: merged_into + successor_of links (source gleif_lei)
        con.execute("DELETE FROM ownership_link WHERE source_id IN ('gleif_lei', 'gleif_rr')")
        links = Counter()
        merged, succ_links = [], []
        for lei, succ_list, expiry in successors:
            child = db.stable_id("de", "lei", lei)
            first = True
            for succ in succ_list:
                if succ not in loaded:
                    skipped["successor_not_loaded"] += 1
                    continue
                parent = db.stable_id("de", "lei", succ)
                if first:
                    merged.append((parent, child))
                    first = False
                succ_links.append((child, parent, "successor_of", expiry, None, "day" if expiry else "unknown",
                                   "gleif_lei", RECORD_URL.format(lei=lei), LINK_CONFIDENCE))
                links["successor_of"] += 1
        con.executemany("UPDATE entity SET merged_into=? WHERE entity_id=?", merged)
        con.executemany(_LINK_SQL, succ_links)
        stats["merged_into_set"] = len(merged)

        # ---- relationship links (source gleif_rr), second read of rr
        rr_rows = 0
        seen_links: set[tuple] = set()
        batch: list[tuple] = []
        member, reader, closers = _open_csv(paths["rr"])
        try:
            cols = _Cols(next(reader, []))
            g = cols.getter
            s_id, s_type = g("Relationship.StartNode.NodeID"), g("Relationship.StartNode.NodeIDType")
            e_id, e_type = g("Relationship.EndNode.NodeID"), g("Relationship.EndNode.NodeIDType")
            r_type, r_status = g("Relationship.RelationshipType"), g("Relationship.RelationshipStatus")
            reg, updated = g("Registration.RegistrationStatus"), g("Registration.LastUpdateDate")
            renewal = g("Registration.NextRenewalDate")
            periods = []
            for c in cols.header:
                m = _PERIOD_TYPE.match(c)
                if m:
                    n = m.group(1)
                    periods.append((g(c), g(f"Relationship.Period.{n}.startDate"), g(f"Relationship.Period.{n}.endDate")))
            for row in reader:
                rr_rows += 1
                if s_type(row) != "LEI" or e_type(row) != "LEI":
                    skipped["rr_node_not_lei"] += 1
                    continue
                reg_status = reg(row)
                if reg_status in SKIP_REGISTRATION:
                    skipped["rr_annulled"] += 1
                    continue
                rtype = r_type(row)
                kind = LINK_KINDS.get(rtype) or ("branch_of" if "BRANCH" in rtype else None)
                if kind is None:
                    skipped[f"rr_type_not_mapped:{rtype or 'blank'}"] += 1
                    continue
                child_lei, parent_lei = s_id(row), e_id(row)
                if child_lei == parent_lei:
                    skipped["rr_self_link"] += 1
                    continue
                if child_lei not in loaded or parent_lei not in loaded:
                    skipped["rr_end_not_loaded"] += 1
                    continue
                start = end = None
                for ptype, pstart, pend in periods:
                    if ptype(row) == "RELATIONSHIP_PERIOD":
                        start, end = _date(pstart(row)), _date(pend(row))
                        break
                ended_reg = reg_status in ENDED_REGISTRATION
                if (r_status(row) != "ACTIVE" or ended_reg) and end is None:
                    end = _date(updated(row))
                    info["inactive_link_end_from_last_update"] += 1
                if ended_reg:
                    info[f"rr_{reg_status.lower()}_written_ended"] += 1
                conf = link_confidence(reg_status, _date(renewal(row)), as_of)
                if conf < LINK_CONFIDENCE and end is None:
                    info["rr_lapsed_open" if conf == LAPSED_CONFIDENCE else "rr_lapsed_stale_open"] += 1
                child, parent = db.stable_id("de", "lei", child_lei), db.stable_id("de", "lei", parent_lei)
                ident = (child, parent, kind, start, end)
                if ident in seen_links:
                    skipped["rr_duplicate_link"] += 1
                    continue
                seen_links.add(ident)
                batch.append((child, parent, kind, start, end, "day" if (start or end) else "unknown",
                              "gleif_rr", RECORD_URL.format(lei=child_lei), conf))
                links[kind] += 1
                if len(batch) >= BATCH:
                    con.executemany(_LINK_SQL, batch)
                    batch = []
            con.executemany(_LINK_SQL, batch)
        finally:
            _close(closers)
        stats["rr_rows_read"] = rr_rows

    stats["entities"] = writer.counts["entities"]
    stats["identifiers"] = writer.counts["identifiers"]
    stats["names"] = writer.counts["names"]
    stats["names_by_kind"] = {k[6:]: v for k, v in sorted(writer.counts.items()) if k.startswith("names_")}
    stats["links"] = dict(sorted(links.items()))
    stats["skipped"] = dict(sorted(skipped.items()))
    stats["fallbacks"] = dict(sorted(info.items()))
    return stats


if __name__ == "__main__":  # PYTHONPATH=pipeline python -m diligraph.sources.gleif DB LEI2 RR [scope]
    import pprint

    connection = db.connect(sys.argv[1])
    pprint.pprint(load(connection, {"lei2": sys.argv[2], "rr": sys.argv[3]},
                       scope=sys.argv[4] if len(sys.argv) > 4 else "us_related"))
