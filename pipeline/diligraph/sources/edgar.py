"""SEC EDGAR filer registry: one entity per organisation that files with the SEC.

Source card ``sec_edgar``. Public domain (U.S. government work).

File
----
``submissions.zip`` from the EDGAR bulk data (about 1.6 GB, 1.0M members, 5.8 GB unzipped).
Members ``CIK##########.json`` hold one filer each (identity, addresses, former names and
its most recent filings under ``filings.recent``). Members ``CIK##########-submissions-
NNN.json`` hold older filings of a filer that has too many for one file; they carry no
identity fields and are skipped without being decompressed.

Reading and memory
------------------
Members are read one at a time (one member decompressed, then ``json.loads``); the zip is
never read whole. ``zipfile.ZipFile`` is not used: it builds a ZipInfo object for each of
the 1M members on open (about 700 MB measured on a synthetic 1M-member zip). A small
reader (``_Zip``) walks the central directory record by record instead. In memory: one
member, one batch of rows, and a set of the CIK integers seen (duplicate detection). Rows are written in batches of ``BATCH`` filers and committed after each
batch, so a failure keeps every batch before it (a re-run converges, see below).

Scope: organisations only, never natural persons
-------------------------------------------------
Most filers are people: company insiders who file Forms 3/4/5, Form 144 and Schedules
13D/13G. EDGAR has no "person" flag (they are entityType ``other``, as are many trusts,
private funds and LLCs), so a filer is kept only on positive evidence that it is an
organisation. The rules, in the order used to name the rule that kept a filer:

Strong evidence (any one keeps the filer):
  ``entity_type_operating``   entityType is ``operating``
  ``entity_type_investment``  entityType is ``investment``
  ``issuer_form``             filings.recent holds a form only an issuer or registrant files
                              (``ISSUER_FORMS``: periodic reports, registration statements,
                              prospectuses, Form D, Reg A/CF, fund reports, proxy statements)
  ``ticker``                  at least one ticker
  ``sic``                     an SIC code (assigned by SEC to registrants)
  ``ein``                     an EIN that is 9 digits and not all zeros
  ``lei``                     a well-formed LEI
  ``category``                a filer category (accelerated filer status etc.)
  ``issuer_insider_flag``     insiderTransactionForIssuerExists = 1 (its insiders report on it)

Weak evidence (keeps the filer only if its filings are not ownership-only):
  ``org_name``                the name ends in a legal-form or institution word (``ORG_WORDS``)
  ``state_of_incorporation``  stateOfIncorporation is filled

"Ownership-only" means every form in filings.recent is an insider/beneficial-owner report
(``OWNER_FORMS``: 3, 4, 5, 144, 13D, 13G and their amendments), or filings.recent is empty
and insiderTransactionForOwnerExists = 1. So a filer whose only evidence is being an
insider owner is never kept, and neither is a family LLC or trust that only files Form 4.

Skip reasons: ``person_insider_owner`` (no evidence, and an insider-owner flag or owner
forms), ``weak_org_evidence_owner_forms_only`` (weak evidence only, ownership-only
filings: counted apart so the size of this group is visible), ``no_org_evidence``
(everything else). ``stats["kept_by_rule"]`` counts the first rule that fired per kept
filer, ``stats["kept_evidence"]`` every rule that fired, and ``stats["kept_type_only"]``
the filers kept on entityType alone. The rule reads ``filings.recent`` only; overflow
files (older filings) are not opened.

Mapping
-------
* Entity id ``stable_id("de", "cik", <10-digit CIK>)``. The CIK comes from the member's
  ``cik`` field (the member name is used when the field is missing).
* ``entity_kind``: operating -> company, investment -> fund, anything else -> unknown.
* ``jurisdiction``: ``US-XX`` when stateOfIncorporation is a US state or territory code.
  EDGAR's non-US codes (``E9``, ``X0``, ``A6``...) are not ISO 3166 codes and no
  conversion table is carried, so they leave jurisdiction NULL and are counted in
  ``stats["foreign_incorporation_codes"]``.
* ``hq_state/hq_city/hq_postal``: the business address (principal executive office). A US
  address gives the bare two-letter state, as gleif.py does; a non-US EDGAR code leaves
  hq_state NULL (city and postal code are still written). The mailing address has no
  column; whether it differs is counted only.
* ``sic`` -> entity.sic. ``status`` is ``active`` on insert and never changed here: EDGAR
  has no status field.
* Identifiers (source ``sec_edgar``): ``cik``; ``ein`` (digits only, 9 digits, not all
  zeros); ``ticker`` (each, as written); ``lei`` (when the field is filled and well formed;
  this is the join key to GLEIF entities later, nothing is merged here).
* Names: the current name as ``legal`` and each formerNames entry as ``former`` with its
  from/to dates (day precision). Former names with the same name key are merged into one
  row spanning the earliest from to the latest to.
* Not in the schema, so counted in stats only: fiscal year end, filer category, mailing
  address, the latest filing date and whether filings.recent holds a 10-K, 20-F or 40-F.

Idempotency
-----------
Entities are upserted and only rewritten when a column changed (``updated_at`` moves only
then). For each batch the filers' ``sec_edgar`` names and identifiers are staged in temp
tables; rows that are no longer in the file are deleted and new or changed rows upserted.
A re-load of the same file therefore changes nothing (``stats["changes"]`` is all zero),
and a renamed filer gets its new legal name, loses the old legal-name row, and gains the
former name. Entities whose filer is missing from a full run (or now out of scope) are
not deleted; they are counted in ``stats["entities_not_in_this_file"]``.
"""
from __future__ import annotations

import hashlib
import json
import re
import struct
import sys
import zlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .. import config, db, http, normalize

SOURCE_ID = "sec_edgar"
URL = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "SEC EDGAR filers (submissions bulk file)",
    "publisher": "U.S. Securities and Exchange Commission",
    "home_url": "https://www.sec.gov/search-filings/edgar-application-programming-interfaces",
    "licence": "Public domain (U.S. government work)",
    "access": "bulk",
    "refresh_cadence": "daily",
    "coverage_note": ("Organisations that file with the SEC: CIK, current and former names with dates, "
                      "EIN, tickers, LEI where given, SIC code, state of incorporation, business address."),
    "known_gaps": ("Natural persons (insiders and other individual filers) are left out on purpose. "
                   "Organisations that only report insider holdings are left out too. EDGAR has no status "
                   "field, so dissolved filers still read as active. Non-US incorporation codes are not "
                   "converted to ISO codes."),
}

BATCH = 5000

_FILER_MEMBER = re.compile(r"(?:^|/)CIK(\d{10})\.json$")
_OVERFLOW_MEMBER = re.compile(r"(?:^|/)CIK\d{10}-submissions-\d+\.json$")
_LEI = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")
_STATE_TAIL = re.compile(r"\s*/[A-Z]{2,3}/?\s*$")
_WORDS = re.compile(r"[A-Z0-9]+")

US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM "
    "NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR VI GU AS MP".split())

# Forms filed by an insider or beneficial owner about someone else's securities. A filer
# whose recent filings are all of these is treated as an owner, not an organisation.
OWNER_FORMS = frozenset({"3", "4", "5", "144", "SC 13D", "SC 13G", "SCHEDULE 13D", "SCHEDULE 13G"})

# Forms only an issuer or registrant files (base form, "/A" stripped). Deliberately left
# out because individuals can file them: 13F-HR/13F-NT (some individual managers), DFAN14A,
# PREC14A, DEFC14A (dissident holders), SC TO-T (bidders), MA-I, X-17A-5.
ISSUER_FORMS = frozenset({
    "10-K", "10-K405", "10-KSB", "10-KT", "10-Q", "10-QSB", "8-K", "20-F", "40-F", "6-K", "11-K", "ARS",
    "S-1", "S-3", "S-4", "S-8", "S-11", "F-1", "F-3", "F-4", "F-10", "SF-1", "SF-3", "10-12B", "10-12G",
    "424B1", "424B2", "424B3", "424B4", "424B5", "424B7", "FWP", "15-12B", "15-12G", "15-15D",
    "D", "1-A", "1-K", "1-SA", "1-U", "C", "C-U", "C-AR",
    "N-CSR", "N-CSRS", "N-CEN", "NPORT-P", "N-1A", "N-2", "485APOS", "485BPOS", "497", "497K",
    "N-MFP", "N-MFP2", "N-MFP3", "10-D", "ABS-15G", "ABS-EE", "SD", "DEF 14A", "PRE 14A", "DEF 14C",
})
ANNUAL_FORMS = frozenset({"10-K", "20-F", "40-F"})

# Last word of a name (EDGAR "/DE/" tail removed) that marks an organisation. Weak evidence.
ORG_WORDS = frozenset({
    "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LLC", "LC", "LLP", "LLLP", "LP",
    "LTD", "LIMITED", "PLC", "GMBH", "AG", "SA", "NV", "BV", "SE", "SARL", "SRL", "SPA", "PLLC",
    "FUND", "FUNDS", "TRUST", "PARTNERS", "PARTNERSHIP", "HOLDINGS", "GROUP", "BANK", "BANCORP",
    "FOUNDATION", "ASSOCIATION", "ASSOCIATES", "ADVISORS", "ADVISERS", "MANAGEMENT", "CAPITAL",
})

ENTITY_KINDS = {"operating": "company", "investment": "fund"}
STRONG_RULES = ("entity_type_operating", "entity_type_investment", "issuer_form", "ticker", "sic", "ein",
                "lei", "category", "issuer_insider_flag")
WEAK_RULES = ("org_name", "state_of_incorporation")


# ---------------------------------------------------------------- fetch

def fetch(tmp_dir) -> dict[str, Path]:
    """Download submissions.zip. SEC requires a declared contact: SEC_CONTACT_EMAIL must
    be set (config.user_agent raises before any request is made when it is not)."""
    config.user_agent(require_contact=True)
    dest = Path(tmp_dir) / "submissions.zip"
    http.download(URL, dest, timeout=300)
    return {"submissions": dest}


# ---------------------------------------------------------------- field helpers

def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _date(value) -> str | None:
    value = _text(value)
    if len(value) >= 10 and value[4] == "-" and value[7] == "-":
        return value[:10]
    return None


def _base_form(form: str) -> str:
    form = form.strip().upper()
    return form[:-2] if form.endswith("/A") else form


def _org_name(name: str) -> bool:
    words = _WORDS.findall(_STATE_TAIL.sub("", name.upper()).replace(".", ""))
    return bool(words) and words[-1] in ORG_WORDS


def _flag(value) -> bool:
    return value in (1, "1", True)


def classify(doc: dict, forms: list[str]) -> tuple[list[str], list[str], str | None]:
    """Return (strong rules fired, weak rules fired, skip reason or None).
    ``forms`` are base forms from filings.recent."""
    etype = _text(doc.get("entityType")).lower()
    strong = []
    if etype == "operating":
        strong.append("entity_type_operating")
    if etype == "investment":
        strong.append("entity_type_investment")
    if any(f in ISSUER_FORMS for f in forms):
        strong.append("issuer_form")
    if any(_text(t) for t in (doc.get("tickers") or [])):
        strong.append("ticker")
    if _text(doc.get("sic")):
        strong.append("sic")
    if _ein(doc.get("ein"))[0]:
        strong.append("ein")
    if _lei(doc.get("lei"))[0]:
        strong.append("lei")
    if _text(doc.get("category")):
        strong.append("category")
    if _flag(doc.get("insiderTransactionForIssuerExists")):
        strong.append("issuer_insider_flag")
    weak = []
    if _org_name(_text(doc.get("name"))):
        weak.append("org_name")
    if _text(doc.get("stateOfIncorporation")):
        weak.append("state_of_incorporation")
    if strong:
        return strong, weak, None
    owner_flag = _flag(doc.get("insiderTransactionForOwnerExists"))
    owner_only = all(f in OWNER_FORMS for f in forms) if forms else owner_flag
    if weak:
        return strong, weak, ("weak_org_evidence_owner_forms_only" if owner_only else None)
    if owner_flag or any(f in OWNER_FORMS for f in forms):
        return strong, weak, "person_insider_owner"
    return strong, weak, "no_org_evidence"


def _ein(value) -> tuple[str | None, str | None]:
    """(ein, problem). Digits only; 9 digits; not all zeros."""
    raw = _text(value)
    if not raw:
        return None, None
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) != 9 or len(digits) != len(raw.replace("-", "")):
        return None, "ein_malformed"
    if digits == "000000000":
        return None, "ein_all_zeros"
    return digits, None


def _lei(value) -> tuple[str | None, str | None]:
    raw = _text(value).upper()
    if not raw:
        return None, None
    if not _LEI.match(raw):
        return None, "lei_malformed"
    return raw, None


def _cik(doc: dict, member_cik: str) -> str | None:
    raw = _text(doc.get("cik")) or member_cik
    try:
        number = int(raw)
    except ValueError:
        return None
    if number <= 0 or number >= 10 ** 10:
        return None
    return f"{number:010d}"


def _address(doc: dict, kind: str) -> dict:
    return ((doc.get("addresses") or {}).get(kind)) or {}


# ---------------------------------------------------------------- one filer

def prepare(doc: dict, cik: str, stats: dict) -> dict | None:
    """Turn one filer document into rows, or None when it is skipped (reason counted)."""
    skipped, info = stats["skipped"], stats["fallbacks"]
    etype = _text(doc.get("entityType")).lower() or "(blank)"
    stats["entity_types_all"][etype] += 1

    recent = ((doc.get("filings") or {}).get("recent")) or {}
    raw_forms = [_text(f) for f in (recent.get("form") or [])]
    forms = [_base_form(f) for f in raw_forms if f]
    strong, weak, reason = classify(doc, forms)
    if reason:
        skipped[reason] += 1
        return None
    name = _text(doc.get("name"))
    if not name:
        skipped["no_name"] += 1
        return None

    for rule in strong + weak:
        stats["kept_evidence"][rule] += 1
    stats["kept_by_rule"][(strong or weak)[0]] += 1
    if strong in (["entity_type_operating"], ["entity_type_investment"]):
        stats["kept_type_only"] += 1
    stats["entity_types_kept"][etype] += 1

    entity_id = db.stable_id("de", "cik", cik)
    key = normalize.name_key(name)
    if not key:
        info["legal_name_empty_key"] += 1

    inc = _text(doc.get("stateOfIncorporation")).upper()
    jurisdiction = None
    if inc in US_STATES:
        jurisdiction = f"US-{inc}"
    elif inc:
        stats["foreign_incorporation_codes"][inc] += 1
    business = _address(doc, "business")
    mailing = _address(doc, "mailing")
    b_state = _text(business.get("stateOrCountry")).upper()
    hq_state = b_state if b_state in US_STATES else None
    if b_state and hq_state is None:
        info["hq_state_non_us_code"] += 1
    hq_city = _text(business.get("city")) or None
    hq_postal = _text(business.get("zipCode")) or None
    if not (hq_city or b_state):
        info["no_business_address"] += 1
    addr_keys = ("street1", "street2", "city", "stateOrCountry", "zipCode")
    if mailing and any(_text(mailing.get(k)) for k in addr_keys) and \
            [_text(mailing.get(k)) for k in addr_keys] != [_text(business.get(k)) for k in addr_keys]:
        stats["counts"]["mailing_differs_from_business"] += 1
    sic = _text(doc.get("sic")) or None
    kind = ENTITY_KINDS.get(etype, "unknown")

    idents = [("cik", cik, None, None)]
    ein, problem = _ein(doc.get("ein"))
    if problem:
        skipped[problem] += 1
    if ein:
        idents.append(("ein", ein, None, None))
        stats["counts"]["with_ein"] += 1
    lei, problem = _lei(doc.get("lei"))
    if problem:
        skipped[problem] += 1
    if lei:
        idents.append(("lei", lei, None, None))
        stats["counts"]["with_lei"] += 1
    tickers = []
    for t in doc.get("tickers") or []:
        t = _text(t).upper()
        if t and t not in tickers:
            tickers.append(t)
    if tickers:
        stats["counts"]["with_ticker"] += 1
    idents.extend(("ticker", t, None, None) for t in tickers)

    names: dict[tuple[str, str], list] = {}
    if key:
        names[(key, "legal")] = [name, None, None]
    former_count = 0
    for former in doc.get("formerNames") or []:
        if not isinstance(former, dict):
            continue
        text = _text(former.get("name"))
        if not text:
            continue
        fkey = normalize.name_key(text)
        if not fkey:
            skipped["name_empty_key"] += 1
            continue
        former_count += 1
        start, end = _date(former.get("from")), _date(former.get("to"))
        row = names.get((fkey, "former"))
        if row is None:
            names[(fkey, "former")] = [text, start, end]
        else:   # same key twice: one row spanning both periods, first spelling kept
            info["former_names_merged"] += 1
            row[1] = min(d for d in (row[1], start) if d) if (row[1] or start) else None
            row[2] = max(d for d in (row[2], end) if d) if (row[2] or end) else None
    if former_count:
        stats["counts"]["with_former_names"] += 1

    # ---- stats-only fields (no column in the schema)
    if _text(doc.get("fiscalYearEnd")):
        stats["counts"]["with_fiscal_year_end"] += 1
    for cat in _text(doc.get("category")).split("<br>"):
        if cat.strip():
            stats["categories_kept"][cat.strip()] += 1
    dates = [d for d in (_date(x) for x in (recent.get("filingDate") or [])) if d]
    if dates:
        stats["latest_filing_year"][max(dates)[:4]] += 1
    else:
        stats["counts"]["no_recent_filings"] += 1
    annual = sorted({f for f in forms if f in ANNUAL_FORMS})
    if annual:
        stats["counts"]["annual_report_in_recent"] += 1
        for f in annual:
            stats["annual_report_forms"][f] += 1
    if sic:
        stats["counts"]["with_sic"] += 1
    if jurisdiction:
        stats["counts"]["with_us_jurisdiction"] += 1

    return {
        "entity": (entity_id, name, key, kind, jurisdiction, hq_state, hq_city, hq_postal, sic),
        "idents": [(s, v, entity_id, f, t) for s, v, f, t in idents],
        "names": [(entity_id, text, k, kind_, start, end) for (k, kind_), (text, start, end) in names.items()],
    }


# ---------------------------------------------------------------- zip reading

class _Zip:
    """Minimal streaming zip reader. ``zipfile.ZipFile`` builds a ZipInfo object per member
    on open, about 700 MB for this file's 1M members; this reader walks the central
    directory record by record instead, so memory stays constant. Supports stored and
    deflated members and ZIP64 (which a 1M-member archive needs); checks each CRC."""

    _EOCD = struct.Struct("<IHHHHIIH")
    _EOCD64_LOC = struct.Struct("<IIQI")
    _EOCD64 = struct.Struct("<IQHHIIQQQQ")
    _CDIR = struct.Struct("<IHHHHHHIIIHHHHHII")
    _LOCAL = struct.Struct("<IHHHHHIIIHH")

    def __init__(self, path):
        self.path = Path(path)
        self.data = open(self.path, "rb")
        try:
            self._find_directory()
        except BaseException:
            self.data.close()
            raise

    def close(self) -> None:
        self.data.close()

    def _find_directory(self) -> None:
        f = self.data
        f.seek(0, 2)
        size = f.tell()
        tail_len = min(size, self._EOCD.size + 65535)
        f.seek(size - tail_len)
        tail = f.read(tail_len)
        pos = tail.rfind(b"PK\x05\x06")
        if pos < 0 or len(tail) - pos < self._EOCD.size:
            raise ValueError(f"{self.path.name} is not a zip file (no end of central directory)")
        _, disk, _, _, entries, cd_size, cd_offset, _ = self._EOCD.unpack_from(tail, pos)
        eocd_at = size - tail_len + pos
        end_of_cd = eocd_at
        if entries == 0xFFFF or cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
            loc_at = pos - self._EOCD64_LOC.size
            sig, _, eocd64_at, _ = self._EOCD64_LOC.unpack_from(tail, loc_at) if loc_at >= 0 else (0, 0, 0, 0)
            if sig != 0x07064B50:
                raise ValueError(f"{self.path.name}: ZIP64 locator missing")
            f.seek(eocd64_at)
            rec = self._EOCD64.unpack(f.read(self._EOCD64.size))
            if rec[0] != 0x06064B50:
                raise ValueError(f"{self.path.name}: ZIP64 end record missing")
            entries, cd_size, cd_offset = rec[7], rec[8], rec[9]
            end_of_cd = eocd64_at
        elif disk != 0:
            raise ValueError(f"{self.path.name}: multi-disk zips are not supported")
        # bytes prepended to the archive shift every offset (zipfile does the same)
        self.concat = end_of_cd - cd_size - cd_offset
        self.cd_start, self.entries = cd_offset + self.concat, entries

    def __iter__(self):
        """Yield (name, entry) per member in directory order; pass entry to read()."""
        with open(self.path, "rb", buffering=1 << 20) as f:
            f.seek(self.cd_start)
            for _ in range(self.entries):
                head = f.read(self._CDIR.size)
                if len(head) < self._CDIR.size:
                    raise ValueError(f"{self.path.name}: central directory truncated")
                (sig, _, _, flags, method, _, _, crc, csize, usize, nlen, elen, clen,
                 _, _, _, offset) = self._CDIR.unpack(head)
                if sig != 0x02014B50:
                    raise ValueError(f"{self.path.name}: bad central directory record")
                raw_name = f.read(nlen)
                extra = f.read(elen)
                if clen:
                    f.seek(clen, 1)
                if 0xFFFFFFFF in (usize, csize, offset):
                    usize, csize, offset = self._zip64(extra, usize, csize, offset)
                name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
                yield name, (offset + self.concat, csize, usize, method, flags, crc)

    @staticmethod
    def _zip64(extra: bytes, usize: int, csize: int, offset: int) -> tuple[int, int, int]:
        i = 0
        while i + 4 <= len(extra):
            tag, length = struct.unpack_from("<HH", extra, i)
            if tag == 0x0001:
                body, j = extra[i + 4:i + 4 + length], 0
                if usize == 0xFFFFFFFF:
                    usize, j = struct.unpack_from("<Q", body, j)[0], j + 8
                if csize == 0xFFFFFFFF:
                    csize, j = struct.unpack_from("<Q", body, j)[0], j + 8
                if offset == 0xFFFFFFFF:
                    offset = struct.unpack_from("<Q", body, j)[0]
                break
            i += 4 + length
        return usize, csize, offset

    def read(self, entry) -> bytes:
        offset, csize, usize, method, flags, crc = entry
        if flags & 0x1:
            raise _MemberError("member_encrypted")
        f = self.data
        f.seek(offset)
        head = f.read(self._LOCAL.size)
        if len(head) < self._LOCAL.size or self._LOCAL.unpack(head)[0] != 0x04034B50:
            raise _MemberError("member_bad_local_header")
        nlen, elen = self._LOCAL.unpack(head)[9:11]
        f.seek(nlen + elen, 1)
        raw = f.read(csize)
        if method == 8:
            try:
                body = zlib.decompress(raw, -15)
            except zlib.error:
                raise _MemberError("member_bad_deflate") from None
        elif method == 0:
            body = raw
        else:
            raise _MemberError(f"member_compression_{method}")
        if len(body) != usize or zlib.crc32(body) != crc:
            raise _MemberError("member_crc_mismatch")
        return body


class _MemberError(Exception):
    """A member that cannot be read; the message is the skip reason."""


# ---------------------------------------------------------------- writing

_ENTITY_COLS = ("legal_name", "name_norm", "entity_kind", "jurisdiction", "hq_state", "hq_city", "hq_postal", "sic")
_ENTITY_SQL = (
    "INSERT INTO entity (entity_id, legal_name, name_norm, entity_kind, jurisdiction, hq_state, hq_city, hq_postal,"
    " sic, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,'active',?,?)"
    " ON CONFLICT(entity_id) DO UPDATE SET "
    + ", ".join(f"{c}=excluded.{c}" for c in _ENTITY_COLS) + ", updated_at=excluded.updated_at WHERE "
    + " OR ".join(f"entity.{c} IS NOT excluded.{c}" for c in _ENTITY_COLS))

_TEMP_SQL = """
CREATE TEMP TABLE IF NOT EXISTS edgar_batch (entity_id TEXT PRIMARY KEY);
CREATE TEMP TABLE IF NOT EXISTS edgar_seen (entity_id TEXT PRIMARY KEY);
CREATE TEMP TABLE IF NOT EXISTS edgar_ident (scheme TEXT, value TEXT, entity_id TEXT, valid_from TEXT, valid_to TEXT);
CREATE TEMP TABLE IF NOT EXISTS edgar_name (entity_id TEXT, name TEXT, name_norm TEXT, name_kind TEXT,
                                            valid_from TEXT, valid_to TEXT);
DELETE FROM edgar_batch; DELETE FROM edgar_seen; DELETE FROM edgar_ident; DELETE FROM edgar_name;
"""

_FLUSH_SQL = {
    "identifiers_removed": f"""
        DELETE FROM entity_identifier WHERE source_id='{SOURCE_ID}'
          AND entity_id IN (SELECT entity_id FROM temp.edgar_batch)
          AND (scheme, value, entity_id) NOT IN (SELECT scheme, value, entity_id FROM temp.edgar_ident)""",
    "identifiers_written": f"""
        INSERT INTO entity_identifier (scheme, value, entity_id, source_id, valid_from, valid_to)
        SELECT scheme, value, entity_id, '{SOURCE_ID}', valid_from, valid_to FROM temp.edgar_ident WHERE true
        ON CONFLICT(scheme, value, entity_id) DO UPDATE SET source_id=excluded.source_id,
          valid_from=excluded.valid_from, valid_to=excluded.valid_to
        WHERE entity_identifier.source_id IS NOT excluded.source_id
           OR entity_identifier.valid_from IS NOT excluded.valid_from
           OR entity_identifier.valid_to IS NOT excluded.valid_to""",
    "names_removed": f"""
        DELETE FROM entity_name WHERE source_id='{SOURCE_ID}'
          AND entity_id IN (SELECT entity_id FROM temp.edgar_batch)
          AND (entity_id, name_norm, name_kind) NOT IN (SELECT entity_id, name_norm, name_kind FROM temp.edgar_name)""",
    "names_written": f"""
        INSERT INTO entity_name (entity_id, name, name_norm, name_kind, valid_from, valid_to, source_id)
        SELECT entity_id, name, name_norm, name_kind, valid_from, valid_to, '{SOURCE_ID}' FROM temp.edgar_name WHERE true
        ON CONFLICT(entity_id, name_norm, name_kind) DO UPDATE SET name=excluded.name,
          valid_from=excluded.valid_from, valid_to=excluded.valid_to, source_id=excluded.source_id
        WHERE entity_name.name IS NOT excluded.name OR entity_name.valid_from IS NOT excluded.valid_from
           OR entity_name.valid_to IS NOT excluded.valid_to OR entity_name.source_id IS NOT excluded.source_id""",
}


class _Writer:
    def __init__(self, con, now: str, stats: dict):
        self.con, self.now, self.stats = con, now, stats
        self.entities: list[tuple] = []
        self.idents: list[tuple] = []
        self.names: list[tuple] = []

    def add(self, prepared: dict) -> None:
        self.entities.append((*prepared["entity"], self.now, self.now))
        self.idents.extend(prepared["idents"])
        self.names.extend(prepared["names"])
        self.stats["entities"] += 1
        self.stats["identifiers"] += len(prepared["idents"])
        self.stats["names"] += len(prepared["names"])
        for row in prepared["idents"]:
            self.stats["identifiers_by_scheme"][row[0]] += 1
        for row in prepared["names"]:
            self.stats["names_by_kind"][row[3]] += 1
        if len(self.entities) >= BATCH:
            self.flush()

    def flush(self) -> None:
        if not self.entities:
            return
        con, changes = self.con, self.stats["changes"]
        ids = [(e[0],) for e in self.entities]
        changes["entities_written"] += con.executemany(_ENTITY_SQL, self.entities).rowcount
        con.executemany("INSERT INTO temp.edgar_batch (entity_id) VALUES (?)", ids)
        con.executemany("INSERT OR IGNORE INTO temp.edgar_seen (entity_id) VALUES (?)", ids)
        con.executemany("INSERT INTO temp.edgar_ident VALUES (?,?,?,?,?)", self.idents)
        con.executemany("INSERT INTO temp.edgar_name VALUES (?,?,?,?,?,?)", self.names)
        for label, sql in _FLUSH_SQL.items():
            changes[label] += max(con.execute(sql).rowcount, 0)
        con.execute("DELETE FROM temp.edgar_batch")
        con.execute("DELETE FROM temp.edgar_ident")
        con.execute("DELETE FROM temp.edgar_name")
        con.commit()
        self.entities, self.idents, self.names = [], [], []


# ---------------------------------------------------------------- load

def _upsert_source(con, now: str) -> None:
    cols = ("source_id", "name", "publisher", "home_url", "licence", "access", "refresh_cadence",
            "coverage_note", "known_gaps")
    con.execute(
        f"INSERT INTO source ({','.join(cols)}, last_fetched_at) VALUES ({','.join('?' * len(cols))},?) "
        "ON CONFLICT(source_id) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in cols[1:])
        + ", last_fetched_at=excluded.last_fetched_at",
        tuple(SOURCE[c] for c in cols) + (now,))


def _capture(con, path: Path, now: str) -> int:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    sha = digest.hexdigest()
    con.execute("INSERT OR IGNORE INTO capture (source_id, url, sha256, fetched_at, bytes) VALUES (?,?,?,?,?)",
                (SOURCE_ID, URL, sha, now, size))
    return con.execute("SELECT capture_id FROM capture WHERE url=? AND sha256=?", (URL, sha)).fetchone()[0]


def _new_stats() -> dict:
    return {
        "members": Counter(), "filers_read": 0, "entities": 0, "identifiers": 0, "names": 0,
        "entity_types_all": Counter(), "entity_types_kept": Counter(),
        "kept_by_rule": Counter(), "kept_evidence": Counter(), "kept_type_only": 0,
        "identifiers_by_scheme": Counter(), "names_by_kind": Counter(), "counts": Counter(),
        "categories_kept": Counter(), "latest_filing_year": Counter(), "annual_report_forms": Counter(),
        "foreign_incorporation_codes": Counter(), "changes": Counter(),
        "skipped": Counter(), "fallbacks": Counter(),
    }


def load(con, paths, *, limit=None) -> dict:
    """Load organisation filers from paths['submissions'] (the submissions.zip).
    ``limit`` caps the number of filer members (CIK##########.json) read."""
    path = Path(paths["submissions"])
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    stats = _new_stats()
    skipped = stats["skipped"]
    seen_ciks: set[int] = set()
    try:
        _upsert_source(con, now)
        capture_id = _capture(con, path, now)
        con.commit()
        con.executescript(_TEMP_SQL)
        writer = _Writer(con, now, stats)
        archive = _Zip(path)
        try:
            for name, entry in archive:
                if name.endswith("/"):
                    continue
                match = _FILER_MEMBER.search(name)
                if match is None:
                    if _OVERFLOW_MEMBER.search(name):
                        stats["members"]["overflow_skipped"] += 1
                    else:
                        stats["members"]["unexpected_skipped"] += 1
                    continue
                if limit is not None and stats["filers_read"] >= limit:
                    break
                stats["filers_read"] += 1
                stats["members"]["filer"] += 1
                member_cik = match.group(1)
                try:
                    doc = json.loads(archive.read(entry))
                except _MemberError as err:
                    skipped[str(err)] += 1
                    continue
                except (ValueError, UnicodeDecodeError):
                    skipped["bad_json"] += 1
                    continue
                if not isinstance(doc, dict):
                    skipped["bad_json"] += 1
                    continue
                cik = _cik(doc, member_cik)
                if cik is None:
                    skipped["bad_cik"] += 1
                    continue
                if cik != member_cik:
                    stats["fallbacks"]["cik_field_differs_from_member_name"] += 1
                if int(cik) in seen_ciks:
                    skipped["duplicate_cik"] += 1
                    continue
                seen_ciks.add(int(cik))
                prepared = prepare(doc, cik, stats)
                if prepared is not None:
                    writer.add(prepared)
        finally:
            archive.close()
        writer.flush()
        del seen_ciks

        if limit is None:
            stats["entities_not_in_this_file"] = con.execute(
                "SELECT count(*) FROM entity_identifier WHERE scheme='cik' AND source_id=? "
                "AND entity_id NOT IN (SELECT entity_id FROM temp.edgar_seen)", (SOURCE_ID,)).fetchone()[0]
        if any(stats["changes"].values()):
            con.execute("UPDATE source SET last_changed_at=? WHERE source_id=?", (now, SOURCE_ID))
        con.execute("DELETE FROM temp.edgar_seen")
        con.commit()
    except BaseException:
        con.rollback()
        raise

    out: dict = {"capture_id": capture_id}
    for k, v in stats.items():
        out[k] = dict(sorted(v.items())) if isinstance(v, Counter) else v
    for k in ("entities_written", "identifiers_written", "identifiers_removed", "names_written", "names_removed"):
        out["changes"].setdefault(k, 0)
    return out


if __name__ == "__main__":  # PYTHONPATH=pipeline python -m diligraph.sources.edgar DB submissions.zip [limit]
    import pprint

    connection = db.connect(sys.argv[1])
    pprint.pprint(load(connection, {"submissions": sys.argv[2]},
                       limit=int(sys.argv[3]) if len(sys.argv) > 3 else None))
