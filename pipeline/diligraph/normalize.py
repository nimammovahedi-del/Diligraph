"""Company-name normalisation used for matching.

The goal is that two spellings of the same legal name produce the same key, without
merging names that differ in a meaningful word. Matching on this key alone is never
enough for a published match: see the grade rules in db/schema.sql (record_match).
"""
from __future__ import annotations

import re
import unicodedata

# Legal-form words dropped from the END of a name only, so "Trust Company of America"
# keeps its meaning. Order does not matter; trailing forms are stripped repeatedly.
LEGAL_FORMS = {
    "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LLC", "LC", "LLP", "LP",
    "LTD", "LIMITED", "PLC", "NA", "SA", "AG", "NV", "BV", "GMBH", "SE", "SARL", "SRL", "SPA",
    "PLLC", "PC", "PA", "LLLP", "HOLDINGS", "HOLDING", "GROUP", "TRUST",
}
# Forms that describe a legal wrapper and are safe to drop; HOLDINGS/GROUP/TRUST are kept
# in the strict key and dropped only in the loose key.
LOOSE_ONLY = {"HOLDINGS", "HOLDING", "GROUP", "TRUST"}

ABBREVIATIONS = {
    "INTL": "INTERNATIONAL", "INTNL": "INTERNATIONAL", "NATL": "NATIONAL", "MFG": "MANUFACTURING",
    "MGMT": "MANAGEMENT", "SVCS": "SERVICES", "SVC": "SERVICE", "ASSOC": "ASSOCIATES",
    "ASSN": "ASSOCIATION", "BROS": "BROTHERS", "CTR": "CENTER", "DEPT": "DEPARTMENT",
    "DIST": "DISTRIBUTION", "ENTERPRISE": "ENTERPRISES", "FIN": "FINANCIAL", "HOSP": "HOSPITAL",
    "INDS": "INDUSTRIES", "IND": "INDUSTRIES", "LABS": "LABORATORIES", "PHARMA": "PHARMACEUTICALS",
    "SYS": "SYSTEMS", "TECH": "TECHNOLOGIES", "TECHNOLOGY": "TECHNOLOGIES", "TELECOM": "TELECOMMUNICATIONS",
    "US": "US", "USA": "US", "AMER": "AMERICA",
}

_DBA = re.compile(r"\b(?:D\s*/?\s*B\s*/?\s*A|DOING BUSINESS AS|A\s*/\s*K\s*/\s*A|F\s*/\s*K\s*/\s*A|T\s*/\s*A)\b.*$")
_PAREN = re.compile(r"\([^)]*\)")
_NON_ALNUM = re.compile(r"[^A-Z0-9 ]+")
_SPACES = re.compile(r"\s+")
_DOTTED = re.compile(r"\b(?:[A-Z]\.){2,}")          # U.S.A. -> USA, N.A. -> NA
_STATE_TAIL = re.compile(r"\s*/[A-Z]{2,3}/?\s*$")   # EDGAR style "ACME CORP /DE/"


def _ascii_upper(name: str) -> str:
    text = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.upper()


def _tokens(name: str) -> list[str]:
    text = _ascii_upper(name)
    text = _STATE_TAIL.sub("", text)
    text = _DBA.sub("", text)
    text = _PAREN.sub(" ", text)
    text = _DOTTED.sub(lambda m: m.group(0).replace(".", ""), text)
    text = text.replace("&", " AND ").replace("+", " AND ")
    text = text.replace("'", "")
    text = _NON_ALNUM.sub(" ", text)
    tokens = [ABBREVIATIONS.get(tok, tok) for tok in _SPACES.sub(" ", text).strip().split(" ") if tok]
    if tokens and tokens[0] == "THE":
        tokens = tokens[1:]
    return tokens


def _strip_tail(tokens: list[str], forms: set[str]) -> list[str]:
    out = list(tokens)
    while len(out) > 1 and out[-1] in forms:
        out.pop()
    # "X AND CO" -> "X"
    if len(out) > 1 and out[-1] == "AND":
        out.pop()
    return out


def name_key(name: str) -> str:
    """Strict key: legal wrapper removed, meaningful words kept.

    >>> name_key("Wells Fargo & Company")
    'WELLS FARGO'
    >>> name_key("The Boeing Co.")
    'BOEING'
    """
    return " ".join(_strip_tail(_tokens(name), LEGAL_FORMS - LOOSE_ONLY))


def loose_key(name: str) -> str:
    """Loose key: also drops HOLDINGS / GROUP / TRUST at the end. Used only to
    propose grade C candidates, never to publish a match on its own."""
    return " ".join(_strip_tail(_tokens(name), LEGAL_FORMS))


def trading_names(name: str) -> list[str]:
    """Names after 'd/b/a', 'a/k/a' or 'f/k/a' in a raw name, if any."""
    upper = _ascii_upper(name)
    parts = re.split(r"\b(?:D\s*/?\s*B\s*/?\s*A|DOING BUSINESS AS|A\s*/\s*K\s*/\s*A|F\s*/\s*K\s*/\s*A)\b", upper)
    return [name_key(p) for p in parts[1:] if name_key(p)]
