"""Shared helpers for the product-safety and sanctions collectors (fda_warning_letters,
cpsc_recalls, ofac_enforcement): a conservative organisation test, US state names to
USPS codes, and a streaming reader for files that hold one JSON array of objects.

Organisation test (``org_reason``): a name is stored only when it is clearly an
organisation. It returns None for an organisation, else the reason it is skipped:
    ``personal_marker``   a professional or personal-capacity marker: M.D., D.O., Ph.D.,
                          D.D.S., D.V.M., R.Ph., "(nmi)", "individually", "an individual",
                          "as an officer"; or a title/suffix token (MR, MRS, MS, DR, JR, SR,
                          II, III, IV, ESQ)
    ``website_name``      the name is a web address ("http://...", "www...", "shop.com")
    ``estate_or_trustee`` ESTATE OF, TRUSTEE(S), ET UX, ET VIR
    ``no_organisation_word`` the part before any d/b/a has no word from ``match.ORG_MARKERS``
                          or ``EXTRA_MARKERS`` (legal forms and business words), and no word
                          ending in a pinyin company word (``ORG_SUFFIXES``: GONGSI, SHANGHANG)
    ``first_name_without_legal_form`` 2-4 words, the first a common US first name
                          (``match.FIRST_NAMES``), and no legal-form word: a sole trader such
                          as "<first> <last> Farms"
    ``empty_name``
This loses companies written without any such word; it never stores a person on purpose.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from ..match import FIRST_NAMES, ORG_MARKERS
from ..normalize import LEGAL_FORMS, _DBA

# Business words and foreign legal forms seen in the FDA, CPSC and OFAC samples that
# ``match.ORG_MARKERS`` does not hold.
EXTRA_FORMS = frozenset("AB LTDA EHF PT KG OY SAS SDN BHD PVT KK MBH SRO SARL SAPI".split())
EXTRA_MARKERS = EXTRA_FORMS | frozenset("""
PHARMACY PHARMACIES PHARMA APOTHECARY LABORATORY LAB SEAFOOD SEAFOODS NUTRITION NUTRITIONALS
VAPOR VAPORS VAPE VAPES CIGARS TOBACCO TECHNOLOGY NETWORKS SECURITIES BROKERS ACADEMY AUTOMATION
LIGHTING CORPORATIVO COMERCIAL INDUSTRIA FABRICA EXPORT EXPORTS IMPORT IMPORTS IMPORTERS
""".split())
# Pinyin company words, often written run together ("...YOUXIANGONGSI", "...SHANGHANG").
ORG_SUFFIXES = ("GONGSI", "SHANGHANG")
LEGAL_WORDS = frozenset(LEGAL_FORMS) | EXTRA_FORMS | frozenset({"PLLC", "PC", "PA", "LTDA"})

_WORD = re.compile(r"[A-Z0-9]+")
_PERSONAL = re.compile(
    r"(?:\bM\.\s?D\b\.?|\bD\.\s?O\.|\bPH\.?\s?D\b|\bD\.\s?D\.\s?S\b|\bD\.\s?V\.\s?M\b|\bR\.\s?PH\b|,\s*MD\b|"
    r"\(NMI\)|\bINDIVIDUALLY\b|\bAN INDIVIDUAL\b|\bINDIVIDUALS\b|\bAS AN? OFFICER\b|\bAS OWNER\b)")
_WEBSITE = re.compile(r"^(?:HTTPS?://|WWW\.)|^\S+\.(?:COM|NET|ORG|BIZ|INFO|US|CO|CO\.UK|UK|CA|DEALS|STORE|SHOP)/?$")
_TITLES = frozenset("MR MRS MS MISS DR JR SR II III IV ESQ".split())
_ESTATE = re.compile(r"\b(?:ESTATE OF|TRUSTEE|TRUSTEES|ET UX|ET VIR)\b")


def upper_ascii(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).upper()


def org_reason(name: str) -> str | None:
    """None when ``name`` is clearly an organisation, else why it is skipped."""
    upper = upper_ascii(name)
    if not _WORD.search(upper):
        return "empty_name"
    if _PERSONAL.search(upper):
        return "personal_marker"
    if _WEBSITE.search(upper.strip()):
        return "website_name"
    base = _DBA.sub("", upper).strip() or upper       # the part before d/b/a, a/k/a ...
    words = _WORD.findall(base.replace("'", ""))
    if not words:
        return "empty_name"
    if any(w in _TITLES for w in words):
        return "personal_marker"
    if _ESTATE.search(" ".join(words)):
        return "estate_or_trustee"
    if not any(w in ORG_MARKERS or w in EXTRA_MARKERS or w.endswith(ORG_SUFFIXES) for w in words):
        return "no_organisation_word"
    if 2 <= len(words) <= 4 and words[0] in FIRST_NAMES and not any(w in LEGAL_WORDS for w in words):
        return "first_name_without_legal_form"
    return None


US_STATES = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR", "CALIFORNIA": "CA", "COLORADO": "CO",
    "CONNECTICUT": "CT", "DELAWARE": "DE", "DISTRICT OF COLUMBIA": "DC", "FLORIDA": "FL", "GEORGIA": "GA",
    "HAWAII": "HI", "IDAHO": "ID", "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS",
    "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD", "MASSACHUSETTS": "MA",
    "MICHIGAN": "MI", "MINNESOTA": "MN", "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT",
    "NEBRASKA": "NE", "NEVADA": "NV", "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM",
    "NEW YORK": "NY", "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK",
    "OREGON": "OR", "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC", "SOUTH DAKOTA": "SD",
    "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT", "VERMONT": "VT", "VIRGINIA": "VA", "WASHINGTON": "WA",
    "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY", "PUERTO RICO": "PR", "GUAM": "GU",
    "VIRGIN ISLANDS": "VI", "U.S. VIRGIN ISLANDS": "VI", "AMERICAN SAMOA": "AS",
    "NORTHERN MARIANA ISLANDS": "MP",
}


def state_code(name: str | None) -> str | None:
    """'New Jersey' -> 'NJ'; a two-letter code is kept; anything else -> None."""
    text = " ".join((name or "").split()).upper()
    if not text:
        return None
    if text in US_STATES:
        return US_STATES[text]
    if re.fullmatch(r"[A-Z]{2}", text) and text in US_STATES.values():
        return text
    return None


# ---------------------------------------------------------------- streaming JSON array

class ArrayReader:
    """Iterate the objects of a file holding one JSON array, reading ``chunk`` characters at a
    time (the file is never read whole). After iteration, ``complete`` says whether the
    closing ']' was reached; a file cut mid-record (a truncated download) ends with
    ``complete`` False and ``tail_chars`` the characters left unread."""

    def __init__(self, path, chunk: int = 1 << 20):
        self.path = Path(path)
        self.chunk = chunk
        self.complete = False
        self.tail_chars = 0
        self.items = 0

    def __iter__(self):
        dec = json.JSONDecoder()
        with open(self.path, encoding="utf-8-sig", errors="replace") as fh:
            buf = fh.read(self.chunk)
            eof = len(buf) < self.chunk
            pos = 0

            def more():
                nonlocal buf, pos, eof
                if eof:
                    return False
                block = fh.read(self.chunk)
                if len(block) < self.chunk:
                    eof = True
                buf = buf[pos:] + block
                pos = 0
                return bool(block)

            # opening bracket
            while True:
                while pos < len(buf) and buf[pos].isspace():
                    pos += 1
                if pos < len(buf) or not more():
                    break
            if pos >= len(buf) or buf[pos] != "[":
                raise ValueError(f"{self.path.name}: not a JSON array")
            pos += 1
            while True:
                while pos < len(buf) and (buf[pos].isspace() or buf[pos] == ","):
                    pos += 1
                if pos >= len(buf):
                    if more():
                        continue
                    break
                if buf[pos] == "]":
                    self.complete = True
                    return
                try:
                    obj, end = dec.raw_decode(buf, pos)
                except ValueError:
                    if more():
                        continue
                    break
                pos = end
                self.items += 1
                yield obj
            self.tail_chars = len(buf) - pos
