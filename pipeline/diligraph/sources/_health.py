"""Helpers shared by the health and safety collectors (cms_nursing_penalties,
openfda_enforcement, hhs_oig_enforcement, nhtsa_recalls).

``registrant_reason``  person test for names that a source lists because the party is a
    registered or certified institution (a Medicare-certified nursing home, a vehicle
    manufacturer that filed a Part 573 report). Such names often carry no company word
    ("MERRY WOOD LODGE", "ASTON MARTIN"), so the organisation-word test of ``_orgnames`` would
    drop most of them. A name is still skipped when ``_orgnames.org_reason`` finds a personal
    marker, an estate or a web address, or ``match.person_reason`` says it looks like a person
    (title, "LAST, FIRST", initials, a common first name).
``split_names``  cuts a list of names as written ("A, LLC and B, Inc.", "X, Y, and Z") into
    names, keeping legal forms ("..., LLC", "..., Inc. d.b.a. ...") and personal suffixes
    ("..., MD") with the name before them.
``iter_json_results``  streams the objects of the top-level "results" array of a JSON file
    object (openFDA bulk files), never reading the file whole.
``header_map``  maps CSV header cells to field keys by comparing normalised text.
"""
from __future__ import annotations

import json
import re

from ..match import person_reason
from . import _orgnames

_SPACES = re.compile(r"\s+")


def clean(text) -> str:
    return _SPACES.sub(" ", str(text or "")).strip()


_DOTTED_FORMS = frozenset("LP LLP LLC NV BV SA AG PC PA NA SE SPA SRL PLC".split())


def registrant_reason(name: str) -> str | None:
    """None when a registered institution's name is kept, else why it is skipped."""
    if not _orgnames._WORD.search(_orgnames.upper_ascii(name)):
        return "empty_name"
    # dotted legal forms count as one word: "KZRV, L.P." -> "KZRV, LP", "Van Hool N.V." -> "Van Hool NV"
    name = re.sub(r"\b((?:[A-Za-z]\.){2,})(?=\s|,|$)",
                  lambda m: m.group(1).replace(".", "") if len(m.group(1)) <= 6 and
                  m.group(1).replace(".", "").upper() in _DOTTED_FORMS else m.group(1), name)
    reason = _orgnames.org_reason(name)
    if reason in ("personal_marker", "estate_or_trustee", "website_name", "empty_name"):
        return reason
    if reason is None:
        return None
    if person_reason(name):
        return "person_like"
    return None


# ---------------------------------------------------------------- name lists

# Pieces that belong to the name before them when a list is cut at commas.
_TRAILING = re.compile(
    r"^(?:INC|INCORPORATED|LLC|L\.?L\.?C|LLP|L\.?L\.?P|LP|L\.?P|LTD|LIMITED|CORP|CORPORATION|CO|COMPANY|PLLC|"
    r"P\.?L\.?L\.?C|PC|P\.?C|PA|P\.?A|N\.?A|PLC|GMBH|AG|SA|S\.?A|NV|BV|MD|M\.?D|DO|D\.?O|DDS|D\.?D\.?S|DPM|"
    r"PHD|PH\.?D|RN|NP|PA-C|DC|D\.?C|JR|SR|II|III|IV|ESQ|U\.?S\.?A?)\b\.?", re.I)
_AND = re.compile(r"\s+and\s+", re.I)
_ALIAS = re.compile(r"^(?:d\.?\s?b\.?\s?a|a\.?k\.?a|f\.?k\.?a)\b", re.I)


def _comma_chunks(text: str) -> list[str]:
    """Cut at commas and semicolons, keeping a legal form or personal suffix with the name before it."""
    chunks: list[str] = []
    for part in re.split(r"[,;]\s+|;", text):
        part = part.strip()
        if not part:
            continue
        m = _TRAILING.match(part)
        if chunks and m and not part.lower().startswith("and "):
            rest = part[m.end():].strip()
            if not rest or _ALIAS.match(rest):
                chunks[-1] = f"{chunks[-1]}, {part}"
                continue
            if rest.lower().startswith("and "):
                chunks[-1] = f"{chunks[-1]}, {part[:m.end()].strip()}"
                part = rest
            else:
                chunks[-1] = f"{chunks[-1]}, {part}"
                continue
        chunks.append(re.sub(r"^and\s+", "", part, flags=re.I).strip())
    return [c for c in chunks if c]


def _core_words(piece: str) -> int:
    return len(_orgnames._WORD.findall(_orgnames.upper_ascii(piece.split(",")[0])))


def split_names(text: str) -> list[str]:
    """'Riverpark Operations, LLC and Avamere Group, LLC' -> ['Riverpark Operations, LLC',
    'Avamere Group, LLC']. Each comma chunk is then cut at ' and '; a one-word piece is
    joined to the piece after it ('Diagnostic and Medical Specialists of Greenwich'), and a
    last one-word piece (with only a legal form after it) to the piece before it ('Hot Springs
    Heart and Vascular, P.A.')."""
    out: list[str] = []
    for chunk in _comma_chunks(clean(text)):
        pieces = [p.strip() for p in _AND.split(chunk) if p.strip()]
        names: list[str] = []
        i = 0
        while i < len(pieces):
            piece = pieces[i]
            while i + 1 < len(pieces) and _core_words(piece) == 1:
                i += 1
                piece = f"{piece} and {pieces[i]}"
            if names and _core_words(piece) == 1 and i == len(pieces) - 1:
                names[-1] = f"{names[-1]} and {piece}"
            else:
                names.append(piece)
            i += 1
        out.extend(n.strip(" ,") for n in names)
    return [o for o in out if o]


# ---------------------------------------------------------------- streamed JSON

_RESULTS = re.compile(r'"results"\s*:\s*\[')


def iter_json_results(fh, chunk: int = 1 << 20):
    """Yield the objects of the first ``"results": [...]`` array in a text file object.
    Sets nothing; raises ValueError when no such array is found. A file cut mid-array ends
    the iteration quietly (the caller checks counts)."""
    dec = json.JSONDecoder()
    buf = ""
    eof = False

    def more() -> bool:
        nonlocal buf, eof
        if eof:
            return False
        block = fh.read(chunk)
        if not block:
            eof = True
            return False
        buf += block
        return True

    pos = -1
    while True:
        m = _RESULTS.search(buf)
        if m:
            pos = m.end()
            break
        keep = buf[-64:]
        if not more():
            raise ValueError("no \"results\" array found")
        if len(buf) > 4 * chunk:
            buf = keep + buf[-chunk:]
    buf = buf[pos:]
    pos = 0
    while True:
        while pos < len(buf) and (buf[pos].isspace() or buf[pos] == ","):
            pos += 1
        if pos >= len(buf):
            buf, pos = "", 0
            if more():
                continue
            return
        if buf[pos] == "]":
            return
        try:
            obj, end = dec.raw_decode(buf, pos)
        except ValueError:
            buf, pos = buf[pos:], 0
            if more():
                continue
            return
        pos = end
        if pos > chunk:
            buf, pos = buf[pos:], 0
        yield obj


# ---------------------------------------------------------------- CSV headers

def norm_header(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")


def header_map(header: list[str], fields: dict[str, str]) -> dict[str, int]:
    """{field key: column index} for the header cells that equal a field key or its
    description once normalised (lower case, non-alphanumerics as '_')."""
    wanted = {}
    for key, desc in fields.items():
        wanted.setdefault(norm_header(key), key)
        wanted.setdefault(norm_header(desc), key)
    out = {}
    for i, cell in enumerate(header):
        key = wanted.get(norm_header(cell.lstrip("﻿")))
        if key and key not in out:
            out[key] = i
    return out
