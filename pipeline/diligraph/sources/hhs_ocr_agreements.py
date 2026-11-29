"""HHS Office for Civil Rights: HIPAA resolution agreements and civil money penalties, organisations only.

Source: ``https://www.hhs.gov/hipaa/for-professionals/compliance-enforcement/agreements/index.html``,
the OCR's list "Resolution Agreements and Civil Money Penalties". The hhs.gov page refused the
build runners on 2026-11-29 (HTTP 403 to every request shape), so ``fetch`` asks hhs.gov once and
then reads the Internet Archive's raw capture of the same page (``web.archive.org/web/2026id_/...``,
one request; the copy sampled on 2026-11-29 was captured 2026-10-23).

What the list is (from that capture, 167 items, 2008 to September 2026)
    One ``<li>`` per item inside the section headed "Resolution Agreements and Civil Money
    Penalties": ``<a href="...">headline</a> - Month D, YYYY`` (sometimes "–", sometimes with
    "(Publicly announced ...)" after the date). The link is the agreement PDF
    (``/sites/default/files/...pdf``), an hhs.gov agreement page, or the OCR press release. The
    list has no separate name, state, amount or status field: the covered entity is named in the
    headline only, and in many headlines not at all ("... Settles HIPAA Ransomware Investigation
    for $90,000", "... with Neurology Practice").

What is stored
    One `record` per item whose headline names an organisation (``covered_entity``): record_type
    ``civil_money_penalty`` when the headline speaks of a penalty / CMP, else
    ``resolution_agreement``; agency ``HHS-OCR``; title the headline as written; event_date the
    date after the link; official_url the item's own hhs.gov link (never the archive URL);
    amount_usd NULL (amounts are only in the headline prose); extra_json: link_kind (pdf, page,
    press_release), archive_url and capture_date when read from the archive.
    The name is taken from the headline by the patterns in ``_PATTERNS`` (``with X``, ``against
    X``, ``X Pays``, ``X Resolution Agreement``, ...). It is kept only when ``name_reason`` is
    None: the register organisation test (``_orgnames``) with health-care words added
    (``HEALTH_MARKERS``: CLINIC, HEALTHCARE, IMAGING, ...; a single word such as "Aetna" or
    "WellPoint" passes too: the OCR names a practitioner with first and last name),
    ``match.person_reason``, no
    personal title (Dr., ...) and not a bare description made only of generic words and state
    names ("Healthcare System", "a Behavioral Health Provider", "Arizona Hospital System").
    Government bodies are not stored. An item without a kept name is skipped and counted
    (``records_skipped``: no_name_in_headline, person, generic_description, government); an
    individual practitioner ("Dr. Linda L. Shen d/b/a Shen Smiles, P.C.") is never stored, and
    neither is the headline that names one. Role ``respondent``. No address.

native_id: 16 hex of sha256 over the link path (stable across captures).
Withdrawal: never from an archive copy (it may be older than the live list); after a live read
only, as ``_records``.
"""
from __future__ import annotations

import gzip
import hashlib
import html
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .. import http  # noqa: F401  (tests patch http through this name)
from ..match import person_reason
from . import _notices, _orgnames, _routes_a, _strictnames

SOURCE_ID = "hhs_ocr_agreements"
AGENCY = "HHS-OCR"
BASE_URL = "https://www.hhs.gov/"
LIST_URL = "https://www.hhs.gov/hipaa/for-professionals/compliance-enforcement/agreements/index.html"
ARCHIVE_URL = "https://web.archive.org/web/2026id_/" + LIST_URL
SECTION = "Resolution Agreements and Civil Money Penalties"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "HHS OCR HIPAA resolution agreements and civil money penalties",
    "publisher": "US Department of Health and Human Services, Office for Civil Rights",
    "home_url": LIST_URL,
    "licence": "US federal government work (public domain)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("HIPAA resolution agreements and civil money penalties that the HHS Office for Civil Rights "
                      "lists for covered entities and business associates since 2008, one row per agreement or "
                      "penalty, with the organisation named in its headline."),
    "known_gaps": ("The list names the organisation only in a headline, and many headlines name none (\"with a "
                   "Behavioral Health Provider\"): those items are not loaded. Names without a business or health-care "
                   "word are loaded only when they are one word (\"Aetna\"). Individual practitioners are never "
                   "loaded. Amounts are only in the headlines and are not loaded."),
}
ARCHIVE_GAP = " The list was read from the Internet Archive capture of {date} of the HHS page."

HEALTH_MARKERS = frozenset("""
HEALTHCARE CLINIC CLINICS CLINICAL IMAGING RADIOLOGY DENTAL DENTISTRY PHARMACY PHARMACIES REHABILITATION
LABORATORY LABORATORIES SURGERY SURGICAL GENETICS PHYSICIANS PLAN INSURER MRI ASC ORTHOPEDIC ORTHOPAEDIC MEDICINE
CARDIOLOGY DERMATOLOGY ONCOLOGY HOSPICE NURSING SUPPLIES DIAGNOSTICS VISION
""".split())
GENERIC = frozenset("""
A AN THE OF FOR AND IN HEALTH HEALTHCARE CARE SYSTEM SYSTEMS PROVIDER PROVIDERS PRACTICE PRACTICES HOSPITAL
HOSPITALS NETWORK CENTER CENTRE PUBLIC MENTAL BEHAVIORAL NEUROLOGY NURSING FACILITY FACILITIES DENTAL CLINIC
LAB LABORATORY CLINICAL MEDICAL RECORDS SERVICE SERVICES COMPANY PLAN INSURER BUSINESS ASSOCIATE CANCER
DIAGNOSTIC IMAGING CONTRACTOR PHYSICIANS GROUP ALLERGY AMBULANCE ORTHOPEDIC CITY COUNTY GOVERNMENT STATE
ENTITY PHYSICAL THERAPY SMALL LARGE CLEARINGHOUSE CLEARINGHOUSES COMMUNITY MULTIPLE UNSECURED PROTECTED
INFORMATION PATIENT PATIENTS
""".split())
_STATE_NAME_WORDS = frozenset(w for name in _orgnames.US_STATES for w in _strictnames.words(name))
_STATE_CODES = frozenset(_orgnames.US_STATES.values())
_PERSON_TITLE = re.compile(r"\b(?:Dr|Mr|Mrs|Ms|DDS|DMD|MD|M\.D|D\.D\.S|D\.M\.D)\b\.?")

_END = r"(?=\s+(?:for|over|regarding|concerning|following|in|to|after|under|on)\b|\s*[(–-]|$)"
_PATTERNS = [
    re.compile(r"\(“?HHS”?\)\s+and\s+(?P<n>.+?)\s*[–-]?\s*$"),
    re.compile(r"^Resolution Agreement with (?:the )?(?P<n>.+?)" + _END, re.I),
    re.compile(r"\bCivil Money Penalty issued to (?P<n>.+?)" + _END, re.I),
    re.compile(r"\brequiring (?P<n>.+?) to pay\b", re.I),
    re.compile(r"\b(?:Penalty|CMP)\s+(?:Against|on)\s+(?P<n>.+?)" + _END, re.I),
    re.compile(r"\b(?:Investigation|Case|Settles|Settlement|Agreement|Breach)\s+(?:of|with|against)\s+(?:the\s+)?"
               r"(?P<n>.+?)(?:\s+Breach)?" + _END, re.I),
    re.compile(r"^(?P<n>.+?)\s+(?:Pays|to Pay|Settles|Resolution Agreement|Settlement Agreement)\b", re.I),
    re.compile(r"\bSettles\s+(?P<n>[A-Z][\w’'.&-]*(?:\s+[A-Z][\w’'.&-]*)*)$"),     # "OCR Settles Optum Medical Care"
]
_SUBJECT = 6                     # index of the "X Pays / X Settles" pattern: its X must read like a name
_NOT_A_NAME = re.compile(r"^(?:HHS|OCR|The United States|U\.?S\.? Department)\b|^[^A-Za-z]", re.I)
_SMALL = frozenset("of and the at for & de la".split())
_TRAILING_STATE = re.compile(r",\s*([A-Z]{2})$")
_ITEM = re.compile(r"<li>\s*<a\s[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>(.*?)</li>", re.S)
_DATE = re.compile(r"((?:January|February|March|April|May|June|July|August|September|October|November|"
                   r"December)\s*\d{1,2},?\s+\d{4})")
_PENALTY = re.compile(r"\b(?:penalt(?:y|ies)|CMP|civil money|civil monetary)\b", re.I)
_CAPTURE = re.compile(r"/web/(\d{14})")


class FetchError(RuntimeError):
    pass


# ---------------------------------------------------------------- parsing

def decode(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":           # the archive serves the original bytes, gzip included
        body = gzip.decompress(body)
    return body.decode("utf-8", errors="replace")


def parse_list(body: str) -> list[dict]:
    start = body.find(SECTION)
    if start < 0:
        return []
    end = body.find("</section>", start)
    part = body[start:end if end > 0 else None]
    items = []
    for href, headline, tail in _ITEM.findall(part):
        title = _notices.text(headline)
        m = _DATE.search(_notices.text(tail))
        items.append({"href": html.unescape(href.strip()), "title": title, "date": m.group(1) if m else None})
    return items


def parse_date(value: str | None) -> str | None:
    if not value:
        return None
    value = re.sub(r"([A-Za-z])(\d)", r"\1 \2", value.replace(",", ", ")).replace(",  ", ", ")
    value = " ".join(value.replace(",", "").split())
    try:
        return datetime.strptime(value, "%B %d %Y").date().isoformat()
    except ValueError:
        return None


def headline_name(title: str) -> str | None:
    """The organisation named in a headline (not yet screened), or None."""
    for i, pattern in enumerate(_PATTERNS):
        m = pattern.search(title)
        if not m:
            continue
        name = m.group("n").strip(" ,;:’'")
        if name.endswith(".") and len(name.rstrip(".").split()[-1].replace(".", "")) > 4:
            name = name.rstrip(".")                                # a sentence stop, not "Inc." or "P.C."
        if _NOT_A_NAME.search(name):
            continue                                               # "HHS Office for Civil Rights Settles ..."
        if i == _SUBJECT and not all(w[:1].isupper() or w.lower() in _SMALL or not w[:1].isalpha()
                                     for w in name.split()):
            continue                                               # "Judge rules in favor of OCR and ..."
        name = re.sub(r"\s+\([A-Z]{2,}\)$", "", name)              # "... Center (UMMC)"
        st = _TRAILING_STATE.search(name)
        if st and st.group(1) in _STATE_CODES:
            name = name[:st.start()]                               # "Cignet Health of Prince George's County, MD"
        parts = [p.strip() for p in name.split(",")]
        if len(parts) > 1 and generic(parts[0]):                   # "Health Care Clearinghouse, Inmediata ..."
            name = ", ".join(p for p in parts[1:] if p)
        return name or None
    return None


def generic(name: str) -> bool:
    """True for a bare description: generic words and state names only ("Arizona Hospital System"),
    after at most one leading two-letter state code written without dots ("NJ Nursing Facility")."""
    ws = _strictnames.words(name)
    first = name.split()[0] if name.split() else ""
    if ws and re.fullmatch(r"[A-Z]{2}", first) and first in _STATE_CODES:
        ws = ws[1:]
    return all(w in GENERIC or w in _STATE_NAME_WORDS or w.isdigit() for w in ws)


def single_word(name: str) -> bool:
    """One word of three or more letters ("Aetna", "WellPoint", "BCBST"): a brand or an abbreviation,
    never a person's full name, which the OCR writes with first and last name."""
    return len(name.split()) == 1 and sum(c.isalpha() for c in name) >= 3


def name_reason(name: str | None) -> str | None:
    """None when ``name`` is kept as an organisation, else the reason it is not."""
    if not name:
        return "no_name_in_headline"
    if re.match(r"(?i)^(?:a|an)\s", name) or generic(name):
        return "generic_description"
    if _PERSON_TITLE.search(name):
        return "person"
    if _strictnames.org_reason(name) == "government":
        return "government"
    reason = _orgnames.org_reason(name)
    ws = _strictnames.words(name)
    if reason == "no_organisation_word" and (any(w in HEALTH_MARKERS for w in ws) or single_word(name)):
        reason = None
    if reason:
        return "person" if reason in ("personal_marker", "first_name_without_legal_form") else reason
    if person_reason(name):
        return "person"
    return None


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    log: dict = {"attempts": []}
    resp, shape = _routes_a.get(LIST_URL, shapes=("browserish",), timeout=60)
    log["attempts"].append({"url": LIST_URL, "shape": shape, "status": resp.status})
    if resp.status == 200 and parse_list(decode(resp.body)):
        log.update({"from": "live", "url": LIST_URL})
    else:
        resp = http.fetch(ARCHIVE_URL, timeout=90, retries=1)
        log["attempts"].append({"url": ARCHIVE_URL, "status": resp.status})
        if resp.status != 200 or not parse_list(decode(resp.body)):
            raise FetchError("HHS OCR resolution agreements: neither hhs.gov nor the archive copy answered with "
                             "the list: " + "; ".join(f"HTTP {a['status'] or 'no answer'}" for a in log["attempts"]))
        cap = _CAPTURE.search(resp.url or "")
        log.update({"from": "archive", "url": LIST_URL, "archive_url": resp.url,
                    "capture": cap.group(1) if cap else None})
    page = out / "agreements.html"
    page.write_bytes(resp.body)
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1), encoding="utf-8")
    return {"page": page, "fetch_log": log_path}


# ---------------------------------------------------------------- load

def _now() -> str:
    return _notices._records.now()


def link_kind(href: str) -> str:
    path = urlsplit(href).path
    if path.lower().endswith(".pdf"):
        return "pdf"
    if "/about/news/" in path:
        return "press_release"
    return "page"


def capture_date(stamp: str | None) -> str | None:
    if not stamp or len(stamp) < 8:
        return None
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"


def build(item: dict, log: dict, stats: dict):
    name = headline_name(item["title"])
    reason = name_reason(name)
    if reason:
        _notices.bump(stats["records_skipped"], reason)
        if reason == "person":
            stats["persons_skipped"] += 1
        elif reason == "government":
            stats["government_skipped"] += 1
        return None
    official = urljoin(BASE_URL, item["href"])
    if urlsplit(official).netloc not in ("www.hhs.gov", "hhs.gov"):
        _notices.bump(stats["records_skipped"], "link_not_hhs")
        return None
    event = parse_date(item["date"])
    if event is None:
        stats["bad_dates"] += 1
    archived = log.get("from") == "archive"
    extra = {"link_kind": link_kind(official), "name_from": "headline",
             "archive_url": log.get("archive_url") if archived else None,
             "capture_date": capture_date(log.get("capture")) if archived else None}
    rtype = "civil_money_penalty" if _PENALTY.search(item["title"]) else "resolution_agreement"
    party = {"role": "respondent", "name": name, "norm": _notices.name_key(name)}
    rec = _notices.record(record_type=rtype, agency=AGENCY, title=item["title"], event_date=event,
                          official_url=official, name_as_written=name, extra_json=extra)
    nid = hashlib.sha256(urlsplit(official).path.encode()).hexdigest()[:16]
    return nid, rec, [party]


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    stats = _notices.new_stats()
    log = {}
    if paths.get("fetch_log"):
        try:
            log = json.loads(Path(paths["fetch_log"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log = {}
    page = Path(paths["page"])
    items = parse_list(decode(page.read_bytes()))
    if not items:
        raise RuntimeError("HHS OCR resolution agreements: the page holds no list item")
    stats["items_on_page"] = len(items)
    source = dict(SOURCE)
    archived = log.get("from") == "archive"
    if archived:
        source["known_gaps"] += ARCHIVE_GAP.format(date=capture_date(log.get("capture")) or "unknown date")
        stats["withdrawal_skipped"] = "read from an archive copy"
    stats["read_from"] = log.get("from") or "unknown"
    return _notices.write_records(con, source, LIST_URL, page, (build(i, log, stats) for i in items), stats,
                                  limit=limit, withdraw=(log.get("from") == "live"), when=_now())
