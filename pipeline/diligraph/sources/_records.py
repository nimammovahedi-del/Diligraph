"""Shared writes for the flat records sources (leie, violations).

The same rules as ``echo.py`` (which keeps its own copy): records are upserted on
(source_id, native_id); first_seen_at is kept; updated_at and capture_id change only when
the record's content or its parties change; parties are replaced in the same transaction
as their record and the record_match rows of that record are deleted then (they point at
party_seq values that may now name a different party). After a full run, records of the
source not seen in the file get withdrawn_at; a withdrawn record that reappears has
withdrawn_at cleared.

One guard echo does not have: when a full run saw fewer than ``WITHDRAW_MIN_FRACTION`` of
the records that were live before it (a truncated or wrong download), nothing is withdrawn
and ``stats["withdrawal_skipped"]`` says why.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

CONTENT_COLS = ("record_type", "agency", "title", "summary", "event_date", "resolved_date", "status",
                "amount_usd", "amount_kind", "name_as_written", "addr_state", "addr_city", "addr_postal",
                "official_url", "extra_json")
PARTY_COLS = ("party_seq", "role", "name_as_written", "name_norm", "addr_street", "addr_city", "addr_state",
              "addr_postal", "sic", "naics", "identifiers_json")
SOURCE_COLS = ("source_id", "name", "publisher", "home_url", "licence", "access", "refresh_cadence",
               "coverage_note", "known_gaps")
WITHDRAW_MIN_FRACTION = 0.5


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_stats() -> dict:
    return {"records_inserted": 0, "records_updated": 0, "records_unchanged": 0, "records_withdrawn": 0,
            "records_restored": 0, "matches_cleared": 0}


def native_id(*parts: str) -> str:
    """20 hex chars of sha256 over the parts, upper-cased with whitespace collapsed."""
    text = "|".join(" ".join((p or "").upper().split()) for p in parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]


def compact_json(obj) -> str | None:
    def clean(o):
        if isinstance(o, dict):
            out = {k: clean(v) for k, v in o.items()}
            return {k: v for k, v in out.items() if v not in (None, "", [], {})}
        if isinstance(o, list):
            return [clean(v) for v in o]
        return o
    obj = clean(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False) if obj else None


def upsert_source(con, source: dict) -> None:
    con.execute(
        f"INSERT INTO source ({','.join(SOURCE_COLS)}) VALUES ({','.join('?' * len(SOURCE_COLS))}) "
        "ON CONFLICT(source_id) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in SOURCE_COLS[1:]),
        tuple(source.get(c) for c in SOURCE_COLS))


def capture(con, source_id: str, url: str, path: Path, when: str) -> int:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    sha = digest.hexdigest()
    con.execute("INSERT OR IGNORE INTO capture (source_id, url, sha256, fetched_at, bytes) VALUES (?,?,?,?,?)",
                (source_id, url, sha, when, size))
    return con.execute("SELECT capture_id FROM capture WHERE url=? AND sha256=?", (url, sha)).fetchone()[0]


def party_rows(parties: list[dict]) -> list[tuple]:
    rows = []
    for seq, p in enumerate(parties):
        ident = json.dumps(p["identifiers"], sort_keys=True, separators=(",", ":")) if p.get("identifiers") else None
        rows.append((seq, p["role"], p["name"], p["norm"], p.get("street") or None, p.get("city") or None,
                     p.get("state") or None, p.get("postal") or None, p.get("sic") or None,
                     p.get("naics") or None, ident))
    return rows


def write(con, source_id: str, record: dict, parties: list[dict], capture_id: int, when: str, stats: dict) -> None:
    rid = record["record_id"]
    new_content = tuple(record.get(c) for c in CONTENT_COLS)
    new_parties = party_rows(parties)
    old = con.execute(f"SELECT {','.join(CONTENT_COLS)}, withdrawn_at FROM record WHERE record_id=?",
                      (rid,)).fetchone()
    insert_parties = (f"INSERT INTO record_party (record_id,{','.join(PARTY_COLS)}) "
                      f"VALUES (?,{','.join('?' * len(PARTY_COLS))})")
    if old is None:
        cols = ("record_id", "source_id", "native_id") + CONTENT_COLS + ("capture_id", "first_seen_at", "updated_at")
        con.execute(f"INSERT INTO record ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    (rid, source_id, record["native_id"]) + new_content + (capture_id, when, when))
        con.executemany(insert_parties, [(rid,) + p for p in new_parties])
        stats["records_inserted"] += 1
        return
    old_parties = [tuple(r) for r in con.execute(
        f"SELECT {','.join(PARTY_COLS)} FROM record_party WHERE record_id=? ORDER BY party_seq", (rid,))]
    content_same = tuple(old)[:len(CONTENT_COLS)] == new_content
    parties_same = old_parties == new_parties
    was_withdrawn = old[len(CONTENT_COLS)] is not None
    if content_same and parties_same and not was_withdrawn:
        stats["records_unchanged"] += 1
        return
    con.execute(f"UPDATE record SET {','.join(c + '=?' for c in CONTENT_COLS)}, capture_id=?, updated_at=?, "
                "withdrawn_at=NULL WHERE record_id=?", new_content + (capture_id, when, rid))
    if not parties_same:
        cur = con.execute("DELETE FROM record_match WHERE record_id=?", (rid,))
        stats["matches_cleared"] += max(cur.rowcount, 0)
        con.execute("DELETE FROM record_party WHERE record_id=?", (rid,))
        con.executemany(insert_parties, [(rid,) + p for p in new_parties])
    stats["records_updated"] += 1
    if was_withdrawn:
        stats["records_restored"] += 1


def live_count(con, source_id: str) -> int:
    return con.execute("SELECT count(*) FROM record WHERE source_id=? AND withdrawn_at IS NULL",
                       (source_id,)).fetchone()[0]


def withdraw_missing(con, source_id: str, seen: set[str], when: str, stats: dict, live_before: int) -> None:
    """Flag live records of the source whose native_id was not seen (full runs only).
    ``live_before`` is ``live_count`` taken before this run wrote anything."""
    live = [r[0] for r in con.execute(
        "SELECT native_id FROM record WHERE source_id=? AND withdrawn_at IS NULL", (source_id,))]
    gone = [n for n in live if n not in seen]
    before = live_before
    if gone and before and len(seen) < WITHDRAW_MIN_FRACTION * before:
        stats["withdrawal_skipped"] = (f"file had {len(seen)} records, under {WITHDRAW_MIN_FRACTION:.0%} of the "
                                       f"{before} live before this run; {len(gone)} not withdrawn")
        stats["records_withdrawn"] = 0
        return
    for i in range(0, len(gone), 500):
        chunk = gone[i:i + 500]
        con.execute(f"UPDATE record SET withdrawn_at=?, updated_at=? WHERE source_id=? AND native_id IN "
                    f"({','.join('?' * len(chunk))})", [when, when, source_id] + chunk)
    stats["records_withdrawn"] = len(gone)


def finish(con, source_id: str, when: str, stats: dict) -> None:
    changed = stats["records_inserted"] + stats["records_updated"] + stats["records_withdrawn"]
    con.execute("UPDATE source SET last_fetched_at=? WHERE source_id=?", (when, source_id))
    if changed:
        con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (when, source_id))
