"""California Attorney General privacy enforcement actions (data breach, CCPA and privacy cases
against companies).

Source: ``https://oag.ca.gov/privacy/privacy-enforcement-actions`` (answered the runners). Seen in
the sample (2026-11-29): one page, newest first, 31 actions, each an ``<h2>`` with the company
("Lyft", "Meta Platforms (Cambridge Analytica)", "Chrome Holding (f/k/a 23andMe)", "Sling TV
L.L.C. and Dish Media Sales L.L.C."), a ``<p>`` describing the case and what was agreed ("Lyft,
Inc., in a stipulated judgment, agreed to pay $1,800,000 to resolve allegations ..."), and a
``<ul>`` of links (Press Release with its date "(10/19/26)" or "(5/8/2026)" when given, Complaint,
Judgment, Stipulation). The section "Privacy Amicus Filings" after them is not an enforcement
action and is not read.

What is stored
    One `record` per action (record_type ``privacy_enforcement_action``, agency ``CA AG``):
    native_id 20 hex of the heading; title the heading; summary the description (cut at 600
    characters); event_date the press release date when the list gives one; official_url the
    press release on oag.ca.gov, else the first document link (judgment, complaint). amount NULL:
    the payment is stated in the description only, and the single "pay(s|ed) $N" figure, when
    there is exactly one, goes into extra_json ``payment_stated``. extra_json: the document links.
    Parties: the heading without a parenthetical (an "f/k/a" parenthetical stays in the name),
    split on " and ", role ``defendant``. The headings name companies by their common name
    ("Google", "Kaiser"), so the test is ``_health.registrant_reason`` (personal markers and
    person-like names fail), plus ``_strictnames`` for public bodies; when unsure, not stored.

Withdrawal: a complete page is the whole list (``_records`` rules, under-half guard).
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urljoin

from .. import http
from ..normalize import name_key
from . import _health, _notices, _records, _strictnames

SOURCE_ID = "ca_ag_privacy"
AGENCY = "CA AG"
LIST_URL = "https://oag.ca.gov/privacy/privacy-enforcement-actions"
BASE = "https://oag.ca.gov/"

SOURCE = {
    "source_id": SOURCE_ID,
    "name": "California Attorney General privacy enforcement actions",
    "publisher": "California Department of Justice, Office of the Attorney General",
    "home_url": LIST_URL,
    "licence": "Public record of the State of California (no licence stated)",
    "access": "html",
    "refresh_cadence": "weekly",
    "coverage_note": ("Privacy and data security cases of the California Attorney General against companies (data "
                      "breaches, the California Consumer Privacy Act, children's privacy), usually stipulated "
                      "judgments with a payment, one row per action as listed by the Office."),
    "known_gaps": ("Only the actions on the Office's privacy enforcement page (about 30 since 2012). Companies are named "
                   "as the page heads them, often by a common name; the payment is in the description and not loaded "
                   "as an amount. Older actions are often undated on the page."),
}

_H2 = re.compile(r"<h2\b[^>]*>(.*?)</h2>(.*?)(?=<h2\b|$)", re.S)
_P = re.compile(r"<p\b[^>]*>(.*?)</p>", re.S)
_LI = re.compile(r"<li\b[^>]*>(.*?)</li>", re.S)
_A = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.S)
_DATE = re.compile(r"\((\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\)")
_PAREN = re.compile(r"\s*\((?!\s*(?:f/k/a|fka|formerly)\b)[^)]*\)", re.I)
_PAY = re.compile(r"\bpa(?:y|ys|id)\s+\$\s?(\d[\d,]*(?:\.\d+)?)", re.I)
_STOP = re.compile(r"amicus", re.I)


def parse_page(text: str) -> list[dict]:
    body = text or ""
    start = body.find('property="content:encoded"')
    body = body[start:] if start >= 0 else body
    out = []
    for head, rest in _H2.findall(body):
        name = _notices.text(head)
        if not name or _STOP.search(name):
            if _STOP.search(name or ""):
                break
            continue
        paras = [_notices.text(p) for p in _P.findall(rest)]
        links = []
        when = None
        for li in _LI.findall(rest):
            a = _A.search(li)
            if not a:
                continue
            label = _notices.text(a.group(2))
            links.append({"label": label, "url": urljoin(BASE, a.group(1).strip())})
            d = _DATE.search(_notices.text(li))
            if d and when is None and label.lower().startswith("press release"):
                y = int(d.group(3))
                y = y + 2000 if y < 100 else y
                when = f"{y}-{int(d.group(1)):02d}-{int(d.group(2)):02d}"
        out.append({"heading": name, "description": " ".join(p for p in paras if p), "links": links, "date": when})
    return out


def names(heading: str) -> list[str]:
    text = _PAREN.sub("", heading).replace("(", "").replace(")", "")
    return [n for n in _notices.split_names(text) if n]


def name_reason(name: str) -> str | None:
    strict = _strictnames.org_reason(name)
    if strict is None:
        return None
    if strict in ("government", "personal_capacity", "estate_or_trustee", "empty_name"):
        return strict
    return _health.registrant_reason(name)


def fetch(tmp_dir) -> dict[str, Path]:
    out = Path(tmp_dir) / SOURCE_ID
    out.mkdir(parents=True, exist_ok=True)
    resp = http.fetch(LIST_URL, timeout=60, headers={"Accept": "text/html"})
    if resp.status != 200:
        raise RuntimeError(f"California AG privacy actions: HTTP {resp.status or 'no answer'}")
    path = out / "privacy_enforcement_actions.html"
    path.write_bytes(resp.body)
    return {"list": path}


def _now() -> str:
    return _records.now()


def build(item: dict, stats: dict):
    ps = []
    for n in names(item["heading"]):
        reason = name_reason(n)
        if reason:
            stats["government_skipped" if reason == "government" else "persons_skipped"] += 1
            _notices.bump(stats["names_rejected"], reason)
            continue
        if all(name_key(n) != p["norm"] for p in ps):
            ps.append({"role": "defendant", "name": n, "norm": name_key(n)})
    if not ps:
        _notices.bump(stats["records_skipped"], "no_organisation_named")
        return None
    press = next((l["url"] for l in item["links"] if l["label"].lower().startswith("press release")), None)
    official = press or (item["links"][0]["url"] if item["links"] else LIST_URL)
    if item.get("date") is None:
        stats["bad_dates"] += 1
    pays = _PAY.findall(item.get("description") or "")
    extra = {"documents": item["links"], "payment_stated": f"${pays[0]}" if len(pays) == 1 else None,
             "official_url_kind": "press_release" if press else ("document" if item["links"] else "list_page")}
    rec = _notices.record(record_type="privacy_enforcement_action", agency=AGENCY, title=item["heading"],
                          summary=(item.get("description") or "")[:600] or None, event_date=item.get("date"),
                          official_url=official, name_as_written=ps[0]["name"], extra_json=extra)
    return _records.native_id(item["heading"]), rec, ps


def load(con, paths: dict, *, limit: int | None = None) -> dict:
    path = Path(paths["list"])
    items = parse_page(path.read_text(encoding="utf-8", errors="replace"))
    if not items:
        raise RuntimeError("California AG privacy actions: no actions found on the page")
    stats = _notices.new_stats(actions_on_page=len(items))
    return _notices.write_records(con, SOURCE, LIST_URL, path, (build(i, stats) for i in items), stats,
                                  limit=limit, withdraw=True, when=_now())
