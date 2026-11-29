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
TAGLINE = "The public record, by company"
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

MARK = ('<svg class="mark" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
        '<path class="mk-f" d="M1 1h6v6H1zM9 9h6v6H9zM17 17h6v6h-6z"/>'
        '<path class="mk-s" d="M7 4h5v5M15 12h5v5"/></svg>')
FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" fill="#5b10c9"/>'
           '<path d="M3 3h5v5H3zM9.500 9.500h5v5h-5zM16 16h5v5h-5z" fill="#fff"/>'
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
            '<header class="top">\n<nav class="nav" aria-label="Site">\n'
            f'<a class="brand" href="/">{MARK}<span>{e(config.PRODUCT)}</span></a>\n'
            f'<p class="nav-tag">{e(TAGLINE)}</p>\n'
            '<div class="nav-links">'
            + link("/companies/", "Companies", "companies") + link("/states/", "States", "states")
            + link("/agencies/", "Agencies", "agencies") + link("/compare/", "Compare", "compare")
            + link("/method/", "Method", "method")
            + link("/docs/", "API and alerts", "docs") + "</div>\n"
            '<a class="box blue nav-cta" href="/#search">Search</a>\n'
            "</nav>\n</header>\n")


def _footer() -> str:
    def col(title, links):
        items = "".join(f'<li><span class="n">{i}</span><a href="{href}">{text}</a></li>'
                        for i, (href, text) in enumerate(links, 1))
        return f'<div class="span4"><p class="small label">{title}</p><ol class="list links">{items}</ol></div>'
    return ('<footer class="wrap foot">\n'
            f'<p class="mid foot-tag">{e(TAGLINE)}</p>\n<div class="grid stack">\n'
            + col("Records", [("/companies/", "Companies"), ("/states/", "By state"), ("/agencies/", "By agency"),
                              ("/compare/", "Compare companies"), ("/method/", "Method and grades")])
            + col("For builders", [("/docs/", "API"), ("/docs/#alerts", "Alerts"), ("/docs/#mcp", "MCP")])
            + '<div class="span4"><a class="tile ink card-link" href="/method/#corrections">'
              '<span>Spot a wrong match?</span><span class="box blue">How corrections work</span></a></div>\n'
            "</div>\n"
            '<p class="small muted foot-note">Built from public records. Each line links to its official source, '
            "which is the authority. Nothing here is legal advice.</p>\n"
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
            f'<input id="{input_id}" name="q" type="search" autocomplete="off" spellcheck="false" '
            f'placeholder="{e(placeholder)}" aria-describedby="{input_id}-s" aria-controls="{input_id}-r">\n'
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


def _dir_table(listing: list[dict], *, start: int = 1) -> str:
    top = max((f["record_count"] for f in listing), default=0)
    out = ['<div class="scroll"><table class="dir">\n<thead><tr><th scope="col" class="r">#</th>'
           '<th scope="col">Company family</th><th scope="col" class="r">Records</th>'
           '<th scope="col" class="barcol"><span class="vh">Share of the largest</span></th>'
           '<th scope="col" class="r">Penalties</th><th scope="col" class="r">Entities</th></tr></thead>\n<tbody>\n']
    for i, f in enumerate(listing, start):
        out.append(f'<tr data-l="{letter_of(f["name"])}" data-i="{i}" data-r="{f["record_count"]}" '
                   f'data-p="{f["penalty_total_usd"] or 0:.0f}" data-k="{e(search_key(f["name"]))}"><td class="r n">{i}</td>'
                   f'<td><a href="/c/{e(f["slug"])}/">{e(nice_name(f["name"]))}</a></td>'
                   f'<td class="r">{f["record_count"]:,}</td><td class="barcol">{share_svg(f["record_count"], top)}</td>'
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
        cols.append('<div class="span6"><h3 class="mid list-h">Largest penalties on record</h3>'
                    '<p class="small muted list-note">Single records, as stated by the source.</p>'
                    + _record_list(big, amount=True) + "</div>\n")
    if latest:
        cols.append('<div class="span6"><h3 class="mid list-h">Most recent records</h3>'
                    '<p class="small muted list-note">The newest dated records matched to a company.</p>'
                    + _record_list(latest, amount=False) + "</div>\n")
    return ('<section class="wrap rule sec" aria-labelledby="h-file">\n'
            '<h2 class="big" id="h-file">On file right now</h2>\n<div class="grid stack file-grid">\n'
            + "".join(cols) + "</div>\n</section>\n")


def _sources_html(ctx: dict) -> str:
    s = ctx["stats"]
    cells = []
    for src in sorted(ctx.get("sources") or [], key=lambda x: -s["by_source"].get(x["source_id"], 0)):
        n = s["by_source"].get(src["source_id"], 0)
        if not n:
            continue
        cells.append(f'<li><p class="numeral sm">{compact(n)}</p><p class="src-name">{e(src["name"])}</p>'
                     f'<p class="small muted">{e(src["publisher"])}</p></li>\n')
    cells.append(f'<li><p class="numeral sm">{compact(s["entities"])}</p><p class="src-name">Legal entities and '
                 'ownership links</p><p class="small muted">SEC EDGAR and the Global Legal Entity Identifier '
                 "Foundation</p></li>\n")
    as_of = (ctx.get("built_at") or "")[:10]
    return ('<section class="wrap rule sec" aria-labelledby="h-src">\n<div class="grid stack dir-head">\n'
            '<div class="span7"><h2 class="big" id="h-src">Where the records come from</h2></div>\n'
            '<div class="span5"><p class="lead">Only public sources, read in bulk and rebuilt from scratch on every '
            f'build.{" Data as of " + e(as_of) + "." if as_of else ""} <a href="/method/#sources">Sources and '
            "licences</a></p></div>\n</div>\n"
            f'<ul class="cells">\n{"".join(cells)}</ul>\n</section>\n')


FAQ = [
    ("Does a record mean the company did something wrong?",
     "No. A record shows that an agency opened a case, issued an order or listed the company. Many cases close "
     "without a penalty or are settled without any admission. The linked official record is the authority."),
    ("Why does a parent company show records filed under other names?",
     "Agencies name the legal entity they acted against, which is often a subsidiary. Each company page groups the "
     "subsidiaries that registries report under one ultimate owner and shows which entity each record names."),
    ("How do you know a record belongs to this company?",
     "By the name and location written in the record. Each match is graded. Grades A and B count toward totals. "
     "Possible matches are listed apart and never counted."),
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
            '<h1 class="giant hero-title" id="h-hero">The record behind the name</h1>\n'
            '<div id="search">\n<p class="lead hero-lead">See which legal entity an agency acted against, who owns it, '
            "and what else is on file for the same corporate family.</p>\n"
            + _search_form("q") + "</div>\n</div>\n"
            f'<div class="span5 hero-aside">\n{aside}</div>\n'
            "</div>\n</div>\n</section>\n")
    nums = ('<section class="wrap sec" aria-label="What is on file">\n<div class="grid stack">\n'
            f'<div class="span4"><p class="numeral" title="{s["records"]:,}">{compact(s["records"])}</p>'
            f'<p class="small cap">Public records loaded<br>{e(s["records_note"])}</p></div>\n'
            f'<div class="span4"><p class="numeral" title="{s["entities"]:,}">{compact(s["entities"])}</p>'
            '<p class="small cap">Legal entities checked<br>from SEC and global entity registries</p></div>\n'
            f'<div class="span4"><p class="numeral" title="{e(money(s["penalties"]))}">{compact(s["penalties"], "$")}</p>'
            '<p class="small cap">Penalties on record<br>as stated in the source records</p></div>\n'
            "</div>\n</section>\n")
    directory = ('<section class="wrap rule sec" aria-labelledby="h-dir">\n<div class="grid stack dir-head">\n'
                 '<div class="span7"><h2 class="big" id="h-dir">Company records</h2></div>\n'
                 f'<div class="span5"><p class="lead">{s["families"]:,} company families have public records on '
                 "file. These are the ones with the most.</p></div>\n</div>\n"
                 + _az(ctx["letters"], "/companies/")
                 + _dir_table(listing[:10])
                 + '<div class="after-table"><p class="small muted">Confirmed records only (grades A and B). '
                   "Possible matches are listed apart on each company page and are never counted.</p>"
                   f'<a class="box blue" href="/companies/">Browse all {len(listing):,} listed companies</a></div>\n'
                 "</section>\n")
    steps = ('<section class="wrap rule sec tight" aria-labelledby="h-how">\n<div class="grid stack">\n'
             '<div class="span3"><h2 class="mid" id="h-how">How a record gets here</h2>'
             '<p class="small muted side-note"><a href="/method/">Read the full method</a></p></div>\n'
             '<div class="span9">'
             + flow_html([("file", "Collect", "Bulk public files from agencies and registries", compact(s["records"]) + " records"),
                          ("match", "Match", "Named party tied to a legal entity, with a grade",
                           f"{s['grades']['A'] + s['grades']['B']:,} confirmed"),
                          ("tree", "Roll up", "Subsidiaries grouped under their current owner",
                           f"{s['families']:,} families"),
                          ("cite", "Cite", "Every line links to the official record", "")],
                         "How a record gets here, in four steps")
             + "</div>\n</div>\n</section>\n")
    g = s["grades"]
    charts = ('<section class="wrap rule sec" aria-labelledby="h-sure">\n<div class="grid stack">\n'
              '<div class="span6"><h2 class="big" id="h-sure">How sure is each match</h2>'
              '<p class="lead muted lead-gap">A name in a government file is not a company ID. Every match carries a '
              "grade, and only the strong ones count toward a company's totals.</p></div>\n"
              '<div class="span6"><figure class="tile"><figcaption><h3>Matches by grade</h3></figcaption>'
              + bars_svg([("Grade A", g["A"], f"{g['A']:,}"), ("Grade B", g["B"], f"{g['B']:,}"),
                          ("Possible (C)", g["C"], f"{g['C']:,}")],
                         f"Matches by grade: {g['A']:,} grade A, {g['B']:,} grade B, {g['C']:,} possible", height=190)
              + '<p class="capt">A: name and location agree. B: the name fits one company family only. '
                "C: possible, shown apart and never counted.</p></figure></div>\n"
              '<div class="span6"><figure class="tile"><figcaption><h3>Records by decade</h3></figcaption>'
              + bars_svg(_decade_bars(s["by_decade"]), "Dated records by decade")
              + f'<p class="capt">{s["dated"]:,} dated records.</p></figure></div>\n'
              '<div class="span6"><figure class="tile blue"><figcaption><h3>Penalties on record by decade</h3>'
              "</figcaption>"
              + bars_svg(_decade_bars(s["by_decade"], "penalty_usd", True), "Penalties on record by decade, in dollars")
              + f'<p class="capt">{e(compact(s["penalties"], "$"))} in total, as stated in the source records.</p>'
                "</figure></div>\n"
              "</div>\n</section>\n")
    desc = (f"{config.PRODUCT} is a free public record of what US agencies have published about each company "
            "family, every line linked to the official source.")
    geo = ""
    if ctx.get("by_state"):
        geo = ('<section class="wrap rule sec" aria-labelledby="h-geo">\n<div class="grid stack">\n'
               '<div class="span5 between"><div><h2 class="big" id="h-geo">Where the companies are</h2>'
               '<p class="lead muted lead-gap">Confirmed records by the headquarters state of each parent company. '
               "Pick a state to see its companies.</p></div>"
               '<div class="pair"><a class="box blue" href="/states/">Browse by state</a>'
               '<a class="box ink" href="/agencies/">Browse by agency</a></div></div>\n'
               f'<div class="start7">{map_svg(ctx["by_state"])}{_map_legend()}</div>\n</div>\n</section>\n')
    return page(config.PRODUCT, hero + nums + directory + _highlights_html(ctx) + geo + steps + charts + _sources_html(ctx)
                + _faq_html() + _builders(), description=desc, current="home")


# ---------------------------------------------------------------- directory

def directory_html(ctx: dict) -> str:
    s, listing = ctx["stats"], ctx["listing"]
    body = ('<section class="wrap page-head" aria-labelledby="h-dir">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-dir">Company records</h1></div>\n'
            f'<div class="span5"><p class="lead lead-b">The {len(listing):,} company families with the most public '
            f"records are listed here. Search covers all {s['families']:,}.</p>\n"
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
    return page("Company records", body, current="companies",
                description=f"Browse the company families with the most public enforcement records on {config.PRODUCT}.")


# ---------------------------------------------------------------- company page

def _title_class(name: str) -> str:
    n = len(name)
    return "title-xl" if n <= 18 else "title-lg" if n <= 34 else "title-md" if n <= 60 else "title-sm"


def rows_html(rows: list[dict], top: str, table_id: str) -> str:
    out = [f'<div class="scroll"><table class="recs" id="{table_id}">\n<thead><tr><th scope="col">Date</th>'
           '<th scope="col">Agency</th><th scope="col">Record</th><th scope="col">Status</th>'
           '<th scope="col" class="r">Amount</th><th scope="col">Named party</th>'
           '<th scope="col">Match</th></tr></thead>\n<tbody>\n']
    for r in rows:
        party = e(r["party_name"])
        if r["matched_entity"] and search_key(r["matched_entity"]) != search_key(r["party_name"]):
            party += f'<br><span class="small muted">matched to {e(r["matched_entity"])}</span>'
        if r["predates_recorded_ownership"]:
            party += f'<br><strong class="flag">before recorded ownership by {e(top)}</strong>'
        title = f'<a href="{e(r["official_url"])}" rel="noopener">{e(r["title"] or r["record_id"])}</a>'
        if r.get("summary_label"):
            title += f'<br><strong class="flag">{e(r["summary_label"])}</strong>'
            if r.get("summary"):
                title += f'<br><span class="small">{e(r["summary"])}</span>'
        if r.get("note_label"):
            title += f'<br><span class="small strong">{e(r["note_label"])}</span>'
            if r.get("summary"):
                title += f'<br><span class="small">{e(r["summary"])}</span>'
            if r.get("more_url"):
                title += f'<br><a class="small" href="{e(r["more_url"])}" rel="noopener">Obligations on Aftermath</a>'
        undated = "summary, undated" if r.get("summary_label") else "undated"
        pen = r["penalty_usd"]
        grade = e(r["grade"])
        out.append(f'<tr data-p="{1 if pen else 0}" data-a="{e(r["agency"])}">'
                   f'<td data-h="Date" class="nw">{e(r["event_date"] or undated)}</td>'
                   f'<td data-h="Agency">{e(r["agency"])}</td>'
                   f'<td data-h="Record">{title}</td>'
                   f'<td data-h="Status">{e(r["status"])}</td>'
                   f'<td data-h="Amount" class="r">{e(money(pen)) if pen is not None else ""}</td>'
                   f'<td data-h="Named party">{party}</td>'
                   f'<td data-h="Match"><span class="pill g-{grade.lower()}" title="{e(GRADE_TEXT.get(r["grade"], ""))}">'
                   f"{grade}</span></td></tr>\n")
    out.append("</tbody>\n</table></div>\n")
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
            out.append(f'<button type="button" aria-pressed="false" data-f="a" data-v="{e(a)}">{e(a)} {n:,}</button>')
    out.append("</div>\n")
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
                description=f"Public enforcement records on {config.PRODUCT}, by the headquarters state of each company.")


def state_html(st: str, info: dict) -> str:
    name = STATES[st]
    fams = info["list"]
    top = max((f["record_count"] for f in fams), default=0)
    rows = []
    for i, f in enumerate(fams, 1):
        rows.append(f'<tr><td class="r n">{i}</td><td><a href="{e(company_href(f["slug"], f["tier"]))}">'
                    f'{e(nice_name(f["name"]))}</a>{"<br><span class=\"small muted\">" + e(f["city"]) + "</span>" if f.get("city") else ""}</td>'
                    f'<td class="r">{f["record_count"]:,}</td><td class="barcol">{share_svg(f["record_count"], top)}</td>'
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
                description=f"Company families headquartered in {name} and the public enforcement records on file for them.")


AGENCY_LIST_CAP = 100
AGENCY_INFO = {
    "EPA": ("EPA", "Environmental Protection Agency",
            "Civil enforcement cases under federal environmental law, from the EPA's ECHO database."),
    "Multiple agencies (FastDOL compilation)": (
        "Multiple agencies", "Several agencies, compiled by FastDOL",
        "Per-employer summaries of labour, safety and other federal violations. A summary row counts many "
        "actions together and is not a single enforcement action."),
    "FTC": ("FTC", "Federal Trade Commission",
            "Orders and agreements, and cases the FTC filed in federal court against a company. Each order's obligations are tracked by the sister project Aftermath."),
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
             "Product recalls since 2016, listed under the makers, importers, distributors and sellers named."),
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
              "Vehicle and equipment safety recalls since 2010, listed under the manufacturer."),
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
    "FinCEN": ("FinCEN", "Financial Crimes Enforcement Network",
               "Civil money penalties and consent orders under the Bank Secrecy Act against banks, money services businesses, casinos and other financial institutions."),
    "OFCCP": ("OFCCP", "Office of Federal Contract Compliance Programs",
              "Conciliation agreements with federal contractors. An agreement resolves findings from a compliance review."),
    "GSA": ("SAM", "General Services Administration, SAM.gov exclusions",
            "Firms currently excluded from federal contracts and assistance."),
}


def _agency_id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agency"


def agencies_html(ctx: dict) -> str:
    """One tab per agency. Without JavaScript every panel is shown, one after another."""
    agencies = ctx["by_agency"]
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
            f'</a></td><td class="r">{f["n"]:,}</td><td class="barcol">{share_svg(f["n"], top)}</td>'
            f'<td class="r">{e(money(f["pen"]) or "none")}</td></tr>\n' for j, f in enumerate(v["top"], 1))
        bars = _decade_bars(v.get("by_decade") or {})
        chart = (f'<figure class="tile ag-chart"><figcaption><h3>Records by decade</h3></figcaption>'
                 f'{bars_svg(bars, f"{short}: confirmed records by decade", height=170)}</figure>' if len(bars) > 1 else "")
        listed = (f'The {len(v["top"]):,} company families with the most records are listed, of {v["families"]:,}. '
                  'Search covers the rest.'
                  if v["families"] > len(v["top"]) else f'All {v["families"]:,} company families are listed.')
        panels.append(
            f'<section class="wrap sec tight ag-panel" id="{aid}" data-ag-panel aria-labelledby="h-{aid}">\n'
            '<div class="grid stack">\n<div class="span5">'
            f'<h2 class="mid" id="h-{aid}">{e(full)}</h2>'
            + (f'<p class="small muted side-note wide">{e(what)}</p>' if what else "")
            + '<div class="ag-nums">'
            f'<div><p class="numeral sm">{compact(v["records"])}</p><p class="small">confirmed records</p></div>'
            f'<div><p class="numeral sm">{v["families"]:,}</p><p class="small">company families</p></div>'
            f'<div><p class="numeral sm">{e(compact(v["penalty_usd"], "$")) if v["penalty_usd"] else "none"}</p>'
            '<p class="small">penalties stated</p></div></div>'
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
            "</div>\n</div>\n</section>\n")
    body = ('<section class="wrap page-head" aria-labelledby="h-ag">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-ag">Records by agency</h1></div>\n'
            '<div class="span5"><p class="lead lead-b">Pick an agency to see what it publishes and the companies it '
            "names most.</p></div>\n</div>\n</section>\n"
            f'<nav class="ag-tabs n{min(len(tabs), 6)}{" many" if len(tabs) > 6 else ""}" data-ag-tabs aria-label="Agencies">{"".join(tabs)}</nav>\n'
            + "".join(panels))
    return page("Records by agency", body, current="agencies",
                description=f"Public enforcement records on {config.PRODUCT}, grouped by the agency that published them.")


def compare_html(ctx: dict | None = None) -> str:
    listing = sorted((ctx or {}).get("listing") or [], key=lambda f: search_key(nice_name(f["name"])))
    options = "".join(f'<option value="{e(f["slug"])}">{e(nice_name(f["name"]))} ({f["record_count"]:,})</option>'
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
                description=f"Compare the public enforcement records of up to three companies on {config.PRODUCT}.")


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
                "matched_entity", "match_grade", "before_recorded_ownership", "official_url", "source", "record_id"])
    def safe(v):
        v = "" if v is None else str(v)
        return "'" + v if v[:1] in ("=", "+", "-", "@") else v      # no spreadsheet formulas
    for kind, rows in (("confirmed", c["records"]), ("possible", c["possible_matches"])):
        for r in rows:
            w.writerow([safe(c["display_name"]), kind, r["event_date"] or "", safe(r["agency"]), safe(r["title"]),
                        safe(r["status"]), "" if r["penalty_usd"] is None else r["penalty_usd"], safe(r["party_name"]),
                        safe(r["matched_entity"]), r["grade"], "yes" if r["predates_recorded_ownership"] else "",
                        r["official_url"], r["source"], r["record_id"]])
    return buf.getvalue()


def _glance_html(c: dict) -> str:
    recs = [r for r in c["records"] if not r.get("summary_label")]
    by_agency: dict[str, int] = {}
    for r in c["records"]:
        by_agency[r["agency"] or "Unknown"] = by_agency.get(r["agency"] or "Unknown", 0) + 1
    by_status: dict[str, int] = {}
    for r in recs:
        if r["status"] and not r.get("note_label"):
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    big = sorted((r for r in recs if r["penalty_usd"]), key=lambda r: (-r["penalty_usd"], r["record_id"]))[:5]
    if len(c["records"]) < 3:
        return ""

    def breakdown(title, counts):
        top = max(counts.values())
        rows = "".join(f'<li><span class="bd-name">{e(k)}</span><span class="v">{n:,}</span>{share_svg(n, top)}</li>'
                       for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:6])
        return f'<div class="span4"><h2 class="tile-h glance-h">{title}</h2><ul class="bd">{rows}</ul></div>\n'
    cols = [breakdown("Records by agency", by_agency)]
    if by_status:
        cols.append(breakdown("Records by status, in the source's words", by_status))
    if big:
        items = "".join(f'<li><span class="bd-name"><a href="{e(r["official_url"])}" rel="noopener">'
                        f'{e(_clip(r["title"] or r["record_id"], 44))}</a><br><span class="small muted">'
                        f'{e(r["event_date"] or "undated")}</span></span><span class="v strong">{e(money(r["penalty_usd"]))}'
                        "</span></li>" for r in big)
        cols.append(f'<div class="span4"><h2 class="tile-h glance-h">Largest penalties</h2><ul class="bd two">{items}</ul></div>\n')
    return ('<section class="wrap rule sec tight" aria-label="At a glance">\n<div class="grid stack">\n'
            + "".join(cols) + "</div>\n</section>\n")


def company_html(c: dict) -> str:
    top = c["top_entity"]
    raw_name = c["display_name"]
    name = nice_name(raw_name)
    t = c["totals"]
    chips = ids_chips(top["identifiers"])
    if place(top["hq_city"], top["hq_state"]):
        chips.append(place(top["hq_city"], top["hq_state"]))
    chips_html = "".join(f"<li>{e(x)}</li>" for x in chips)
    dec = _decade_bars(t["by_decade"])
    if dec:
        tile = ('<figure class="tile blue"><figcaption><h2 class="tile-h">Confirmed records by decade</h2></figcaption>'
                + bars_svg(dec, f"Confirmed records for {raw_name} by decade", height=190)
                + f'<p class="capt">{t["record_count"]:,} confirmed records. Possible matches are not counted.</p>'
                  "</figure>")
    else:
        tile = ('<div class="tile blue"><h2 class="tile-h">No confirmed records</h2><p class="capt">Only possible '
                "matches are on file for this company family. They are listed below.</p></div>")
    size = c.get("family_size") or len(c["members"]) or 1
    head = ('<section class="wrap page-head" aria-labelledby="h-name">\n'
            '<nav class="crumbs small" aria-label="Breadcrumb"><a href="/companies/">Companies</a> / '
            f"<span>{e(name)}</span></nav>\n"
            '<div class="grid stack">\n<div class="span8 between co-title">\n'
            f'<div><p class="small muted eyebrow">Company record</p>'
            f'<h1 class="giant {_title_class(name)}" id="h-name">{e(name)}</h1></div>\n'
            f'<div class="title-foot"><ul class="chips static" aria-label="Identifiers">{chips_html}</ul>'
            f'<p class="small actions"><a href="/compare/?c={e(c["slug"])}">Compare</a>'
            f'<a href="/api/v1/company/{e(c["slug"])}.csv">CSV</a>'
            f'<a href="/api/v1/company/{e(c["slug"])}.json">JSON</a></p></div>\n</div>\n'
            f'<div class="span4 vline">{tile}</div>\n</div>\n</section>\n')
    nums = ('<section class="wrap rule nums" aria-label="Totals">\n<div class="grid stack">\n'
            f'<div class="span4"><p class="numeral">{t["record_count"]:,}</p>'
            '<p class="small cap">Confirmed records<br>match grades A and B</p></div>\n'
            f'<div class="span4"><p class="numeral" title="{e(money(t["penalty_total_usd"]))}">'
            f'{compact(t["penalty_total_usd"], "$")}</p>'
            '<p class="small cap">Penalties on record<br>as stated in the source records</p></div>\n'
            f'<div class="span4"><p class="numeral">{size:,}</p>'
            f'<p class="small cap">{"Legal entities" if size != 1 else "Legal entity"} in the family<br>'
            "under one ultimate owner</p></div>\n</div>\n</section>\n")
    out = [head, nums, _glance_html(c)]

    timeline = years_svg(c["records"], f"Confirmed records for {raw_name} by year")
    if timeline:
        out.append('<section class="wrap rule sec tight" aria-labelledby="h-years">\n<div class="grid stack">\n'
                   '<div class="span3"><h2 class="mid" id="h-years">Records by year</h2><p class="small muted side-note">'
                   "Confirmed records by the date the source gives. The tallest year is labelled.</p></div>\n"
                   f'<div class="span9">{timeline}</div>\n</div>\n</section>\n')
    out.append('<section class="wrap rule sec tight" aria-labelledby="h-recs">\n<div class="grid stack">\n'
               '<div class="span3"><h2 class="mid" id="h-recs">Records</h2><p class="small muted side-note">Newest '
               "first. Each title links to the official record. Status is the source's own word.</p></div>\n"
               '<div class="span9">\n')
    if c["records"]:
        out.append(_filters(c["records"]))
        out.append(rows_html(c["records"], raw_name, "recs"))
        out.append('<p class="small muted" data-count="recs" role="status" hidden></p>\n'
                   '<p class="more" data-more="recs" hidden><button type="button" class="box mist" data-step>Show more'
                   '</button><button type="button" class="text-btn" data-all>Show all</button></p>\n')
    else:
        out.append('<p class="lead">No confirmed records.</p>\n')
    if c["records_not_shown"]:
        out.append(f'<p class="small muted">{c["records_not_shown"]:,} more records are in the data file.</p>\n')
    out.append("</div>\n</div>\n</section>\n")

    kids = sorted((m for m in c["members"] if not m["is_top"] and m["record_count"]),
                  key=lambda m: (-m["record_count"], m["name"]))
    out.append('<section class="wrap rule sec tight" aria-labelledby="h-fam">\n<div class="grid stack">\n'
               '<div class="span3"><h2 class="mid" id="h-fam">Companies named in these records</h2>'
               '<p class="small muted side-note">Ownership as reported to the entity registries, with the date each '
               "link was first recorded where one is given.</p></div>\n")
    if kids:
        out.append('<div class="span4">'
                   + tree_svg(nice_name(top["name"]), [(nice_name(m["name"]), f"{m['record_count']:,}") for m in kids[:4]],
                              f"Ownership sketch of {top['name']} and the companies named most often in its records")
                   + "</div>\n<div class=\"span5\">")
    else:
        out.append('<div class="span9">')
    out.append('<ol class="list members">\n')
    for i, m in enumerate(sorted(c["members"], key=lambda m: (not m["is_top"], -m["record_count"], m["name"])), 1):
        bits = []
        if place(m["hq_city"], m["hq_state"]):
            bits.append(place(m["hq_city"], m["hq_state"]))
        if ids_text(m["identifiers"]):
            bits.append(ids_text(m["identifiers"]))
        if m["chain_to_top"]:
            bits.append("owned via " + " then ".join(h["parent_name"] for h in m["chain_to_top"]))
        if m["owned_since"]:
            bits.append(f"ownership recorded since {m['owned_since']}")
        counts = f"{m['record_count']:,} record{'' if m['record_count'] == 1 else 's'}"
        if m["possible_match_count"]:
            counts += f", {m['possible_match_count']:,} possible"
        sub = f'<br><span class="small muted">{e("; ".join(bits))}</span>' if bits else ""
        out.append(f'<li><span class="n">{i}</span><span>{e(m["name"])}{sub}</span>'
                   f'<span class="v">{e(counts)}</span></li>\n')
    out.append("</ol></div>\n</div>\n</section>\n")

    pm = t["possible_match_count"]
    out.append('<section class="wrap rule sec tight" aria-labelledby="h-poss">\n<div class="grid stack">\n'
               '<div class="span3"><h2 class="mid" id="h-poss">Possible matches (not confirmed)</h2></div>\n'
               '<div class="span9"><p class="lead poss-lead">These records name a party with the same name as a '
               "company in this family but could not be confirmed. They may concern a different business and are "
               "not counted above.</p>\n")
    if c["possible_matches"]:
        out.append(f'<details class="poss"><summary>Show {len(c["possible_matches"]):,} possible '
                   f'{"match" if len(c["possible_matches"]) == 1 else "matches"}</summary>\n'
                   + rows_html(c["possible_matches"], raw_name, "poss") + "</details>\n")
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
    desc = (f"{t['record_count']:,} confirmed public records and {money(t['penalty_total_usd']) or '$0'} in "
            f"penalties on file for {name} and its corporate family, each linked to the official source.")
    return page(name, "".join(out), description=desc, current="companies",
                head=f'<link rel="alternate" type="application/json" href="/api/v1/company/{e(c["slug"])}.json">\n')


def tail_html() -> str:
    body = ('<div id="company" data-tail>\n<section class="wrap page-head"><p class="lead">Loading the record.</p>'
            "</section>\n</div>\n"
            '<noscript><section class="wrap"><p class="lead">This page needs JavaScript. The same data is at '
            '<a href="/docs/">the API</a>.</p></section></noscript>\n'
            f'<section class="wrap rule sec tight"><div class="grid stack"><div class="span3"></div>'
            f'<div class="span9 prose">{how_made_html()}</div></div></section>\n')
    return page("Company record", body, current="companies",
                description=f"A company record on {config.PRODUCT}, built from public sources.")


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
            '<div class="span5"><p class="lead lead-b">How records are collected, matched to companies and graded, '
            "and what the pages do not tell you.</p></div>\n</div>\n"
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
            "words, titles and amounts are shown as the source wrote them. A summary row from a compiled list is "
            "labelled as a summary, not as a single enforcement action.</p>"
            f'<figure class="tile src-tile"><figcaption><h3>Records loaded by source</h3></figcaption>{src_bars}</figure></div>\n'
            '<div class="span9">'
            '<div class="scroll"><table><thead><tr><th scope="col">Source</th><th scope="col">Publisher</th>'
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
            + '<p class="small muted after-note">A contact address for corrections will be listed here. Until then '
              "this is a preview build.</p></div>\n</div></section>\n")
    return page("Method", body, current="method",
                description=f"How {config.PRODUCT} collects public records, matches them to companies and grades each match.")


def docs_html() -> str:
    def ep(method, path, what, key):
        return (f'<tr><td class="nw"><code>{method}</code></td><td><code>{e(path)}</code></td><td>{what}</td>'
                f"<td>{key}</td></tr>\n")
    static = (ep("GET", "/api/v1/index.json", "Build time, counts and the list of endpoints.", "no")
              + ep("GET", "/api/v1/companies.json", "Every company family that has its own page.", "no")
              + ep("GET", "/api/v1/company/{slug}.json", "One company family: totals, records, members, sources.", "no")
              + ep("GET", "/api/v1/company/{slug}.csv", "The same company's confirmed and possible records as a "
                   "spreadsheet file.", "no")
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
            '<div class="span5"><p class="lead lead-b">Everything on the site is also plain JSON. Reading needs no '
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
                description=f"The free {config.PRODUCT} API, change alerts by webhook and MCP server.")


def notfound_html() -> str:
    body = ('<section class="wrap page-head" aria-labelledby="h-nf">\n<div class="grid stack head-row">\n'
            '<div class="span7"><h1 class="giant title-md" id="h-nf">Not found</h1></div>\n'
            '<div class="span5"><p class="lead lead-b">There is no page at this address. Try a search, or browse '
            'the <a href="/companies/">company list</a>.</p>\n' + _search_form("q") + "</div>\n</div>\n</section>\n")
    return page("Not found", body, description="Page not found.")


HEADERS = """/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  X-Frame-Options: DENY
  Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
  X-Robots-Tag: noindex

/assets/*
  Cache-Control: public, max-age=3600
"""
