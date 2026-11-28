"""FTC orders and the obligations in them, from the Aftermath static export (contract v1).

One `record` per FTC order (``order_id``), with the order's respondents that are
organisations as its `record_party` rows. The obligations themselves are not stored one by
one: each record says how many obligations Aftermath tracks for the order and by which
status, and links to Aftermath's page for the details.

The export (sister project "Aftermath", contract ``docs/export-contract.md`` there, v1)
    ``<base>/exports/v1/manifest.json``: ``schema_version`` (the string "1"), ``generated_at``,
    ``files[]`` with ``path`` (relative to the manifest), ``count`` and ``sha256``.
    ``<base>/exports/v1/obligations.ndjson.gz``: a full snapshot each build, one JSON object
    per obligation, sorted by ``id`` (``<order_id>#<clause>``). Fields used here:
    ``record_type`` (order | agreement | merger_remedy), ``order_id``, ``agency``,
    ``order_title``, ``order_date``, ``order_date_source``, ``order_url`` (the FTC case page),
    ``respondents[]`` {name_as_written, role, state, address, identifiers {cik, lei, uei, ...}},
    ``obligation`` {category, clause, proposed, due_date, status}, ``source_url`` (the order
    document), ``confidence``, ``page_url`` (the Aftermath page plus ``#<anchor>``).
    The base URL is ``DEFAULT_BASE_URL`` unless ``AFTERMATH_EXPORT_URL`` is set.

Checks (each failure raises, so the build reports this collector as failed)
    ``schema_version`` must be "1" (``fetch`` checks before downloading, ``load`` again);
    the manifest must list ``obligations.ndjson.gz``; the sha256 of the downloaded file must
    equal the manifest's (checked in ``fetch`` and again in ``load`` on the file it reads).
    A manifest ``count`` that differs from the lines read is reported, not raised
    (``stats["manifest_count_matches"]``).

Field rules (per order; the obligation lines of one order are folded together)
    native_id      ``order_id``.
    record_type    the export's ``record_type`` (first line of the order; disagreeing lines
                   are counted in ``record_type_conflicts``).
    agency         the export's ``agency`` when it is a short code (``FTC``), else "FTC".
    title          ``order_title``. event_date ``order_date`` when it is YYYY-MM-DD, else NULL
                   (counted in ``bad_dates``). official_url ``order_url``, else ``source_url``
                   (``official_url_fallbacks``); an order with neither is skipped.
    status         Built only from the export's own status words: "Proposed order" when every
                   obligation is proposed; otherwise "<n> obligation(s): <k> <status>, ..." in
                   the fixed order of ``STATUS_ORDER`` (the export's vocabulary order), a null
                   status written "proposed", words not in the vocabulary last, alphabetically.
    summary        Obligations tracked, how many are from a proposed order, the earliest due
                   date among ``not_yet_due`` obligations (a date the export computed as today
                   or later on its build date), and a pointer to the Aftermath page.
    amount_usd     NULL (amounts are inside the obligations, not summed here).
    extra_json     aftermath_page_url (``page_url`` without its fragment), source_url,
                   order_date_source, obligation_counts (by status, "proposed" for null),
                   obligation_total, proposed_total, categories (counts), min_confidence,
                   generated_at (from the manifest).

Parties
    One per distinct respondent across the order's lines: same name (spaces collapsed, case
    ignored) and same role is the same party; the first spelling and the first non-empty
    state and address are kept, identifiers are merged (null values dropped). Role as the
    export gives it (respondent, defendant, relief_defendant; matching reads respondent and
    defendant only). ``state`` goes to addr_state when it is a two-letter code (else counted in
    ``state_other_shape``), ``address`` as written goes to addr_street, identifiers to
    identifiers_json.

Natural persons are never stored (``person_reason``): a respondent is skipped when its role
names an individual (``individual_defendant``), when its name says it is named in a personal
capacity ("individually", "as an officer of"), when the part of the name before any d/b/a
carries no organisation marker word (``match.ORG_MARKERS``: legal forms such as INC, LLC,
CORP, CO, LTD, LP, PLC and business words such as GROUP, HOLDINGS, SERVICES, BANK), or when
it names an estate or a trustee. This loses a company written without any such word; it never
stores a person. Skipped respondents are only counted (``persons_skipped``, by reason); their
names are not kept anywhere. An order whose respondents are all skipped is stored with no
parties (it will not match).

Idempotency and disappearance: as ``_records`` (upserts; parties replaced with their record;
after a full run, orders gone from the snapshot get withdrawn_at, cleared when they come back;
a run that saw under half of the live orders withdraws nothing). Because ``generated_at`` is
part of extra_json, every order is rewritten (updated_at) when a new snapshot is built.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urldefrag, urljoin

from .. import http
from ..match import ORG_MARKERS
from ..normalize import _DBA, name_key
from . import _records

SOURCE_ID = "aftermath_ftc_orders"
DEFAULT_BASE_URL = "https://aftermath-ledger.pages.dev"
PLACEHOLDER_BASE = "https://aftermath.example"   # some exports carry this in page_url; read as the real base
ENV_URL = "AFTERMATH_EXPORT_URL"
MANIFEST_PATH = "exports/v1/manifest.json"
DATA_FILE = "obligations.ndjson.gz"
SCHEMA_VERSION = "1"
DEFAULT_AGENCY = "FTC"

STATUS_ORDER = ("not_yet_due", "due_date_unknown", "in_force", "evidence_on_record", "no_public_evidence",
                "modified", "ended_early", "expired", "proposed")
PROPOSED = "proposed"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FTC orders and their obligations (Aftermath export)",
    "publisher": "Federal Trade Commission, compiled by Aftermath",
    "home_url": DEFAULT_BASE_URL,
    "licence": ("The orders are US government works (public domain). The extraction of obligations, their "
                "statuses and the Aftermath pages are by the sister project Aftermath, from the official order "
                "documents."),
    "access": "lane_export",
    "refresh_cadence": "daily",
    "coverage_note": ("FTC orders (administrative and federal court) and the obligations in them, one row per "
                      "order, with the organisations each order binds. Obligation counts by status are as "
                      "Aftermath computes them; each obligation is on the Aftermath page."),
    "known_gaps": ("Only orders Aftermath has read. Court orders may bind only some defendants; only the parties "
                   "an order binds are listed. Individuals named in an order are not loaded. A status of "
                   "no_public_evidence means no public record of completion was found, not a breach. Proposed "
                   "orders carry no status."),
}

_SPACES = re.compile(r"\s+")
_WORD = re.compile(r"[A-Z0-9]+")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_AGENCY = re.compile(r"^[A-Z][A-Z-]{1,11}$")
_STATE = re.compile(r"^[A-Z]{2}$")
_CAPACITY = re.compile(r"\b(?:INDIVIDUALLY|AS AN OFFICER|AS OFFICER|AS A DIRECTOR|AS AN OWNER|AS OWNER|"
                       r"AS A MEMBER|AS MANAGER|AS A MANAGER)\b")
_ESTATE = re.compile(r"\b(?:ESTATE OF|TRUSTEE|TRUSTEES|ET UX|ET VIR)\b")
COMMIT_EVERY = 500


class ExportError(RuntimeError):
    """The export is not what contract v1 promises (schema version, file list, sha256)."""


def base_url() -> str:
    return (os.environ.get(ENV_URL, "").strip() or DEFAULT_BASE_URL).rstrip("/")


def manifest_url() -> str:
    return f"{base_url()}/{MANIFEST_PATH}"


# ---------------------------------------------------------------- manifest checks

def data_entry(manifest: dict) -> dict:
    """The manifest's files[] entry for the obligations file. Raises ExportError when the
    schema version is not "1" or the file is not listed."""
    version = manifest.get("schema_version") if isinstance(manifest, dict) else None
    if version != SCHEMA_VERSION:
        raise ExportError(f"Aftermath export schema_version is {version!r}; this collector reads {SCHEMA_VERSION!r}")
    for f in manifest.get("files") or []:
        if isinstance(f, dict) and str(f.get("path", "")).rsplit("/", 1)[-1] == DATA_FILE:
            if not f.get("sha256"):
                raise ExportError(f"manifest lists {DATA_FILE} without a sha256")
            return f
    raise ExportError(f"manifest does not list {DATA_FILE}")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_sha(entry: dict, path: Path, actual: str | None = None) -> str:
    actual = actual or file_sha256(path)
    if actual.lower() != str(entry["sha256"]).lower():
        raise ExportError(f"sha256 of {DATA_FILE} is {actual}, manifest says {entry['sha256']}")
    return actual


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    tmp = Path(tmp_dir)
    tmp.mkdir(parents=True, exist_ok=True)
    murl = manifest_url()
    resp = http.fetch(murl, timeout=60, headers={"Accept": "application/json"})
    if resp.status != 200:
        raise ExportError(f"manifest {murl}: HTTP {resp.status or 'no answer'} {resp.body[:200]!r}")
    try:
        manifest = json.loads(resp.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        raise ExportError(f"manifest {murl} is not JSON: {err}") from None
    entry = data_entry(manifest)
    mpath = tmp / "manifest.json"
    mpath.write_bytes(resp.body)
    dpath = tmp / DATA_FILE
    got = http.download(urljoin(murl, entry["path"]), dpath, timeout=300)
    check_sha(entry, dpath, got.get("sha256"))
    return {"manifest": mpath, "obligations": dpath}


# ---------------------------------------------------------------- values

def _clean(value) -> str:
    return _SPACES.sub(" ", value if isinstance(value, str) else "").strip()


def _upper_ascii(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).upper()


def person_reason(name: str, role: str | None) -> str | None:
    """Why a respondent is treated as a natural person (and skipped), or None for an
    organisation. Conservative: an organisation needs a marker word."""
    if "INDIVIDUAL" in (role or "").upper():
        return "role_individual"
    upper = _upper_ascii(name)
    plain = " ".join(_WORD.findall(upper.replace("'", "")))
    if _CAPACITY.search(plain):
        return "personal_capacity"
    base = _DBA.sub("", upper).strip()          # the part before d/b/a, a/k/a, f/k/a
    words = _WORD.findall(base.replace("'", ""))
    if not words:
        return "empty_name"
    if not any(w in ORG_MARKERS for w in words):
        return "no_organisation_word"
    if _ESTATE.search(" ".join(words)):
        return "estate_or_trustee"
    return None


def status_phrase(counts: Counter, total: int) -> str:
    """'Proposed order', or '<n> obligations: <k> <status>, ...' in STATUS_ORDER."""
    if total and counts.get(PROPOSED, 0) == total:
        return "Proposed order"
    known = [s for s in STATUS_ORDER if counts.get(s)]
    other = sorted(s for s in counts if s not in STATUS_ORDER and counts[s])
    parts = ", ".join(f"{counts[s]} {s}" for s in known + other)
    noun = "obligation" if total == 1 else "obligations"
    return f"{total} {noun}: {parts}" if parts else f"{total} {noun}"


def summary_text(total: int, proposed: int, next_due: str | None) -> str:
    noun = "obligation" if total == 1 else "obligations"
    first = f"Aftermath tracks {total} {noun} in this order"
    if proposed and proposed == total:
        first += ", all from a proposed order that carries no status yet"
    elif proposed:
        first += f", {proposed} of them from a proposed order"
    parts = [first + "."]
    if next_due:
        parts.append(f"The earliest upcoming due date is {next_due}.")
    parts.append("Each obligation, with its clause and status, is on the Aftermath page.")
    return " ".join(parts)


def _agency(value) -> str:
    value = _clean(value)
    return value if _AGENCY.match(value) else DEFAULT_AGENCY


def _iso(value) -> str | None:
    value = _clean(value)
    if not _DATE.match(value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


# ---------------------------------------------------------------- one order

class _Order:
    """What the obligation lines of one order add up to."""

    def __init__(self, line: dict):
        self.order_id = line["order_id"]
        self.first = line
        self.counts: Counter = Counter()
        self.categories: Counter = Counter()
        self.total = 0
        self.proposed = 0
        self.next_due: str | None = None
        self.min_conf: float | None = None
        self.parties: dict[tuple, dict] = {}
        self.skipped: dict[tuple, str] = {}

    def add(self, line: dict, stats: dict) -> None:
        ob = line.get("obligation") if isinstance(line.get("obligation"), dict) else {}
        self.total += 1
        status = ob.get("status")
        if ob.get("proposed") is True or status is None:
            if status is not None:
                stats["proposed_with_status"] += 1
            if ob.get("proposed") is not True:
                stats["null_status_not_proposed"] += 1
            label = PROPOSED
            self.proposed += 1
        else:
            label = _clean(str(status))
            if label not in STATUS_ORDER:
                stats["status_unknown"][label] = stats["status_unknown"].get(label, 0) + 1
        self.counts[label] += 1
        cat = _clean(ob.get("category")) if isinstance(ob.get("category"), str) else ""
        if cat:
            self.categories[cat] += 1
        else:
            stats["category_missing"] += 1
        if status == "not_yet_due":
            due = _iso(ob.get("due_date"))
            if due and (self.next_due is None or due < self.next_due):
                self.next_due = due
        conf = line.get("confidence")
        if isinstance(conf, (int, float)) and not isinstance(conf, bool):
            self.min_conf = conf if self.min_conf is None else min(self.min_conf, conf)
        for field in ("record_type", "order_title", "order_date", "order_url"):
            if line.get(field) != self.first.get(field):
                stats[f"{field}_conflicts"] += 1
        for r in line.get("respondents") or []:
            if isinstance(r, dict):
                self._respondent(r, stats)

    def _respondent(self, r: dict, stats: dict) -> None:
        name = _clean(r.get("name_as_written"))
        role = _clean(r.get("role")) or "respondent"
        key = (name.casefold(), role)
        if not name:
            stats["respondents_without_name"] += 1
            return
        if key in self.skipped:
            return
        reason = person_reason(name, role)
        if reason:
            self.skipped[key] = reason
            return
        p = self.parties.get(key)
        if p is None:
            p = self.parties[key] = {"role": role, "name": name, "norm": name_key(name), "street": None,
                                     "city": None, "state": None, "postal": None, "identifiers": {}}
        if not p["state"]:
            state = _clean(r.get("state")).upper()
            if state and _STATE.match(state):
                p["state"] = state
            elif state:
                stats["state_other_shape"][state] = stats["state_other_shape"].get(state, 0) + 1
        if not p["street"]:
            p["street"] = _clean(r.get("address")) or None
        ids = r.get("identifiers") if isinstance(r.get("identifiers"), dict) else {}
        for k, v in sorted(ids.items()):
            v = _clean(str(v)) if v is not None else ""
            if v and k not in p["identifiers"]:
                p["identifiers"][k] = v

    def build(self, generated_at: str | None, stats: dict) -> tuple[dict, list[dict]] | None:
        f = self.first
        official = _clean(f.get("order_url"))
        if not official:
            official = _clean(f.get("source_url"))
            if official:
                stats["official_url_fallbacks"] += 1
        if not official:
            stats["orders_skipped"]["no_official_url"] = stats["orders_skipped"].get("no_official_url", 0) + 1
            return None
        event = _iso(f.get("order_date"))
        if event is None:
            stats["bad_dates"] += 1
        record_type = _clean(f.get("record_type")) or "order"
        stats["record_types"][record_type] = stats["record_types"].get(record_type, 0) + 1
        agency = _agency(f.get("agency"))
        stats["agencies"][agency] = stats["agencies"].get(agency, 0) + 1
        title = _clean(f.get("order_title")) or self.order_id
        page = _clean(f.get("page_url"))
        if page and (page == PLACEHOLDER_BASE or page.startswith(PLACEHOLDER_BASE + "/")):
            page = DEFAULT_BASE_URL + page[len(PLACEHOLDER_BASE):]
        extra = {
            "aftermath_page_url": urldefrag(page)[0] if page else None,
            "source_url": _clean(f.get("source_url")) or None,
            "order_date_source": f.get("order_date_source"),
            "obligation_counts": dict(self.counts),     # keys sorted by compact_json
            "obligation_total": self.total,
            "proposed_total": self.proposed,
            "categories": dict(sorted(self.categories.items())),
            "min_confidence": self.min_conf,
            "generated_at": generated_at,
        }
        parties = list(self.parties.values())
        first = parties[0] if parties else None
        record = {
            "record_id": f"{SOURCE_ID}:{self.order_id}",
            "native_id": self.order_id,
            "record_type": record_type,
            "agency": agency,
            "title": title,
            "summary": summary_text(self.total, self.proposed, self.next_due),
            "event_date": event,
            "resolved_date": None,
            "status": status_phrase(self.counts, self.total),
            "amount_usd": None,
            "amount_kind": None,
            "name_as_written": first["name"] if first else title,
            "addr_state": first["state"] if first else None,
            "addr_city": None,
            "addr_postal": None,
            "official_url": official,
            "extra_json": _records.compact_json(extra),
        }
        stats["parties_stored"] += len(parties)
        for reason in self.skipped.values():
            stats["persons_skipped"][reason] = stats["persons_skipped"].get(reason, 0) + 1
        if self.skipped and not parties:
            stats["orders_with_no_party_stored"] += 1
        if self.proposed == self.total:
            stats["orders_proposed"] += 1
        return record, parties


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({
        "schema_version": None, "generated_at": None, "manifest_count": None, "sha256": None, "sha256_ok": False,
        "lines_read": 0, "obligations_read": 0, "manifest_count_matches": None, "bad_lines": 0,
        "lines_without_order_id": 0, "orders": 0, "orders_loaded": 0, "orders_proposed": 0, "orders_skipped": {},
        "orders_with_no_party_stored": 0, "obligations_proposed": 0, "obligation_status_counts": {},
        "status_unknown": {}, "proposed_with_status": 0, "null_status_not_proposed": 0, "category_missing": 0,
        "record_types": {}, "agencies": {}, "bad_dates": 0, "official_url_fallbacks": 0, "parties_stored": 0,
        "persons_skipped": {}, "respondents_without_name": 0, "state_other_shape": {},
        "record_type_conflicts": 0, "order_title_conflicts": 0, "order_date_conflicts": 0,
        "order_url_conflicts": 0,
    })
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load orders from paths["manifest"] and paths["obligations"]. ``limit`` caps the
    obligation lines read (and turns off withdrawal). Returns stats."""
    mpath, dpath = Path(paths["manifest"]), Path(paths["obligations"])
    when = _now()
    stats = _new_stats()
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except ValueError as err:
        raise ExportError(f"{mpath.name} is not JSON: {err}") from None
    entry = data_entry(manifest)
    stats["schema_version"] = manifest["schema_version"]
    stats["generated_at"] = generated_at = manifest.get("generated_at")
    stats["manifest_count"] = entry.get("count")
    stats["sha256"] = check_sha(entry, dpath)
    stats["sha256_ok"] = True

    orders: dict[str, _Order] = {}
    with gzip.open(dpath, "rt", encoding="utf-8") as fh:
        for raw in fh:
            if not raw.strip():
                continue
            if limit is not None and stats["lines_read"] >= limit:
                break
            stats["lines_read"] += 1
            try:
                line = json.loads(raw)
            except ValueError:
                stats["bad_lines"] += 1
                continue
            if not isinstance(line, dict):
                stats["bad_lines"] += 1
                continue
            oid = _clean(line.get("order_id"))
            if not oid:
                stats["lines_without_order_id"] += 1
                continue
            line["order_id"] = oid
            order = orders.get(oid)
            if order is None:
                order = orders[oid] = _Order(line)
            order.add(line, stats)
            stats["obligations_read"] += 1
    if limit is None and isinstance(entry.get("count"), int):
        stats["manifest_count_matches"] = entry["count"] == stats["lines_read"]
    stats["orders"] = len(orders)

    url = urljoin(manifest_url(), str(entry["path"]))
    try:
        _records.upsert_source(con, {**SOURCE, "home_url": base_url()})
        capture_id = _records.capture(con, SOURCE_ID, url, dpath, when)
        live_before = _records.live_count(con, SOURCE_ID)
        seen: set[str] = set()
        for oid in sorted(orders):
            order = orders[oid]
            built = order.build(generated_at, stats)
            for s, n in order.counts.items():
                stats["obligation_status_counts"][s] = stats["obligation_status_counts"].get(s, 0) + n
            stats["obligations_proposed"] += order.proposed
            if built is None:
                continue
            record, parties = built
            seen.add(record["native_id"])
            _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
            stats["orders_loaded"] += 1
            if stats["orders_loaded"] % COMMIT_EVERY == 0:
                con.commit()
        if limit is None:
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    stats["capture_id"] = capture_id
    stats["state_other_shape"] = dict(Counter(stats["state_other_shape"]).most_common(40))
    stats["status_unknown"] = dict(Counter(stats["status_unknown"]).most_common(40))
    return stats
