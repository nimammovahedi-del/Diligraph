"""Run the collectors end to end and write a report of what the real data produced.

    PYTHONPATH=pipeline python -m diligraph.build --db build/diligraph.sqlite --report build/build-report.json

After the collectors the build runs entity resolution, record matching and families, in
that order (``STEPS``), then the static export into ``--site`` (``export``) and the audit
sample into ``--audit`` (``audit_export``). Each step is caught on its own like a collector,
so a failure in one still lets the report be written (and fails the job).

Collectors in ``OPTIONAL_COLLECTORS`` (the Aftermath export, a sister project's site that
may be down or not yet built; the company registers; the agency sources) do not fail the job: their error is recorded in the report
with ``"optional": true`` and the build goes on with what the other sources loaded. With
``--cache``, an optional collector that keeps no store of its own loads its last good copy
instead (``"from_cache": "stale"``, see ``LAST_GOOD_MAX_BYTES``), so its records stay on the site.

The site is written but not deployed here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import resource
import sys
import time
import traceback
from pathlib import Path

from . import audit_export, db, export, families, http, match, normalize, resolve
from .sources import cftc_enforcement, fedreg_consent_decrees, nlrb_cases, nydfs_enforcement, uk_fca_fines
from .sources import court_cases
from .sources import eeoc_press, ftc_cases
from .sources import doj_corporate_crime, fincen_enforcement, ofccp_conciliation, sec_fcpa_cases
from .sources import doj_fcpa_actions, nrc_enforcement, occ_enforcement
from .sources import hhs_ocr_agreements
from .sources import cpsc_penalties, dea_decisions, dot_aviation_orders, fcc_enforcement, nhtsa_investigations, phmsa_enforcement
from .sources import bsee_incs, ca_ag_privacy, ferc_penalties, state_ag_press
from .sources import cms_nursing_penalties, hhs_oig_enforcement, nhtsa_recalls, openfda_enforcement
from .sources import (aftermath, cfpb_enforcement, cms_providers, cpsc_recalls, doj_press, dol_osha, dol_whd, echo,
                      edgar, fdic, fda_warning_letters, fmcsa_census, form5500, frb_enforcement, gleif, irs_eo, leie,
                      msha_assessed, ofac_enforcement, sam_exclusions, sec_enforcement, violations, wikidata_brands)

# Company registers added 2026-11-29 (Form 5500 sponsors, IRS exempt organisations, FDIC
# institutions): entity rows only, read after EDGAR. Optional: a failure is reported and the
# build goes on with the entities already in the database.
# Added 2026-11-29 too: CMS hospitals and nursing homes, FMCSA motor carriers with 20+ power
# units, and Wikidata brand aliases (names only, on SEC entities: it runs after EDGAR).
REGISTER_COLLECTORS = {"form5500": form5500, "irs_eo": irs_eo, "fdic": fdic, "cms_providers": cms_providers,
                       "fmcsa_census": fmcsa_census, "wikidata_brands": wikidata_brands}
COLLECTORS = {"echo": echo, "gleif": gleif, "edgar": edgar, **REGISTER_COLLECTORS, "leie": leie,
              "violations": violations, "aftermath": aftermath}
# Agency sources added 2026-11-28. Each reads an agency page, file or keyed API that can change
# or refuse a runner, so a failure is reported and the job carries on without that source.
AGENCY_COLLECTORS = {"msha_assessed": msha_assessed, "fda_warning_letters": fda_warning_letters,
                     "cpsc_recalls": cpsc_recalls, "ofac_enforcement": ofac_enforcement,
                     "dol_osha": dol_osha, "dol_whd": dol_whd, "sam_exclusions": sam_exclusions,
                     "doj_press": doj_press, "sec_enforcement": sec_enforcement,
                     "frb_enforcement": frb_enforcement, "cfpb_enforcement": cfpb_enforcement}
AGENCY_COLLECTORS.update({"cms_nursing_penalties": cms_nursing_penalties, "openfda_enforcement": openfda_enforcement,
                          "hhs_oig_enforcement": hhs_oig_enforcement, "nhtsa_recalls": nhtsa_recalls,
                          "fedreg_consent_decrees": fedreg_consent_decrees, "cftc_enforcement": cftc_enforcement,
                          "nlrb_cases": nlrb_cases, "nydfs_enforcement": nydfs_enforcement,
                          "uk_fca_fines": uk_fca_fines})
# Added 2026-11-29: federal court cases brought by the United States or an agency against a
# company (CourtListener search, keyed, 40 requests a build; keeps its own store in DILIGRAPH_CACHE).
AGENCY_COLLECTORS["court_cases"] = court_cases
# Added 2026-11-29: the FTC's cases and proceedings list and EEOC press releases on suits and
# settlements (HTML lists read newest first; each keeps its own store in DILIGRAPH_CACHE and
# fills in the older pages over several builds).
AGENCY_COLLECTORS.update({"ftc_cases": ftc_cases, "eeoc_press": eeoc_press})
# Added 2026-11-29: agency list pages (FinCEN actions, OFCCP conciliation agreements, SEC FCPA
# cases) and the DOJ Corporate Crime Case Database (paged, up to 40 pages).
AGENCY_COLLECTORS.update({"fincen_enforcement": fincen_enforcement, "ofccp_conciliation": ofccp_conciliation,
                          "sec_fcpa_cases": sec_fcpa_cases, "doj_corporate_crime": doj_corporate_crime})
# Added 2026-11-29: OCC enforcement actions (the EASearch CSV export), the DOJ Fraud Section's FCPA
# related enforcement actions (one page per year) and NRC escalated enforcement actions issued to
# reactor licensees (one page per letter, listed under the plant).
AGENCY_COLLECTORS.update({"occ_enforcement": occ_enforcement, "doj_fcpa_actions": doj_fcpa_actions,
                          "nrc_enforcement": nrc_enforcement})
AGENCY_COLLECTORS["hhs_ocr_agreements"] = hhs_ocr_agreements   # HHS OCR HIPAA agreements (hhs.gov, else its archive copy)
AGENCY_COLLECTORS.update({m.SOURCE_ID: m for m in (phmsa_enforcement, cpsc_penalties, dea_decisions, fcc_enforcement, dot_aviation_orders, nhtsa_investigations)})   # routes-b, 2026-11-29: alternate routes (PHMSA data file, Federal Register, FCC feeds, Internet Archive, NHTSA bulk file)
AGENCY_COLLECTORS.update({m.SOURCE_ID: m for m in (ferc_penalties, bsee_incs, ca_ag_privacy, state_ag_press)})   # routes-b2, 2026-11-29: FERC (Internet Archive), BSEE INC file, CA AG privacy page, six state AG listings
COLLECTORS.update(AGENCY_COLLECTORS)
OPTIONAL_COLLECTORS = frozenset(("aftermath", *REGISTER_COLLECTORS, *AGENCY_COLLECTORS))   # a failure is reported, the job does not fail
URL_CHECK_SOURCES = (leie.SOURCE_ID, violations.SOURCE_ID)   # one record each, after the ECHO three
# Keyed APIs with small daily allowances (SAM allows about ten requests a day). Their raw files
# are kept between builds: a copy younger than CACHE_FRESH_HOURS is used without asking the
# source, and an older copy is used when the source refuses.
CACHED_COLLECTORS = frozenset(("sam_exclusions",))   # dol_osha and dol_whd keep their own store
CACHE_FRESH_HOURS = 20
# Collectors that keep their own store under $DILIGRAPH_CACHE/<name>/ and add to it each build
# (tests check this list against the source modules). The build leaves their directory alone.
OWN_STORE_COLLECTORS = frozenset(("cftc_enforcement", "court_cases", "doj_press", "dol_osha", "dol_whd",
                                  "eeoc_press", "ftc_cases", "nlrb_cases"))
OWN_STORE_COLLECTORS = OWN_STORE_COLLECTORS | {"fcc_enforcement", "dot_aviation_orders"}   # routes-b stores (_routesb.Store)
OWN_STORE_COLLECTORS = OWN_STORE_COLLECTORS | {"ferc_penalties", "state_ag_press"}   # routes-b2 stores (_routesb.Store)
OWN_STORE_COLLECTORS = OWN_STORE_COLLECTORS | {"doj_corporate_crime"}   # page store (live, archive, seed pages)
# Every other optional collector keeps a last good copy of what it fetched under <cache>/<name>/:
# saved after a fetch and load that worked, loaded (at any age) when the source fails, so that
# its records stay on the site. A copy over LAST_GOOD_MAX_BYTES is not saved (the big register
# files), and a run that loaded fewer than KEEP_LARGER_RATIO of the records the copy held does
# not replace it (the copy is loaded instead).
LAST_GOOD_MAX_BYTES = 60 * 1024 * 1024
KEEP_LARGER_RATIO = 0.5
STEPS = ("resolve", "match", "families")
OUTPUT_STEPS = ("export", "audit")   # run by run_steps only when given a site dir / audit path
PAGE_FAMILIES = 500
AUDIT_PER_GRADE = 60
AUDIT_B_FLAGGED = 20     # B rows whose entity is non-US or whose legal form differs, shown first
PROBE_NAMES = (           # natural spellings; the keys come from normalize.name_key
    "General Electric Company", "General Motors Company", "Ford Motor Company", "Walmart Inc.",
    "Honeywell International Inc.", "Union Carbide Corporation", "Occidental Chemical Corporation",
    "United Parcel Service, Inc.", "BASF Corporation", "Chevron U.S.A. Inc.", "E.I. DuPont de Nemours & Co.",
    "E. I. du Pont de Nemours and Company",
    "Exxon Mobil Corporation", "Shell Oil Company", "The Dow Chemical Company", "Monsanto Company", "3M Company",
    "Tyson Foods, Inc.", "The Boeing Company", "Wells Fargo & Company", "PPG Industries, Inc.",
    "Koch Industries, Inc.", "ConocoPhillips", "International Paper Company", "Georgia-Pacific LLC",
    "Union Pacific Railroad Company", "CSX Transportation, Inc.", "Atlantic Richfield Company", "DuPont",
    "Syngenta Crop Protection, LLC", "FMC Corporation", "Bank of America, N.A.", "JPMorgan Chase Bank, N.A.",
    "Pfizer Inc.", "Johnson & Johnson", "Amazon.com Services LLC", "Meta Platforms, Inc.", "Tesla, Inc.",
    "Goodyear Tire & Rubber Company", "Hercules Incorporated", "Citibank, N.A.",
    # rule:v12: a common word plus a generic industry word, which a small member of a large family may
    # carry (the NHTSA "Marathon Industries" recall shown on Ford): these should be C unless supported
    "Marathon Industries", "Eagle Industries, Inc.", "Atlas Industries", "Superior Products",
    "Pioneer Enterprises", "Liberty Manufacturing",
)
PROBE_C_PREFIXES = 4          # most frequent evidence prefixes of a probe's C matches
PROBE_C_PREFIX_CHARS = 90
PROBE_ENTITIES = 8
PROBE_MATCHED = 4             # matched entities per probe, with their place in the family (rule:v12 probe)


def _rows(con, sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args)]


def summarise(con) -> dict:
    """Counts plus a first, unpublished look at how many enforcement parties share
    an exact normalised name with a registry entity. This is a size estimate for
    the matching step, not a match."""
    out: dict = {"tables": {}}
    for table in ("source", "entity", "entity_identifier", "entity_name", "ownership_link",
                  "record", "record_party", "capture"):
        out["tables"][table] = con.execute(f"select count(*) from {table}").fetchone()[0]
    out["entity_kinds"] = _rows(con, "select entity_kind, status, count(*) n from entity group by 1,2 order by n desc")
    out["entities_by_source"] = _rows(con, """
        select i.source_id, count(distinct i.entity_id) entities,
               count(distinct case when e.status = 'merged' then i.entity_id end) merged
        from entity_identifier i join entity e on e.entity_id = i.entity_id group by 1 order by 1""")
    out["link_kinds"] = _rows(con, "select link_kind, count(*) n, sum(end_date is null) open_ended from ownership_link group by 1")
    out["record_status"] = _rows(con, "select status, count(*) n from record group by 1 order by n desc limit 15")
    out["records_by_source"] = _rows(con, "select source_id, record_type, count(*) n, sum(withdrawn_at is not null) "
                                          "withdrawn from record group by 1, 2 order by 1, 2")
    out["record_years"] = _rows(con, "select substr(event_date,1,3)||'0s' decade, count(*) n, "
                                     "round(sum(coalesce(amount_usd,0))) penalties from record group by 1 order by 1")
    out["party_roles"] = _rows(con, "select role, count(*) n, count(distinct name_norm) names from record_party group by 1")
    out["name_overlap"] = _rows(con, """
        with party as (select distinct name_norm from record_party where role in ('defendant','respondent') and name_norm <> ''),
             reg as (select name_norm, count(distinct entity_id) n from entity_name group by 1)
        select (select count(*) from party) party_names,
               (select count(*) from party p join reg r using (name_norm)) names_in_registry,
               (select count(*) from party p join reg r using (name_norm) where r.n = 1) names_unique_in_registry
    """)
    # Identifier overlap: SEC filers that state an LEI which GLEIF also has. A join key for
    # the matching step, not a match.
    out["sec_lei_in_gleif"] = _rows(con, """
        with sec as (select distinct value from entity_identifier where scheme = 'lei' and source_id = 'sec_edgar'),
             gl as (select distinct value from entity_identifier where scheme = 'lei' and source_id = 'gleif_lei')
        select (select count(*) from sec) sec_lei_values,
               (select count(*) from sec join gl using (value)) also_in_gleif
    """)
    out["echo_sec_name_overlap"] = _rows(con, """
        with party as (select distinct p.name_norm from record_party p join record r using (record_id)
                       where r.source_id = 'epa_echo_cases' and p.role in ('defendant','respondent') and p.name_norm <> ''),
             sec as (select name_norm, count(distinct entity_id) n from entity_name where source_id = 'sec_edgar' group by 1)
        select (select count(*) from party) party_names,
               (select count(*) from party p join sec s using (name_norm)) names_in_sec,
               (select count(*) from party p join sec s using (name_norm) where s.n = 1) names_unique_in_sec
    """)
    out["top_defendants"] = _rows(con, """
        select p.name_norm, count(distinct p.record_id) cases, round(sum(coalesce(r.amount_usd,0))) penalties
        from record_party p join record r using (record_id)
        where p.role = 'defendant' and p.name_norm <> '' group by 1 order by cases desc limit 40""")
    out["sample_records"] = _rows(con, "select record_id, title, status, event_date, resolved_date, amount_usd, "
                                       "name_as_written, official_url from record where amount_usd is not null "
                                       "order by event_date desc limit 5")
    return out


def _clip(value, n: int):
    if value is None:
        return None
    value = str(value)
    return value if len(value) <= n else value[: n - 1] + "…"


def match_report(con) -> dict:
    """Match counts, the top families, a fixed pseudo-random audit sample per grade
    (flags: non_us_entity, legal_form_differs, event_predates_recorded_ownership),
    family_checks (chains of the top families' biggest members) and probes."""
    out: dict = {}
    out["matches_by_grade"] = _rows(con, "select grade, method, count(*) n, count(distinct record_id) records "
                                         "from record_match group by 1, 2 order by 1, 2")
    out["confirmed_by_source"] = _rows(con, """
        select r.source_id, r.agency, count(distinct r.record_id) records,
               count(distinct case when m.grade in ('A', 'B') then r.record_id end) confirmed
        from record r left join record_match m on m.record_id = r.record_id
        where r.withdrawn_at is null group by 1, 2 order by 1, 2""")
    out["top_families"] = _rows(con, """
        select family_id, display_name, slug, record_count, round(penalty_total_usd) penalty_total_usd,
               (select count(*) from family_member m where m.family_id = f.family_id) members
        from family f where record_count > 0 order by record_count desc, penalty_total_usd desc, family_id limit 40""")
    resolve.canon_table(con)   # temp.canon: merged entity -> survivor, for the identifier lists below
    group = "(select ? union select entity_id from temp.canon where canon_id = ?)"
    sample: dict = {}
    for grade in ("A", "B", "C"):
        keys, flags = [], {}
        for record_id, seq, entity_id, party, legal, hq_state, jur in con.execute("""
                select m.record_id, m.party_seq, m.entity_id, p.name_as_written, e.legal_name, e.hq_state, e.jurisdiction
                from record_match m join record_party p using (record_id, party_seq)
                join entity e on e.entity_id = m.entity_id where m.grade = ?""", (grade,)):
            k = (record_id, seq, entity_id)
            keys.append(k)
            f = [n for n, hit in (("non_us_entity", not match.is_us(hq_state, jur)),
                                  ("legal_form_differs", match.form_differs(party, legal))) if hit]
            if f:
                flags[k] = f
        keys.sort(key=lambda k: hashlib.sha256("|".join(map(str, k)).encode()).hexdigest())
        if grade == "B":   # stratified: the rows most likely to be a wrong entity first
            first = [k for k in keys if k in flags][:AUDIT_B_FLAGGED]
            keys = first + [k for k in keys if k not in set(first)]
        out.setdefault("audit_flagged_counts", {})[grade] = len(flags)
        rows = []
        for record_id, seq, entity_id in keys[:AUDIT_PER_GRADE]:
            r = con.execute("""
                select p.name_as_written party, p.role party_role, r.title case_title, r.event_date case_date,
                       r.amount_usd penalty_usd, e.legal_name entity, e.entity_id, e.status entity_status,
                       e.hq_city, e.hq_state, e.jurisdiction, m.method, m.confidence, m.evidence, m.owner_at_event,
                       (select legal_name from entity o where o.entity_id = m.owner_at_event) owner_name
                from record_match m join record_party p using (record_id, party_seq)
                join record r using (record_id) join entity e on e.entity_id = m.entity_id
                where m.record_id = ? and m.party_seq = ? and m.entity_id = ?""",
                (record_id, seq, entity_id)).fetchone()
            item = dict(r)
            idents = [f"{i['scheme']}:{i['value']}" for i in con.execute(
                f"select distinct scheme, value from entity_identifier where entity_id in {group} "
                "order by scheme <> 'lei', scheme, value limit 8", (entity_id, entity_id))]
            sources = [s[0] for s in con.execute(
                f"select distinct source_id from entity_identifier where entity_id in {group} order by 1",
                (entity_id, entity_id))]
            fac = [f"{f[0] or '?'}, {f[1] or '?'} {f[2] or ''}".rstrip() for f in con.execute(
                "select addr_city, addr_state, addr_postal from record_party where record_id = ? and role = 'facility' "
                "order by party_seq limit 4", (record_id,))]
            item["flags"] = list(flags.get((record_id, seq, entity_id), []))
            if (item["evidence"] or "").startswith(match.PREDATES_TAG):
                item["flags"].append("event_predates_recorded_ownership")
            item.update(record_id=record_id, party_seq=seq, entity_sources=sources, entity_identifiers=idents,
                        case_facilities=fac,
                        case_title=_clip(item["case_title"], 120), party=_clip(item["party"], 120),
                        evidence=_clip(item["evidence"], 400))
            if item["owner_at_event"] == entity_id:
                item.pop("owner_name")
                item["owner_at_event"] = "(itself)"
            rows.append(item)
        sample[grade] = rows
    out["audit_sample"] = sample
    own = families.Ownership(con)
    names = _Names(con)
    out["family_checks"] = family_checks(con, own, names)
    out["probes"] = probes(con, own, names)
    try:
        out["_hidden_names"] = hidden_names(con, own, names)
    except Exception:  # noqa: BLE001 - a diagnostic; never fails the report
        out["_hidden_names"] = {"error": traceback.format_exc()[-1500:]}
    return out


HIDDEN_NAMES = 220   # most frequent party names with no confirmed match, written beside the report


def hidden_names(con, own=None, names=None, top: int = HIDDEN_NAMES) -> dict:
    """The party name keys with the most defendant/respondent rows that have no A or B match,
    each with the probe detail (candidate entities, grades, reasons). Shows where recall is lost."""
    rows = con.execute("""
        select p.name_norm, count(*) n, max(p.name_as_written) from record_party p
        where p.role in ('defendant', 'respondent') and p.name_norm is not null and p.name_norm != ''
          and not exists (select 1 from record_match m where m.record_id = p.record_id
                          and m.party_seq = p.party_seq and m.grade in ('A', 'B'))
        group by p.name_norm order by n desc, p.name_norm limit ?""", (top,)).fetchall()
    detail = probes(con, own, names, keys=[r[0] for r in rows])
    return {"names": [{"key": r[0], "hidden_rows": r[1], "as_written": r[2], **detail.get(r[0], {})} for r in rows]}


class _Names:
    """entity_id -> legal name, cached."""

    def __init__(self, con):
        self.con, self.cache = con, {}

    def __call__(self, eid: str) -> str:
        if eid not in self.cache:
            r = self.con.execute("select legal_name from entity where entity_id = ?", (eid,)).fetchone()
            self.cache[eid] = _clip(r[0], 50) if r else eid
        return self.cache[eid]


def _hop(link: dict, names) -> str:
    """'kind: child -> parent [from..to] conf source' for a families.Ownership.chain hop."""
    return (f"{link['kind']}: {names(link['child'])} [{link['child']}] -> {names(link['parent'])} [{link['parent']}] "
            f"{link['valid_from'] or '?'}..{link['valid_to'] or 'open'} conf {link['confidence']} {link['source']}")


def _chain_text(own, eid: str, names) -> dict:
    out = {"chain": [_hop(h, names) for h in own.chain(eid)]}
    ignored = [_hop({"kind": l[1], "child": eid, "parent": l[0], "valid_from": l[2], "valid_to": l[3],
                     "confidence": l[4], "source": l[5]}, names) for l in own.ignored.get(eid, ()) if l[3] is None]
    if ignored:
        out["ignored_stale_links"] = ignored
    since = own.owned_since(eid)
    if since:
        out["owned_since"] = since
    return out


FAMILY_CHECKS = 30
FAMILY_CHECK_MEMBERS = 3


def family_checks(con, own, names) -> list[dict]:
    """For the top FAMILY_CHECKS families by A/B records: the top entity and the
    FAMILY_CHECK_MEMBERS member entities with the most A/B records, each with its chain of
    links to the top (families.Ownership.chain) and how many of its A/B records predate the
    chain (event_date < owned_since). Needs temp.canon."""
    out = []
    for fid, top, display, records, penalty in con.execute("""
            select family_id, top_entity_id, display_name, record_count, round(penalty_total_usd)
            from family where record_count > 0
            order by record_count desc, penalty_total_usd desc, family_id limit ?""", (FAMILY_CHECKS,)).fetchall():
        rows = con.execute("""
            select x.eid, count(distinct x.record_id) n, round(sum(r.amount_usd)) usd,
                   group_concat(r.event_date, ',') dates
            from (select distinct coalesce(c.canon_id, m.entity_id) eid, m.record_id
                  from record_match m left join temp.canon c on c.entity_id = m.entity_id
                  where m.grade in ('A', 'B')) x
            join family_member fm on fm.entity_id = x.eid and fm.family_id = ?
            join record r on r.record_id = x.record_id
            group by x.eid order by n desc, x.eid limit ?""", (fid, FAMILY_CHECK_MEMBERS)).fetchall()
        members = []
        for eid, n, usd, dates in rows:
            item = {"entity": f"{names(eid)} [{eid}]", "ab_records": n, "penalty_usd": usd}
            item.update(_chain_text(own, eid, names))
            since = item.get("owned_since")
            if since:
                item["ab_records_before_owned_since"] = sum(1 for d in (dates or "").split(",") if d and d < since)
            members.append(item)
        out.append({"family_id": fid, "display_name": display, "top": f"{names(top)} [{top}]",
                    "record_count": records, "penalty_total_usd": penalty, "top_members": members})
    return out


def probes(con, own=None, names=None, keys=None) -> dict:
    """For each probe name key: every entity carrying it (one line each, at most
    PROBE_ENTITIES), the defendant/respondent rows carrying it by best grade, and the
    PROBE_C_PREFIXES most frequent evidence prefixes (first PROBE_C_PREFIX_CHARS characters,
    with counts) of its grade C matches (``c_evidence_top``).
    Needs temp.canon (match_report builds it); uses temp.resolve_outcome when resolve ran on
    this connection."""
    own = own or families.Ownership(con)
    names = names or _Names(con)
    has_outcome = con.execute("select 1 from sqlite_temp_master where name = 'resolve_outcome'").fetchone()
    losers: dict[str, list[str]] = {}
    for loser, survivor in con.execute("select entity_id, canon_id from temp.canon order by entity_id"):
        losers.setdefault(survivor, []).append(loser)
    out: dict = {}
    for key in (keys if keys is not None else dict.fromkeys(normalize.name_key(n) for n in PROBE_NAMES)):
        ents = con.execute("select entity_id, group_concat(distinct name_kind) from entity_name where name_norm = ? "
                           "group by entity_id order by entity_id", (key,)).fetchall()
        lines = []
        for eid, kinds in ents[:PROBE_ENTITIES]:
            e = con.execute("select legal_name, status, merged_into, jurisdiction, hq_city, hq_state from entity "
                            "where entity_id = ?", (eid,)).fetchone()
            src = ",".join(r[0] for r in con.execute(
                "select distinct source_id from entity_identifier where entity_id = ? order by 1", (eid,)))
            ids = ",".join(f"{r[0]}:{r[1]}" for r in con.execute(
                "select scheme, value from entity_identifier where entity_id = ? and scheme in ('lei','cik','ticker') "
                "order by scheme, value limit 4", (eid,)))
            canon = e["merged_into"] if e["status"] == "merged" and e["merged_into"] else eid
            fam = con.execute("select f.family_id, f.top_entity_id, (select count(*) from family_member x "
                              "where x.family_id = f.family_id) from family_member m join family f using (family_id) "
                              "where m.entity_id = ?", (canon,)).fetchone()
            res = None
            if has_outcome:
                r = con.execute("select outcome, gleif_id from temp.resolve_outcome where entity_id = ?",
                                (eid,)).fetchone()
                res = (r[0] + (f" (gleif {r[1]})" if r[1] and r[0].startswith("refused") else "")) if r else None
            if losers.get(eid):
                res = f"survivor of {','.join(losers[eid][:3])}"
            merged = f"merged->{e['merged_into']}" if e["status"] == "merged" else \
                e["status"] + (f" (gleif successor {e['merged_into']})" if e["merged_into"] else "")
            lines.append(" | ".join([
                eid, _clip(e["legal_name"], 60), src or "?", merged, e["jurisdiction"] or "-",
                f"{e['hq_city'] or '-'}, {e['hq_state'] or '-'}", ids or "-", f"names:{kinds}",
                f"family {fam[0]} top {fam[1]} size {fam[2]}" if fam else "no family row (standalone)",
                f"resolve:{res or '-'}"]
                + ([f"chain: {' ; '.join(c['chain']) or '-'}"
                    + (f" ; ignored stale: {' ; '.join(c['ignored_stale_links'])}" if "ignored_stale_links" in c else "")]
                   if (c := _chain_text(own, canon, names))["chain"] or "ignored_stale_links" in c else [])))
        grades: dict = {}
        by_source: dict = {}
        for g, src, states in con.execute(f"""
                select coalesce(min(m.grade), 'none'), r.source_id,
                       (select group_concat(distinct f.addr_state) from record_party f
                        where f.record_id = p.record_id and f.addr_state is not null
                          and (f.role = 'facility' or f.party_seq = p.party_seq))
                from record_party p join record r on r.record_id = p.record_id
                left join record_match m on m.record_id = p.record_id and m.party_seq = p.party_seq
                where p.name_norm = ? and p.role in ({match._ROLE_SQL})
                group by p.record_id, p.party_seq""", (key,)):
            grades[g] = grades.get(g, 0) + 1
            b = by_source.setdefault(src, {"grades": {}, "states": {}})
            b["grades"][g] = b["grades"].get(g, 0) + 1
            for st in (states or "").split(","):    # the reverse check: where this name is seen in the source
                if st:
                    b["states"][st] = b["states"].get(st, 0) + 1
        for b in by_source.values():
            b["grades"] = dict(sorted(b["grades"].items()))
            b["states"] = dict(sorted(b["states"].items(), key=lambda kv: (-kv[1], kv[0]))[:5])
        prefixes = {}
        for grade, ev, n in con.execute(f"""
                select m.grade, substr(m.evidence, 1, ?) ev, count(*) n from record_party p
                join record_match m on m.record_id = p.record_id and m.party_seq = p.party_seq
                where p.name_norm = ? and p.role in ({match._ROLE_SQL})
                group by 1, 2 order by 3 desc, 2""", (PROBE_C_PREFIX_CHARS, key)):
            rows = prefixes.setdefault("c" if grade == "C" else "ab", [])
            if len(rows) < PROBE_C_PREFIXES:
                rows.append({"evidence": ev, "matches": n} if grade == "C" else
                            {"grade": grade, "evidence": ev, "matches": n})
        # rule:v12 targeted probe: each matched entity's place in its family and the rule that fired
        matched = []
        for eid, grade, n, ev in con.execute(f"""
                select m.entity_id, m.grade, count(*), min(m.evidence) from record_party p
                join record_match m on m.record_id = p.record_id and m.party_seq = p.party_seq
                where p.name_norm = ? and p.role in ({match._ROLE_SQL})
                group by 1, 2 order by 3 desc, 1, 2 limit ?""", (key, PROBE_MATCHED)):
            fam = con.execute("select f.family_id, f.top_entity_id, (select count(*) from family_member x "
                              "where x.family_id = f.family_id), m.depth from family_member m "
                              "join family f using (family_id) where m.entity_id = ?", (eid,)).fetchone()
            src = ",".join(r[0] for r in con.execute(
                "select distinct source_id from entity_identifier where entity_id = ? order by 1", (eid,)))
            matched.append({"entity": f"{eid} {names(eid)}", "grade": grade, "matches": n, "sources": src or "?",
                            "family_top": f"{fam[1]} {names(fam[1])}" if fam else None,
                            "family_size": fam[2] if fam else 1, "is_top": bool(fam and fam[1] == eid),
                            "depth": fam[3] if fam else 0,
                            "rule": _clip((ev or "").split(":")[0], PROBE_C_PREFIX_CHARS)})
        out[key] = {"entities_total": len(ents), "entities": lines, "parties": sum(grades.values()),
                    "parties_by_best_grade": dict(sorted(grades.items())), "c_evidence_top": prefixes.get("c", []),
                    "ab_evidence_top": prefixes.get("ab", []), "parties_by_source": dict(sorted(by_source.items())),
                    "matched_entities": matched}
    return out


REPORT_LIMIT = 390_000   # bytes; the report is committed to a public branch


def fit_report(report: dict, limit: int = REPORT_LIMIT) -> str:
    """Serialise the report; if it is over ``limit`` bytes, shorten the audit sample's
    evidence and titles, then drop sample rows (the same rows every time), until it fits.
    What was cut is recorded in report["report_trimmed"]."""
    text = json.dumps(report, indent=1, default=str)
    sample = report.get("matching", {}).get("audit_sample")
    if len(text) <= limit or not sample:
        return text
    report["report_trimmed"] = []
    for clip in (200, 120):
        for rows in sample.values():
            for row in rows:
                row["evidence"] = _clip(row.get("evidence"), clip)
                row["case_title"] = _clip(row.get("case_title"), 80)
        report["report_trimmed"].append(f"audit evidence clipped to {clip} chars")
        text = json.dumps(report, indent=1, default=str)
        if len(text) <= limit:
            return text
    while len(text) > limit and any(sample.values()):
        keep = max(len(rows) for rows in sample.values()) - 10
        for grade in sample:
            sample[grade] = sample[grade][:max(keep, 0)]
        report["report_trimmed"].append(f"audit sample cut to {max(keep, 0)} per grade")
        text = json.dumps(report, indent=1, default=str)
    return text


def run_steps(con, report: dict, site_dir=None, audit_path=None, built_at: str | None = None) -> bool:
    """Run resolve, match, families, then export (when ``site_dir`` is given) and audit (when
    ``audit_path`` is given). Returns True if one failed. Each step gets an entry in
    report["steps"]; a step after a failed one still runs on what is there."""
    failed = False
    report["steps"] = {}
    own = None
    names = STEPS + (("export",) if site_dir else ()) + (("audit",) if audit_path else ())
    for name in names:
        entry: dict = {}
        start = time.monotonic()
        try:
            if name == "resolve":
                entry["stats"] = resolve.run(con)
            elif name == "match":
                own = families.prepare(con)
                entry["stats"] = match.run(con, own)
            elif name == "families":
                own = own or families.prepare(con)
                entry["stats"] = families.run(con, own)
            elif name == "export":
                entry["stats"] = export.run(con, site_dir, page_families=PAGE_FAMILIES,
                                            built_at=built_at or report.get("started_at"), own=own)
            else:
                entry["stats"] = audit_export.write(audit_export.run(con), audit_path)
            con.commit()
        except Exception as err:  # noqa: BLE001 - report every step, then fail the job
            con.rollback()
            failed = True
            own = None
            entry["error"] = str(err)
            entry["trace"] = traceback.format_exc()[-3000:]
        entry["seconds"] = round(time.monotonic() - start, 1)
        entry["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
        report["steps"][name] = entry
        print(name, json.dumps({k: v for k, v in entry.items() if k not in ("stats", "stats_new")})[:600], file=sys.stderr)
    return failed


def check_urls(con) -> list[dict]:
    """Open a few official links so a broken URL pattern is caught before it ships: the three
    latest ECHO records, then one record of each source in URL_CHECK_SOURCES (their links are
    a search page and a dataset page, so mentions_id is expected to be false there)."""
    checks = []
    rows = con.execute("select record_id, official_url from record where source_id = 'epa_echo_cases' "
                       "order by event_date desc limit 3").fetchall()
    for source_id in URL_CHECK_SOURCES:
        rows += con.execute("select record_id, official_url from record where source_id = ? and withdrawn_at is null "
                            "order by event_date desc, record_id limit 1", (source_id,)).fetchall()
    for row in rows:
        resp = http.fetch(row["official_url"], retries=1, max_bytes=60_000)
        body = resp.body.decode("utf-8", "replace")
        native = row["record_id"].split(":", 1)[1]
        checks.append({"record_id": row["record_id"], "url": row["official_url"], "status": resp.status,
                       "final_url": resp.url, "bytes": len(resp.body),
                       "title": body.split("<title>")[1].split("</title>")[0].strip()[:120] if "<title>" in body else None,
                       "mentions_id": native in body})
    return checks


def _cache_index(cache: Path | None) -> dict | None:
    try:
        index = json.loads((cache / "index.json").read_text())
        return index if isinstance(index, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _cached(cache: Path | None, max_age_hours: float | None = None) -> dict | None:
    """Paths of a stored copy ({key: path}), or None when there is none (or it is too old)."""
    try:
        index = json.loads((cache / "index.json").read_text())
        if max_age_hours is not None and time.time() - float(index["saved_at"]) > max_age_hours * 3600:
            return None
        paths = {k: cache / v for k, v in index["files"].items()}
        return paths if paths and all(p.is_file() for p in paths.values()) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _store_cache(cache: Path, paths: dict, root: Path | None = None, meta: dict | None = None) -> None:
    """Store a copy of ``paths`` in ``cache`` (written beside it, then put in place). Without
    ``root`` the files are numbered. With ``root`` (the collector's fetch directory) every file
    under it is copied under ``files/`` with its path relative to ``root``, since loaders read
    file names and manifests that list files beside them; a path outside ``root`` goes under
    ``extra/``. ``meta`` is added to index.json."""
    new = cache.with_name(cache.name + ".new")
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(parents=True)
    files = {}
    if root is None:
        for n, (key, src) in enumerate(sorted(paths.items())):
            files[key] = f"{n:04d}{Path(src).suffix}"
            shutil.copyfile(src, new / files[key])
    else:
        root = Path(root).resolve()
        for src in sorted(p for p in root.rglob("*") if p.is_file()):
            dest = new / "files" / src.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        for n, (key, src) in enumerate(sorted(paths.items())):
            src = Path(src).resolve()
            try:
                files[key] = (Path("files") / src.relative_to(root)).as_posix()
            except ValueError:
                files[key] = f"extra/{n:04d}{src.suffix}"
                (new / "extra").mkdir(exist_ok=True)
                shutil.copyfile(src, new / files[key])
    (new / "index.json").write_text(json.dumps({**(meta or {}), "saved_at": time.time(), "files": files}))
    shutil.rmtree(cache, ignore_errors=True)
    new.rename(cache)


def _tree_bytes(path: Path) -> int:
    try:
        return sum(p.stat().st_size for p in Path(path).rglob("*") if p.is_file())
    except OSError:
        return 0


def _copy_bytes(root: Path, paths: dict) -> int:
    """Bytes a last good copy of ``paths`` fetched into ``root`` would take."""
    root = Path(root).resolve()
    outside = 0
    for src in paths.values():
        src = Path(src).resolve()
        if root not in src.parents:
            outside += src.stat().st_size
    return _tree_bytes(root) + outside


def _keeps_last_good(name: str) -> bool:
    return name in OPTIONAL_COLLECTORS and name not in OWN_STORE_COLLECTORS and name not in CACHED_COLLECTORS


def _records_loaded(stats) -> int | None:
    n = stats.get("records_loaded") if isinstance(stats, dict) else None
    return n if isinstance(n, int) and not isinstance(n, bool) else None


def _load(con, module, paths: dict, entry: dict) -> None:
    entry["files"] = {k: Path(v).stat().st_size for k, v in paths.items()}
    start = time.monotonic()
    entry["stats"] = module.load(con, paths)
    con.commit()
    entry["load_seconds"] = round(time.monotonic() - start, 1)


def _load_last_good(con, module, keep: Path, entry: dict, how: str) -> None:
    """Load the last good copy in place of what this build fetched (``how``: stale, kept_larger)."""
    con.rollback()   # drop what the fresh files left uncommitted
    index = _cache_index(keep) or {}
    entry["from_cache"] = how
    try:
        entry["cache_age_hours"] = round((time.time() - float(index["saved_at"])) / 3600, 1)
    except (KeyError, TypeError, ValueError):
        entry["cache_age_hours"] = None
    entry.pop("stats", None)
    _load(con, module, _cached(keep), entry)


def _collect(con, name: str, module, args, entry: dict) -> None:
    """Fetch and load one collector into ``entry``; raises when it failed."""
    keep = Path(args.cache) / name if args.cache and _keeps_last_good(name) else None
    try:
        start = time.monotonic()
        cache = Path(args.cache) / name if args.cache and name in CACHED_COLLECTORS else None
        paths = _cached(cache, max_age_hours=CACHE_FRESH_HOURS) if cache else None
        if paths is not None:
            entry["from_cache"] = "fresh"
        else:
            entry["failed_step"] = "fetch"
            try:
                paths = module.fetch(Path(args.tmp) / name)
                if cache:
                    _store_cache(cache, paths)
            except Exception as err:  # noqa: BLE001 - a rate limited source falls back to its last good copy
                paths = _cached(cache) if cache else None
                if paths is None:
                    raise
                entry["from_cache"] = "after_failure"
                entry["fetch_error"] = str(err)[:300]
        entry["fetch_seconds"] = round(time.monotonic() - start, 1)
        entry["files"] = {k: Path(v).stat().st_size for k, v in paths.items()}
        entry["failed_step"] = "load"
        start = time.monotonic()
        stats = module.load(con, paths)
        entry.pop("failed_step")
    except Exception as err:  # noqa: BLE001 - an optional source falls back to its last good copy
        if keep is None or _cached(keep) is None:
            entry.pop("failed_step", None)
            raise
        entry["fetch_error"] = str(err)[:300]
        _load_last_good(con, module, keep, entry, "stale")
        return
    if keep is not None:
        kept = (_cache_index(keep) or {}).get("records_loaded")
        new_n = _records_loaded(stats)
        if (isinstance(kept, int) and new_n is not None and new_n < kept * KEEP_LARGER_RATIO
                and _cached(keep) is not None):
            entry["records_loaded_new"], entry["records_loaded_kept"] = new_n, kept
            entry["stats_new"] = stats
            _load_last_good(con, module, keep, entry, "kept_larger")
            return
    entry["stats"] = stats
    con.commit()
    entry["load_seconds"] = round(time.monotonic() - start, 1)
    if keep is not None:
        size = _copy_bytes(Path(args.tmp) / name, paths)
        if size > LAST_GOOD_MAX_BYTES:
            entry["last_good"] = {"saved": False, "bytes": size, "reason": f"over {LAST_GOOD_MAX_BYTES} bytes"}
            return
        try:
            _store_cache(keep, paths, root=Path(args.tmp) / name, meta={"records_loaded": _records_loaded(stats)})
            entry["last_good"] = {"saved": True, "bytes": _tree_bytes(keep)}
        except OSError as err:
            entry["last_good"] = {"saved": False, "bytes": size, "reason": str(err)[:300]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="build/diligraph.sqlite")
    parser.add_argument("--report", default="build/build-report.json")
    parser.add_argument("--tmp", default="build/tmp")
    parser.add_argument("--only", nargs="*", default=list(COLLECTORS))
    parser.add_argument("--site", default="build/site", help="static export directory")
    parser.add_argument("--audit", default="build/audit/sample.json", help="audit sample file")
    parser.add_argument("--cache", default=None, help="directory kept between builds for rate limited sources")
    parser.add_argument("--no-steps", action="store_true", help="skip resolve, match, families, export and audit")
    args = parser.parse_args(argv)

    if args.cache:
        os.environ["DILIGRAPH_CACHE"] = str(Path(args.cache).resolve())   # collectors that keep their own store
    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = db.create(db_path) if not db_path.exists() else db.connect(db_path)
    report: dict = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "collectors": {}}
    failed = False
    for name in args.only:
        module = COLLECTORS[name]
        entry: dict = {}
        try:
            _collect(con, name, module, args, entry)
        except Exception as err:  # noqa: BLE001 - report every collector, then fail the job
            if name in OPTIONAL_COLLECTORS:
                entry["optional"] = True
            else:
                failed = True
            entry["error"] = str(err)
            entry["trace"] = traceback.format_exc()[-3000:]
        entry["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
        report["collectors"][name] = entry
        print(name, json.dumps({k: v for k, v in entry.items() if k not in ("stats", "stats_new")})[:600], file=sys.stderr)
    con.rollback()   # drop anything a failed collector left uncommitted before the steps commit
    if args.cache and Path(args.cache).is_dir():   # actions/cache allows 10 GB a repository
        report["cache_bytes"] = _tree_bytes(Path(args.cache))
        report["cache_copies"] = {p.name: _tree_bytes(p) for p in sorted(Path(args.cache).iterdir()) if p.is_dir()}
    if not args.no_steps:
        failed = run_steps(con, report, site_dir=args.site, audit_path=args.audit) or failed
    try:
        report["summary"] = summarise(con)
    except Exception as err:  # noqa: BLE001
        failed = True
        report["summary_error"] = traceback.format_exc()[-3000:]
    try:
        report["matching"] = match_report(con)
    except Exception as err:  # noqa: BLE001
        failed = True
        report["matching_error"] = traceback.format_exc()[-3000:]
    try:
        report["url_checks"] = check_urls(con)
    except Exception as err:  # noqa: BLE001
        failed = True
        report["url_checks_error"] = traceback.format_exc()[-3000:]
    con.close()
    report["db_bytes"] = db_path.stat().st_size
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    hidden = (report.get("matching") or {}).pop("_hidden_names", None)
    if hidden is not None:
        Path(args.report).with_name("hidden-names.json").write_text(json.dumps(hidden, indent=1))
    Path(args.report).write_text(fit_report(report))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
