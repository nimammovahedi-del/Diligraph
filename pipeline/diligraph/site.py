"""HTML, CSS and browser script for the public site.

Everything here is a pure function of the data handed in by ``export.py``. Pages carry no inline
script and no inline style, so the site can run under a strict Content-Security-Policy
(``_headers``): one stylesheet (``/assets/site.css``), one script (``/assets/site.js``), two
self-hosted font files and inline SVG charts whose colours come from classes.

The look: a ruled sheet with hairlines, very large light headlines, square corners, one electric
blue, large grey numerals, and charts or diagrams wherever a photo would otherwise sit.
"""
from __future__ import annotations

import html
import re
import unicodedata

from . import config

GRADE_TEXT = {
    "A": "A: the name matches and the record is corroborated by an address or identifier of the company.",
    "B": "B: the name matches one company family only, without address confirmation.",
    "C": "C: possible match, not confirmed; it may be a different business with the same name.",
}
HOW_MADE = (
    "Records on this page come from public data published by government agencies and from public "
    "compilations of agency data, each named under Sources. "
    "They are matched to this company family by the name and location written in each record; "
    "nothing is added to what the source says, and each status is shown in the source's own words. "
    "Grade A means the name matches and an address or identifier in the record corroborates it. "
    "Grade B means the name matches this company family and no other, without address confirmation. "
    "Possible matches (grade C) share a name with the company but could not be confirmed and may "
    "concern a different business. Every row links to the official record, which is the authority. "
    "A row marked \"before recorded ownership\" is dated before the date from which our sources "
    "record the named company as owned by its current parent; the parent may not have owned it then."
)
# ---- the words the site uses to describe itself, in one place (the product name is config.PRODUCT)
TAGLINE = "Company families and their public records"
HEADLINE = "Every company and its subsidiaries, on the record"      # used when the count is unknown


def headline(companies: int | None) -> str:
    """The landing headline with the real number of active companies in the register, rounded
    down so it never overstates: 1,108,646 -> "1.1 million companies and their subsidiaries, on
    the record"."""
    n = int(companies or 0)
    if n >= 1_000_000:
        count = f"{(n // 100_000) / 10:g} million"
    elif n >= 1_000:
        count = f"{(n // 1_000) * 1_000:,}"
    elif n > 0:
        count = f"{n:,}"
    else:
        return HEADLINE
    return f"{count} companies and their subsidiaries, on the record"
PITCH = ("Look up any company to see its whole corporate family in one place, who owns whom, plus every public "
         "record tied to any member, explained in plain words.")
ABOUT = ("A free lookup of company families: who owns whom, and the public records from government sources tied "
         "to any member, each linked to the official record.")
NOT_A_VERDICT = ("These are public records, not judgments of character. A record is not proof of wrongdoing, and "
                 "the linked official record is the authority.")
FOOT_NOTE = ("Built from public records. " + NOT_A_VERDICT + " Nothing here is legal, financial or investment "
             "advice.")

# ---- what each kind of record is, in plain words: source_id -> (short label, group, one-line explanation)
GROUPS = ("Safety and recalls", "Workplace and pay", "Environment", "Money and markets", "Consumer protection",
          "Courts", "Ownership")
KINDS = {
    "phmsa_enforcement": ("Pipeline safety case", "Safety and recalls", "A pipeline safety enforcement case against a pipeline operator, such as a notice of probable violation or a warning letter, from PHMSA."),
    "nhtsa_investigations": ("Vehicle defect investigation", "Safety and recalls", "An NHTSA investigation into a possible safety defect in a vehicle or equipment. It is not a finding."),
    "cpsc_penalties": ("Product safety penalty", "Safety and recalls", "A civil penalty settlement with the Consumer Product Safety Commission, usually for reporting a product hazard late."),
    "dea_decisions": ("DEA registration decision", "Safety and recalls", "A DEA decision on a pharmacy's or distributor's registration to handle controlled substances."),
    "fcc_enforcement": ("FCC enforcement action", "Consumer protection", "A proposed fine, fine, consent decree or citation from the Federal Communications Commission. A proposed fine is not a final finding."),
    "ferc_penalties": ("FERC civil penalty action", "Money and markets", "A civil penalty action of the Federal Energy Regulatory Commission against an energy company, usually an approved settlement."),
    "bsee_incs": ("Offshore noncompliance summary", "Environment", "Incidents of noncompliance BSEE issued to an offshore operator in one year, added up. A summary, not a single action."),
    "ca_ag_privacy": ("California privacy action", "Consumer protection", "A privacy or data security case of the California Attorney General against a company, usually a settlement."),
    "state_ag_press": ("State AG settlement or suit", "Consumer protection", "A state attorney general press release announcing a settlement with, or a suit against, the company. A suit is an allegation, not a finding."),
    "dot_aviation_orders": ("Airline consumer order", "Consumer protection", "A Department of Transportation order against an airline or ticket agent under aviation consumer protection rules."),
    "cpsc_recalls": ("Product recall", "Safety and recalls",
                     "A consumer product recall announced with the Consumer Product Safety Commission, naming the "
                     "makers and sellers involved."),
    "nhtsa_recalls": ("Vehicle recall", "Safety and recalls",
                      "A vehicle or equipment safety recall filed with the National Highway Traffic Safety "
                      "Administration."),
    "openfda_enforcement": ("FDA recall", "Safety and recalls",
                            "A recall of a food, drug or medical device, as reported to the Food and Drug "
                            "Administration."),
    "fda_warning_letters": ("FDA warning letter", "Safety and recalls",
                            "A letter in which the FDA sets out problems it found, often after an inspection. It "
                            "is not a final finding."),
    "nrc_enforcement": ("Nuclear safety action", "Safety and recalls",
                        "A Nuclear Regulatory Commission action against a reactor licensee, such as a notice of "
                        "violation or a fine."),
    "cms_nursing_penalties": ("Nursing home penalty", "Safety and recalls",
                              "A fine or payment denial Medicare and Medicaid imposed on a nursing home after an "
                              "inspection."),
    "msha_assessed": ("Mine safety summary", "Safety and recalls",
                      "A total of the safety violations assessed at one mine. It counts many items together and "
                      "is not a single action."),
    "dol_osha": ("OSHA inspection", "Workplace and pay",
                 "A visit by federal workplace safety inspectors, with any violations cited and penalties "
                 "proposed."),
    "dol_whd": ("Wage and hour case", "Workplace and pay",
                "A Labor Department review of whether workers were paid the minimum wage and overtime they were "
                "owed."),
    "fastdol_cross_agency": ("Employer summary", "Employer summaries (several agencies)",
                             "One line per employer location adding up its records at OSHA, WHD, MSHA, EPA and "
                             "NLRB, compiled by FastDOL. It has no date and is not a single action."),
    "nlrb_cases": ("Labor board charge", "Workplace and pay",
                   "A charge filed with the National Labor Relations Board that an employer broke labour law. A "
                   "charge is an allegation, not a finding."),
    "eeoc_press": ("Discrimination case", "Workplace and pay",
                   "A job discrimination lawsuit or settlement announced by the Equal Employment Opportunity "
                   "Commission."),
    "ofccp_conciliation": ("Contractor agreement", "Workplace and pay",
                           "An agreement in which a federal contractor commits to fix findings from an equal "
                           "opportunity review."),
    "epa_echo_cases": ("EPA case", "Environment",
                       "A civil case under federal environmental law, such as the Clean Air or Clean Water Act, "
                       "from the EPA's ECHO database."),
    "sec_enforcement": ("SEC action", "Money and markets",
                        "A Securities and Exchange Commission lawsuit or proceeding under the securities laws."),
    "sec_fcpa_cases": ("SEC bribery case", "Money and markets",
                       "An SEC case under the Foreign Corrupt Practices Act, the law against bribing foreign "
                       "officials."),
    "cftc_enforcement": ("CFTC action", "Money and markets",
                         "An action by the Commodity Futures Trading Commission, which oversees futures, options "
                         "and swaps."),
    "frb_enforcement": ("Federal Reserve action", "Money and markets",
                        "A Federal Reserve order or agreement with a bank or banking group, often requiring changes "
                        "to how it is run."),
    "occ_enforcement": ("Bank regulator action", "Money and markets",
                        "An action by the Comptroller of the Currency against a national bank or one of its "
                        "service providers."),
    "fincen_enforcement": ("Money laundering penalty", "Money and markets",
                           "A penalty or order under the anti-money-laundering rules, from the Financial Crimes "
                           "Enforcement Network."),
    "ofac_enforcement": ("Sanctions penalty", "Money and markets",
                         "A civil penalty or settlement for breaking US sanctions rules, from the Treasury's OFAC."),
    "nydfs_enforcement": ("New York finance action", "Money and markets",
                          "An action by New York State's financial regulator against a bank, insurer or other firm "
                          "it licenses."),
    "uk_fca_fines": ("UK financial fine", "Money and markets",
                     "A fine from the United Kingdom's Financial Conduct Authority. Amounts are in pounds."),
    "sam_exclusions": ("Federal contract exclusion", "Money and markets",
                       "A current listing on SAM.gov that bars a firm from federal contracts and grants."),
    "ftc_cases": ("FTC case", "Consumer protection",
                  "A Federal Trade Commission case or order about deceptive or unfair practices or about "
                  "competition."),
    "aftermath_ftc_orders": ("FTC order", "Consumer protection",
                             "An FTC order and the obligations it places on the company, as tracked by the sister "
                             "project Decretal."),
    "cfpb_enforcement": ("CFPB action", "Consumer protection",
                         "An action by the Consumer Financial Protection Bureau about how a firm treats people who "
                         "use financial products."),
    "hhs_ocr_agreements": ("Health privacy settlement", "Consumer protection", "A HIPAA resolution agreement or civil money penalty from the HHS Office for Civil Rights about how a health care organisation protected patients' records."),
    "hhs_oig_enforcement": ("Health care fraud action", "Consumer protection",
                            "A civil penalty, exclusion or integrity agreement from the Inspector General of Health "
                            "and Human Services."),
    "hhs_oig_leie": ("Health program exclusion", "Consumer protection",
                     "A listing that bars a business from billing Medicare, Medicaid and other federal health "
                     "programmes."),
    "doj_press": ("Justice Department release", "Courts",
                  "A Justice Department press release that names the company in a case or settlement."),
    "doj_corporate_crime": ("Corporate criminal case", "Courts",
                            "A case listed in the Justice Department's Corporate Crime Case Database."),
    "doj_fcpa_actions": ("DOJ bribery case", "Courts",
                         "A Justice Department case under the Foreign Corrupt Practices Act."),
    "court_cases": ("Federal court case", "Courts",
                    "A criminal or civil case the United States brought in federal court. A filed case is an "
                    "allegation, not a finding."),
    "fedreg_consent_decrees": ("Consent decree notice", "Courts",
                               "Notice of a proposed consent decree: a court-approved settlement in which a company "
                               "agrees to take or stop certain actions."),
}
GROUP_LINES = {
    "Safety and recalls": "Product, vehicle, food and drug recalls, FDA letters, nursing home and mine safety",
    "Workplace and pay": "Safety inspections, unpaid wages, labour charges, discrimination cases",
    "Environment": "Civil cases under federal air, water and waste laws",
    "Money and markets": "Securities, banking, sanctions, money laundering, federal contract bars",
    "Consumer protection": "FTC and CFPB cases and orders, health care fraud and exclusions",
    "Courts": "Federal court cases, consent decrees, Justice Department releases",
    "Ownership": "Who owns whom, from SEC filings and the global legal entity registry",
}


SUMMARY_GROUP = "Employer summaries (several agencies)"
SUMMARY_AGENCY = "Multiple agencies (FastDOL compilation)"      # the agency value the collector stores
SUMMARY_WHAT = ("Each row is one employer location from FastDOL's Cross-Agency Federal Violations compilation "
                "(CC BY 4.0), with that employer's totals at OSHA, WHD, MSHA, EPA and NLRB as FastDOL publishes "
                "them. The rows have no dates or case numbers, they overlap the agencies' own records shown "
                "elsewhere, and nothing is added up across agencies.")
SUMMARY_AGENCY_GROUP = {"OSHA": "Workplace and pay", "WHD": "Workplace and pay", "NLRB": "Workplace and pay",
                        "MSHA": "Safety and recalls", "EPA": "Environment"}


SAME_MATTER_LABEL = "Filed under more than one case number; counted once"


def shown_records(c: dict) -> list[dict]:
    """A family's confirmed records as rows on its page: a matter filed under several case numbers is one
    row (the first; the others are listed under it, ``same_matter_records``)."""
    return [r for r in c["records"] if not r.get("same_matter_as")]


def is_employer_summary(r: dict) -> bool:
    return r.get("source") == "fastdol_cross_agency" or r.get("agency") == SUMMARY_AGENCY


def kind_of(r: dict) -> tuple[str, str, str]:
    """(label, group, explanation) of a record, by its source."""
    return KINDS.get(r.get("source") or "", (r.get("agency") or "Public record", "Other", ""))


def match_why(grade: str | None, method: str | None, evidence: str | None, *, member: str | None = None,
              is_top: bool | None = None) -> str:
    """Why a record is attached to a company, in plain words, from the grade, method and evidence of the match.
    member / is_top (the matched family member's name, and whether it is the family's top) make a name-only
    B say which member carries the name: a subsidiary's name is weaker evidence than the parent's own."""
    ev = (evidence or "").strip()
    while ev.startswith("[") and "]" in ev:          # drop bracketed tags (ownership date, compiled list)
        ev = ev[ev.index("]") + 1:].lstrip()
    low = ev.lower()
    if low.startswith("curated name pin"):
        why = "reviewed name link: this name was checked by hand against the company"
    elif grade == "C":
        why = ("same name only, and other companies share it; not confirmed" if re.match(r"\d+ candidate families", low)
               else "same name only; not confirmed by an address or identifier")
    elif method == "identifier":
        why = "same name, and the record carries the company's own identifier"
    elif "only this one corroborated" in low:
        why = "same name and address; other companies with this name are located elsewhere"
    elif method == "name_address" or "corroborated" in low.split(":")[0] and grade == "A":
        why = "same name and address"
    elif "one substantial" in low:
        why = "same name; the only large company with this name"
    elif "held the name at the case date" in low:
        why = "same name, which this company held on the date of the record"
    elif "matched through a former name" in low:
        why = "a former name of this company, in use on the date of the record"
    elif "distinctive name" in low:
        why = ("same distinctive name; no other company family has it" if not member or is_top is not False
               else f"same distinctive name as {member}, a subsidiary; no other company family has it")
    elif member and is_top:
        why = f"same name as {member}, the parent company; no other company family has it"
    elif member and is_top is False:
        why = f"same name as {member}, a subsidiary; no address to confirm"
    else:
        why = "same name; no other company family has it"
    if low.startswith("matched ignoring spacing"):
        why += " (spacing aside)"
    return why[0].upper() + why[1:]


def via_former_name(evidence: str | None) -> bool:
    return "former name '" in (evidence or "")


ROWS_STEP = 25


# ---------------------------------------------------------------- small helpers

def search_key(name: str | None) -> str:
    text = unicodedata.normalize("NFKD", name or "").lower()
    return re.sub(r"[^a-z0-9]", "", text)


def e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def money(value) -> str:
    if value is None:
        return ""
    return f"${value:,.0f}" if float(value).is_integer() else f"${value:,.2f}"


def compact(value: float, prefix: str = "") -> str:
    """217050 -> 217k, 1082020 -> 1.08M, 16.4e9 -> 16.4B; small numbers stay exact."""
    v = float(value or 0)
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e4, "k")):
        if abs(v) >= size:
            x = v / (1e3 if unit == "k" else size)
            text = f"{x:.0f}" if x >= 100 else f"{x:.1f}" if x >= 10 else f"{x:.2f}"
            if "." in text:
                text = text.rstrip("0").rstrip(".")
            return f"{prefix}{text}{unit}"
    return f"{prefix}{v:,.0f}"


def place(city, state) -> str:
    return ", ".join(x for x in (city, state) if x)


_KEEP_LOWER = {"and", "of", "the", "for", "de", "du", "la", "le", "von", "van", "plc"}
_KEEP_UPPER = {"llc", "lp", "llp", "usa", "us", "na", "ii", "iii", "iv", "lllp", "pllc"}
_SHORT_WORDS = {"inc", "co", "the", "and", "of", "for", "new", "oil", "gas", "air", "sun", "dow", "big", "red",
                "one", "two", "sea", "bay", "ltd", "van", "von", "del", "los", "las", "san", "old", "all", "tri",
                "pet", "tea", "ice", "sky", "car", "bus", "box", "can", "pan", "pro", "eco", "bio", "tex", "mid",
                "tin", "day", "son", "st", "mt", "ft", "de", "la", "le", "el", "du", "plc", "at", "on", "in",
                "by", "to", "up", "ag", "sa", "nv", "bv", "ab", "oy", "as", "se"} - {"ag", "sa", "nv", "bv", "ab", "oy", "as", "se"}


def _nice_part(part: str) -> str:
    low = part.lower()
    if low.startswith("mc") and len(part) > 3:
        return "Mc" + part[2:].capitalize()
    return part.capitalize()


def _nice_token(tok: str, first: bool) -> str:
    core = tok.strip(".,()\"")
    if not core or re.search(r"[\d&.]", core):
        return tok                                   # 3M, AT&T, U.S., L.L.C.
    low = core.lower()
    if low in _KEEP_UPPER:
        return tok
    if low in _KEEP_LOWER and not first:
        return tok.lower()
    if len(core) <= 3 and low not in _SHORT_WORDS:
        return tok                                   # FMC, PPG, GE, BP
    pieces = re.split(r"([-/'])", tok)
    out = []
    for i, piece in enumerate(pieces):
        if piece in ("-", "/", "'"):
            out.append(piece)
        elif i >= 2 and pieces[i - 1] == "'" and len(piece.strip(".,()")) == 1:
            out.append(piece.lower())                # McDonald's
        else:
            out.append(_nice_part(piece))
    return "".join(out)


def nice_name(name: str | None) -> str:
    """Soften an ALL-CAPS registry name for display only. Mixed-case names are left alone."""
    name = name or ""
    if name != name.upper() or not re.search(r"[A-Z]{2}", name):
        return name
    return " ".join(_nice_token(t, i == 0) for i, t in enumerate(name.split(" ")))


def ids_chips(ids: dict) -> list[str]:
    labels = {"ticker": "Ticker", "cik": "SEC CIK", "lei": "LEI"}
    out = []
    for scheme in ("ticker", "cik", "lei"):
        vals = ids.get(scheme) or []
        if vals:
            more = f" +{len(vals) - 2}" if len(vals) > 2 else ""
            out.append(f"{labels[scheme]} {', '.join(vals[:2])}{more}")
    return out


def ids_text(ids: dict) -> str:
    return "; ".join(f"{k.upper()} {', '.join(v)}" for k, v in sorted(ids.items()))


# ---------------------------------------------------------------- charts (inline SVG, class-coloured)

# The mark, "chain of three": three squares stepping down, joined by elbow lines. The first and last
# squares are solid; the middle one is hollow (paper inside, an outline as heavy as the lines).
MARK = ('<svg class="mark" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
        '<path class="mk-f" d="M1 1h6v6H1zM17 17h6v6h-6z"/>'
        '<rect class="mk-h" x="10" y="10" width="4" height="4"/>'
        '<path class="mk-s" d="M7 4h5v5M15 12h5v5"/></svg>')
# On the purple tile the ink is white, so the hollow square shows the tile's purple inside a white outline.
FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" fill="#5b10c9"/>'
           '<path d="M3 3h5v5H3zM16 16h5v5h-5z" fill="#fff"/>'
           '<rect x="10.250" y="10.250" width="3.500" height="3.500" fill="#5b10c9" stroke="#fff" stroke-width="1.5"/>'
           '<path d="M8 5.500h4v4M14.500 12h4v4" fill="none" stroke="#fff" stroke-width="1.5"/></svg>\n')


def bars_svg(data: list[tuple[str, float, str]], label: str, *, height: int = 210) -> str:
    """data: (axis label, value, value label). The largest bar is the emphasised one."""
    if not data:
        return ""
    width, pad, gap = 420, 22, 10
    bw = (width - (len(data) - 1) * gap) / len(data)
    top = max(v for _l, v, _t in data) or 1
    out = [f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{e(label)}">',
           f'<line class="c-axis" x1="0" x2="{width}" y1="{height - pad}" y2="{height - pad}"/>']
    for i, (axis, value, text) in enumerate(data):
        h = max(2.0, (height - pad - 26) * value / top) if value else 0.0
        x, y = i * (bw + gap), height - pad - h
        cls = "c-bar hi" if value == top else "c-bar"
        out.append(f'<rect class="{cls}" x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{h:.1f}"/>')
        out.append(f'<text class="c-val" x="{x + bw / 2:.1f}" y="{y - 6:.1f}" text-anchor="middle">{e(text)}</text>')
        out.append(f'<text class="c-lab" x="{x + bw / 2:.1f}" y="{height - 6}" text-anchor="middle">{e(axis)}</text>')
    out.append("</svg>")
    return "".join(out)


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def tree_svg(root: str, kids: list[tuple[str, str]], label: str) -> str:
    """An ownership sketch: one filled box for the parent, outlined boxes for the named companies."""
    width = 420
    height = 60 + 44 * len(kids)
    out = [f'<svg class="chart tree" viewBox="0 0 {width} {height}" role="img" aria-label="{e(label)}">',
           '<rect class="t-root" x="0" y="6" width="250" height="40"/>',
           f'<text class="t-root-text" x="12" y="31">{e(_clip(root, 30))}</text>']
    for i, (name, note) in enumerate(kids):
        y = 66 + i * 44
        out.append(f'<path class="t-line" d="M24 46V{y + 17}H64"/>')
        out.append(f'<rect class="t-box" x="64" y="{y}" width="262" height="34"/>')
        out.append(f'<text class="t-text" x="76" y="{y + 22}">{e(_clip(name, 33))}</text>')
        if note:
            out.append(f'<text class="t-note" x="{width - 2}" y="{y + 22}" text-anchor="end">{e(note)}</text>')
    out.append("</svg>")
    return "".join(out)


def share_svg(part: float, whole: float) -> str:
    pct = 0 if not whole else max(1.0, min(100.0, 100.0 * part / whole))
    return (f'<svg class="share" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true" focusable="false">'
            f'<rect class="s-bg" width="100" height="6"/><rect class="s-fg" width="{pct:.1f}" height="6"/></svg>')


# ---------------------------------------------------------------- page frame

def _nav(current: str) -> str:
    def link(href, text, key):
        cur = ' aria-current="page"' if key == current else ""
        return f'<a href="{href}"{cur}>{text}</a>'
    return ('<a class="skip" href="#main">Skip to content</a>\n'
            '<header class="top" id="top">\n<nav class="nav" aria-label="Site">\n'
            f'<a class="brand" href="/">{MARK}<span>{e(config.PRODUCT)}</span></a>\n'
            f'<p class="nav-tag">{e(TAGLINE)}</p>\n'
            '<div class="nav-links" id="site-menu">'
            + link("/companies/", "Companies", "companies") + link("/states/", "States", "states")
            + link("/agencies/", "Agencies", "agencies") + link("/compare/", "Compare", "compare")
            + link("/method/", "Method", "method")
            + link("/docs/", "API and alerts", "docs") + "</div>\n"
            '<a class="box blue nav-cta" href="/#search">Search</a>\n'
            '<button class="menu-btn" type="button" aria-expanded="false" aria-controls="site-menu" data-menu-button '
            'hidden><span class="menu-ico" aria-hidden="true"></span>Menu</button>\n'
            "</nav>\n</header>\n")


def _footer() -> str:
    def col(title, links):
        items = "".join(f'<li><span class="n">{i}</span><a href="{href}">{text}</a></li>'
                        for i, (href, text) in enumerate(links, 1))
        return f'<div class="span4"><p class="small label">{title}</p><ol class="list links">{items}</ol></div>'
    return ('<footer class="wrap foot">\n'
            f'<p class="mid foot-tag">{e(TAGLINE)}</p>\n<div class="grid stack">\n'
            + col("Look up", [("/companies/", "Companies"), ("/states/", "By state"), ("/agencies/", "By agency"),
                              ("/compare/", "Compare companies"), ("/method/", "Method and limits")])
            + col("For builders", [("/docs/", "API"), ("/docs/#alerts", "Alerts"), ("/docs/#mcp", "MCP")])
            + '<div class="span4"><a class="tile ink card-link" href="/method/#corrections">'
              '<span>Spot a wrong match?</span><span class="box blue">How corrections work</span></a></div>\n'
            "</div>\n"
            f'<p class="small muted foot-note">{e(FOOT_NOTE)} Each record links to its official source.</p>\n'
            f'<p class="wordmark" aria-hidden="true">{MARK}<span>{e(config.PRODUCT)}</span></p>\n</footer>\n')


def _asset_version() -> str:
    """Short hash of the stylesheet and script, so a new build is never hidden by a cached copy."""
    import hashlib
    from pathlib import Path
    h = hashlib.sha256()
    for name in ("site.css", "site.js"):
        h.update((Path(__file__).parent / "assets" / name).read_bytes())
    return h.hexdigest()[:10]


ASSET_V = _asset_version()


def page(title: str, body: str, *, description: str, current: str = "", head: str = "", script: bool = True) -> str:
    full = title if title == config.PRODUCT else f"{title} - {config.PRODUCT}"
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{e(full)}</title>\n"
            f"<meta name=\"description\" content=\"{e(description)}\">\n"
            "<meta name=\"theme-color\" content=\"#5b10c9\">\n"
            "<link rel=\"icon\" href=\"/favicon.svg\" type=\"image/svg+xml\">\n"
            "<link rel=\"preload\" href=\"/assets/sg-latin.woff2\" as=\"font\" type=\"font/woff2\" crossorigin>\n"
            f"<link rel=\"stylesheet\" href=\"/assets/site.css?v={ASSET_V}\">\n"
            + head +
            (f"<script src=\"/assets/site.js?v={ASSET_V}\" defer></script>\n" if script else "") +
            "</head>\n<body>\n" + _nav(current) + f"<main id=\"main\">\n{body}</main>\n" + _footer() +
            "</body>\n</html>\n")


def _search_form(input_id: str, placeholder: str = "Search a company") -> str:
    return (f'<form class="search" role="search" action="/companies/" data-search>\n'
            f'<label class="vh" for="{input_id}">Search companies by name</label>\n'
            f'<input id="{input_id}" name="q" type="search" autocomplete="off" autocapitalize="off" spellcheck="false" '
            'inputmode="search" enterkeyhint="search" '
            f'placeholder="{e(placeholder)}"'
            + (' data-ph-short="Company or brand name"' if len(placeholder) > 28 else "")
            + f' aria-describedby="{input_id}-s" aria-controls="{input_id}-r">\n'
            '<button type="submit">Search</button>\n</form>\n'
            f'<p class="vh" id="{input_id}-s" role="status" aria-live="polite"></p>\n'
            f'<ul class="results" id="{input_id}-r" hidden></ul>\n'
            '<noscript><p class="small">Search needs JavaScript. The <a href="/companies/">company list</a> '
            "works without it.</p></noscript>\n")


def _az(letters: set[str], base: str) -> str:
    cells = []
    for ch in "abcdefghijklmnopqrstuvwxyz#":
        shown = "0-9" if ch == "#" else ch.upper()
        key = "0" if ch == "#" else ch
        if key in letters:
            cells.append(f'<a href="{base}#{key}" data-l="{key}">{shown}</a>')
        else:
            cells.append(f'<span aria-hidden="true">{shown}</span>')
    return ('<nav class="az" aria-label="Browse companies by first letter" data-az>'
            f'<a href="{base}#all" data-l="all">All</a>' + "".join(cells) + "</nav>\n")


def letter_of(name: str) -> str:
    k = search_key(name)
    return k[0] if k and k[0].isalpha() else "0"


def recs_of(f: dict) -> int:
    """The "records" number of a family (or list row): ``records_confirmed`` (export._totals), the one
    definition shown everywhere; ``record_count`` only for data written before it existed."""
    return f.get("records_confirmed", f.get("record_count", 0))


def _summ_note(f: dict) -> str:
    """'+ N summaries' under a records number, never added in."""
    n = f.get("summaries") or 0
    return f'<br><span class="small muted">+ {n:,} {"summary" if n == 1 else "summaries"}</span>' if n else ""


def _dir_table(listing: list[dict], *, start: int = 1) -> str:
    top = max((recs_of(f) for f in listing), default=0)
    out = ['<div class="scroll"><table class="dir">\n<thead><tr><th scope="col" class="r">#</th>'
           '<th scope="col">Company family</th><th scope="col" class="r">Records</th>'
           '<th scope="col" class="barcol"><span class="vh">Share of the largest</span></th>'
           '<th scope="col" class="r">Penalties</th><th scope="col" class="r">Entities</th></tr></thead>\n<tbody>\n']
    for i, f in enumerate(listing, start):
        out.append(f'<tr data-l="{letter_of(f["name"])}" data-i="{i}" data-r="{recs_of(f)}" '
                   f'data-p="{f["penalty_total_usd"] or 0:.0f}" data-k="{e(search_key(f["name"]))}"><td class="r n">{i}</td>'
                   f'<td><a href="/c/{e(f["slug"])}/">{e(nice_name(f["name"]))}</a></td>'
                   f'<td class="r">{recs_of(f):,}{_summ_note(f)}</td><td class="barcol">{share_svg(recs_of(f), top)}</td>'
                   f'<td class="r">{e(money(f["penalty_total_usd"]) or "none")}</td>'
                   f'<td class="r">{f.get("family_size") or ""}</td></tr>\n')
    out.append("</tbody>\n</table></div>\n")
    return "".join(out)


def _builders() -> str:
    return ('<section class="wrap rule sec" aria-labelledby="h-build">\n<div class="grid stack">\n'
            '<div class="span5 between"><h2 class="big pale" id="h-build">Building something on this data?</h2>'
            '<div class="pair"><p class="small muted">A free API, change alerts by webhook, and an MCP server for '
            'AI tools.</p><a class="box ink" href="/docs/">Read the docs</a></div></div>\n'
            '<div class="start7"><div class="tile"><h3>What a builder gets</h3><ol class="list">'
            '<li><span class="n">1</span><span>Company record as JSON</span><span class="v">no key</span></li>'
            '<li><span class="n">2</span><span>Search by name</span><span class="v">no key</span></li>'
            '<li><span class="n">3</span><span>Alerts when a record changes</span><span class="v">free key</span></li>'
            '<li><span class="n">4</span><span>MCP server for assistants</span><span class="v">no key</span></li>'
            "</ol></div></div>\n</div>\n</section>\n")


# ---------------------------------------------------------------- home

def _decade_bars(by_decade: dict, key: str = "records", money_axis: bool = False) -> list[tuple[str, float, str]]:
    out = []
    for dec in sorted(d for d in by_decade if d != "undated" and "1960s" <= d <= "2090s"):   # drops mistyped years
        v = by_decade[dec][key]
        out.append((dec, v, compact(v, "$" if money_axis else "")))
    return out[-7:]


def family_panel(spot: dict) -> str:
    """The hero's 'one family, many names' panel: the parent, then each named company with its count."""
    total = spot["record_count"] or 1
    top_n = max([c for _n, c in spot["kids"]] + [spot.get("own_count") or 0]) or 1
    rows = []
    for name, count in spot["kids"]:
        rows.append(f'<li><span class="fam-name">{e(nice_name(name))}</span>'
                    f'<span class="fam-num">{count:,}</span>'
                    f'<span class="fam-lab">record{"" if count == 1 else "s"}<br>{round(100 * count / total)}% of the family</span>'
                    f'{share_svg(count, top_n)}</li>\n')
    own = spot.get("own_count")
    if own:
        rows.append(f'<li class="fam-own"><span class="fam-name">Under the parent\'s own name</span>'
                    f'<span class="fam-num">{own:,}</span>'
                    f'<span class="fam-lab">record{"" if own == 1 else "s"}<br>{round(100 * own / total)}% of the family</span>'
                    f'{share_svg(own, top_n)}</li>\n')
    others = spot["family_size"] - 1 - len(spot["kids"])
    foot = (f'<p class="small fam-foot">{others:,} more legal entities in this family are checked against every '
            "new record.</p>\n" if others > 0 else "")
    return ('<p class="small fam-eyebrow">One family, many names</p>\n<div class="fam">\n'
            f'<a class="fam-root" href="/c/{e(spot["slug"])}/"><span class="fam-root-name">{e(nice_name(spot["name"]))}</span>'
            f'<span class="fam-root-meta">{spot["record_count"]:,} confirmed records across '
            f'{spot["family_size"]:,} legal entities</span></a>\n'
            f'<ol class="fam-kids">\n{"".join(rows)}</ol>\n</div>\n{foot}')


def company_href(slug: str, tier: str) -> str:
    return f"/c/{slug}/" if tier == "page" else f"/t/?s={slug}"


def _record_list(rows: list[dict], *, amount: bool) -> str:
    out = ['<ol class="list recs-list">\n']
    for i, r in enumerate(rows, 1):
        right = money(r["penalty_usd"]) if amount else (r["event_date"] or "")
        meta = [x for x in ((r["event_date"] if amount else money(r["penalty_usd"])), r["agency"], r["status"]) if x]
        out.append(f'<li><span class="n">{i}</span><span><a href="{e(company_href(r["slug"], r["tier"]))}">'
                   f'{e(nice_name(r["company"]))}</a><br><span class="small muted">'
                   f'<a href="{e(r["official_url"])}" rel="noopener">{e(_clip(r["title"], 70))}</a>'
                   f'{" · " + e(" · ".join(meta)) if meta else ""}</span></span>'
                   f'<span class="v strong">{e(right)}</span></li>\n')
    out.append("</ol>\n")
    return "".join(out)


def _highlights_html(ctx: dict) -> str:
    big, latest = ctx.get("top_penalties") or [], ctx.get("latest") or []
    if not big and not latest:
        return ""
    cols = []
    if big:
        cols.append('<div class="span6"><h3 class="mid list-h">Largest stated amounts</h3>'
                    '<p class="small muted list-note">Single records, with the amount the source states.</p>'
                    + _record_list(big, amount=True) + "</div>\n")
    if latest:
        cols.append('<div class="span6"><h3 class="mid list-h">Most recent records</h3>'
                    '<p class="small muted list-note">The newest dated records tied to a company family.</p>'
                    + _record_list(latest, amount=False) + "</div>\n")
    return ('<section class="wrap rule sec" aria-labelledby="h-file">\n'
            '<h2 class="big" id="h-file">Recent and notable records</h2>\n<div class="grid stack file-grid">\n'
            + "".join(cols) + "</div>\n</section>\n")


FAQ = [
    ("What is a company family?",
     "A parent company together with the companies it owns, directly or through other subsidiaries. Ownership "
     "comes from what companies report to the SEC and to the global legal entity registry (GLEIF)."),
    ("Why does a parent company show records filed under other names?",
     "Agencies name the legal entity they dealt with, which is often a subsidiary, a plant or a brand company. "
     "Each company page shows which member of the family every record names, and why it is attached."),
    ("Does a record mean the company did something wrong?",
     "No. A record shows that an agency inspected, recalled, filed, settled, listed or ordered something. Many "
     "cases close without a penalty or are settled without any admission. The linked official record is the "
     "authority."),
    ("How do you know a record belongs to this company?",
     "By the name and location written in the record, compared with the registries. Every match is graded. "
     "Grades A and B count toward totals. Possible matches are listed apart and never counted."),
    ("What does it cost?",
     "Nothing. Pages, data files, search and the API are free, with no account needed to read."),
]


def _faq_html() -> str:
    items = "".join(f'<details class="faq"><summary>{e(q)}</summary><p>{e(a)}</p></details>\n' for q, a in FAQ)
    return ('<section class="wrap rule sec" aria-labelledby="h-faq">\n<div class="grid stack">\n'
            '<div class="span5"><h2 class="big" id="h-faq">Questions people ask</h2></div>\n'
            f'<div class="start7">{items}<p class="after-steps"><a class="text-link" href="/method/">Read the full '
            "method</a></p></div>\n</div>\n</section>\n")


ICONS = {
    "file": '<path class="i-s" d="M7 3h9l5 5v17H7z"/><path class="i-s" d="M16 3v5h5"/><path class="i-s" d="M10 13h8M10 17h8M10 21h5"/>',
    "match": '<rect class="i-s" x="3" y="9" width="9" height="10"/><rect class="i-f" x="16" y="9" width="9" height="10"/><path class="i-s" d="M12 14h4"/>',
    "tree": '<rect class="i-f" x="10" y="3" width="8" height="6"/><path class="i-s" d="M14 9v5M6 18v-4h16v4"/><rect class="i-s" x="3" y="18" width="6" height="6"/><rect class="i-s" x="19" y="18" width="6" height="6"/>',
    "cite": '<path class="i-s" d="M4 6h20v16H4z"/><path class="i-s" d="M8 11h8M8 15h5"/><path class="i-s" d="M17 18l3 3 5-7"/>',
    "page": '<rect class="i-s" x="4" y="4" width="20" height="20"/><rect class="i-f" x="7" y="8" width="8" height="3"/><path class="i-s" d="M7 15h14M7 19h14"/>',
}


def _icon(name: str) -> str:
    return f'<svg class="ico" viewBox="0 0 28 28" aria-hidden="true" focusable="false">{ICONS[name]}</svg>'


def flow_html(steps: list[tuple[str, str, str, str]], label: str) -> str:
    """A left-to-right process diagram: boxes joined by arrows. steps: (icon, title, line, figure)."""
    items = "".join(
        f'<li>{_icon(icon)}<h3 class="flow-t">{e(title)}</h3><p class="small muted">{e(line)}</p>'
        f'{"<p class=\"flow-n\">" + e(fig) + "</p>" if fig else ""}</li>\n' for icon, title, line, fig in steps)
    return f'<ol class="flow n{len(steps)}" aria-label="{e(label)}">\n{items}</ol>\n'


def group_counts(stats: dict) -> dict[str, int]:
    """Official records loaded per plain-words group, from the build's per-source counts (employer summaries
    are not in any group); Ownership counts entities."""
    out = {g: 0 for g in GROUPS}
    for sid, n in (stats.get("by_source") or {}).items():
        g = KINDS.get(sid, ("", "", ""))[1]
        if g in out:
            out[g] += n
    out["Ownership"] = stats.get("entities") or 0
    return out


USES = [
    ("buy", "Before you buy from a company", "See recalls, safety letters and consumer cases across the whole family behind a brand."),
    ("work", "Before you work for one", "Check workplace safety inspections, unpaid wage cases and labour charges."),
    ("invest", "Before you invest in one", "Find market regulator actions and court cases tied to the parent and its subsidiaries."),
    ("deal", "Before you do business with one", "Check exclusions from federal contracts and health programmes, and past settlements."),
    ("write", "Before you write about one", "Start from official records, each linked to its source, with how each match was made."),
]

PAGE_PARTS = [
    ("At a glance", "The key facts counted from the records: how many, which years, the largest stated amounts, the newest."),
    ("Family tree", "The parent company and the members named in records, with who owns whom."),
    ("Records", "Every public record, newest first, each linked to the official source and explained in a line."),
    ("Which member", "The company in the family that the record names, and how it relates to the page's company."),
    ("Why it is attached", "The evidence that ties the record to that company, such as the same name and address."),
]


def page_diagram_svg() -> str:
    """A labelled wireframe of a company page; numbers match PAGE_PARTS."""
    def num(n, x, y):
        return (f'<rect class="pd-n" x="{x}" y="{y}" width="24" height="24"/>'
                f'<text class="pd-nt" x="{x + 12}" y="{y + 17}" text-anchor="middle">{n}</text>')
    out = ['<svg class="chart pdiag" viewBox="0 0 520 430" role="img" aria-label="Sketch of a company page: '
           '1 at a glance, 2 family tree, 3 records, 4 which member each record names, 5 why it is attached">',
           '<rect class="pd-page" x="0.5" y="0.5" width="519" height="429"/>',
           '<rect class="pd-ink" x="20" y="20" width="210" height="22"/>',
           '<rect class="pd-soft" x="20" y="50" width="70" height="9"/><rect class="pd-soft" x="96" y="50" width="54" height="9"/>']
    for i, x in enumerate((20, 182, 344)):                 # at a glance tiles
        out.append(f'<rect class="pd-soft" x="{x}" y="78" width="156" height="66"/>')
        out.append(f'<rect class="pd-grey" x="{x + 12}" y="92" width="{48 + 14 * i}" height="20"/>')
        out.append(f'<rect class="pd-line" x="{x + 12}" y="122" width="110" height="6"/>')
    out.append(num(1, 490, 70))
    # family tree
    out += ['<rect class="pd-ink" x="20" y="166" width="150" height="22"/>',
            '<path class="pd-l" d="M34 188V246M34 206H62M34 226H62M34 246H62"/>',
            '<rect class="pd-box" x="62" y="198" width="132" height="16"/>',
            '<rect class="pd-box" x="62" y="218" width="132" height="16"/>',
            '<rect class="pd-box" x="62" y="238" width="132" height="16"/>',
            '<rect class="pd-line" x="230" y="172" width="250" height="6"/><rect class="pd-line" x="230" y="190" width="210" height="6"/>',
            '<rect class="pd-line" x="230" y="208" width="234" height="6"/><rect class="pd-line" x="230" y="226" width="180" height="6"/>']
    out.append(num(2, 200, 162))
    # records table
    out += ['<path class="pd-l" d="M20 290H500"/>',
            '<rect class="pd-hi" x="316" y="276" width="86" height="140"/>',
            '<rect class="pd-hi2" x="408" y="276" width="92" height="140"/>']
    for j in range(5):
        y = 300 + j * 23
        out.append(f'<path class="pd-l2" d="M20 {y + 16}H500"/>')
        out.append(f'<rect class="pd-line" x="20" y="{y}" width="34" height="6"/>')
        out.append(f'<rect class="pd-dark" x="64" y="{y}" width="{150 - 13 * (j % 3)}" height="6"/>')
        out.append(f'<rect class="pd-line" x="250" y="{y}" width="52" height="6"/>')
        out.append(f'<rect class="pd-blue" x="322" y="{y}" width="{62 - 8 * (j % 2)}" height="6"/>')
        out.append(f'<rect class="pd-line" x="414" y="{y}" width="{74 - 10 * (j % 3)}" height="6"/>')
    out.append(num(3, 20, 256))
    out.append(num(4, 316, 248))
    out.append(num(5, 408, 248))
    out.append("</svg>")
    return "".join(out)


def headline_html(companies: int | None) -> str:
    """The headline as markup: its closing phrase "on the record" is the emphasised part (pure
    white; the lead-in is a lighter tint, see ``.hero-title`` in site.css)."""
    text = headline(companies)
    lead, sep, tail = text.rpartition(" on the record")
    if not sep or tail:
        return e(text)
    return f'{e(lead)} <span class="otr">on the record</span>'


def home_html(ctx: dict) -> str:
    """ctx: stats (see export._site_stats), listing (ranked page families), spotlight, letters."""
    s, listing, spot = ctx["stats"], ctx["listing"], ctx.get("spotlight")
    if spot:
        aside = family_panel(spot)
    else:
        aside = ('<p class="small on-blue">Records by decade</p>\n'
                 + bars_svg(_decade_bars(s["by_decade"]), "Dated records by decade") + "\n")
    hero = ('<section class="blueblock" aria-labelledby="h-hero">\n<div class="wrap">\n<div class="grid stack hero">\n'
            '<div class="span7 between">\n'
            f'<h1 class="giant hero-title" id="h-hero">{headline_html(s.get("companies"))}</h1>\n'
            f'<div id="search">\n<p class="lead hero-lead">{e(PITCH)}</p>\n'
            + _search_form("q", "Type a company name, such as a brand or its parent") + "</div>\n</div>\n"
            f'<div class="span5 hero-aside">\n{aside}</div>\n'
            "</div>\n</div>\n</section>\n")

    counts = group_counts(s)
    summ = (ctx.get("summaries") or {}).get("loaded_per_group") or {}
    cells = "".join(
        f'<li><p class="numeral sm" title="{n:,}">{compact(n)}</p><p class="src-name">{e(g)}</p>'
        f'<p class="small muted">{e(GROUP_LINES[g])}</p>'
        f'<p class="small cell-u">{"legal entities" if g == "Ownership" else "official records"}'
        + (f'<br><a href="/agencies/employer-summaries/">+ {compact(summ[g])} employer summaries</a>'
           if summ.get(g) else "") + '</p></li>\n'
        for g, n in counts.items() if n or g == "Ownership")
    get = ('<section class="wrap sec" aria-labelledby="h-get">\n<div class="grid stack dir-head">\n'
           '<div class="span7"><h2 class="big" id="h-get">What you get</h2></div>\n'
           '<div class="span5"><p class="lead">One page per company family. The family shows who owns whom; the '
           "records are everything public that names any member, sorted into plain groups.</p></div>\n</div>\n"
           '<div class="grid stack get-row">\n'
           '<div class="span4"><figure class="tile get-fam"><figcaption><h3>One family, many names</h3></figcaption>'
           + tree_svg("Parent Holdings Inc.", [("Parent Chemicals LLC", "12 records"), ("Parent Foods Inc.", "4 records"),
                                               ("Old Parent Corp (former name)", "1 record")],
                      "An example family: a parent, two subsidiaries and a former name, each with its records")
           + f'<p class="capt">Agencies name the legal entity they dealt with, often a subsidiary. Here they are '
             f'grouped: {s["families"]:,} families, {compact(s["entities"])} legal entities checked.</p></figure></div>\n'
           f'<div class="span8"><ul class="cells groups">\n{cells}</ul>'
           f'<p class="small muted after-note">Counts are records loaded from each group\'s sources in this build. '
           "</p></div>\n</div>\n</section>\n")

    uses = "".join(f'<li><p class="numeral sm use-n">{i:02d}</p><p class="src-name">{e(t)}</p>'
                   f'<p class="small muted">{e(line)}</p></li>\n' for i, (_k, t, line) in enumerate(USES, 1))
    when = ('<section class="wrap rule sec" aria-labelledby="h-when">\n<div class="grid stack dir-head">\n'
            '<div class="span7"><h2 class="big" id="h-when">When to use it</h2></div>\n'
            '<div class="span5"><p class="lead">Everyday due diligence: a quick look at the public record before '
            "you commit to a company.</p></div>\n</div>\n"
            f'<ol class="cells uses">\n{uses}</ol>\n</section>\n')

    legend = "".join(f'<li><span class="n pd-key">{i}</span><span><strong class="strong">{e(t)}</strong><br>'
                     f'<span class="small muted">{e(line)}</span></span></li>\n'
                     for i, (t, line) in enumerate(PAGE_PARTS, 1))
    example = (f'<p class="after-steps"><a class="box blue read-ex" href="/c/{e(spot["slug"])}/">See a real one: '
               f'{e(nice_name(spot["name"]))}</a></p>' if spot else "")
    read = ('<section class="wrap rule sec" aria-labelledby="h-read">\n<div class="grid stack">\n'
            '<div class="span5 between"><div><h2 class="big" id="h-read">How to read a company page</h2>'
            '<p class="lead muted lead-gap">Five parts, top to bottom. Start with the facts at a glance, then check '
            "which member each record names and why.</p></div>"
            f'<ol class="list pd-legend">\n{legend}</ol>{example}</div>\n'
            f'<div class="start7"><figure class="pd-fig">{page_diagram_svg()}</figure></div>\n'
            "</div>\n</section>\n")

    n_sources = sum(1 for k, v in (s.get("by_source") or {}).items() if v and k in KINDS)
    as_of = (ctx.get("built_at") or "")[:10]
    limits = ('<section class="wrap rule sec" aria-labelledby="h-lim">\n<div class="grid stack dir-head">\n'
              '<div class="span7"><h2 class="big" id="h-lim">Where it comes from, and its limits</h2></div>\n'
              '<div class="span5"><p class="lead">Only official public sources. Read <a href="/method/">the method</a> '
              "for each source, its time window and licence.</p></div>\n</div>\n"
              '<ul class="cells lim">\n'
              f'<li><p class="numeral sm">{n_sources:,}</p><p class="src-name">Official public sources</p>'
              '<p class="small muted">US federal agencies and courts, New York State and the UK financial regulator, '
              "read in bulk. Ownership from SEC filings and GLEIF.</p></li>\n"
              '<li><p class="numeral sm">Daily</p><p class="src-name">Rebuilt from the sources</p>'
              f'<p class="small muted">Every page is rebuilt from scratch.{" Data as of " + e(as_of) + "." if as_of else ""}'
              "</p></li>\n"
              '<li><p class="numeral sm">Gaps</p><p class="src-name">What is not covered</p>'
              '<p class="small muted">People (no individuals are shown), most state and local agencies, private '
              "lawsuits, credit or financial health, and anything outside each source's time window.</p></li>\n"
              '<li><p class="numeral sm">A&nbsp;B&nbsp;C</p><p class="src-name">Every match is graded</p>'
              '<p class="small muted">Matches use the name and place written in the record. Possible matches (C) '
              "are shown apart and never counted. " + e(NOT_A_VERDICT) + "</p></li>\n"
              "</ul>\n"
              '<p class="after-steps"><a class="box ink lim-link" href="/method/">Method, sources and limits</a></p>\n'
              "</section>\n")

    directory = ('<section class="wrap rule sec" aria-labelledby="h-dir">\n<div class="grid stack dir-head">\n'
                 '<div class="span7"><h2 class="big" id="h-dir">Companies with the most public records</h2></div>\n'
                 f'<div class="span5"><p class="lead">{s["families"]:,} company families have public records. '
                 f"The {min(10, len(listing)):,} below have the most; large companies with many sites usually do.</p></div>\n</div>\n"
                 + _az(ctx["letters"], "/companies/")
                 + _dir_table(listing[:10])
                 + '<div class="after-table"><p class="small muted">Confirmed records only (grades A and B). '
                   "Possible matches are listed apart on each company page and are never counted.</p>"
                   f'<a class="box blue" href="/companies/">Browse all {len(listing):,} listed companies</a></div>\n'
                 "</section>\n")
    desc = f"{config.PRODUCT}: {ABOUT}"
    geo = ""
    if ctx.get("by_state"):
        geo = ('<section class="wrap rule sec" aria-labelledby="h-geo">\n<div class="grid stack">\n'
               '<div class="span5 between"><div><h2 class="big" id="h-geo">Where the companies are</h2>'
               '<p class="lead muted lead-gap">Confirmed records by the headquarters state of each parent company. '
               "Pick a state to see its companies.</p></div>"
               '<div class="pair"><a class="box blue" href="/states/">Browse by state</a>'
               '<a class="box ink" href="/agencies/">Browse by agency</a></div></div>\n'
               f'<div class="start7">{map_svg(ctx["by_state"])}{_map_legend()}</div>\n</div>\n</section>\n')
    return page(config.PRODUCT, hero + get + when + read + limits + directory + _highlights_html(ctx) + geo
                + _faq_html() + _builders(), description=desc, current="home")


# ---------------------------------------------------------------- directory

def directory_html(ctx: dict) -> str:
    s, listing = ctx["stats"], ctx["listing"]
    body = ('<section class="wrap page-head" aria-labelledby="h-dir">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-dir">Companies</h1></div>\n'
            f'<div class="span5"><p class="lead lead-b">Each company family is a parent and the companies it owns. The '
            f"{len(listing):,} with the most public records are listed here; search covers all {s['families']:,}.</p>\n"
            + _search_form("q") + "</div>\n</div>\n"
            + _az(ctx["letters"], "")
            + '<div class="chips sorts" data-sorts hidden><span class="small muted">Sort by</span>'
              '<button type="button" aria-pressed="true" data-s="r">Most records</button>'
              '<button type="button" aria-pressed="false" data-s="p">Largest penalties</button>'
              '<button type="button" aria-pressed="false" data-s="k">A to Z</button></div>\n'
              '<p class="small muted filter-note" data-filter-note hidden></p>\n'
            "</section>\n"
            '<section class="wrap sec tight" aria-label="Ranked list">\n'
            + _dir_table(listing)
            + '<p class="small muted after-note">Ranked by confirmed records (grades A and B). Penalties are the '
              "amounts stated in the source records. Entities is the number of legal entities in the family.</p>\n"
            "</section>\n" + _builders())
    return page("Companies", body, current="companies",
                description=f"Company families with the most public records, ranked. {config.PRODUCT}: {ABOUT}")


# ---------------------------------------------------------------- company page

def _title_class(name: str) -> str:
    n = len(name)
    return "title-xl" if n <= 18 else "title-lg" if n <= 34 else "title-md" if n <= 60 else "title-sm"


def member_anchor(entity_id: str) -> str:
    return "m-" + (re.sub(r"[^a-z0-9]+", "-", (entity_id or "").lower()).strip("-") or "x")


def relation(m: dict | None) -> str:
    """A member's place relative to the page's company, which is the top of the family."""
    if not m:
        return "in this family"
    if m.get("is_top"):
        return "this company"
    chain = m.get("chain_to_top") or []
    if len(chain) == 1:
        return "subsidiary"
    if chain:
        return f"subsidiary of {nice_name(chain[0]['parent_name'])}"
    return "in this family"


def rows_html(rows: list[dict], top: str, table_id: str, members: dict | None = None) -> str:
    """members: entity_id -> member, to link each row to the family member it attaches to."""
    members = members or {}
    out = [f'<div class="scroll"><table class="recs" id="{table_id}">\n<thead><tr><th scope="col">Date</th>'
           '<th scope="col">Record</th><th scope="col" class="r">Amount</th>'
           '<th scope="col">Name in the record</th><th scope="col">Attached to, and why</th></tr></thead>\n<tbody>\n']
    for r in rows:
        label, _group, _ex = kind_of(r)
        ag = agency_short(r["agency"])
        meta = ("Employer summary · compiled by FastDOL" if is_employer_summary(r)
                else label if label == ag else f'{label} · {ag or "agency not given"}')
        title = (f'<span class="small kind">{e(meta)}</span><br>'
                 f'<a href="{e(r["official_url"])}" rel="noopener">{e(r["title"] or r["record_id"])}</a>')
        if r.get("location"):
            title += f'<br><span class="small muted">{e(r["location"])}</span>'
        if r.get("summary_label"):
            title += f'<br><strong class="flag">{e(r["summary_label"])}</strong>'
            if r.get("summary_parts"):
                title += parts_html(r["summary_parts"], r.get("summary"))
            elif r.get("summary"):
                title += f'<br><span class="small">{e(r["summary"])}</span>'
        if r.get("note_label"):
            title += f'<br><span class="small strong">{e(r["note_label"])}</span>'
            if r.get("summary"):
                title += f'<br><span class="small">{e(r["summary"])}</span>'
            if r.get("more_url"):
                title += f'<br><a class="small" href="{e(r["more_url"])}" rel="noopener">Obligations on Decretal</a>'
        if r["status"] and not r.get("note_label"):
            title += f'<br><span class="small muted">Status: {e(r["status"])}</span>'
        if r.get("same_matter_records"):
            also = " · ".join(f'<a href="{e(o["official_url"])}" rel="noopener">{e(o["title"] or o["record_id"])}</a>'
                              for o in r["same_matter_records"])
            title += (f'<br><strong class="flag">{e(SAME_MATTER_LABEL)}</strong>'
                      f'<br><span class="small muted">Also filed as: {also}</span>')
        m = members.get(r["matched_entity_id"])
        who = nice_name(r["matched_entity"] or (m or {}).get("name") or "")
        link = f'<a href="#{member_anchor(r["matched_entity_id"])}">{e(who)}</a>' if m else e(who)
        rel = relation(m) + (", under a former name" if via_former_name(r.get("evidence")) else "")
        why = r.get("match_why") or match_why(r["grade"], r.get("method"), r.get("evidence"))
        grade = e(r["grade"])
        att = (f'{link}<br><span class="small rel">{e(rel)}</span><br>'
               f'<span class="small muted">{e(why)}</span> '
               f'<span class="pill g-{grade.lower()}" title="{e(GRADE_TEXT.get(r["grade"], ""))}">{grade}</span>')
        if r["predates_recorded_ownership"]:
            att += f'<br><strong class="flag">before recorded ownership by {e(top)}</strong>'
        undated = "summary, undated" if r.get("summary_label") else "undated"
        pen = r["penalty_usd"]
        same = " same" if search_key(r["party_name"]) == search_key(r["matched_entity"] or (m or {}).get("name")) else ""
        out.append(f'<tr data-p="{1 if pen else 0}" data-v="{pen or 0:g}" data-a="{e(r["agency"])}">'
                   f'<td data-h="Date" class="nw c-date">{e(r["event_date"] or undated)}</td>'
                   f'<td data-h="Record" class="c-rec">{title}</td>'
                   f'<td data-h="Amount" class="r c-amt">{e(money(pen)) if pen is not None else ""}</td>'
                   f'<td data-h="Named as" class="c-name{same}">{e(r["party_name"])}</td>'
                   f'<td data-h="Attached to" class="c-att">{att}</td></tr>\n')
    out.append("</tbody>\n</table></div>\n")
    return "".join(out)


def agency_short(agency: str | None) -> str:
    return AGENCY_INFO.get(agency or "", (agency or "",))[0]


def fig(value, is_money: bool) -> str:
    if isinstance(value, str):
        return value
    return money(value) if is_money else f"{value:,}"


def parts_html(parts: list[dict], prose: str | None = None) -> str:
    """An employer summary's figures, one small block per agency; nothing is added across agencies."""
    blocks = "".join(
        f'<div class="sp-a"><p class="sp-h">{e(p["agency"])}</p><dl>'
        + "".join(f'<div><dt>{e(i["label"])}</dt><dd>{e(fig(i["value"], i["money"]))}</dd></div>' for i in p["items"])
        + "</dl></div>" for p in parts)
    tip = f' title="{e(prose)}"' if prose else ""
    return f'<div class="sp"{tip}>{blocks}</div>'


def kinds_html(records: list[dict]) -> str:
    """'What these records are': one plain line per kind of record on the page, grouped."""
    groups: dict[str, dict[str, list]] = {}
    for r in records:
        label, group, ex = kind_of(r)
        groups.setdefault(group, {}).setdefault(label, [0, ex])[0] += 1
    if not groups:
        return ""
    out = ['<details class="kinds" open data-fold-phone><summary><h3 class="tile-h">What these records are</h3></summary>'
           '<div class="kinds-g">']
    for g in [*GROUPS, SUMMARY_GROUP, "Other"]:
        if g not in groups:
            continue
        items = "".join(f'<dt>{e(label)} <span class="v">{n:,}</span></dt>'
                        + (f"<dd>{e(ex)}</dd>" if ex else "")
                        for label, (n, ex) in sorted(groups[g].items(), key=lambda kv: (-kv[1][0], kv[0])))
        out.append(f'<div class="kg"><p class="small kg-h">{e(g)}</p><dl>{items}</dl></div>')
    out.append("</div></details>\n")
    return "".join(out)


def how_made_html() -> str:
    grades = "".join(f"<li>{e(t)}</li>" for t in GRADE_TEXT.values())
    return (f'<h2 class="mid" id="h-made">How this page was made</h2>\n<p>{e(HOW_MADE)}</p>\n'
            f'<ul class="plain">{grades}</ul>\n<p><a class="text-link" href="/method/">Read the full method</a></p>\n')


def _filters(records: list[dict]) -> str:
    agencies: dict[str, int] = {}
    for r in records:
        if r["agency"]:
            agencies[r["agency"]] = agencies.get(r["agency"], 0) + 1
    with_pen = sum(1 for r in records if r["penalty_usd"])
    out = [f'<div class="chips" data-filters="recs" hidden>'
           f'<button type="button" aria-pressed="true" data-f="all">All {len(records):,}</button>']
    if 0 < with_pen < len(records):
        out.append(f'<button type="button" aria-pressed="false" data-f="p">With a penalty {with_pen:,}</button>')
    if len(agencies) > 1:
        for a, n in sorted(agencies.items(), key=lambda kv: (-kv[1], kv[0]))[:5]:
            out.append(f'<button type="button" aria-pressed="false" data-f="a" data-v="{e(a)}">{e(agency_short(a))} {n:,}</button>')
    out.append("</div>\n")
    if 0 < with_pen:
        out.append('<div class="chips rsort" data-order="recs" hidden><span class="small muted">Order</span>'
                   '<button type="button" aria-pressed="true" data-o="d">Newest first</button>'
                   '<button type="button" aria-pressed="false" data-o="v">Largest amount first</button></div>\n')
    return "".join(out)


# ---------------------------------------------------------------- states, agencies, compare

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
# A tile map: every state the same size, placed roughly where it sits. (column, row)
TILES = {
    "AK": (0, 0), "ME": (10, 0), "VT": (9, 1), "NH": (10, 1),
    "WA": (0, 2), "ID": (1, 2), "MT": (2, 2), "ND": (3, 2), "MN": (4, 2), "IL": (5, 2), "WI": (6, 2), "MI": (7, 2),
    "NY": (8, 2), "RI": (9, 2), "MA": (10, 2),
    "OR": (0, 3), "NV": (1, 3), "WY": (2, 3), "SD": (3, 3), "IA": (4, 3), "IN": (5, 3), "OH": (6, 3), "PA": (7, 3),
    "NJ": (8, 3), "CT": (9, 3),
    "CA": (0, 4), "UT": (1, 4), "CO": (2, 4), "NE": (3, 4), "MO": (4, 4), "KY": (5, 4), "WV": (6, 4), "VA": (7, 4),
    "MD": (8, 4), "DE": (9, 4),
    "AZ": (1, 5), "NM": (2, 5), "KS": (3, 5), "AR": (4, 5), "TN": (5, 5), "NC": (6, 5), "SC": (7, 5), "DC": (8, 5),
    "OK": (3, 6), "LA": (4, 6), "MS": (5, 6), "AL": (6, 6), "GA": (7, 6),
    "HI": (0, 7), "TX": (3, 7), "FL": (8, 7),
}
STATE_LIST_CAP = 150


def map_svg(by_state: dict, *, link: bool = True) -> str:
    """Tile map of confirmed records by headquarters state, five shades by rank."""
    vals = sorted(v["records"] for v in by_state.values() if v["records"])
    def shade(n):
        if not n or not vals:
            return 0
        rank = sum(1 for v in vals if v <= n) / len(vals)
        return 1 + min(3, int(rank * 4 - 1e-9))
    size, gap = 54, 5
    w, h = 11 * (size + gap) - gap, 8 * (size + gap) - gap
    out = [f'<svg class="chart usmap" viewBox="0 0 {w} {h}" role="img" aria-label="Map of the United States, each '
           'state shaded by the confirmed records of companies headquartered there">']
    for st, (cx, cy) in sorted(TILES.items()):
        n = by_state.get(st, {}).get("records", 0)
        x, y = cx * (size + gap), cy * (size + gap)
        k = shade(n)
        inner = (f'<rect class="m{k}" x="{x}" y="{y}" width="{size}" height="{size}"/>'
                 f'<text class="mt{k} m-st" x="{x + 8}" y="{y + 22}">{st}</text>'
                 f'<text class="mt{k} m-n" x="{x + 8}" y="{y + size - 9}">{compact(n) if n else ""}</text>'
                 f'<title>{e(STATES[st])}: {n:,} confirmed records</title>')
        out.append(f'<a href="/states/{st.lower()}/" data-st="{st.lower()}">{inner}</a>' if link and n
                   else f'<g data-st="{st.lower()}">{inner}</g>')
    out.append("</svg>")
    return "".join(out)


def _map_legend() -> str:
    return ('<p class="small muted legend"><span class="sw m1"></span>fewest<span class="sw m2"></span>'
            '<span class="sw m3"></span><span class="sw m4"></span>most confirmed records, by headquarters state. '
            'Select a state to open its page.</p>')


def states_html(ctx: dict) -> str:
    by_state = ctx["by_state"]
    rows = []
    top = max((v["records"] for v in by_state.values()), default=0)
    for i, (st, v) in enumerate(sorted(by_state.items(), key=lambda kv: (-kv[1]["records"], kv[0])), 1):
        rows.append(f'<tr data-k="{e(STATES[st].lower())} {st.lower()}"><td class="r n">{i}</td>'
                    f'<td><a href="/states/{st.lower()}/">{e(STATES[st])}</a></td>'
                    f'<td class="r">{v["families"]:,}</td><td class="r">{v["records"]:,}</td>'
                    f'<td class="barcol">{share_svg(v["records"], top)}</td>'
                    f'<td class="r">{e(money(v["penalty_usd"]) or "none")}</td></tr>\n')
    body = ('<section class="wrap page-head" aria-labelledby="h-st">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-st">Records by state</h1></div>\n'
            '<div class="span5"><p class="lead lead-b">Company families grouped by the state of the parent company\'s '
            "headquarters. A record can concern a site in another state.</p></div>\n</div>\n</section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            f'<div class="span7">{map_svg(by_state)}{_map_legend()}</div>\n'
            '<div class="span5">'
            '<div class="search st-search" role="search" data-st-search hidden>'
            '<label class="vh" for="st-q">Find a state</label>'
            '<input id="st-q" type="search" autocomplete="off" spellcheck="false" placeholder="Find a state" '
            'aria-controls="st-table"></div>\n'
            '<p class="small muted st-note" data-st-note role="status" aria-live="polite" hidden></p>\n'
            '<div class="scroll"><table class="dir" id="st-table" data-st-table>\n<thead><tr><th scope="col" class="r">#</th>'
            '<th scope="col">State</th><th scope="col" class="r">Companies</th><th scope="col" class="r">Records</th>'
            '<th scope="col" class="barcol"><span class="vh">Share of the largest</span></th>'
            '<th scope="col" class="r">Penalties</th></tr></thead>\n<tbody>\n' + "".join(rows)
            + "</tbody>\n</table></div>\n"
            '<p class="more" data-st-more hidden><button type="button" class="box" aria-expanded="false" '
            'aria-controls="st-table"></button></p>'
            "</div>\n</div></section>\n")
    return page("Records by state", body, current="states",
                description=f"Company families and their public records, by the headquarters state of the parent. {config.PRODUCT}: {ABOUT}")


def state_html(st: str, info: dict) -> str:
    name = STATES[st]
    fams = info["list"]
    top = max((recs_of(f) for f in fams), default=0)
    rows = []
    for i, f in enumerate(fams, 1):
        rows.append(f'<tr><td class="r n">{i}</td><td><a href="{e(company_href(f["slug"], f["tier"]))}">'
                    f'{e(nice_name(f["name"]))}</a>{"<br><span class=\"small muted\">" + e(f["city"]) + "</span>" if f.get("city") else ""}</td>'
                    f'<td class="r">{recs_of(f):,}{_summ_note(f)}</td><td class="barcol">{share_svg(recs_of(f), top)}</td>'
                    f'<td class="r">{e(money(f["penalty_total_usd"]) or "none")}</td></tr>\n')
    more = (f'<p class="small muted after-note">The {len(fams):,} companies with the most records are listed, of '
            f'{info["families"]:,} in {e(name)}. Search finds the rest.</p>\n' if info["families"] > len(fams) else "")
    body = ('<section class="wrap page-head" aria-labelledby="h-st">\n'
            '<nav class="crumbs small" aria-label="Breadcrumb"><a href="/states/">States</a> / '
            f"<span>{e(name)}</span></nav>\n"
            '<div class="grid stack head-row">\n'
            f'<div class="span7"><h1 class="giant title-md" id="h-st">{e(name)}</h1></div>\n'
            f'<div class="span5"><p class="lead lead-b">Company families whose parent is headquartered in {e(name)}.'
            "</p>\n" + _search_form("q") + "</div>\n</div>\n</section>\n"
            '<section class="wrap rule nums" aria-label="Totals">\n<div class="grid stack">\n'
            f'<div class="span4"><p class="numeral">{info["families"]:,}</p><p class="small cap">Company families<br>'
            "with records on file</p></div>\n"
            f'<div class="span4"><p class="numeral">{compact(info["records"])}</p><p class="small cap">Confirmed records'
            "<br>match grades A and B</p></div>\n"
            f'<div class="span4"><p class="numeral" title="{e(money(info["penalty_usd"]))}">'
            f'{compact(info["penalty_usd"], "$")}</p><p class="small cap">Penalties on record<br>as stated in the '
            "source records</p></div>\n</div>\n</section>\n"
            '<section class="wrap rule sec tight">\n<div class="scroll"><table class="dir">\n<thead><tr>'
            '<th scope="col" class="r">#</th><th scope="col">Company family</th><th scope="col" class="r">Records</th>'
            '<th scope="col" class="barcol"><span class="vh">Share of the largest</span></th>'
            '<th scope="col" class="r">Penalties</th></tr></thead>\n<tbody>\n' + "".join(rows)
            + f"</tbody>\n</table></div>\n{more}</section>\n")
    return page(f"{name} company records", body, current="states",
                description=f"Company families headquartered in {name} and the public records tied to them. {config.PRODUCT}: {ABOUT}")


AGENCY_LIST_CAP = 100
AGENCY_INFO = {
    "PHMSA": ("PHMSA", "Pipeline and Hazardous Materials Safety Administration", "Pipeline safety enforcement cases against pipeline operators, open and closed."),
    "DEA": ("DEA", "Drug Enforcement Administration", "Decisions on the controlled-substance registrations of pharmacies, distributors and other firms, from the Federal Register."),
    "FCC": ("FCC", "Federal Communications Commission", "Proposed fines, fines, consent decrees and citations whose headline names a company."),
    "DOT": ("DOT", "Department of Transportation", "Aviation consumer protection orders against airlines and ticket agents."),
    "FERC": ("FERC", "Federal Energy Regulatory Commission", "Civil penalty actions against energy companies since 2007, mostly approved settlements, read from archived copies of the Commission's year pages."),
    "BSEE": ("BSEE", "Bureau of Safety and Environmental Enforcement", "Incidents of noncompliance issued to offshore oil and gas operators, added up per operator and year. A summary row counts many notices together and is not a single action."),
    "CA AG": ("California AG", "California Attorney General", "Privacy enforcement actions against companies, and press releases naming a company settled with or sued."),
    "PA AG": ("Pennsylvania AG", "Pennsylvania Attorney General", "Press releases naming a company settled with or sued."),
    "OH AG": ("Ohio AG", "Ohio Attorney General", "Press releases naming a company settled with or sued."),
    "NY AG": ("New York AG", "New York Attorney General", "Press releases naming a company settled with or sued."),
    "WA AG": ("Washington AG", "Washington Attorney General", "Press releases naming a company settled with or sued."),
    "TX AG": ("Texas AG", "Texas Attorney General", "Press releases naming a company settled with or sued."),
    "EPA": ("EPA", "Environmental Protection Agency",
            "Civil enforcement cases under federal environmental law, from the EPA's ECHO database."),
    "Multiple agencies (FastDOL compilation)": (
        "Employer summaries", "Employer summaries (several agencies)",
        "Per-employer totals at OSHA, WHD, MSHA, EPA and NLRB, compiled by FastDOL. A summary row counts many "
        "records together, has no date and is not a single action."),
    "FTC": ("FTC", "Federal Trade Commission",
            "Orders and agreements, and cases the FTC filed in federal court against a company. Each order's obligations are tracked by the sister project Decretal."),
    "HHS-OIG": ("HHS-OIG", "Health and Human Services, Office of Inspector General",
                "Exclusions from federal health care programmes, civil money penalties and corporate integrity agreements."),
    "DOJ": ("DOJ", "Department of Justice",
            "Press releases whose headline names a company as the subject of a case or settlement, notices of proposed consent decrees published in the Federal Register, and federal criminal and civil cases brought by the United States against a company, corporate cases listed in the Department's Corporate Crime Case Database, and the Fraud Section's list of Foreign Corrupt Practices Act cases against companies. A filed case is an allegation, not a finding."),
    "SEC": ("SEC", "Securities and Exchange Commission",
            "Litigation releases and administrative proceedings that name a company, civil cases the SEC filed in federal court against a company, and the SEC's list of Foreign Corrupt Practices Act cases."),
    "FRB": ("Fed", "Federal Reserve Board",
            "Enforcement actions against banking organisations, from the Board's published list."),
    "OCC": ("OCC", "Office of the Comptroller of the Currency",
            "Enforcement actions against national banks, federal savings associations and their service providers, from the OCC's published list."),
    "NRC": ("NRC", "Nuclear Regulatory Commission",
            "Escalated enforcement actions issued to nuclear reactor licensees, listed under the plant they concern."),
    "CFPB": ("CFPB", "Consumer Financial Protection Bureau",
             "Enforcement actions listed by the Bureau."),
    "FDA": ("FDA", "Food and Drug Administration",
            "Warning letters and product recalls since 2016. A warning letter states the agency's concerns and is not a final finding."),
    "CPSC": ("CPSC", "Consumer Product Safety Commission",
             "Product recalls since 2016, listed under the makers, importers, distributors and sellers named, and civil penalty settlements, mostly for late reporting of product hazards."),
    "OFAC": ("OFAC", "Treasury, Office of Foreign Assets Control",
             "Civil penalties and settlements under US sanctions rules."),
    "MSHA": ("MSHA", "Mine Safety and Health Administration",
             "Per-mine summaries of assessed violations. A summary row counts many violations together "
             "and is not a single enforcement action."),
    "OSHA": ("OSHA", "Occupational Safety and Health Administration",
             "Workplace inspections from the last year with the largest penalties."),
    "WHD": ("WHD", "Labor Department, Wage and Hour Division",
            "Wage and hour compliance actions from the last two years."),
    "CMS": ("CMS", "Centers for Medicare and Medicaid Services",
            "Fines and payment denials against nursing homes over the last three years."),
    "NHTSA": ("NHTSA", "National Highway Traffic Safety Administration",
              "Vehicle and equipment safety recalls since 2010, listed under the manufacturer, and defect investigations (preliminary evaluations, engineering analyses, recall queries). An investigation is not a finding."),
    "CFTC": ("CFTC", "Commodity Futures Trading Commission",
             "Enforcement actions published by the regulator of futures, options and swaps markets."),
    "EEOC": ("EEOC", "Equal Employment Opportunity Commission",
             "Employment discrimination suits the Commission filed in federal court, and its press releases on suits, settlements and consent decrees with a named company. A filed case is an allegation, not a finding."),
    "NLRB": ("NLRB", "National Labor Relations Board",
             "Unfair labor practice charges filed against employers. A charge is an allegation, not a finding."),
    "NYDFS": ("NY DFS", "New York State Department of Financial Services",
              "Enforcement actions against banks and financial firms regulated by New York State."),
    "UK FCA": ("UK FCA", "Financial Conduct Authority, United Kingdom",
               "Fines published by the United Kingdom's financial regulator. Amounts are in pounds and are not totalled here."),
    "HHS-OCR": ("HHS-OCR", "Health and Human Services, Office for Civil Rights", "HIPAA resolution agreements and civil money penalties with health care organisations and their business associates."),
    "FinCEN": ("FinCEN", "Financial Crimes Enforcement Network",
               "Civil money penalties and consent orders under the Bank Secrecy Act against banks, money services businesses, casinos and other financial institutions."),
    "OFCCP": ("OFCCP", "Office of Federal Contract Compliance Programs",
              "Conciliation agreements with federal contractors. An agreement resolves findings from a compliance review."),
    "GSA": ("SAM", "General Services Administration, SAM.gov exclusions",
            "Firms currently excluded from federal contracts and assistance."),
}


def _agency_id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agency"


SUMMARY_LIST_CAP = 50
SUMMARY_TABLE_CAP = 300
SUMMARY_SECTION = "Employer summaries (compiled by FastDOL)"


def _summary_rows_for(summ: dict, agency: str) -> list[dict]:
    """The rows with figures at one agency, largest first by the agency's money column (else its first column)."""
    cols = summ["columns"][agency]
    key = next((k for k, _l, m in cols if m), cols[0][0])
    rows = [r for r in summ["rows"] if agency in r["figures"]]
    return sorted(rows, key=lambda r: (-(r["figures"][agency].get(key) or 0), r["employer"], r["slug"]))


def _summary_table(summ: dict, agencies: list[str], rows: list[dict], *, table_id: str = "", cls: str = "dir") -> str:
    """Employer, location, then one column group per agency. Blank cells: no figure at that agency."""
    groups = "".join(f'<th scope="colgroup" colspan="{len(summ["columns"][a])}" class="sg">{e(a)}</th>' for a in agencies)
    heads = "".join(f'<th scope="col" class="r{" sg" if i == 0 else ""}">{e(label)}</th>'
                    for a in agencies for i, (_k, label, _m) in enumerate(summ["columns"][a]))
    two = len(agencies) > 1
    out = [f'<div class="scroll"><table class="{cls} sumtab"{f" id={chr(34)}{table_id}{chr(34)}" if table_id else ""}>\n<thead>'
           + (f'<tr><th scope="col" colspan="2"></th>{groups}</tr>' if two else "")
           + f'<tr><th scope="col">Employer and company family</th><th scope="col">Location</th>{heads}</tr></thead>\n<tbody>\n']
    for r in rows:
        cells = []
        for a in agencies:
            vals = r["figures"].get(a) or {}
            for i, (k, label, is_money) in enumerate(summ["columns"][a]):
                v = vals.get(k)
                cells.append(f'<td data-h="{e(a + " " + label.lower())}" class="r{" sg" if i == 0 else ""}">'
                             f'{e(fig(v, is_money)) if v is not None else ""}</td>')
        out.append(f'<tr><td data-h="Employer">{e(nice_name(r["employer"]))}<br><a class="small" '
                   f'href="{e(company_href(r["slug"], r["tier"]))}">{e(nice_name(r["family"]))}</a></td>'
                   f'<td data-h="Location">{e(r["location"])}</td>{"".join(cells)}</tr>\n')
    out.append("</tbody>\n</table></div>\n")
    return "".join(out)


def _agency_summaries_html(summ: dict, agency: str, official: int, aid: str) -> str:
    if agency not in summ.get("columns", {}):
        return ""
    rows = _summary_rows_for(summ, agency)
    if not rows:
        return ""
    cols = summ["columns"][agency]
    key = next((label for _k, label, m in cols if m), cols[0][1])
    shown = rows[:SUMMARY_LIST_CAP]
    listed = (f"The {len(shown):,} with the largest {key.lower()} are listed, of {len(rows):,}; every row is on its "
              "company page." if len(rows) > len(shown) else f"All {len(rows):,} are listed.")
    return (f'<div class="ag-summ" id="{aid}-summaries">'
            f'<h3 class="mid">{e(SUMMARY_SECTION)}</h3>'
            f'<p class="small muted side-note wide">{len(rows):,} employer {"summary has" if len(rows) == 1 else "summaries have"} '
            f'{e(agency)} figures. They are counted apart from the {official:,} official {e(agency)} records above, '
            "which they overlap, and they have no dates. "
            '<a href="/agencies/employer-summaries/">What these rows are</a></p>'
            + _summary_table(summ, [agency], shown, cls="recs")
            + f'<p class="small muted after-note">{listed}</p></div>\n')


def agencies_html(ctx: dict) -> str:
    """One tab per agency. Without JavaScript every panel is shown, one after another. Employer summaries
    have their own page; each agency they have figures for shows them in a section apart from its records."""
    agencies = {a: v for a, v in ctx["by_agency"].items() if a != SUMMARY_AGENCY}
    summ = ctx.get("summaries") or {"rows": [], "per_agency": {}, "columns": {}}
    for a, n in summ.get("per_agency", {}).items():
        if n and a not in agencies:
            agencies[a] = {"families": 0, "records": 0, "penalty_usd": 0.0, "top": [], "by_decade": {}}
    order = sorted(agencies, key=lambda a: (-agencies[a]["records"], a))
    tabs, panels = [], []
    for a in order:
        v = agencies[a]
        short, full, what = AGENCY_INFO.get(a, (a, a, ""))
        aid = _agency_id(short)
        tabs.append(f'<a href="#{aid}" data-ag="{aid}"><span>{e(short)}</span>'
                    f'<span class="ag-n">{compact(v["records"])}</span></a>')
        top = max((f["n"] for f in v["top"]), default=0)
        rows = "".join(
            f'<tr data-i="{j}" data-n="{f["n"]}" data-p="{f["pen"] or 0}" data-k="{e(search_key(nice_name(f["name"])))}">'
            f'<td class="r n">{j}</td><td><a href="{e(company_href(f["slug"], f["tier"]))}">{e(nice_name(f["name"]))}'
            f'</a></td><td class="r">{f["n"]:,}{_summ_note({"summaries": f.get("s")})}</td><td class="barcol">{share_svg(f["n"], top)}</td>'
            f'<td class="r">{e(money(f["pen"]) or "none")}</td></tr>\n' for j, f in enumerate(v["top"], 1))
        bars = _decade_bars(v.get("by_decade") or {})
        chart = (f'<figure class="tile ag-chart"><figcaption><h3>Records by decade</h3></figcaption>'
                 f'{bars_svg(bars, f"{short}: confirmed records by decade", height=170)}</figure>' if len(bars) > 1 else "")
        listed = (f'The {len(v["top"]):,} company families with the most records are listed, of {v["families"]:,}. '
                  'Search covers the rest.'
                  if v["families"] > len(v["top"]) else f'All {v["families"]:,} company families are listed.'
                  if v["families"] else "No official records from this agency are tied to a company family in this build.")
        n_summ = summ.get("per_agency", {}).get(a, 0)
        summ_num = (f'<div><p class="numeral sm">{compact(n_summ)}</p><p class="small">employer summaries, '
                    f'<a href="#{aid}-summaries">counted apart</a></p></div>' if n_summ else "")
        if v.get("summaries"):              # MSHA mine and BSEE operator-year summaries: a number apart
            summ_num += (f'<div><p class="numeral sm">{compact(v["summaries"])}</p><p class="small">summary rows, '
                         "counted apart</p></div>")
        panels.append(
            f'<section class="wrap sec tight ag-panel" id="{aid}" data-ag-panel aria-labelledby="h-{aid}">\n'
            '<div class="grid stack">\n<div class="span5">'
            f'<h2 class="mid" id="h-{aid}">{e(full)}</h2>'
            + (f'<p class="small muted side-note wide">{e(what)}</p>' if what else "")
            + f'<div class="ag-nums{" n4" if summ_num else ""}">'
            f'<div><p class="numeral sm">{compact(v["records"])}</p><p class="small">official records, confirmed</p></div>'
            f'<div><p class="numeral sm">{v["families"]:,}</p><p class="small">company families</p></div>'
            f'<div><p class="numeral sm">{e(compact(v["penalty_usd"], "$")) if v["penalty_usd"] else "none"}</p>'
            '<p class="small">penalties stated</p></div>' + summ_num + '</div>'
            + chart + "</div>\n"
            '<div class="span7">'
            '<div class="ag-tools" data-ag-tools hidden>'
            f'<div class="search st-search"><label class="vh" for="q-{aid}">Find a company in {e(short)} records</label>'
            f'<input id="q-{aid}" type="search" autocomplete="off" spellcheck="false" '
            f'placeholder="Find a company in {e(short)} records"></div>'
            '<div class="chips" role="group" aria-label="Sort">'
            '<button type="button" data-s="n" aria-pressed="true">Most records</button>'
            '<button type="button" data-s="p" aria-pressed="false">Largest penalties</button>'
            '<button type="button" data-s="k" aria-pressed="false">A to Z</button></div></div>\n'
            '<div class="scroll"><table class="dir">\n<thead><tr><th scope="col" class="r">#</th>'
            '<th scope="col">Company family</th><th scope="col" class="r">Records</th>'
            '<th scope="col" class="barcol"><span class="vh">Share of the largest</span></th>'
            '<th scope="col" class="r">Penalties</th></tr></thead>\n<tbody>\n' + rows + "</tbody>\n</table></div>\n"
            '<p class="more ag-more" data-ag-more hidden><button type="button" class="box">Show more</button>'
            '<span class="small muted" data-ag-count></span></p>'
            f'<p class="small muted after-note">{listed}</p>'
            + _agency_summaries_html(summ, a, v["records"], aid)
            + "</div>\n</div>\n</section>\n")
    if summ.get("rows"):
        tabs.append(f'<a class="ag-sub" href="/agencies/employer-summaries/"><span>{e(SUMMARY_GROUP)}</span>'
                    f'<span class="ag-n">{compact(len(summ["rows"]))}</span></a>')
    body = ('<section class="wrap page-head" aria-labelledby="h-ag">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-ag">Records by agency</h1></div>\n'
            '<div class="span5"><p class="lead lead-b">Pick an agency to see what it publishes, in plain words, and the '
            "company families it names most.</p></div>\n</div>\n</section>\n"
            f'<nav class="ag-tabs n{min(len(tabs), 6)}{" many" if len(tabs) > 6 else ""}" data-ag-tabs aria-label="Agencies">{"".join(tabs)}</nav>\n'
            + "".join(panels))
    return page("Records by agency", body, current="agencies",
                description=f"Public records grouped by the agency that published them. {config.PRODUCT}: {ABOUT}")


def summaries_html(ctx: dict) -> str:
    """The employer summaries page: what the rows are, how many have figures at each agency, links to each
    agency's section, and one table with a column group per agency (rows with the most agencies first)."""
    summ = ctx.get("summaries") or {"rows": [], "per_agency": {}, "by_agencies": {}, "columns": {}}
    rows, agencies = summ["rows"], [a for a in summ["columns"] if summ["per_agency"].get(a)]
    per = bars_svg([(a, summ["per_agency"][a], f'{summ["per_agency"][a]:,}') for a in agencies],
                   "Employer summaries with figures at each agency", height=190)
    by_n = bars_svg([(f"{n} {'agency' if n == 1 else 'agencies'}", summ["by_agencies"].get(n, 0),
                      f'{summ["by_agencies"].get(n, 0):,}') for n in range(1, 6) if summ["by_agencies"].get(n)],
                    "Employer summaries by the number of agencies with figures", height=190)
    links = "".join(f'<a class="box mist" href="/agencies/#{_agency_id(agency_short(a))}">{e(a)}: '
                    f'{summ["per_agency"][a]:,} {"row" if summ["per_agency"][a] == 1 else "rows"}</a>' for a in agencies)
    ordered = sorted(rows, key=lambda r: (-sum(1 for a in r["figures"] if a in summ["columns"]), r["employer"], r["slug"]))
    shown = ordered[:SUMMARY_TABLE_CAP]
    listed = (f"The {len(shown):,} rows with figures at the most agencies are listed, of {len(rows):,}. Every row is on "
              "its company page and in the company's JSON and CSV." if len(rows) > len(shown)
              else f"All {len(rows):,} rows are listed.")
    body = ('<section class="wrap page-head" aria-labelledby="h-es">\n'
            '<nav class="crumbs small" aria-label="Breadcrumb"><a href="/agencies/">Agencies</a> / '
            f"<span>{e(SUMMARY_GROUP)}</span></nav>\n"
            '<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-es">Employer summaries</h1></div>\n'
            f'<div class="span5"><p class="lead lead-b">{e(SUMMARY_WHAT)}</p></div>\n</div>\n</section>\n'
            '<section class="wrap rule sec tight" aria-label="Counts"><div class="grid stack">\n'
            f'<div class="span4"><p class="numeral">{compact(len(rows))}</p><p class="small cap">confirmed employer '
            "summaries<br>tied to a company family</p>"
            '<p class="small muted side-note">Each row counts once under every agency it has figures for. They are '
            "never added to an agency's official records.</p></div>\n"
            f'<div class="span4"><figure class="tile"><figcaption><h3>Rows with figures at each agency</h3></figcaption>{per}'
            "</figure></div>\n"
            f'<div class="span4"><figure class="tile"><figcaption><h3>Rows by number of agencies</h3></figcaption>{by_n}'
            "</figure></div>\n</div></section>\n"
            '<section class="wrap rule sec tight" aria-labelledby="h-es-ag"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="h-es-ag">By agency</h2><p class="small muted side-note">Each agency '
            "page has a section with its own columns, next to its official records.</p></div>\n"
            f'<div class="span9"><p class="es-links">{links}</p></div>\n</div></section>\n'
            '<section class="wrap rule sec tight" aria-labelledby="h-es-all">\n'
            '<h2 class="mid es-h" id="h-es-all">All agencies side by side</h2>\n'
            '<p class="small muted after-note">One column group per agency, figures as FastDOL publishes them. A blank '
            "group means no figure at that agency, and a blank cell a zero or missing figure. Nothing is added up across "
            "agencies.</p>\n"
            + _summary_table(summ, agencies, shown, table_id="recs", cls="recs")
            + '<p class="small muted" data-count="recs" role="status" hidden></p>\n'
              '<p class="more" data-more="recs" hidden><button type="button" class="box mist" data-step>Show more'
              '</button><button type="button" class="text-btn" data-all>Show all</button></p>\n'
            + f'<p class="small muted after-note">{listed} Source: FastDOL, Cross-Agency Federal Violations Database '
              "(CC BY 4.0).</p>\n</section>\n")
    return page("Employer summaries", body, current="agencies",
                description=f"Employer summaries compiled by FastDOL, by agency. {config.PRODUCT}: {ABOUT}")


def compare_html(ctx: dict | None = None) -> str:
    listing = sorted((ctx or {}).get("listing") or [], key=lambda f: search_key(nice_name(f["name"])))
    options = "".join(f'<option value="{e(f["slug"])}">{e(nice_name(f["name"]))} ({recs_of(f):,})</option>'
                      for f in listing)
    picker = ('<div class="pick" data-pick hidden>\n<label class="small label" for="pick">Pick from the '
              f'{len(listing):,} companies with the most records</label>\n'
              '<div class="pick-row"><select id="pick"><option value="">Choose a company</option>'
              f'{options}</select><button type="button" class="box blue">Add to comparison</button></div>\n</div>\n'
              if listing else "")
    body = ('<section class="wrap page-head" aria-labelledby="h-cmp">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-cmp">Compare companies</h1></div>\n'
            '<div class="span5"><p class="lead lead-b">Put up to three company families side by side. Search for a '
            "company to add a column, or pick one from the list below.</p>\n" + _search_form("q", "Add a company")
            + "</div>\n</div>\n</section>\n"
            '<section class="wrap rule sec tight" aria-live="polite">\n<div class="cmp" data-compare>'
            '<p class="lead muted">No companies picked yet.</p></div>\n'
            '<noscript><p class="lead">Comparing needs JavaScript.</p></noscript>\n'
            '<p class="small muted after-note">Totals count confirmed records only (grades A and B). A larger company '
            "with more sites will usually have more records, so compare with care.</p>\n" + picker + "</section>\n")
    return page("Compare companies", body, current="compare",
                description=f"Compare the families and public records of up to three companies. {config.PRODUCT}: {ABOUT}")


def years_svg(records: list[dict], label: str) -> str:
    years: dict[int, int] = {}
    for r in records:
        d = r["event_date"] or ""
        if len(d) >= 4 and d[:4].isdigit() and 1960 <= int(d[:4]) <= 2099:
            years[int(d[:4])] = years.get(int(d[:4]), 0) + 1
    if len(years) < 3:
        return ""
    lo, hi = min(years), max(years)
    n = hi - lo + 1
    width, height, pad = 1000, 170, 24
    step = width / n
    bw = max(2.0, step - (3 if n <= 60 else 1))
    top = max(years.values())
    out = [f'<svg class="chart years" viewBox="0 0 {width} {height}" role="img" aria-label="{e(label)}">',
           f'<line class="c-axis" x1="0" x2="{width}" y1="{height - pad}" y2="{height - pad}"/>']
    for y in range(lo, hi + 1):
        v = years.get(y, 0)
        x = (y - lo) * step
        if v:
            h = max(2.0, (height - pad - 22) * v / top)
            cls = "c-bar hi" if v == top else "c-bar"
            out.append(f'<rect class="{cls}" x="{x:.1f}" y="{height - pad - h:.1f}" width="{bw:.1f}" height="{h:.1f}">'
                       f"<title>{y}: {v:,} record{'' if v == 1 else 's'}</title></rect>")
            if v == top:
                out.append(f'<text class="c-val" x="{x + bw / 2:.1f}" y="{height - pad - h - 6:.1f}" '
                           f'text-anchor="middle">{v:,}</text>')
        if y % (5 if n <= 45 else 10) == 0 or y in (lo, hi) and n <= 12:
            out.append(f'<text class="c-lab" x="{x + bw / 2:.1f}" y="{height - 6}" text-anchor="middle">{y}</text>')
    out.append("</svg>")
    return "".join(out)


def company_csv(c: dict) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["company_family", "list", "event_date", "agency", "title", "status", "penalty_usd", "named_party",
                "matched_entity", "match_grade", "before_recorded_ownership", "official_url", "source", "record_id",
                "counted_in_records"])

    def why_not(kind, r):
        """'yes' when the row counts in the page's records number (records_confirmed), else why not."""
        if kind != "confirmed":
            return "no: possible match"
        if r.get("summary_label"):
            return "no: summary, counted apart"
        if r.get("same_matter_as"):
            return f"no: same matter as {r['same_matter_as']}, amount counted once"
        return "yes"
    def safe(v):
        v = "" if v is None else str(v)
        return "'" + v if v[:1] in ("=", "+", "-", "@") else v      # no spreadsheet formulas
    for kind, rows in (("confirmed", c["records"]), ("possible", c["possible_matches"])):
        for r in rows:
            w.writerow([safe(c["display_name"]), kind, r["event_date"] or "", safe(r["agency"]), safe(r["title"]),
                        safe(r["status"]), "" if r["penalty_usd"] is None else r["penalty_usd"], safe(r["party_name"]),
                        safe(r["matched_entity"]), r["grade"], "yes" if r["predates_recorded_ownership"] else "",
                        r["official_url"], r["source"], r["record_id"], why_not(kind, r)])
    return buf.getvalue()


def _year(d) -> int | None:
    return int(d[:4]) if d and len(d) >= 4 and d[:4].isdigit() and 1960 <= int(d[:4]) <= 2099 else None


def _open_obligations(status: str | None) -> int:
    """Obligations in force or not yet due, from a Decretal status line ('5 obligations: 2 not_yet_due, ...')."""
    n = 0
    for k, word in re.findall(r"(\d+) ([a-z_]+)", status or ""):
        if word in ("not_yet_due", "in_force", "due_date_unknown"):
            n += int(k)
    return n


def glance_facts(c: dict, ref_date: str | None = None) -> dict:
    """The facts at the top of a company page, all counted from the page's own data."""
    recs = shown_records(c)
    total = recs_of(c["totals"])
    own = sum(recs_of(m) for m in c["members"] if m["is_top"])
    years = sorted(y for y in (_year(r["event_date"]) for r in recs if not r.get("summary_label")) if y)
    dated = [r for r in recs if _year(r["event_date"]) and (not ref_date or r["event_date"] <= ref_date)]
    ref = ref_date or (dated[0]["event_date"] if dated else None)
    big = sorted((r for r in recs if r["penalty_usd"] and not r.get("summary_label")),
                 key=lambda r: (-r["penalty_usd"], r["record_id"]))[:3]
    agencies = sorted(((a, recs_of(v)) for a, v in c["totals"]["by_agency"].items()
                       if a != SUMMARY_AGENCY and recs_of(v)), key=lambda kv: (-kv[1], kv[0]))
    ftc = [r for r in recs if r.get("note_label")]
    summ = [r for r in recs if r.get("summary_label")]
    emp = [r for r in recs if is_employer_summary(r)]
    emp_agencies: dict[str, int] = {}
    for r in emp:
        for p in r.get("summary_parts") or []:
            emp_agencies[p["agency"]] = emp_agencies.get(p["agency"], 0) + 1
    return {"total": total, "own": own, "years": (years[0], years[-1]) if years else None,
            "members_with": sum(1 for m in c["members"] if recs_of(m)),
            "kids_with": sum(1 for m in c["members"] if recs_of(m) and not m["is_top"]),
            "size": c.get("family_size") or len(c["members"]) or 1, "big": big,
            "latest": dated[0] if dated else None, "ref": ref, "agencies": agencies[:3],
            "ftc": len(ftc), "ftc_open": sum(1 for r in ftc if _open_obligations(r["status"])),
            "ftc_url": next((r["more_url"] for r in ftc if r.get("more_url")), None),
            "possible": c["totals"]["possible_match_count"],
            "summaries": c["totals"].get("summaries", len(summ)), "employer": len(emp), "employer_agencies": emp_agencies,
            "official": total,
            "predates": sum(1 for r in recs if r["predates_recorded_ownership"])}


def plain_reading(f: dict, name: str) -> str:
    if not f["total"]:
        return "No confirmed records. Only possible matches are on file, and they may concern a different business."
    if f["own"] == f["total"]:
        return f"Every record here names {name} itself."
    if f["own"] == 0:
        return f"All records here belong to subsidiaries, not to {name} itself."
    if f["total"] - f["own"] > f["own"]:
        return f"Most records here belong to subsidiaries, not to {name} itself."
    return f"Most records here name {name} itself; the rest belong to subsidiaries."


def _yr(r) -> str:
    return (r["event_date"] or "")[:4] or "undated"


def _glance_html(c: dict, f: dict, name: str) -> str:
    cells = []
    if f["size"] > 1:
        cells.append(("Place in the family", '<p class="gl-big">Ultimate parent</p>',
                      f"Top of a family of {f['size']:,} legal entities, as reported to the registries."))
    else:
        cells.append(("Place in the family", '<p class="gl-big">Single company</p>',
                      "No subsidiaries are on file in the registries."))
    cells.append(("Members with records", f'<p class="numeral sm">{f["members_with"]:,}<span class="of"> of {f["size"]:,}</span></p>',
                  "family members are named in at least one confirmed record."))
    span = (f"from {f['years'][0]} to {f['years'][1]}" if f["years"] and f["years"][0] != f["years"][1]
            else f"all in {f['years'][0]}" if f["years"] else "none dated")
    poss = f" Plus {f['possible']:,} possible {'match' if f['possible'] == 1 else 'matches'}, not counted." if f["possible"] else ""
    summ = (f" Plus {f['summaries']:,} undated {'summary' if f['summaries'] == 1 else 'summaries'}, counted apart."
            if f["summaries"] else "")
    cells.append(("Records", f'<p class="numeral sm">{f["official"]:,}</p>', f"confirmed, {span}.{summ}{poss}"))
    if f["big"]:
        items = "".join(f'<li><span class="strong">{e(money(r["penalty_usd"]))}</span> '
                        f'<span class="small muted">{e(r["agency"] or "")} · {e(_yr(r))}</span><br>'
                        f'<a class="small clamp2" href="{e(r["official_url"])}" rel="noopener" title="{e(r["title"] or r["record_id"])}">'
                        f'{e(r["title"] or r["record_id"])}</a></li>'
                        for r in f["big"])
        cells.append(("Largest stated amounts", f'<ul class="gl-list">{items}</ul>', ""))
    if f["latest"]:
        r = f["latest"]
        cells.append(("Most recent record", f'<p class="gl-big">{e(r["event_date"])}</p>',
                      None, f'{e(kind_of(r)[0])}: <a class="clamp2" href="{e(r["official_url"])}" rel="noopener" '
                            f'title="{e(r["title"] or r["record_id"])}">{e(r["title"] or r["record_id"])}</a>'))
    if f["agencies"]:
        items = "".join(f'<li><span>{e(agency_short(a) if a != "unknown" else "Agency not given")}</span>'
                        f'<span class="v">{n:,}</span></li>' for a, n in f["agencies"])
        cells.append(("Agencies that appear most", f'<ul class="gl-ag">{items}</ul>', ""))
    if f["employer"]:
        items = " · ".join(f"{a} {n:,}" for a, n in sorted(f["employer_agencies"].items(), key=lambda kv: (-kv[1], kv[0])))
        cells.append(("Employer summaries", f'<p class="numeral sm">{f["employer"]:,}</p>', None,
                      f'Rows compiled by FastDOL, with figures at {e(items) or "no agency"}. Not single actions; '
                      'see <a href="/agencies/employer-summaries/">what they are</a>.'))
    if f["ftc"]:
        more = (f' <a href="{e(f["ftc_url"])}" rel="noopener">Obligations on Decretal</a>' if f["ftc_url"] else "")
        cells.append(("FTC orders", f'<p class="numeral sm">{f["ftc"]:,}</p>', None,
                      f'{f["ftc_open"]:,} with obligations in force or not yet due, as tracked by Decretal.{more}'))
    lis = []
    for cell in cells:
        k, body, note = cell[0], cell[1], cell[2]
        note_html = cell[3] if len(cell) > 3 else (e(note) if note else "")
        lis.append(f'<li><p class="small gl-k">{e(k)}</p>{body}'
                   + (f'<p class="small muted gl-note">{note_html}</p>' if note_html else "") + "</li>\n")
    return ('<section class="wrap rule sec tight" aria-labelledby="h-glance">\n<div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="h-glance">At a glance</h2><p class="small muted side-note">'
            "Facts counted from the records on this page. No scores and no opinions.</p></div>\n"
            f'<div class="span9"><p class="lead glance-read">{e(plain_reading(f, name))}</p>'
            f'<ul class="gl">\n{"".join(lis)}</ul></div>\n</div>\n</section>\n')


def look_at(c: dict, f: dict, name: str) -> list[str]:
    """Three or four due diligence pointers, each computed from the page's data."""
    recs = shown_records(c)
    out = []
    by_kind: dict[str, set] = {}
    count: dict[str, int] = {}
    for r in recs:
        y = _year(r["event_date"])
        label = kind_of(r)[0]
        count[label] = count.get(label, 0) + 1
        if y:
            by_kind.setdefault(label, set()).add(y)
    rep = sorted(((k, ys) for k, ys in by_kind.items() if len(ys) >= 3), key=lambda kv: (-len(kv[1]), kv[0]))
    if rep:
        k, ys = rep[0]
        out.append(f"Repeated records of one kind: {count[k]:,} {k} records across {len(ys)} different years "
                   f"({min(ys)} to {max(ys)}). A pattern over years says more than any single record.")
    if f["ref"] and f["total"]:
        y = int(f["ref"][:4])
        n = sum(1 for r in recs if _year(r["event_date"]) and y - 2 <= _year(r["event_date"]) <= y
                and r["event_date"] <= f["ref"])
        out.append(f"Recent records: {n:,} of {f['official']:,} records are dated in the last three years of data "
                   f"({y - 2} to {y}). Older records may describe a company that has since changed.")
    if f["total"] and f["own"] != f["total"]:
        out.append(f"Exact company or relative: {f['own']:,} of {f['total']:,} records name {name} itself, and "
                   f"{f['total'] - f['own']:,} name {f['kids_with']:,} other family "
                   f"{'member' if f['kids_with'] == 1 else 'members'}. The Attached to column shows which.")
    if f["employer"] and len(out) < 3:
        out.append(f"Employer summaries: {f['employer']:,} undated "
                   f"{'row adds' if f['employer'] == 1 else 'rows add'} up records at several agencies, as compiled by "
                   "FastDOL. Read them as a pointer to the agencies' own records, not as extra cases.")
    if f["predates"]:
        out.append(f"Ownership dates: {f['predates']:,} {'record is' if f['predates'] == 1 else 'records are'} dated "
                   f"before the parent's recorded ownership of the named company, so the parent may not have owned it then.")
    elif f["possible"]:
        out.append(f"Possible matches: {f['possible']:,} more {'record shares' if f['possible'] == 1 else 'records share'} "
                   "a name with this family but could not be confirmed. They are listed apart and not counted.")
    out.append("Read the source: each title opens the official record, which is the authority. Status words are "
               "the source's own.")
    return out[:4]


def company_html(c: dict, ref_date: str | None = None) -> str:
    """ref_date: the newest record date in the build (no later than the build date), for 'recent'."""
    top = c["top_entity"]
    raw_name = c["display_name"]
    name = nice_name(raw_name)
    t = c["totals"]
    chips = ids_chips(top["identifiers"])
    if place(top["hq_city"], top["hq_state"]):
        chips.append(place(top["hq_city"], top["hq_state"]))
    chips_html = "".join(f"<li>{e(x)}</li>" for x in chips)
    dec = _decade_bars(t["by_decade"], key="records_confirmed" if "records_confirmed" in t else "records")
    n_summ = t.get("summaries") or 0
    if dec:
        tile = ('<figure class="tile blue"><figcaption><h2 class="tile-h">Confirmed records by decade</h2></figcaption>'
                + bars_svg(dec, f"Confirmed records for {raw_name} by decade", height=190)
                + f'<p class="capt">{recs_of(t):,} confirmed records'
                + (f' + {n_summ:,} {"summary" if n_summ == 1 else "summaries"}, counted apart' if n_summ else "")
                + ". Possible matches are not counted.</p></figure>")
    else:
        tile = ('<div class="tile blue"><h2 class="tile-h">No confirmed records</h2><p class="capt">Only possible '
                "matches are on file for this company family. They are listed below.</p></div>")
    f = glance_facts(c, ref_date)
    head = ('<section class="wrap page-head" aria-labelledby="h-name">\n'
            '<nav class="crumbs small" aria-label="Breadcrumb"><a href="/companies/">Companies</a> / '
            f"<span>{e(name)}</span></nav>\n"
            '<div class="grid stack">\n<div class="span8 between co-title">\n'
            f'<div><p class="small muted eyebrow">Company family and its public records</p>'
            f'<h1 class="giant {_title_class(name)}" id="h-name">{e(name)}</h1></div>\n'
            f'<div class="title-foot"><ul class="chips static" aria-label="Identifiers">{chips_html}</ul>'
            f'<p class="small actions"><a href="/compare/?c={e(c["slug"])}">Compare</a>'
            f'<a href="/api/v1/company/{e(c["slug"])}.csv">CSV</a>'
            f'<a href="/api/v1/company/{e(c["slug"])}.json">JSON</a></p></div>\n</div>\n'
            f'<div class="span4 vline">{tile}</div>\n</div>\n</section>\n')
    jump = [("h-glance", "Glance"), ("h-fam", "Family"), ("h-recs", "Records"), ("h-poss", "Possible")]
    out = [head, '<nav class="jump" aria-label="On this page" data-jump>'
           + "".join(f'<a href="#{i}">{t}</a>' for i, t in jump)
           + '<a class="jump-top" href="#top"><span aria-hidden="true">&uarr;</span> Top</a></nav>\n',
           _glance_html(c, f, name)]
    tips = "".join(f'<li><span class="n">{i}</span><span>{e(x)}</span></li>\n' for i, x in enumerate(look_at(c, f, name), 1))
    out.append('<section class="wrap rule sec tight" aria-labelledby="h-look">\n<div class="grid stack">\n'
               '<div class="span3"><h2 class="mid" id="h-look">What to look at</h2><p class="small muted side-note">'
               "A due diligence reading guide, written from this page's own numbers.</p></div>\n"
               f'<div class="span9"><ol class="list look">\n{tips}</ol></div>\n</div>\n</section>\n')

    members = {m["entity_id"]: m for m in c["members"]}
    kids = sorted((m for m in c["members"] if not m["is_top"] and recs_of(m)),
                  key=lambda m: (-recs_of(m), m["name"]))
    out.append('<section class="wrap rule sec tight" aria-labelledby="h-fam">\n<div class="grid stack">\n'
               '<div class="span3"><h2 class="mid" id="h-fam">Who owns whom</h2>'
               '<p class="small muted side-note">The family members named in these records. Ownership as reported '
               "to the entity registries, with the date each link was first recorded where one is given.</p></div>\n")
    if kids:
        out.append('<div class="span4 co-tree">'
                   + tree_svg(nice_name(top["name"]), [(nice_name(m["name"]), f"{recs_of(m):,}") for m in kids[:4]],
                              f"Ownership sketch of {top['name']} and the companies named most often in its records")
                   + "</div>\n<div class=\"span5\">")
    else:
        out.append('<div class="span9">')
    out.append('<ol class="list members" data-fold-list>\n')
    for i, m in enumerate(sorted(c["members"], key=lambda m: (not m["is_top"], -recs_of(m), m["name"])), 1):
        bits = [relation(m)]
        if place(m["hq_city"], m["hq_state"]):
            bits.append(place(m["hq_city"], m["hq_state"]))
        if ids_text(m["identifiers"]):
            bits.append(ids_text(m["identifiers"]))
        if len(m["chain_to_top"]) > 1:
            bits.append("owned via " + " then ".join(nice_name(h["parent_name"]) for h in m["chain_to_top"]))
        if m["owned_since"]:
            bits.append(f"ownership recorded since {m['owned_since']}")
        counts = f"{recs_of(m):,} record{'' if recs_of(m) == 1 else 's'}"
        if m.get("summaries"):
            counts += f" + {m['summaries']:,} {'summary' if m['summaries'] == 1 else 'summaries'}"
        if m["possible_match_count"]:
            counts += f", {m['possible_match_count']:,} possible"
        sub = f'<br><span class="small muted">{e("; ".join(bits))}</span>'
        out.append(f'<li id="{member_anchor(m["entity_id"])}"><span class="n">{i}</span><span>{e(nice_name(m["name"]))}{sub}</span>'
                   f'<span class="v">{e(counts)}</span></li>\n')
    out.append("</ol></div>\n</div>\n</section>\n")

    rows = shown_records(c)
    timeline = years_svg(rows, f"Confirmed records for {raw_name} by year")
    if timeline:
        out.append('<section class="wrap rule sec tight" aria-labelledby="h-years">\n<div class="grid stack">\n'
                   '<div class="span3"><h2 class="mid" id="h-years">Records by year</h2><p class="small muted side-note">'
                   "Confirmed records by the date the source gives. The tallest year is labelled.</p></div>\n"
                   f'<div class="span9">{timeline}</div>\n</div>\n</section>\n')
    out.append('<section class="wrap rule sec tight" aria-labelledby="h-recs">\n<div class="grid stack">\n'
               '<div class="span3"><h2 class="mid" id="h-recs">Records</h2><p class="small muted side-note">Newest '
               "first. Each title links to the official record. Each row shows the family member it is attached "
               "to and why.</p></div>\n"
               '<div class="span9">\n')
    if rows:
        out.append(kinds_html(rows))
        out.append(_filters(rows))
        out.append(rows_html(rows, name, "recs", members))
        out.append('<p class="small muted" data-count="recs" role="status" hidden></p>\n'
                   '<p class="more" data-more="recs" hidden><button type="button" class="box mist" data-step>Show more'
                   '</button><button type="button" class="text-btn" data-all>Show all</button></p>\n')
    else:
        out.append('<p class="lead">No confirmed records.</p>\n')
    if c["records_not_shown"]:
        out.append(f'<p class="small muted">{c["records_not_shown"]:,} more records are in the data file.</p>\n')
    out.append("</div>\n</div>\n</section>\n")

    pm = t["possible_match_count"]
    out.append('<section class="wrap rule sec tight" aria-labelledby="h-poss">\n<div class="grid stack">\n'
               '<div class="span3"><h2 class="mid" id="h-poss">Possible matches (not confirmed)</h2></div>\n'
               '<div class="span9"><p class="lead poss-lead">These records name a party with the same name as a '
               "company in this family but could not be confirmed. They may concern a different business and are "
               "not counted above.</p>\n")
    if c["possible_matches"]:
        out.append(f'<details class="poss"><summary>Show {len(c["possible_matches"]):,} possible '
                   f'{"match" if len(c["possible_matches"]) == 1 else "matches"}</summary>\n'
                   + rows_html(c["possible_matches"], name, "poss", members) + "</details>\n")
    else:
        out.append('<p class="small muted">None.</p>\n')
    if c["possible_matches_not_shown"]:
        out.append(f'<p class="small muted">{c["possible_matches_not_shown"]:,} more possible matches are not '
                   f"listed ({pm:,} in total).</p>\n")
    out.append("</div>\n</div>\n</section>\n")

    out.append('<section class="wrap rule sec tight" aria-labelledby="h-made">\n<div class="grid stack">\n'
               '<div class="span3">')
    if c.get("sources"):
        out.append('<h2 class="mid" id="h-src">Sources</h2>\n<ul class="plain small">\n')
        for src in c["sources"]:
            out.append(f'<li><a href="{e(src["home_url"])}" rel="noopener">{e(src["name"])}</a> '
                       f'({e(src["publisher"])}). Licence: {e(src["licence"])}</li>\n')
        out.append("</ul>\n")
    out.append(f'<p class="small data-link"><a class="text-link" href="/api/v1/company/{e(c["slug"])}.json">This '
               'record as JSON</a><br>'
               f'<a class="text-link" href="/api/v1/company/{e(c["slug"])}.csv">Download the records as CSV</a><br>'
               f'<a class="text-link" href="/compare/?c={e(c["slug"])}">Compare with another company</a></p></div>\n'
               f'<div class="span9 prose">{how_made_html()}</div>\n</div>\n</section>\n')
    desc = (f"{name} and its corporate family: who owns whom, and {recs_of(t):,} public "
            f"record{'' if recs_of(t) == 1 else 's'} tied to any member, each linked to the official source.")
    return page(name, "".join(out), description=desc, current="companies",
                head=f'<link rel="alternate" type="application/json" href="/api/v1/company/{e(c["slug"])}.json">\n')


def tail_html() -> str:
    body = ('<div id="company" data-tail>\n<section class="wrap page-head"><p class="lead">Loading the record.</p>'
            "</section>\n</div>\n"
            '<noscript><section class="wrap"><p class="lead">This page needs JavaScript. The same data is at '
            '<a href="/docs/">the API</a>.</p></section></noscript>\n'
            f'<section class="wrap rule sec tight"><div class="grid stack"><div class="span3"></div>'
            f'<div class="span9 prose">{how_made_html()}</div></div></section>\n')
    return page("Company family", body, current="companies",
                description=f"A company family and its public records. {config.PRODUCT}: {ABOUT}")


# ---------------------------------------------------------------- method, docs, 404

def _match_card(grade: str, title: str, checks: list[tuple[str, str, str]], verdict: str) -> str:
    """One worked example: what the record says, what the registry says, and whether they agree."""
    rows = "".join(f'<tr><th scope="row">{e(k)}</th><td>{e(a)}</td><td>{e(b)}</td></tr>' for k, a, b in checks)
    return (f'<li class="mcard"><p class="mcard-h"><span class="pill g-{grade.lower()}">{grade}</span>{e(title)}</p>'
            '<table class="mini"><thead><tr><th scope="col"><span class="vh">Field</span></th>'
            '<th scope="col">In the record</th><th scope="col">In the registry</th></tr></thead>'
            f"<tbody>{rows}</tbody></table>"
            f'<p class="small mcard-v">{e(verdict)}</p></li>\n')


def _ownership_svg() -> str:
    """A date line: a record before the first recorded date of ownership is flagged."""
    return ('<svg class="chart" viewBox="0 0 600 150" role="img" aria-label="A timeline: a record dated before the '
            'first recorded date of ownership is flagged, a later one is not">'
            '<line class="c-axis" x1="10" x2="590" y1="84" y2="84"/>'
            '<rect class="m1" x="300" y="68" width="290" height="32"/>'
            '<text class="c-lab" x="304" y="62">Ownership recorded from 2016</text>'
            '<line class="t-line" x1="300" x2="300" y1="40" y2="110"/>'
            '<circle class="dot warn" cx="150" cy="84" r="7"/><circle class="dot ok" cx="450" cy="84" r="7"/>'
            '<text class="c-val" x="150" y="122" text-anchor="middle">Record dated 2010</text>'
            '<text class="c-lab flagtext" x="150" y="140" text-anchor="middle">shown, marked "before recorded ownership"</text>'
            '<text class="c-val" x="450" y="122" text-anchor="middle">Record dated 2021</text>'
            '<text class="c-lab" x="450" y="140" text-anchor="middle">shown without a mark</text>'
            '<text class="c-lab" x="10" y="20">An example subsidiary and its parent</text></svg>')


WHY_EXAMPLES = [
    ("A", "Same name and address", "The record gives an address that matches the company's own."),
    ("A", "Same name, and the record carries the company's own identifier", "Such as an SEC or LEI number."),
    ("A", "Same name and address; other companies with this name are located elsewhere", "Namesakes exist but sit in other places."),
    ("B", "Same distinctive name; no other company family has it", "No address to check, but the name is unique in the registries."),
    ("B", "Same name; the only large company with this name", "Other holders of the name are small single filings or set aside."),
    ("B", "A former name of this company, in use on the date of the record", "The company was called this at the time."),
    ("B", "Reviewed name link", "A name checked by hand against the company."),
    ("C", "Same name only; not confirmed", "Listed apart as a possible match and never counted."),
]


def _why_table() -> str:
    rows = "".join(f'<tr><td><span class="pill g-{g.lower()}">{g}</span></td><td>{e(w)}</td><td class="muted">{e(n)}</td></tr>\n'
                   for g, w, n in WHY_EXAMPLES)
    return ('<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="why">Why a record is attached</h2><p class="small muted side-note">'
            "Every row on a company page names the family member the record is attached to, its relation to the "
            "page's company (this company, a subsidiary, or a former name), and one of these reasons.</p></div>\n"
            '<div class="span9"><div class="scroll"><table class="stk"><thead><tr><th scope="col">Grade</th><th scope="col">'
            'Reason shown</th><th scope="col">What it means</th></tr></thead>\n<tbody>\n' + rows
            + "</tbody></table></div></div>\n</div></section>\n")


def _kinds_table() -> str:
    blocks = []
    for g in (*GROUPS, SUMMARY_GROUP):
        items = [(label, ex) for _sid, (label, grp, ex) in KINDS.items() if grp == g]
        if not items:
            continue
        dl = "".join(f"<dt>{e(label)}</dt><dd>{e(ex)}</dd>" for label, ex in items)
        blocks.append(f'<div class="kg"><p class="small kg-h">{e(g)}</p><dl>{dl}</dl></div>')
    return ('<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="kinds">Kinds of records</h2><p class="small muted side-note">'
            "What each kind of record is, in one line. Company pages show the same line for each kind they "
            "list.</p></div>\n"
            f'<div class="span9"><div class="kinds"><div class="kinds-g">{"".join(blocks)}</div></div></div>\n'
            "</div></section>\n")


def method_html(sources: list[dict], stats: dict) -> str:
    g = stats["grades"]
    ranked_sources = sorted(sources, key=lambda x: -stats["by_source"].get(x["source_id"], 0))
    rows = "".join(
        f'<tr><td><a href="{e(s["home_url"])}" rel="noopener">{e(s["name"])}</a></td><td>{e(s["publisher"])}</td>'
        f'<td class="r">{stats["by_source"].get(s["source_id"], 0):,}</td><td>{e(s["licence"])}</td></tr>\n'
        for s in ranked_sources)
    src_bars = bars_svg([(_clip(s["publisher"], 18), stats["by_source"].get(s["source_id"], 0),
                          compact(stats["by_source"].get(s["source_id"], 0))) for s in ranked_sources
                         if stats["by_source"].get(s["source_id"], 0)][:6], "Records loaded by source", height=190)
    confirmed = g["A"] + g["B"]
    body = ('<section class="wrap page-head" aria-labelledby="h-m">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-m">Method</h1></div>\n'
            f'<div class="span5"><p class="lead lead-b">{e(PITCH)} This page explains how records are collected, '
            "tied to companies and graded, and what the pages do not tell you.</p></div>\n</div>\n"
            + flow_html([("file", "Collect", "Bulk public files, read whole on every build", compact(stats["records"]) + " records"),
                         ("match", "Match", "Each named party compared with legal entities", compact(stats["entities"]) + " entities"),
                         ("cite", "Grade", "A and B are confirmed, C is only possible", f"{confirmed:,} confirmed"),
                         ("tree", "Roll up", "Entities grouped under their ultimate owner", f"{stats['families']:,} families"),
                         ("page", "Publish", "Static pages and data files, each line cited", "")],
                        "The pipeline in five steps")
            + "</section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="grades">Match grades</h2><p class="small muted side-note">A '
            "government record names a party in words and rarely carries a company identifier. Each record is "
            "matched by the name and the location written in it. Three made-up examples show the grades.</p></div>\n"
            '<div class="span9"><ul class="mcards">\n'
            + _match_card("A", "Name and location agree",
                          [("Name", "ACME CHEMICAL CO", "Acme Chemical Company"), ("Place", "Houston, TX", "Houston, TX")],
                          "Counted in totals.")
            + _match_card("B", "Distinctive name, one candidate",
                          [("Name", "ACME CHEMICAL CO", "Acme Chemical Company"), ("Place", "not given", "Houston, TX")],
                          "Counted in totals. No other company family has this name.")
            + _match_card("C", "Shared name, not confirmed",
                          [("Name", "ACME SERVICES", "Acme Services LLC and others"), ("Place", "Dayton, OH", "Houston, TX")],
                          "Listed apart as a possible match. Never counted.")
            + "</ul>\n"
            '<div class="grid stack mrow"><figure class="tile span6"><figcaption><h3>Matches by grade</h3></figcaption>'
            + bars_svg([("Grade A", g["A"], f"{g['A']:,}"), ("Grade B", g["B"], f"{g['B']:,}"),
                        ("Possible (C)", g["C"], f"{g['C']:,}")], "Matches by grade", height=180)
            + '</figure>\n<div class="span6 between"><p class="numeral">'
            + (f"{round(100 * confirmed / (confirmed + g['C']))}%" if confirmed + g["C"] else "0%")
            + '</p><p class="small">of all matches are strong enough to count. The rest are shown as possible '
              "matches, and weaker candidates are not shown at all.</p></div></div>\n"
            "</div>\n</div></section>\n"
            + _why_table() + _kinds_table() +
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="families">Company families</h2><p class="small muted side-note">'
            "Subsidiaries are grouped under their ultimate owner using the ownership links companies report to the "
            "global legal entity registry, together with SEC filer data. Lapsed and stale links are not followed."
            "</p></div>\n"
            '<div class="span4"><figure class="tile"><figcaption><h3>One owner, several named companies</h3></figcaption>'
            + tree_svg("Parent Holdings Inc.", [("Parent Chemicals LLC", "12 records"), ("Parent Pipeline LP", "4 records"),
                                                ("Parent Offshore Inc.", "1 record")],
                       "An example family: a parent with three subsidiaries that are named in records")
            + '<p class="capt">A company page lists every entity named in its records.</p></figure></div>\n'
            '<div class="span5"><figure class="tile"><figcaption><h3>Records older than the ownership</h3></figcaption>'
            + _ownership_svg()
            + '<p class="capt">The parent may not have owned the company then, so the row says so.</p></figure></div>\n'
            "</div></section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="sources">Sources</h2><p class="small muted side-note">Status '
            "words, titles and amounts are shown as the source wrote them. A summary row is labelled as a summary, "
            "not as a single action, and is never counted as a dated record. Employer summaries from the FastDOL "
            'compilation show their figures per agency and are counted under each agency apart from its own records: '
            '<a href="/agencies/employer-summaries/">employer summaries</a>.</p>'
            f'<figure class="tile src-tile"><figcaption><h3>Records loaded by source</h3></figcaption>{src_bars}</figure></div>\n'
            '<div class="span9">'
            '<div class="scroll"><table class="stk"><thead><tr><th scope="col">Source</th><th scope="col">Publisher</th>'
            '<th scope="col" class="r">Records</th><th scope="col">Licence</th></tr></thead>\n<tbody>\n'
            + rows + "</tbody></table></div></div>\n</div></section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="limits">What this is not</h2></div>\n<div class="span9">'
            '<ul class="cells three">\n'
            '<li><p class="src-name">Not a finding of wrongdoing</p><p class="small muted">Many cases end without a '
            "penalty, are settled without admission, or name several parties.</p></li>\n"
            '<li><p class="src-name">Not reviewed by hand</p><p class="small muted">An automated pipeline makes the '
            "matches. Sampled checks found most right and a small share pointing at a sister company or a namesake."
            "</p></li>\n"
            '<li><p class="src-name">Not legal advice</p><p class="small muted">The official record linked on each '
            "line is the authority. Treat a match as a lead to verify.</p></li>\n</ul></div>\n</div></section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="corrections">Corrections</h2></div>\n<div class="span9">'
            + flow_html([("file", "Report", "Tell us which record and which company", ""),
                         ("match", "Check", "The match is compared with the official record", ""),
                         ("cite", "Fix", "Removed or regraded, or a company reply added", "")],
                        "How a correction is handled")
            + '<p class="small muted after-note">Spot a wrong match? Email '
              '<a href="mailto:contactunvault@gmail.com">contactunvault@gmail.com</a> with the company and the record.</p>'
              "</div>\n</div></section>\n")
    return page("Method", body, current="method",
                description=f"How {config.PRODUCT} collects public records, ties them to company families, grades each match, and what it does not cover.")


def docs_html() -> str:
    def ep(method, path, what, key):
        return (f'<tr><td class="nw"><code>{method}</code></td><td><code>{e(path)}</code></td><td>{what}</td>'
                f"<td>{key}</td></tr>\n")
    static = (ep("GET", "/api/v1/index.json", "Build time, counts and the list of endpoints.", "no")
              + ep("GET", "/api/v1/companies.json", "Every company family that has its own page, with "
                   "<code>records_confirmed</code> and <code>summaries</code>.", "no")
              + ep("GET", "/api/v1/company/{slug}.json", "One company family: totals, records, members, sources. Each record "
                   "has <code>match_why</code>; an employer summary also has <code>summary_parts</code>, its figures "
                   "per agency. In <code>totals</code>, <code>records_confirmed</code> is the records number the site "
                   "shows: confirmed records (grades A and B) without summary rows and without the extra case numbers "
                   "of one matter; <code>summaries</code> counts the summary rows apart. <code>record_count</code> "
                   "keeps its older meaning (every confirmed row, summaries included). A record filed under more than "
                   "one case number carries <code>same_matter_as</code> (the record it is counted with) and its "
                   "amount counts once in <code>penalty_total_usd</code>.", "no")
              + ep("GET", "/api/v1/company/{slug}.csv", "The same company's confirmed and possible records as a "
                   "spreadsheet file. The column <code>counted_in_records</code> says which rows make up the "
                   "records number, and why the others do not.", "no")
              + ep("GET", "/api/v1/tail/{hh}.json", "Smaller families, keyed by slug. <code>hh</code> is the first "
                   "two hex characters of the SHA-256 of the slug.", "no"))
    live = (ep("GET", "/api/v1/search?q=", "Name search. Up to 20 results with page and data links.", "optional")
            + ep("GET", "/api/v1/lookup?slug=", "The company JSON for any slug, large or small.", "optional")
            + ep("POST", "/api/v1/keys", "Create a free key. It is shown once.", "no")
            + ep("POST", "/api/v1/webhooks", "Subscribe a URL to changes. Up to 5 per key.", "required")
            + ep("GET", "/api/v1/webhooks", "List your subscriptions.", "required")
            + ep("DELETE", "/api/v1/webhooks/{id}", "Remove a subscription.", "required")
            + ep("POST", "/mcp", "MCP server (Streamable HTTP, stateless).", "optional"))
    thead = ('<thead><tr><th scope="col">Method</th><th scope="col">Path</th><th scope="col">What it returns</th>'
             '<th scope="col">Key</th></tr></thead>\n')
    body = ('<section class="wrap page-head" aria-labelledby="h-d">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-d">API and alerts</h1></div>\n'
            '<div class="span5"><p class="lead lead-b">Every company family and its public records is also plain JSON. Reading needs no '
            "key. A free key raises your limits and lets you subscribe to changes.</p></div>\n</div>\n</section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="files">Data files</h2><p class="small muted side-note">Static '
            "files, rebuilt with each data build. Fetch them as often as you like.</p></div>\n"
            f'<div class="span9"><div class="scroll"><table class="eps">{thead}<tbody>\n{static}</tbody></table></div>'
            '<pre class="code" tabindex="0"><code>curl https://THIS-SITE/api/v1/companies.json</code></pre></div>\n'
            "</div></section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="live">Search, keys and alerts</h2><p class="small muted side-note">'
            "These calls share a daily budget. Without a key you get 60 calls a minute. Send a key as "
            "<code>Authorization: Bearer &lt;key&gt;</code>.</p></div>\n"
            f'<div class="span9"><div class="scroll"><table class="eps">{thead}<tbody>\n{live}</tbody></table></div>'
            '<pre class="code" tabindex="0"><code>curl "https://THIS-SITE/api/v1/search?q=general+electric"\n'
            "curl -X POST https://THIS-SITE/api/v1/keys</code></pre></div>\n"
            "</div></section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="alerts">Alerts</h2></div>\n<div class="span9 prose">'
            "<p>A webhook subscription stores a URL against your key. Deliveries are signed so you can check they "
            "came from this site. Subscriptions can be created today; delivery of change events starts once the "
            "weekly data build is scheduled.</p></div>\n</div></section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="mcp">MCP</h2></div>\n<div class="span9 prose">'
            "<p>AI assistants that speak the Model Context Protocol can connect to <code>/mcp</code> on this site "
            "to search companies and read a company record. The server is read-only and uses no AI itself.</p>"
            "</div>\n</div></section>\n"
            '<section class="wrap rule sec tight"><div class="grid stack">\n'
            '<div class="span3"><h2 class="mid" id="terms">Fair use</h2></div>\n<div class="span9 prose">'
            "<p>The service is free and runs on a small budget. When the daily budget is spent, live calls return "
            "429 until midnight UTC, while pages and data files keep working. Cite the official record linked on "
            "each line, and keep the match grade with any record you reuse.</p></div>\n</div></section>\n")
    return page("API and alerts", body, current="docs",
                description=f"The free {config.PRODUCT} API, change alerts by webhook and MCP server. {ABOUT}")


def notfound_html() -> str:
    body = ('<section class="wrap page-head" aria-labelledby="h-nf">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-nf">Not found</h1></div>\n'
            '<div class="span5"><p class="lead lead-b">There is no page at this address. ' + e(PITCH)
            + ' Try a search, or browse the <a href="/companies/">company list</a>.</p>\n' + _search_form("q")
            + "</div>\n</div>\n</section>\n")
    return page("Not found", body, description=f"Page not found. {config.PRODUCT}: {ABOUT}")


HEADERS = """/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  X-Frame-Options: DENY
  Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
  X-Robots-Tag: noindex

/assets/*
  Cache-Control: public, max-age=3600
"""
