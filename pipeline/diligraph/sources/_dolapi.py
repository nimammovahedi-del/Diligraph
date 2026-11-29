"""Shared helpers for the Labor Department API v4 collectors (dol_osha, dol_whd) and the
person test they share with sam_exclusions.

API (samples of 2026-11-28 and experiments of 2026-11-29)
    ``https://apiprod.dol.gov/v4/get/<AGENCY>/<endpoint>/json?limit=..&offset=..&X-API-KEY=<key>``
    answers ``{"data": [ {column: value, ...}, ... ]}``. Seen working: ``limit``, ``offset``
    (offset 300,000 on WHD), ``sort_by=<column>&sort=desc`` (OSHA violation issuance_date, WHD
    findings_end_date, OSHA inspection activity_nr and close_case_date; open_date gave 502;
    null dates sort first), and ``filter_object={"field", "operator", "value"}`` with ``gt``
    (initial_penalty, cmp_assd) and ``in`` (activity_nr). ``eq`` on activity_nr gave 500. A
    response above 6 MB is refused with HTTP 413 (``limit=10000`` on OSHA violation).
    Rate limit: 13 calls 20 s apart got 429 on calls 12 and 13, 9 calls 30 s apart all passed;
    no Retry-After header. So every DOL call goes through ``Session``: at least
    ``MIN_GAP_SECONDS`` between two calls of this process (one clock for both collectors),
    a 429 waits ``RATE_LIMIT_WAIT`` and is retried once, a second one stops the session, and a
    collector makes at most ``CALL_BUDGET`` calls a build (retries included). GUESS: a daily
    allowance, if any, is not known.

The store
    Each collector keeps what it fetched under ``$DILIGRAPH_CACHE/<source_id>/`` (state.json
    with the query cursors, plus JSON lines of rows) and loads from it every build, so the
    tables fill in over builds. Without ``DILIGRAPH_CACHE`` the store is ``<tmp_dir>/store``.

The key
    Read from ``DOL_API_KEY`` (or ``SAM_API_KEY``) in ``fetch`` only, appended to the request
    URL last, and never returned, stored, logged or put in an exception: URLs kept for the
    capture table and the manifest are built without it, response bodies are scrubbed of it
    before they are written, and errors are re-raised with the key replaced and without their
    original exception chained.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, urlencode

from .. import http
from ..match import ORG_MARKERS
from ..match import person_reason as _match_person_reason
from ..normalize import _DBA

BASE = "https://apiprod.dol.gov/v4/get"
ENV_DOL = "DOL_API_KEY"
RETRY_STATUSES = (0, 429, 500, 502, 503, 504)


class MissingKeyError(RuntimeError):
    """The API key environment variable is not set."""


class SourceError(RuntimeError):
    """A request failed; the message never holds the key."""


def api_key(env: str) -> str:
    key = os.environ.get(env, "").strip()
    if not key:
        raise MissingKeyError(f"{env} is not set; this collector needs an API key in that environment variable")
    return key


def scrub(text: str, key: str) -> str:
    return text.replace(key, "REDACTED").replace(quote(key, safe=""), "REDACTED") if key else text


def public_url(agency: str, endpoint: str, params: dict) -> str:
    """The request URL without the key (what is stored and reported)."""
    query = urlencode({k: v for k, v in params.items() if v is not None})
    return f"{BASE}/{agency}/{endpoint}/json" + (f"?{query}" if query else "")


def get(agency: str, endpoint: str, params: dict, key: str, *, retries: int = 3, timeout: float = 120):
    """GET one API page. Returns (status, body bytes scrubbed of the key). Never raises with
    the key in the message."""
    url = public_url(agency, endpoint, params)
    url += ("&" if "?" in url else "?") + "X-API-KEY=" + quote(key, safe="")
    try:
        resp = http.fetch(url, timeout=timeout, retries=retries)
    except Exception as err:  # noqa: BLE001 - re-raised without the key
        raise SourceError(f"{agency}/{endpoint} request failed: {scrub(type(err).__name__ + ': ' + str(err), key)}") \
            from None
    body = resp.body or b""
    if key.encode() in body:
        body = body.replace(key.encode(), b"REDACTED")
    return resp.status, body


def rows_of(body: bytes) -> list[dict] | None:
    """The ``data`` list of a page, or None when the body is not a page."""
    try:
        doc = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    if isinstance(doc, dict) and isinstance(doc.get("data"), list):
        return [r for r in doc["data"] if isinstance(r, dict)]
    return None


def write_page(tmp_dir: Path, name: str, body: bytes) -> Path:
    path = Path(tmp_dir) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def write_manifest(tmp_dir: Path, manifest: dict) -> Path:
    path = Path(tmp_dir) / "manifest.json"
    path.write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
    return path


def filter_param(field: str, operator: str, value) -> str:
    return json.dumps({"field": field, "operator": operator, "value": value}, separators=(",", ":"))


# ---------------------------------------------------------------- paced calls

MIN_GAP_SECONDS = 30        # between the end of one DOL call and the start of the next, both collectors
RATE_LIMIT_WAIT = 60        # after a 429, before the single retry
CALL_BUDGET = 9             # HTTP calls per collector per build, retries included
MIN_LIMIT = 100             # 413 halves the page size down to this
MAX_URL_CHARS = 6000        # whole request URL, key included
_clock = time.monotonic     # patched by tests
_sleep = time.sleep
_last_call: list = [None]   # end time of the last DOL call in this process (shared by both collectors)


def reset_pacing() -> None:
    _last_call[0] = None


def pace(min_gap: float = MIN_GAP_SECONDS) -> float:
    """Sleep until ``min_gap`` seconds have passed since the last DOL call ended. Returns the wait."""
    wait = 0.0
    if _last_call[0] is not None:
        wait = _last_call[0] + min_gap - _clock()
        if wait > 0:
            _sleep(wait)
    return max(wait, 0.0)


class Session:
    """The DOL calls of one collector in one build: paced, counted against ``budget``, logged
    without the key. A 429 waits ``RATE_LIMIT_WAIT`` seconds and is retried once; a second 429
    stops the session (``stopped``). A 5xx or network failure is retried once (paced). Every
    attempt counts as a call."""

    def __init__(self, key: str, budget: int | None = None):
        self.key, self.budget = key, CALL_BUDGET if budget is None else budget
        self.calls = 0
        self.statuses: list[int] = []
        self.log: list[dict] = []
        self.stopped: str | None = None
        self.waited = 0.0

    def left(self) -> int:
        return 0 if self.stopped else max(self.budget - self.calls, 0)

    def _once(self, agency: str, endpoint: str, params: dict, min_gap: float) -> tuple[int, bytes]:
        self.waited += pace(min_gap)
        self.calls += 1
        try:
            status, body = get(agency, endpoint, params, self.key, retries=0)
        except SourceError as err:   # already scrubbed
            status, body = 0, str(err).encode()
        finally:
            _last_call[0] = _clock()
        self.statuses.append(status)
        self.log.append({"url": public_url(agency, endpoint, params), "status": status, "bytes": len(body)})
        return status, body

    def request(self, agency: str, endpoint: str, params: dict) -> tuple[int | None, bytes]:
        """(status, body); status None when no call was left."""
        if self.left() <= 0:
            return None, b""
        status, body = self._once(agency, endpoint, params, MIN_GAP_SECONDS)
        if status == 429:
            if self.left() <= 0:
                self.stopped = "rate_limited (HTTP 429, no call left for the retry)"
                return status, body
            status, body = self._once(agency, endpoint, params, max(RATE_LIMIT_WAIT, MIN_GAP_SECONDS))
            if status == 429:
                self.stopped = "rate_limited (HTTP 429 twice)"
        elif status in (0, 500, 502, 503, 504) and self.left() > 0:
            status, body = self._once(agency, endpoint, params, MIN_GAP_SECONDS)
            if status == 429:
                self.stopped = "rate_limited (HTTP 429 on a retry)"
        return status, body

    def page(self, agency: str, endpoint: str, params: dict) -> tuple[int | None, list[dict] | None, int]:
        """One page; HTTP 413 halves ``limit`` (down to ``MIN_LIMIT``) and asks again.
        Returns (status, rows or None, the limit that was used)."""
        params = dict(params)
        while True:
            status, body = self.request(agency, endpoint, params)
            if status == 413 and int(params["limit"]) // 2 >= MIN_LIMIT and self.left() > 0:
                params["limit"] = int(params["limit"]) // 2
                continue
            return status, (rows_of(body) if status == 200 else None), int(params["limit"])

    def report(self) -> dict:
        return {"calls": self.calls, "budget": self.budget, "statuses": self.statuses,
                "seconds_waited": round(self.waited, 1), "stopped": self.stopped}


# ---------------------------------------------------------------- a query read by cursor

def query_params(spec: dict, offset: int, limit: int) -> dict:
    return {"limit": limit, "offset": offset, "sort_by": spec["sort_by"], "sort": "desc",
            "filter_object": filter_param(spec["field"], spec["operator"], spec["value"])}


def new_cursor(spec: dict) -> dict:
    return {"offset": 0, "done": False, "limit": spec["limit"], "oldest": None, "pages": 0}


def _oldest(rows, field: str, current):
    dates = [d for d in (iso_date(r.get(field)) for r in rows) if d]
    if not dates:
        return current
    return min([*dates, current]) if current else min(dates)


def read_page(session: Session, agency: str, endpoint: str, spec: dict, cursor: dict, offset: int, check,
              log: dict) -> list[dict] | None:
    """One page of a cursor query; None when it failed or the filter was not applied (both in
    ``log``). Remembers a limit lowered by 413 in the cursor."""
    status, rows, limit = session.page(agency, endpoint, query_params(spec, offset, cursor["limit"]))
    cursor["limit"] = limit
    if status is None:
        log["stop"] = "no_call_left"
        return None
    if rows is None:
        log["stop"] = f"http_{status}"
        return None
    if rows and not all(check(r) for r in rows):
        log["stop"] = "filter_not_applied"
        return None
    return rows


def head_pass(session: Session, agency: str, endpoint: str, spec: dict, cursor: dict, *, check, known,
              keep, max_pages: int) -> dict:
    """Pages from offset 0 until one holds a row stored before this build (``known``, checked
    before ``keep`` takes the page's rows), a short page, or ``max_pages``. Skipped while the
    backfill has not started (it starts at offset 0 itself)."""
    log = {"pages": 0, "rows": 0, "caught_up": False}
    if cursor["offset"] == 0 and not cursor["done"]:
        log["stop"] = "backfill_not_started"
        return log
    offset = 0
    while log["pages"] < max_pages:
        rows = read_page(session, agency, endpoint, spec, cursor, offset, check, log)
        if rows is None:
            return log
        hit = any(known(r) for r in rows)
        keep(rows)
        log["pages"] += 1
        log["rows"] += len(rows)
        if hit or len(rows) < cursor["limit"]:
            log["caught_up"] = True
            log["stop"] = "reached_known_rows" if hit else "short_page"
            return log
        offset += len(rows)
    log["stop"] = "page_cap (newest rows not all read)"
    return log


def backfill_step(session: Session, agency: str, endpoint: str, spec: dict, cursor: dict, *, check, keep,
                  log: dict) -> bool:
    """One page at the cursor; advances it. False when the page failed (``log['stop']``)."""
    rows = read_page(session, agency, endpoint, spec, cursor, cursor["offset"], check, log)
    if rows is None:
        return False
    keep(rows)
    log["pages"] = log.get("pages", 0) + 1
    log["rows"] = log.get("rows", 0) + len(rows)
    cursor["pages"] += 1
    cursor["offset"] += len(rows)
    cursor["oldest"] = _oldest(rows, spec["sort_by"], cursor["oldest"])
    if len(rows) < cursor["limit"]:
        cursor["done"] = True
        log["stop"] = "end_of_table"
    return True


# ---------------------------------------------------------------- the store kept across builds

ENV_CACHE = "DILIGRAPH_CACHE"


def store_dir(source_id: str, tmp_dir: Path) -> Path:
    """``$DILIGRAPH_CACHE/<source_id>/`` (kept between builds), else ``<tmp_dir>/store``."""
    root = os.environ.get(ENV_CACHE, "").strip()
    return Path(root) / source_id if root else Path(tmp_dir) / "store"


def read_json(path: Path, default):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, type(default)) else default
    except (OSError, ValueError):
        return default


def read_jsonl(path: Path, key: str) -> dict:
    out: dict = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                    out[str(item[key])] = item
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return out


def write_atomic(path: Path, text_or_lines) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".partial")
    with open(tmp, "w", encoding="utf-8") as fh:
        if isinstance(text_or_lines, str):
            fh.write(text_or_lines)
        else:
            for item in text_or_lines:
                fh.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)
    return path


def compact(row: dict, columns=None) -> dict:
    """A row without null, empty and zero values (or only ``columns``), for the store."""
    out = {}
    for k, v in row.items():
        if columns is not None and k not in columns:
            continue
        if v is None or v == "" or (isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0):
            continue
        out[k] = v
    return out

# ---------------------------------------------------------------- values

_SPACES = re.compile(r"\s+")
_WORD = re.compile(r"[A-Z0-9]+")
_CAPACITY = re.compile(r"\b(?:INDIVIDUALLY|AS AN OFFICER|AS OFFICER|AS A DIRECTOR|AS AN OWNER|AS OWNER|"
                       r"AS A MEMBER|AS MANAGER|AS A MANAGER)\b")
_ESTATE = re.compile(r"\b(?:ESTATE OF|TRUSTEE|TRUSTEES|ET UX|ET VIR)\b")


def clean(value) -> str:
    if value is None:
        return ""
    return _SPACES.sub(" ", str(value)).strip()


def number(value) -> float | None:
    """A numeric column value (JSON number or numeric string) as float; None when absent."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("$", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def iso_date(value) -> str | None:
    """'2003-08-07T00:00:00' or '2003-08-07' -> '2003-08-07'; anything else None."""
    text = clean(value)
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$", text)
    if not m or text.startswith(("0000", "1900-01-01")):
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return None
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def zip5(value) -> str | None:
    digits = clean(value).replace("-", "")
    if not digits.isdigit() or set(digits) == {"0"}:
        return None
    if len(digits) == 5:
        return digits
    if len(digits) == 9:
        return digits[:5]
    return None


def state2(value) -> str | None:
    text = clean(value).upper()
    return text if re.fullmatch(r"[A-Z]{2}", text) else None


def _upper_ascii(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).upper()


def person_reason(name: str) -> str | None:
    """Why a party name is treated as a natural person (and skipped), or None.

    Conservative, for names in employer columns: ``match.person_reason`` (titles, "LAST,
    FIRST", initials, a common first name), plus personal-capacity and estate wording, plus a
    name shaped like a person's (2-3 alphabetic words before any d/b/a, no organisation word
    from ``match.ORG_MARKERS`` and no '&'). The part before a d/b/a is tested, so a sole
    proprietor written "JOHN SMITH D/B/A SMITH ROOFING" is skipped.
    """
    upper = _upper_ascii(name)
    plain = " ".join(_WORD.findall(upper.replace("'", "")))
    if not plain:
        return "empty_name"
    if _CAPACITY.search(plain):
        return "personal_capacity"
    reason = _match_person_reason(name)
    if reason:
        return reason
    base = _DBA.sub("", upper).strip()
    words = _WORD.findall(base.replace("'", ""))
    if not words:
        return "empty_name"
    if _ESTATE.search(" ".join(words)):
        return "estate_or_trustee"
    if any(w in ORG_MARKERS for w in words) or "&" in base:
        return None
    if 2 <= len(words) <= 3 and all(w.isalpha() for w in words):
        return "person_shaped_name"
    return None
