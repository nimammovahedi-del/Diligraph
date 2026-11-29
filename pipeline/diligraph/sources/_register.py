"""Shared writing and screening for the company-register collectors (form5500, irs_eo, fdic).

These sources only write ``entity`` / ``entity_name`` / ``entity_identifier`` rows (and, for
FDIC, ``ownership_link`` rows); they never write records and never decide matches.

Natural persons (``person_reason``)
-----------------------------------
A register row is stored only when its name is clearly an organisation. The tests, in order
(the first that fires names the skip reason, counted in ``stats["skipped"]``):
  * ``_orgnames.org_reason``: personal markers (M.D., D.D.S. with dots, "individually"),
    titles and suffixes, ESTATE OF / TRUSTEE / ET UX, no organisation word at all, or a common
    first name and no legal-form word. Register names also count as organisation words the
    institution words in ``REGISTER_MARKERS`` (ORCHESTRA, MUSEUM, SOCIETY, MINISTRIES, LODGE,
    CHAMBER ...), which no personal name consists of; the first-name rule still applies;
  * ``professional_designation``: a token DDS, DMD, MD, DPM, DVM, OD, CPA, PHD, ESQ, JD, RN,
    LCSW, LPC, PSYD, CRNA written without dots, and no business word (``match.ORG_MARKERS``
    other than legal forms) in the rest of the name ("JOHN SMITH DDS PC"): a practice named
    after its practitioner is skipped even when it carries a legal form, while "UNIVERSITY OF
    TEXAS MD ANDERSON CANCER CENTER" is kept;
  * ``match.person_reason`` (the test used for record parties).
This loses some real organisations; it never stores a person on purpose.

Entity ids
----------
``db.stable_id("de", <source scheme>, <value>)``. The scheme is qualified by the source where
two registers share an identifier (``f5500_ein``, ``irs_eo_ein``) so that a Form 5500 sponsor
and an exempt organisation with the same EIN are two entities until ``resolve`` merges them.

Writing and re-runs
-------------------
``Writer`` upserts entities in batches (a row is only rewritten when a column changed, so
``updated_at`` moves only then), and for each batch replaces this source's name and identifier
rows of the batch's entities as a difference (rows no longer given are deleted, new or changed
rows upserted), the same way ``edgar.py`` does. A merged entity keeps status 'merged' and its
``merged_into`` (resolve owns those columns). Entities that a full run no longer sees are kept
and counted (``entities_not_in_this_file``).
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path

from .. import match
from ..normalize import _DBA
from ._orgnames import EXTRA_MARKERS, LEGAL_WORDS, org_reason, upper_ascii

BATCH = 5000

_DESIGNATIONS = frozenset("DDS DMD MD DPM DVM OD CPA PHD ESQ JD RN LCSW LPC PSYD CRNA".split())
_WORD = re.compile(r"[A-Z0-9]+")
# Institution words of exempt organisations and employers that match.ORG_MARKERS lacks.
REGISTER_MARKERS = frozenset("""
ORCHESTRA SYMPHONY PHILHARMONIC MUSEUM LIBRARY SOCIETY LODGE CHAPEL CATHEDRAL MINISTRIES MINISTRY
TEMPLE SYNAGOGUE MOSQUE CONGREGATION ACADEMY HOSPICE CLINIC CLINICS SHELTER ALLIANCE COUNCIL LEAGUE
UNION FEDERATION COALITION CONFERENCE FELLOWSHIP AUXILIARY CHAMBER COMMERCE CHARITIES CHARITY
MISSION YMCA YWCA NETWORK PROGRAM PROGRAMS PROJECT CAMP THEATRE THEATER BALLET OPERA CHOIR CHORUS
GUILD CEMETERY HEALTHCARE PEDIATRICS DENTAL ORTHOPEDICS CARDIOLOGY RADIOLOGY ANESTHESIA
LABORATORY PHARMACY TRANSPORT TRANSIT ACADEMIES SCHOOLS SEMINARY ABBEY MONASTERY CONVENT
HOSPITALS NURSING REHABILITATION BANCORP BANCSHARES BANKSHARES SAVINGS CREDIT INSURANCE ASSURANCE
""".split())


def person_reason(name: str) -> str | None:
    """None when ``name`` is clearly an organisation, else why it is skipped (see module doc)."""
    reason = org_reason(name)
    words = _WORD.findall(upper_ascii(name).replace(".", "").replace("'", ""))
    if reason == "no_organisation_word" and any(w in REGISTER_MARKERS for w in words):
        base = _WORD.findall(_DBA.sub("", upper_ascii(name)).replace("'", ""))
        if 2 <= len(base) <= 4 and base[0] in match.FIRST_NAMES and not any(w in LEGAL_WORDS for w in base):
            return "first_name_without_legal_form"
        reason = None
    if reason:
        return reason
    if any(w in _DESIGNATIONS for w in words):
        core = [w for w in words if w not in _DESIGNATIONS and w not in LEGAL_WORDS]
        if not any(w in match.ORG_MARKERS or w in EXTRA_MARKERS for w in core):
            return "professional_designation"
    reason = match.person_reason(name)
    if reason:
        return f"person_{reason}"
    return None


def trading_reason(name: str) -> str | None:
    """None when ``name`` may be stored as a trading name of an organisation already kept: it
    needs no organisation word (a trade name rarely has one), but must pass every other test of
    ``person_reason`` and ``match.person_reason`` (the rule form5500.py applies to DBA names)."""
    why = person_reason(name)
    if why == "no_organisation_word":
        why = match.person_reason(name)
    return why


def entity_kind(name: str, default: str) -> str:
    """'government' when the name reads as a public body (``match.government_reason``), so the
    matcher never offers it as a company; otherwise ``default``."""
    return "government" if match.government_reason(name) else default


def ein(value) -> tuple[str | None, str | None]:
    """(9-digit EIN, problem). Digits and one optional hyphen; not all zeros."""
    raw = (value or "").strip()
    if not raw:
        return None, "ein_missing"
    digits = raw.replace("-", "")
    if len(digits) != 9 or not digits.isdigit():
        return None, "ein_malformed"
    if digits == "000000000":
        return None, "ein_all_zeros"
    return digits, None


def text(value) -> str:
    return " ".join(str(value or "").split())


def us_state(value) -> str | None:
    value = text(value).upper()
    return value if value in match.US_STATES else None


def upsert_source(con, source: dict, now: str) -> None:
    cols = ("source_id", "name", "publisher", "home_url", "licence", "access", "refresh_cadence",
            "coverage_note", "known_gaps")
    con.execute(
        f"INSERT INTO source ({','.join(cols)}, last_fetched_at) VALUES ({','.join('?' * len(cols))},?) "
        "ON CONFLICT(source_id) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in cols[1:])
        + ", last_fetched_at=excluded.last_fetched_at",
        tuple(source[c] for c in cols) + (now,))


def capture(con, source_id: str, url: str, path, now: str) -> int:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    sha = digest.hexdigest()
    con.execute("INSERT OR IGNORE INTO capture (source_id, url, sha256, fetched_at, bytes) VALUES (?,?,?,?,?)",
                (source_id, url, sha, now, size))
    return con.execute("SELECT capture_id FROM capture WHERE url=? AND sha256=?", (url, sha)).fetchone()[0]


_ENTITY_COLS = ("legal_name", "name_norm", "entity_kind", "jurisdiction", "hq_state", "hq_city", "hq_postal",
                "sic", "naics")
_ENTITY_SQL = (
    "INSERT INTO entity (entity_id, legal_name, name_norm, entity_kind, jurisdiction, hq_state, hq_city, hq_postal,"
    " sic, naics, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
    " ON CONFLICT(entity_id) DO UPDATE SET "
    + ", ".join(f"{c}=excluded.{c}" for c in _ENTITY_COLS)
    + ", status=CASE WHEN entity.status = 'merged' THEN 'merged' ELSE excluded.status END"
    + ", updated_at=excluded.updated_at WHERE "
    + " OR ".join(f"entity.{c} IS NOT excluded.{c}" for c in _ENTITY_COLS)
    + " OR (entity.status <> 'merged' AND entity.status IS NOT excluded.status)")


class Writer:
    """Batched, diffing writer for one register source (see module doc).

    add(entity, idents, names):
      entity  (entity_id, legal_name, name_norm, entity_kind, jurisdiction, hq_state, hq_city,
               hq_postal, sic, naics, status)
      idents  [(scheme, value, valid_from, valid_to)]
      names   [(name, name_norm, name_kind)]
    """

    def __init__(self, con, source_id: str, now: str, stats: dict):
        self.con, self.source_id, self.now, self.stats = con, source_id, now, stats
        self.entities: list[tuple] = []
        self.idents: list[tuple] = []
        self.names: list[tuple] = []
        self.t = f"reg_{source_id}"
        t = self.t
        con.executescript(f"""
            CREATE TEMP TABLE IF NOT EXISTS {t}_batch (entity_id TEXT PRIMARY KEY);
            CREATE TEMP TABLE IF NOT EXISTS {t}_seen (entity_id TEXT PRIMARY KEY);
            CREATE TEMP TABLE IF NOT EXISTS {t}_ident (scheme TEXT, value TEXT, entity_id TEXT, valid_from TEXT,
                                                      valid_to TEXT);
            CREATE TEMP TABLE IF NOT EXISTS {t}_name (entity_id TEXT, name TEXT, name_norm TEXT, name_kind TEXT);
            DELETE FROM {t}_batch; DELETE FROM {t}_seen; DELETE FROM {t}_ident; DELETE FROM {t}_name;
        """)
        sid = source_id
        self.flush_sql = {
            "identifiers_removed": f"""
                DELETE FROM entity_identifier WHERE source_id='{sid}'
                  AND entity_id IN (SELECT entity_id FROM temp.{t}_batch)
                  AND (scheme, value, entity_id) NOT IN (SELECT scheme, value, entity_id FROM temp.{t}_ident)""",
            "identifiers_written": f"""
                INSERT INTO entity_identifier (scheme, value, entity_id, source_id, valid_from, valid_to)
                SELECT scheme, value, entity_id, '{sid}', valid_from, valid_to FROM temp.{t}_ident WHERE true
                ON CONFLICT(scheme, value, entity_id) DO UPDATE SET source_id=excluded.source_id,
                  valid_from=excluded.valid_from, valid_to=excluded.valid_to
                WHERE entity_identifier.source_id IS NOT excluded.source_id
                   OR entity_identifier.valid_from IS NOT excluded.valid_from
                   OR entity_identifier.valid_to IS NOT excluded.valid_to""",
            "names_removed": f"""
                DELETE FROM entity_name WHERE source_id='{sid}'
                  AND entity_id IN (SELECT entity_id FROM temp.{t}_batch)
                  AND (entity_id, name_norm, name_kind) NOT IN
                      (SELECT entity_id, name_norm, name_kind FROM temp.{t}_name)""",
            "names_written": f"""
                INSERT INTO entity_name (entity_id, name, name_norm, name_kind, valid_from, valid_to, source_id)
                SELECT entity_id, name, name_norm, name_kind, NULL, NULL, '{sid}' FROM temp.{t}_name WHERE true
                ON CONFLICT(entity_id, name_norm, name_kind) DO UPDATE SET name=excluded.name,
                  source_id=excluded.source_id
                WHERE entity_name.name IS NOT excluded.name OR entity_name.source_id IS NOT excluded.source_id""",
        }

    def add(self, entity: tuple, idents: list[tuple], names: list[tuple]) -> None:
        eid = entity[0]
        self.entities.append((*entity, self.now, self.now))
        seen_idents, seen_names = set(), set()
        for scheme, value, vf, vt in idents:
            if (scheme, value) not in seen_idents:
                seen_idents.add((scheme, value))
                self.idents.append((scheme, value, eid, vf, vt))
                self.stats["identifiers_by_scheme"][scheme] += 1
        for name, key, kind in names:
            if key and (key, kind) not in seen_names:
                seen_names.add((key, kind))
                self.names.append((eid, name, key, kind))
                self.stats["names_by_kind"][kind] += 1
        self.stats["entities"] += 1
        if len(self.entities) >= BATCH:
            self.flush()

    def flush(self) -> None:
        if not self.entities:
            return
        con, t, changes = self.con, self.t, self.stats["changes"]
        ids = [(e[0],) for e in self.entities]
        changes["entities_written"] += max(con.executemany(_ENTITY_SQL, self.entities).rowcount, 0)
        con.executemany(f"INSERT OR IGNORE INTO temp.{t}_batch (entity_id) VALUES (?)", ids)
        con.executemany(f"INSERT OR IGNORE INTO temp.{t}_seen (entity_id) VALUES (?)", ids)
        con.executemany(f"INSERT INTO temp.{t}_ident VALUES (?,?,?,?,?)", self.idents)
        con.executemany(f"INSERT INTO temp.{t}_name VALUES (?,?,?,?)", self.names)
        for label, sql in self.flush_sql.items():
            changes[label] += max(con.execute(sql).rowcount, 0)
        con.execute(f"DELETE FROM temp.{t}_batch")
        con.execute(f"DELETE FROM temp.{t}_ident")
        con.execute(f"DELETE FROM temp.{t}_name")
        self.entities, self.idents, self.names = [], [], []

    def finish(self, full_run: bool, own_scheme: str) -> None:
        """Flush; on a full run count this source's entities the file no longer holds."""
        self.flush()
        if full_run:
            self.stats["entities_not_in_this_file"] = self.con.execute(
                f"SELECT count(DISTINCT entity_id) FROM entity_identifier WHERE source_id=? AND scheme=? "
                f"AND entity_id NOT IN (SELECT entity_id FROM temp.{self.t}_seen)",
                (self.source_id, own_scheme)).fetchone()[0]
        self.con.execute(f"DELETE FROM temp.{self.t}_seen")


def new_stats() -> dict:
    return {"rows_read": 0, "entities": 0, "skipped": Counter(), "skipped_examples": {}, "counts": Counter(),
            "identifiers_by_scheme": Counter(), "names_by_kind": Counter(), "changes": Counter()}


def skip(stats: dict, reason: str, example: str | None = None, keep: int = 3) -> None:
    """Count a skipped row. Examples are kept only for reasons that are not about persons."""
    stats["skipped"][reason] += 1
    if example and not _personal(reason):
        ex = stats["skipped_examples"].setdefault(reason, [])
        if len(ex) < keep:
            ex.append(example[:80])


def _personal(reason: str) -> bool:
    return reason.startswith("person") or reason in (
        "personal_marker", "estate_or_trustee", "no_organisation_word", "first_name_without_legal_form",
        "professional_designation")


def finish_stats(stats: dict) -> dict:
    out: dict = {}
    for k, v in stats.items():
        out[k] = dict(sorted(v.items())) if isinstance(v, Counter) else v
    for k in ("entities_written", "identifiers_written", "identifiers_removed", "names_written", "names_removed"):
        out["changes"].setdefault(k, 0)
    return out


def path_of(paths: dict, key: str) -> Path | None:
    p = paths.get(key)
    return Path(p) if p else None
