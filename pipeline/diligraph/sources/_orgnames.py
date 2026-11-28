"""Organisation-or-not test shared by the DOJ press release and SEC enforcement collectors.

Both sources name people far more often than companies, and neither marks which is which,
so a name is kept only when it passes ``org_reason`` (None means "keep"). The test is
stricter than ``aftermath.person_reason``: it needs a STRONG organisation word, a subset of
``match.ORG_MARKERS`` without the words that are also common surnames or place words
(PARK, MILLS, INN, STEEL, ...), plus a few securities-industry words that are not in
ORG_MARKERS (``EXTRA_STRONG``: ADVISORS, SECURITIES, FINANCIAL, ...). The short legal forms
that are also state codes or initials (CO, PA, PC, NA, SA, SE, AG, NV, BV, LC) count only as
the last word of the name, or anywhere when written with dots (S.A., N.V., B.V., N.A.). Then, in order:

    government          ``match.government_reason`` hits, or a word of ``GOV_WORDS`` (courts,
                        DOJ components, U.S. Attorney's offices, police) is in the name
    personal_capacity   "individually", "as an officer of", "in their capacities as",
                        "as administrator of", "deceased", "as receiver"
    estate_or_trustee   ESTATE OF, TRUSTEE(S), ET UX, ET VIR, a personal trust (REVOCABLE /
                        IRREVOCABLE / LIVING / FAMILY TRUST, "Trust dated ...")
    no_organisation_word  no strong word in the part before any d/b/a, a/k/a, f/k/a
    person_like         ``match.person_reason`` still calls it a person

A company written without such a word ("HB Wealth Advisors" passes, "Gotbit" alone would
not) is lost; a person is never kept.
"""
from __future__ import annotations

import re
import unicodedata

from ..match import ORG_MARKERS, government_reason, person_reason
from ..normalize import _DBA, LEGAL_FORMS

SHORT_FORMS = frozenset("CO PA PC NA SA SE AG NV BV LC".split())
STRONG_WORDS = frozenset("""
INC INCORPORATED CORP CORPORATION COMPANY LLC LLP LP LLLP LTD LIMITED PLC PLLC GMBH SARL SRL SPA
HOLDINGS HOLDING GROUP TRUST BANK BANCORP FUND FUNDS FOUNDATION UNIVERSITY COLLEGE INSTITUTE
ASSOCIATES ASSOCIATION ENTERPRISES ENTERPRISE INDUSTRIES SERVICES SYSTEMS SOLUTIONS TECHNOLOGIES
PRODUCTS MANAGEMENT PROPERTIES REALTY INVESTMENTS INVESTMENT CAPITAL VENTURES MANUFACTURING
CONSTRUCTION PARTNERS PARTNERSHIP LABORATORIES LABS PHARMACEUTICALS INTERNATIONAL INTL MFG SVCS
ASSN LOGISTICS DISTRIBUTORS CONTRACTORS TECHNOLOGIES COOPERATIVE
""".split()) & ORG_MARKERS | (LEGAL_FORMS - SHORT_FORMS) & ORG_MARKERS
EXTRA_STRONG = frozenset("ADVISORS ADVISERS ADVISORY SECURITIES FINANCIAL COMPANIES BROKERAGE EXCHANGE "
                         "CONSULTING".split())
GOV_WORDS = re.compile(r"\b(?:COURT|COURTS|ATTORNEY|ATTORNEYS|USAO|JUSTICE DEPARTMENT|DEPARTMENT OF JUSTICE|"
                       r"FBI|DEA|ATF|POLICE|SHERIFF|SHERIFFS|MARSHALS|FEDERAL RESERVE|FEDERAL BUREAU|"
                       r"DRUG ENFORCEMENT|HOMELAND SECURITY|INSPECTOR GENERAL|TASK FORCE|U S ATTORNEY|"
                       r"SECURITIES AND EXCHANGE COMMISSION|STATE OF|WORLD BANK)\b")
_CAPACITY = re.compile(r"\b(?:INDIVIDUALLY|AS AN OFFICER|AS OFFICER|AS A DIRECTOR|AS AN OWNER|AS OWNER|"
                       r"AS A MEMBER|AS MANAGER|AS A MANAGER|CAPACITY|CAPACITIES|AS ADMINISTRATOR|"
                       r"AS ADMINISTRATRIX|AS EXECUTOR|AS EXECUTRIX|AS RECEIVER|AS PERSONAL REPRESENTATIVE|"
                       r"DECEASED)\b")
_ESTATE = re.compile(r"\b(?:ESTATE OF|TRUSTEE|TRUSTEES|ET UX|ET VIR|(?:REVOCABLE|IRREVOCABLE|LIVING|FAMILY) TRUST|"
                     r"TRUST DATED|TRUST U ?A ?D|TRUST DTD)\b")
_WORD = re.compile(r"[A-Z0-9]+")
_DOTTED_FORM = re.compile(r"(?<![A-Z.])(?:S\.A|N\.V|B\.V|N\.A|S\.E|S\.P\.A|S\.R\.L)\.")


def upper_ascii(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).upper()


def words(text: str) -> list[str]:
    """Upper-case ASCII words; dotted initials such as "N.A." or "L.P." become one word."""
    upper = re.sub(r"\b((?:[A-Z]\.){2,})", lambda m: m.group(1).replace(".", ""), upper_ascii(text))
    return _WORD.findall(upper.replace("'", "").replace("’", ""))


def has_strong_word(name: str) -> bool:
    base = _DBA.sub("", upper_ascii(name)).strip()
    ws = words(base)
    if not ws:
        return False
    if any(w in STRONG_WORDS or w in EXTRA_STRONG for w in ws):
        return True
    if _DOTTED_FORM.search(base):
        return True                        # "Petroleo Brasileiro S.A. - Petrobras"
    return ws[-1] in SHORT_FORMS and len(ws) > 1


def org_reason(name: str) -> str | None:
    """None when ``name`` is kept as an organisation, else the reason it is not."""
    ws = words(name)
    if not ws:
        return "empty_name"
    plain = " ".join(ws)
    if government_reason(name) or GOV_WORDS.search(plain):
        return "government"
    if _CAPACITY.search(plain):
        return "personal_capacity"
    if _ESTATE.search(plain):
        return "estate_or_trustee"
    if not has_strong_word(name):
        return "no_organisation_word"
    if person_reason(name):
        return "person_like"
    return None


def is_government(reason: str | None) -> bool:
    return reason == "government"
