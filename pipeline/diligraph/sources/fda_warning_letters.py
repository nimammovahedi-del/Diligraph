"""FDA warning letters, from the static JSON behind FDA's warning letters table.

One `record` (record_type 'warning_letter') per letter, with the recipient as its one
`record_party` (role 'respondent') when the recipient is an organisation.

The source
    The page https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/
    compliance-actions-and-activities/warning-letters loads ``WARNING_LETTERS_URL``, one JSON
    array with one object per letter (sample of the first 700,000 bytes, 2026-11-28: 569
    letters issued 2017-2018, so the file appears ordered by posting, oldest first; the live
    file is larger). Fields used (Drupal views names, as in the file):
      ``path``                               site path of the letter page, e.g.
                                             /inspections-compliance-enforcement-and-criminal-
                                             investigations/warning-letters/<slug>
      ``field_company_name_warning_lette``   ``<a href="<path>">Company</a>`` (HTML-escaped)
      ``field_change_date_2``                the table's "Posted Date", MM/DD/YYYY
      ``field_letter_issue_datetime``        "Letter Issue Date", MM/DD/YYYY
      ``field_building``                     "Issuing Office" (the table's column reads it)
      ``field_detailed_description_2``       "Subject"
      ``field_letter_type``                  always "Warning Letter" in the sample
      ``field_recipient_state``              US state name (often empty)
      ``field_associated_for_closeout_le`` / ``field_associated_for_response_le``
                                             ``<a href=..><time datetime=..>MM/DD/YYYY</time></a>``
                                             when a close-out / response letter is posted
      ``term_node_tid``                      product topics (HTML-escaped), often empty

Field rules
    native_id      the last segment of ``path`` (the letter's slug, unique in the sample).
    title          the company name as FDA writes it (tags stripped, entities unescaped).
    summary        "FDA warning letter from <office>. Subject: <subject>." (source fields only).
    event_date     the letter issue date; unparsable -> NULL (``bad_dates``).
    status         NULL (the table carries no status word; close-out and response letters are
                   in extra_json).
    official_url   https://www.fda.gov + ``path``.
    amount_usd     NULL. agency "FDA".
    addr_state     ``field_recipient_state`` as a USPS code when it is a US state name.
    extra_json     posted_date, issuing_office, subject, letter_type, product_topics,
                   closeout_letter {url, date}, response_letter {url, date}, changed.

Natural persons
    Some letters are addressed to physicians, pharmacists or sole traders. The recipient's
    name is the title and is in the letter's URL, so a letter whose recipient does not pass
    ``_orgnames.org_reason`` (an organisation word is required; M.D., "(nmi)" and similar
    markers, first-name-led names without a legal form are refused) is not stored at all:
    it is counted in ``persons_skipped`` by reason and ``records_skipped``. In the sample
    90 of 569 letters (16%) are skipped this way: 10 with a personal marker, 13 addressed to
    a web address, 67 without a company word. Many of the 67 are businesses ("Everything
    Herbs", "Humaworm"); losing them is the price of never storing a person.

Scope: the whole file (no cap). From the sample's ~1.2 KB per letter, a file of some ten to
thirty thousand letters is 10-40 MB; it is streamed (``_orgnames.ArrayReader``), never read
whole. A file that does not end with ']' (cut download) is loaded but withdraws nothing.
"""
from __future__ import annotations

import html
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..normalize import name_key
from . import _orgnames, _records

SOURCE_ID = "fda_warning_letters"
AGENCY = "FDA"
BASE = "https://www.fda.gov"
WARNING_LETTERS_URL = f"{BASE}/files/api/datatables/static/warning-letters.json"
PAGE_URL = (f"{BASE}/inspections-compliance-enforcement-and-criminal-investigations/"
            "compliance-actions-and-activities/warning-letters")
COMMIT_EVERY = 2000

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "FDA warning letters",
    "publisher": "U.S. Food and Drug Administration",
    "home_url": PAGE_URL,
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "weekly",
    "coverage_note": ("Warning letters FDA has posted in its warning letters table, one row per letter, with "
                      "the company the letter is addressed to."),
    "known_gaps": ("Letters addressed to individuals, and to businesses whose name carries no company word, "
                   "are not loaded. FDA posts letters some time after issuing them and may redact them. A "
                   "warning letter is FDA's notice of observed violations; close-out letters are listed where "
                   "FDA posted one."),
}

_TAGS = re.compile(r"<[^>]+>")
_HREF = re.compile(r'href="([^"]+)"')
_SPACES = re.compile(r"\s+")


def fetch(tmp_dir) -> dict[str, Path]:
    dest = Path(tmp_dir) / "warning-letters.json"
    http.download(WARNING_LETTERS_URL, dest, timeout=300, headers={"Accept": "application/json"})
    return {"letters": dest}


# ---------------------------------------------------------------- values

def text(value) -> str:
    """Tags stripped, entities unescaped, spaces collapsed."""
    if not isinstance(value, str):
        return ""
    return _SPACES.sub(" ", html.unescape(_TAGS.sub(" ", value))).strip()


def us_date(value) -> str | None:
    """'01/06/2017' -> '2017-01-06'; anything else -> None."""
    value = text(value)
    try:
        return datetime.strptime(value, "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def linked_letter(value) -> dict | None:
    """{url, date} from a close-out / response letter cell, or None when empty."""
    if not isinstance(value, str) or not value.strip():
        return None
    m = _HREF.search(value)
    url = urljoin(BASE + "/", html.unescape(m.group(1))) if m else None
    return {"url": url, "date": us_date(text(value))} if url or text(value) else None


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


# ---------------------------------------------------------------- one letter

def build_row(item: dict, stats: dict) -> tuple[dict, list[dict]] | None:
    path = item.get("path") if isinstance(item.get("path"), str) else ""
    path = path.strip()
    if not path.startswith("/"):
        _bump(stats["records_skipped"], "no_path")
        return None
    slug = path.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        _bump(stats["records_skipped"], "no_path")
        return None
    company = text(item.get("field_company_name_warning_lette"))
    if not company:
        _bump(stats["records_skipped"], "no_company_name")
        return None
    reason = _orgnames.org_reason(company)
    if reason:
        _bump(stats["persons_skipped"], reason)
        _bump(stats["records_skipped"], "recipient_not_an_organisation")
        return None

    issued = us_date(item.get("field_letter_issue_datetime"))
    if issued is None:
        stats["bad_dates"] += 1
    posted = us_date(item.get("field_change_date_2"))
    office = text(item.get("field_building")) or text(item.get("field_issuing_office_loc_name"))
    subject = text(item.get("field_detailed_description_2"))
    letter_type = text(item.get("field_letter_type")) or "Warning Letter"
    _bump(stats["letter_types"], letter_type)
    state_raw = text(item.get("field_recipient_state"))
    state = _orgnames.state_code(state_raw)
    if state_raw and not state:
        _bump(stats["state_unmapped"], state_raw)

    parts = [f"FDA {letter_type.lower()}" + (f" from {office}." if office else ".")]
    if subject:
        parts.append(f"Subject: {subject}.")
    closeout = linked_letter(item.get("field_associated_for_closeout_le"))
    response = linked_letter(item.get("field_associated_for_response_le"))
    if closeout:
        stats["with_closeout_letter"] += 1
    extra = {"posted_date": posted, "issuing_office": office, "subject": subject, "letter_type": letter_type,
             "product_topics": text(item.get("term_node_tid")) or text(item.get("topics-product")),
             "recipient_state_as_written": state_raw if state_raw and not state else None,
             "closeout_letter": closeout, "response_letter": response,
             "changed": text(item.get("changed"))}
    record = {
        "record_id": f"{SOURCE_ID}:{slug}",
        "native_id": slug,
        "record_type": "warning_letter",
        "agency": AGENCY,
        "title": company,
        "summary": " ".join(parts),
        "event_date": issued,
        "resolved_date": None,
        "status": None,
        "amount_usd": None,
        "amount_kind": None,
        "name_as_written": company,
        "addr_state": state,
        "addr_city": None,
        "addr_postal": None,
        "official_url": BASE + path,
        "extra_json": _records.compact_json(extra),
    }
    party = {"role": "respondent", "name": company, "norm": name_key(company), "state": state}
    return record, [party]


# ---------------------------------------------------------------- load

def _now() -> str:
    return _records.now()


def _new_stats() -> dict:
    stats = _records.new_stats()
    stats.update({"items_read": 0, "records_loaded": 0, "records_skipped": {}, "persons_skipped": {},
                  "parties_stored": 0, "bad_dates": 0, "not_objects": 0, "duplicate_ids": 0,
                  "letter_types": {}, "state_unmapped": {}, "with_closeout_letter": 0,
                  "file_complete": None})
    return stats


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    """Load letters from paths["letters"]. ``limit`` caps the items read (and turns off
    withdrawal). Returns stats."""
    path = Path(paths["letters"])
    when = _now()
    stats = _new_stats()
    reader = _orgnames.ArrayReader(path)
    try:
        _records.upsert_source(con, SOURCE)
        capture_id = _records.capture(con, SOURCE_ID, WARNING_LETTERS_URL, path, when)
        live_before = _records.live_count(con, SOURCE_ID)
        seen: set[str] = set()
        stopped = False
        for item in reader:
            if limit is not None and stats["items_read"] >= limit:
                stopped = True
                break
            stats["items_read"] += 1
            if not isinstance(item, dict):
                stats["not_objects"] += 1
                continue
            built = build_row(item, stats)
            if built is None:
                continue
            record, parties = built
            if record["native_id"] in seen:
                stats["duplicate_ids"] += 1
                continue
            seen.add(record["native_id"])
            _records.write(con, SOURCE_ID, record, parties, capture_id, when, stats)
            stats["records_loaded"] += 1
            stats["parties_stored"] += len(parties)
            if stats["records_loaded"] % COMMIT_EVERY == 0:
                con.commit()
        stats["file_complete"] = reader.complete if not stopped else None
        if limit is None and reader.complete:
            _records.withdraw_missing(con, SOURCE_ID, seen, when, stats, live_before)
        elif limit is None:
            stats["withdrawal_skipped"] = (f"file ended before its closing bracket ({reader.tail_chars} characters "
                                           "left unparsed); nothing withdrawn")
        _records.finish(con, SOURCE_ID, when, stats)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    stats["capture_id"] = capture_id
    stats["state_unmapped"] = dict(Counter(stats["state_unmapped"]).most_common(40))
    return stats
