"""Shared helpers for the notice and list collectors of the "notices" batch
(fedreg_consent_decrees, cftc_enforcement, nlrb_cases, nydfs_enforcement, uk_fca_fines).

- ``text``: an HTML fragment as plain text (tags dropped, entities decoded, spaces collapsed).
- ``screen``: the organisation test for one name, with counting. ``strict`` (the default) is
  ``_strictnames.org_reason``, for names taken from prose (case captions, headlines, document
  titles). ``register`` is ``_orgnames.org_reason`` plus the government test of
  ``_strictnames``, for a field that holds one party name and nothing else (NLRB case names).
  A name that fails is never stored: a government body is counted in
  ``stats["government_skipped"]``, anything else in ``stats["persons_skipped"]`` (the reason
  in ``stats["names_rejected"]``).
- ``split_names``: a list of names written in prose ("A, Inc.; B LLC and C Corp., et al.") ->
  names, through ``sec_enforcement.split_names``, except that " and " / " & " stays inside a
  name when the words before it have no strong organisation word but do have a word of
  ``match.ORG_MARKERS`` or start with "The" ("Industrial and Commercial Bank of China",
  "The Fidelity and Deposit Company of Maryland", "Crédit Agricole Corporate & Investment
  Bank"). Words before " and " that look like neither ("Solerti-Coto and Global ... LLC") are
  split off, so that an individual's name is never kept inside an organisation name.
- ``parties``: names -> record_party dicts (deduplicated on ``name_key``).
- ``store_dir``: the directory kept between builds (env ``DILIGRAPH_CACHE``) for one source.
- ``write_records``: the shared load loop on ``_records`` (capture, upsert, optional withdrawal).
"""
from __future__ import annotations

import html
import os
import re
from pathlib import Path

from ..match import ORG_MARKERS
from ..normalize import name_key
from . import _orgnames, _records, _strictnames

ENV_CACHE = "DILIGRAPH_CACHE"

_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


def text(fragment: str | None) -> str:
    out = html.unescape(_TAGS.sub(" ", fragment or "")).replace("­", "").replace("\xa0", " ")
    return _SPACES.sub(" ", out).strip()


_CONJ = re.compile(r"\s+(?:and|&)\s+", re.I)
_JOIN = "\x01"


def split_names(text_: str) -> list[str]:
    from .sec_enforcement import split_names as sec_split   # imported here: sec_enforcement is a collector

    text_ = text_ or ""
    out, last = [], 0
    for m in _CONJ.finditer(text_):
        start = max(text_.rfind(";", 0, m.start()), text_.rfind(",", 0, m.start()), last - 1) + 1
        left = text_[start:m.start()].strip()
        out.append(text_[last:m.start()])
        ws = _strictnames.words(left)
        if ws and not _strictnames.has_strong_word(left) and (ws[0] == "THE" or any(w in ORG_MARKERS for w in ws)):
            out.append(m.group(0).strip().join([_JOIN, _JOIN]))
        else:
            out.append(m.group(0))
        last = m.end()
    out.append(text_[last:])
    return [n.replace(_JOIN, " ").strip() for n, _label in sec_split("".join(out))]


def bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


def new_stats(**extra) -> dict:
    stats = _records.new_stats()
    stats.update({"records_read": 0, "records_loaded": 0, "records_skipped": {}, "parties_stored": 0,
                  "persons_skipped": 0, "government_skipped": 0, "names_rejected": {}, "bad_dates": 0})
    stats.update(extra)
    return stats


def screen(name: str, stats: dict, *, test: str = "strict") -> str | None:
    """None when ``name`` may be stored as an organisation, else the reason (counted)."""
    if test == "register":
        reason = "government" if _strictnames.org_reason(name) == "government" else _orgnames.org_reason(name)
    else:
        reason = _strictnames.org_reason(name)
    if reason:
        if reason == "government":
            stats["government_skipped"] += 1
        else:
            stats["persons_skipped"] += 1
        bump(stats["names_rejected"], reason)
    return reason


def parties(names, role: str, stats: dict, *, test: str = "strict", fields: dict | None = None):
    """(party dicts, number of names left out as not an organisation)."""
    out, seen, left_out = [], set(), 0
    for name in names:
        name = _SPACES.sub(" ", name or "").strip(" ,;")
        if not name:
            continue
        reason = screen(name, stats, test=test)
        if reason:
            if reason != "government":
                left_out += 1
            continue
        norm = name_key(name)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append({"role": role, "name": name, "norm": norm, **(fields or {})})
    return out, left_out


def store_dir(source_id: str) -> Path | None:
    root = os.environ.get(ENV_CACHE, "").strip()
    return Path(root) / source_id if root else None


def write_records(con, source: dict, capture_url: str, capture_path: Path, built, stats: dict, *,
                  limit: int | None = None, withdraw: bool = False, when: str | None = None) -> dict:
    """Write ``built`` (an iterable of (native_id, record, parties) or None for a row that was
    read but not stored) in one transaction. ``limit`` caps rows read and turns off withdrawal;
    ``withdraw`` runs ``_records.withdraw_missing`` after a complete read."""
    sid = source["source_id"]
    when = when or _records.now()
    try:
        _records.upsert_source(con, source)
        capture_id = _records.capture(con, sid, capture_url, capture_path, when)
        live_before = _records.live_count(con, sid)
        seen: set[str] = set()
        for item in built:
            if limit is not None and stats["records_read"] >= limit:
                break
            stats["records_read"] += 1
            if item is None:
                continue
            nid, record, ps = item
            if nid in seen:
                stats["records_skipped"]["duplicate"] = stats["records_skipped"].get("duplicate", 0) + 1
                continue
            seen.add(nid)
            record["record_id"], record["native_id"] = f"{sid}:{nid}", nid
            _records.write(con, sid, record, ps, capture_id, when, stats)
            stats["records_loaded"] += 1
            stats["parties_stored"] += len(ps)
        if withdraw and limit is None:
            _records.withdraw_missing(con, sid, seen, when, stats, live_before)
        _records.finish(con, sid, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    stats["capture_id"] = capture_id
    return stats


def record(**fields) -> dict:
    """A record dict with every content column (missing ones NULL)."""
    out = {c: None for c in _records.CONTENT_COLS}
    out.update(fields)
    if fields.get("extra_json") is not None and not isinstance(fields["extra_json"], str):
        out["extra_json"] = _records.compact_json(fields["extra_json"])
    return out
