"""Shared helpers for the Labor Department API v4 collectors (dol_osha, dol_whd) and the
person test they share with sam_exclusions.

API (seen in samples fetched 2026-11-28 from GitHub Actions)
    ``https://apiprod.dol.gov/v4/get/<AGENCY>/<endpoint>/json?limit=..&offset=..&X-API-KEY=<key>``
    answers ``{"data": [ {column: value, ...}, ... ]}``. Confirmed: ``limit`` and ``offset``
    (``limit=5&offset=1000000`` on OSHA inspection worked). The endpoint is flaky: two plain
    first-page calls and one sorted call on OSHA inspection answered HTTP 502
    ``{"message": "Internal server error"}``.
    GUESSES (from DOL's API documentation, not seen working in a sample): ``filter_object``
    (a JSON object ``{"field", "operator", "value"}``, operators eq/gt/lt/in/like), and the
    largest ``limit`` the API accepts. Callers check each filtered page against the filter
    and fall back to plain paging when the filter is not applied.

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


def page_table(tmp_dir: Path, agency: str, endpoint: str, key: str, manifest: dict, paths: dict, *,
               page_size: int, filt: str | None, check, max_pages: int, plain_pages: int, prefix: str,
               max_failures: int = 3, deadline: float | None = None) -> str:
    """Page one table into ``<prefix>_NNNN.json`` files. Returns the mode that ran: 'filtered',
    or 'plain' when the filter was refused (4xx on the first page) or not applied (rows that
    fail ``check``); plain pages carry no filter. Failed pages are listed and skipped."""
    mode = "filtered" if filt else "plain"
    offset = page = failures = ok = 0
    statuses = []
    while page < (max_pages if mode == "filtered" else plain_pages):
        if deadline is not None and ok and time.monotonic() > deadline:
            manifest["notes"].append(f"{endpoint}: time budget spent after {ok} pages")
            break
        params = {"limit": page_size, "offset": offset}
        if mode == "filtered":
            params["filter_object"] = filt
        status, body = get(agency, endpoint, params, key)
        statuses.append(status)
        rows = rows_of(body) if status == 200 else None
        entry = {"url": public_url(agency, endpoint, params), "status": status, "mode": mode}
        manifest["pages"].append(entry)
        if rows is None:
            entry["failed"] = True
            if mode == "filtered" and ok == 0 and 400 <= status < 500:
                manifest["notes"].append(f"{endpoint}: filtered call refused (HTTP {status}); plain paging used")
                mode, offset, page, failures = "plain", 0, 0, 0
                continue
            failures += 1
            if failures >= max_failures:
                manifest["notes"].append(f"{endpoint}: stopped after {failures} failed pages in a row")
                break
            offset += page_size
            page += 1
            continue
        if mode == "filtered" and rows and not all(check(r) for r in rows):
            # The API ignored the filter, so the pages so far are plain pages at the same offsets.
            manifest["notes"].append(f"{endpoint}: filter_object not applied by the API (seen at offset {offset}); "
                                     "plain paging used")
            mode = entry["mode"] = "plain"
        failures = 0
        ok += 1
        name = f"{prefix}_{ok - 1:04d}.json"
        paths[name] = write_page(tmp_dir, name, body)
        entry.update({"file": name, "rows": len(rows)})
        if len(rows) < page_size:
            break
        offset += page_size
        page += 1
    if ok == 0:
        raise SourceError(f"{agency} {endpoint}: no page came back (HTTP statuses {statuses})")
    return mode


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
