"""NRC escalated enforcement actions issued to reactor licensees (the NRC's letter pages).

Source: ``https://www.nrc.gov/documents-reports/document-collections/enforcement-documents/
significant-enforcement-actions/reactor-licensees`` (the index; sample fetched 2026-11-29)
links one page per letter, ``.../reactor-licensees/<a..z>``. The letter links are read from
the index at run time (``LETTERS`` when the index cannot be read).

What a letter page holds (letter B sampled: 6 plants, 52 actions since 1996): for each plant a
heading paragraph ``<p id="BeaverValley"><strong>Beaver Valley 1 & 2 - Docket Nos. 050-00334;
050-00412</strong></p>`` and a table with a header row ("NRC Action Number(s) and Facility
Name", "Action Type (Severity) & Civil Penalty (if any)", "Date Issued", "Description") and one
row per action:
    cell 1  one or more action numbers ("EA-12-254", "EA-00-045<br>EA-00-053",
            "EA-09-009; EA-09-203") and the facility name ("Browns Ferry Nuclear Plant, Unit 2"),
            sometimes with a note in parentheses ("(ORDER applies to multiple Exelon and AmerGen
            facilities)");
    cell 2  a link to the action's document (an ADAMS PDF ``/docs/ML.../ML....pdf`` or an NRC page
            ``.../reactor-licensees/ea99212``) whose text is the action type (NOV, NOVCP, ORDER,
            CPORDER), the severity in parentheses ("(SL III)", "(White)", "(Yellow & White)") and
            for some NOVCPs the proposed civil penalty (an order is written "(ORDER)" or "NOV and
            (ORDER)": a parenthesis holding an action type is read as the type, not a severity) ("$100,000", "$ 80,000 W/drawal of CP");
    cell 3  the date issued (MM/DD/YYYY); cell 4 a description in prose.
The rows name the plant, not the licensee company: the company appears only in the prose (and
not on every row). The materials licensees section is also published, but its letter pages
(``.../materials-licensees/escalated-enforcement-actions-issued-to-materials-licensees---<x>``)
were not sampled (the sample is the index page only, and materials licensees include
individual practitioners), so it is not loaded.

What is stored
    One `record` per action (record_type ``enforcement_action``, agency ``NRC``), keyed on its
    first action number; an action listed under several plants (one order to several sites)
    is one record with each plant as a party.
    - native_id: the first action number ("EA-12-254"); a row without one gets "row-<20 hex>"
      over (plant, date, action cell).
    - title: "<action numbers>: <action type> (<severity>), <plant>".
    - event_date: Date Issued. status NULL. summary NULL (the description is prose and can
      name people; it is not stored).
    - amount_usd: the civil penalty when the action cell states exactly one dollar figure and
      nothing else after the severity; amount_kind 'proposed civil penalty' for NOVCP,
      'civil penalty' otherwise. Any other text with a "$" (a withdrawal) -> NULL and
      ``extra_json.civil_penalty_text``.
    - official_url: the action's document link (made absolute against https://www.nrc.gov/),
      else the letter page with the plant's anchor (``official_url_kind`` 'document' /
      'list_page').
    - extra_json: action_numbers, action_type, severity, civil_penalty_text, plant_note,
      dockets (from the plant heading), letter.
Parties: each plant with role ``facility`` (the name as written in cell 1, without the note);
no company party, as the rows name none. A plant name is not a person; nothing from the
description is stored.

Fetch: the index, then each letter page (``PAGE_PAUSE`` seconds apart). A letter that answers
403/404 (or anything but 200) is recorded in the fetch log and skipped; the fetch fails when
every letter page fails. Withdrawal only after a run in which every letter page was read.
GUESS: the letter pages other than B are assumed to have B's layout (one index lists them all
under the same path).
"""
from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..normalize import name_key
from . import _notices, _records

SOURCE_ID = "nrc_enforcement"
AGENCY = "NRC"
BASE_URL = "https://www.nrc.gov/"
INDEX_URL = ("https://www.nrc.gov/documents-reports/document-collections/enforcement-documents/"
             "significant-enforcement-actions/reactor-licensees")
LETTERS = "abcdefghijklmnopqrstuvwxyz"
ACTION_TYPES = frozenset(("NOV", "NOVCP", "ORDER", "CPORDER"))
PAGE_PAUSE = 1.0

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "NRC escalated enforcement actions (reactor licensees)",
    "publisher": "US Nuclear Regulatory Commission",
    "home_url": INDEX_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Escalated enforcement actions the Nuclear Regulatory Commission has issued to reactor "
                      "licensees since 1996 (notices of violation, proposed civil penalties and orders), listed "
                      "by plant with the action type, severity, civil penalty and date."),
    "known_gaps": ("The NRC lists these actions by plant, not by licensee company, so they are shown under the "
                   "plant name and are not attributed to a company. Actions issued to materials licensees are not "
                   "loaded."),
}

_LETTER_LINK = re.compile(r'href="(/documents-reports/document-collections/enforcement-documents/'
                          r'significant-enforcement-actions/reactor-licensees/([a-z](?:-[a-z])?))"')
_CONTENT = re.compile(r'id="(?:main-content|block-nrc-uswds-content)"|<main\b', re.I)
_HEADING = re.compile(r'<p\s+id="([^"]*)"[^>]*>\s*<strong>(.*?)</strong>\s*</p>', re.S)
_TABLE = re.compile(r"<table\b.*?</table>", re.S)
_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S)
_HREF = re.compile(r'<a\s[^>]*href="([^"]+)"')
_BR = re.compile(r"<br\s*/?>", re.I)
_TAGS = re.compile(r"<[^>]+>")
_EA = re.compile(r"\bEA-\d{2}-\d{3,4}[A-Z]?\b")
_SEVERITY = re.compile(r"\(([^()]*)\)")
_MONEY = re.compile(r"^\$\s*(\d{1,3}(?:,\d{3})+|\d+)$")
_DOCKETS = re.compile(r"\s+-\s+Docket Nos?\.\s*(.*)$", re.I)


class FetchError(RuntimeError):
    pass


# ---------------------------------------------------------------- parsing

def letter_links(index_html: str) -> list[tuple[str, str]]:
    out: dict[str, str] = {}
    for href, letter in _LETTER_LINK.findall(index_html):
        out.setdefault(letter, urljoin(BASE_URL, href))
    return sorted(out.items())


def _lines(fragment: str) -> list[str]:
    return [t for t in (_notices.text(p) for p in _BR.split(fragment)) if t]


def parse_date(value: str) -> str | None:
    try:
        return datetime.strptime((value or "").strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def parse_action_cell(fragment: str) -> dict:
    """'NOVCP<br>(SL III)<br>$100,000' -> type, severity, amount (or penalty text)."""
    href = _HREF.search(fragment)
    text = _notices.text(_BR.sub(" ", fragment))
    sev = _SEVERITY.search(text)
    before = text[:sev.start()] if sev else text
    after = text[sev.end():] if sev else ""
    kind = before.strip()
    severity = sev.group(1).strip() if sev else None
    if severity and severity.upper() in ACTION_TYPES:      # "(ORDER)", "NOV and (ORDER)"
        kind, severity = f"{kind} {severity}".strip(), None
    money_text = after.strip()
    value = None
    if money_text:
        m = _MONEY.match(money_text)
        if m:
            value = float(m.group(1).replace(",", ""))
    return {"href": href.group(1).strip() if href else None, "action_type": kind or None,
            "severity": severity, "amount": value,
            "penalty_text": money_text if money_text and value is None else None, "text": text}


def parse_page(body: str) -> list[dict]:
    """The action rows of one letter page, each with its plant heading."""
    start = _CONTENT.search(body)
    body = body[start.start():] if start else body
    marks = [(m.start(), m.group(1), _notices.text(m.group(2))) for m in _HEADING.finditer(body)]
    rows = []
    for table in _TABLE.finditer(body):
        heading = None
        for pos, anchor, text in marks:
            if pos < table.start():
                heading = (anchor, text)
        plant_heading, dockets = None, []
        if heading:
            m = _DOCKETS.search(heading[1])
            plant_heading = heading[1][:m.start()].strip() if m else heading[1]
            dockets = [d.strip() for d in re.split(r"[;,]", m.group(1)) if d.strip()] if m else []
        for row in _ROW.findall(table.group(0)):
            cells = _CELL.findall(row)
            if len(cells) < 3:
                continue                         # the header row is <th>
            first = _lines(cells[0])
            numbers = [n for line in first for n in _EA.findall(line)]
            rest = [line for line in first if not _EA.fullmatch(line.strip(" ;,"))]
            rest = [_EA.sub("", line).strip(" ;,") for line in rest]
            facility = " ".join(x for x in rest if x)
            note = None
            m = re.search(r"\(([^()]*)\)\s*$", facility)
            if m:
                note = m.group(1).strip()
                facility = facility[:m.start()].strip()
            rows.append({"numbers": list(dict.fromkeys(numbers)), "facility": facility or plant_heading,
                         "note": note, "action": parse_action_cell(cells[1]),
                         "date_raw": _notices.text(cells[2]), "anchor": heading[0] if heading else None,
                         "plant_heading": plant_heading, "dockets": dockets})
    return rows


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    log = {"index": None, "failed": {}, "pages": 0, "no_rows": [], "complete": False}
    resp = http.fetch(INDEX_URL, timeout=60, headers={"Accept": "text/html"})
    letters = letter_links(resp.body.decode("utf-8", errors="replace")) if resp.status == 200 else []
    log["index"] = resp.status or "no answer"
    if not letters:
        letters = [(c, f"{INDEX_URL}/{c}") for c in LETTERS]
        log["letters_from"] = "LETTERS constant"
    paths: dict[str, Path] = {}
    for i, (letter, url) in enumerate(letters):
        time.sleep(PAGE_PAUSE)
        page = http.fetch(url, timeout=60, headers={"Accept": "text/html"})
        if page.status != 200:
            log["failed"][letter] = page.status or "no answer"
            continue
        if not parse_page(page.body.decode("utf-8", errors="replace")):
            log["no_rows"].append(letter)
        path = out / f"letter_{letter}.html"
        path.write_bytes(page.body)
        paths[f"letter_{letter}"] = path
        log["pages"] += 1
    if not paths:
        raise FetchError(f"NRC enforcement: every letter page failed ({log['failed']}; index {log['index']})")
    log["complete"] = not log["failed"]
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    paths["fetch_log"] = log_path
    return paths


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _native_id(row: dict) -> str:
    if row["numbers"]:
        return row["numbers"][0]
    return "row-" + _records.native_id(row["facility"] or "", row["date_raw"], row["action"]["text"])


def build(rows: list[dict], letter: str, url: str, stats: dict):
    """One record from the rows (one per plant) that share an action number."""
    first = rows[0]
    act = first["action"]
    event = parse_date(first["date_raw"])
    if event is None:
        stats["bad_dates"] += 1
    numbers = list(dict.fromkeys(n for r in rows for n in r["numbers"]))
    parties, seen = [], set()
    for r in rows:
        name = r["facility"]
        norm = name_key(name or "")
        if name and norm and norm not in seen:
            seen.add(norm)
            parties.append({"role": "facility", "name": name, "norm": norm})
    if not parties:
        stats["rows_without_facility"] += 1
    if act["href"]:
        official, kind = urljoin(BASE_URL, html.unescape(act["href"])), "document"
    else:
        official, kind = url + (f"#{first['anchor']}" if first["anchor"] else ""), "list_page"
        stats["official_url_list_page"] += 1
    amount = act["amount"]
    if amount is not None:
        stats["amounts_loaded"] += 1
    if act["penalty_text"]:
        stats["penalty_text_not_loaded"] += 1
    label = act["action_type"] or "Action"
    if act["severity"]:
        label += f" ({act['severity']})"
    plants = "; ".join(p["name"] for p in parties) or (first["plant_heading"] or "")
    title = (", ".join(numbers) + ": " if numbers else "") + label + (f", {plants}" if plants else "")
    extra = {"action_numbers": numbers, "action_type": act["action_type"], "severity": act["severity"],
             "civil_penalty_text": act["penalty_text"], "plant_note": first["note"],
             "dockets": list(dict.fromkeys(d for r in rows for d in r["dockets"])), "letter": letter,
             "official_url_kind": kind, "listed_under_plants": len(rows) if len(rows) > 1 else None}
    rec = _notices.record(record_type="enforcement_action", agency=AGENCY, title=title, event_date=event,
                          amount_usd=amount,
                          amount_kind=(("proposed civil penalty" if (act["action_type"] or "").upper() == "NOVCP"
                                        else "civil penalty") if amount is not None else None),
                          official_url=official, name_as_written=parties[0]["name"] if parties else None,
                          extra_json=extra)
    return rec, parties


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    stats = _notices.new_stats(pages_read=0, rows_read=0, rows_merged=0, rows_without_facility=0,
                               official_url_list_page=0, amounts_loaded=0, penalty_text_not_loaded=0)
    log = {}
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log = {}
    pages = sorted((k.split("_", 1)[1], Path(p)) for k, p in paths.items() if re.fullmatch(r"letter_[a-z-]+", k))
    if not pages:
        raise RuntimeError("NRC enforcement: no letter pages to load")
    stats["letters_failed"] = log.get("failed") or {}
    groups: dict[str, list] = {}
    for letter, path in pages:
        stats["pages_read"] += 1
        for row in parse_page(path.read_text(encoding="utf-8", errors="replace")):
            stats["rows_read"] += 1
            nid = _native_id(row)
            if nid in groups:
                stats["rows_merged"] += 1
                groups[nid][2].append(row)
            else:
                groups[nid] = (letter, f"{INDEX_URL}/{letter}", [row])

    def items():
        for nid, (letter, url, rows) in groups.items():
            rec, parties = build(rows, letter, url, stats)
            yield nid, rec, parties

    complete = bool(log.get("complete"))
    if not complete:
        stats["withdrawal_skipped"] = "not every letter page was read" if log else "no fetch log"
    return _notices.write_records(con, SOURCE, INDEX_URL, pages[0][1], items(), stats, limit=limit,
                                  withdraw=complete, when=_now())
