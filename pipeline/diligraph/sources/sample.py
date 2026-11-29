"""Pull small real samples of each bulk source so collectors are written against
actual columns and values. Writes header + first rows + row counts per file.

    PYTHONPATH=pipeline python -m diligraph.sources.sample --out build/samples
"""
from __future__ import annotations

import argparse
import time
import csv
import io
import json
import sys
import traceback
import zipfile
from pathlib import Path

from .. import http

csv.field_size_limit(1 << 30)
WATCH = ("BOEING", "WELLS FARGO", "TYSON FOODS", "EXXON", "3M CO")


def _sample_csv(handle, out_path: Path, *, rows: int = 60, watch_cols: tuple[str, ...] = ()) -> dict:
    """Copy header + first `rows` rows, plus up to 40 rows naming a watched company."""
    reader = csv.reader(io.TextIOWrapper(handle, encoding="utf-8", errors="replace", newline=""))
    header = next(reader, [])
    watch_idx = [header.index(c) for c in watch_cols if c in header]
    kept, watched, total = [], [], 0
    for row in reader:
        total += 1
        if total <= rows:
            kept.append(row)
        elif watch_idx and len(watched) < 40:
            cells = " ".join(row[i] for i in watch_idx if i < len(row)).upper()
            if any(w in cells for w in WATCH):
                watched.append(row)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(header)
        writer.writerows(kept)
        writer.writerows(watched)
    return {"file": out_path.name, "columns": len(header), "rows_total": total,
            "rows_sampled": len(kept) + len(watched), "header": header}


def _sample_zip(zip_path: Path, out_dir: Path, watch: dict[str, tuple[str, ...]] | None = None,
                rows: int = 60) -> list[dict]:
    results = []
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            entry = {"member": info.filename, "bytes": info.file_size}
            if info.filename.lower().endswith(".csv"):
                cols = ()
                for key, value in (watch or {}).items():
                    if key.lower() in info.filename.lower():
                        cols = value
                with archive.open(info) as handle:
                    entry.update(_sample_csv(handle, out_dir / Path(info.filename).name, rows=rows, watch_cols=cols))
            results.append(entry)
    return results


def gleif(out: Path, tmp: Path) -> dict:
    index = json.loads(http.fetch("https://goldencopy.gleif.org/api/v2/golden-copies/publishes/lei2/latest").body)
    rr_index = json.loads(http.fetch("https://goldencopy.gleif.org/api/v2/golden-copies/publishes/rr/latest").body)
    (out / "gleif").mkdir(parents=True, exist_ok=True)
    (out / "gleif" / "lei2_latest.json").write_text(json.dumps(index, indent=1))
    (out / "gleif" / "rr_latest.json").write_text(json.dumps(rr_index, indent=1))
    report = {}
    for kind, idx, watch in (("rr", rr_index, {}),
                             ("lei2", index, {".csv": ("Entity.LegalName",)})):
        url = idx["data"]["full_file"]["csv"]["url"]
        meta = http.download(url, tmp / f"gleif_{kind}.zip")
        report[kind] = {"url": url, "bytes": meta["bytes"],
                        "files": _sample_zip(tmp / f"gleif_{kind}.zip", out / "gleif" / kind, watch)}
    return report


def echo(out: Path, tmp: Path) -> dict:
    report = {}
    for name, watch in (("case_downloads", {"DEFENDANTS": ("DEFENDANT_NAME",), "FACILITIES": ("FACILITY_NAME",)}),
                        ("frs_downloads", {"FRS_FACILITIES": ("FAC_NAME",), "ORGANIZATION": ("ORG_NAME",)})):
        url = f"https://echo.epa.gov/files/echodownloads/{name}.zip"
        meta = http.download(url, tmp / f"{name}.zip")
        report[name] = {"url": url, "bytes": meta["bytes"], "last_modified": meta["headers"].get("Last-Modified"),
                        "files": _sample_zip(tmp / f"{name}.zip", out / "echo" / name, watch, rows=40)}
    return report


def small_json(out: Path, tmp: Path) -> dict:
    post = {"Content-Type": "application/json"}
    calls = {
        "usaspending_recipient_search.json": ("https://api.usaspending.gov/api/v2/recipient/", post,
                                              json.dumps({"keyword": "boeing", "limit": 10}).encode()),
        "usaspending_recipient_search_p.json": ("https://api.usaspending.gov/api/v2/recipient/", post,
                                                json.dumps({"keyword": "tyson foods", "limit": 10, "award_type": "all"}).encode()),
        "usaspending_bulk_download_list.json": ("https://api.usaspending.gov/api/v2/bulk_download/list_monthly_files/", post,
                                                json.dumps({"agency": "all", "fiscal_year": 2026, "type": "contracts"}).encode()),
        "hf_fastdol_dataset.json": ("https://huggingface.co/api/datasets/FastDOLz/cross-agency-federal-violations", {}, None),
        "hf_fastdol_tree.json": ("https://huggingface.co/api/datasets/FastDOLz/cross-agency-federal-violations/tree/main?recursive=true", {}, None),
        "hf_fastdol_readme.md": ("https://huggingface.co/datasets/FastDOLz/cross-agency-federal-violations/raw/main/README.md", {}, None),
        "zenodo_fastdol_search.json": ("https://zenodo.org/api/records?q=fastdol&size=5", {}, None),
        "lda_registrants.json": ("https://lda.gov/api/v1/registrants/?page_size=3", {}, None),
        "lda_filings.json": ("https://lda.gov/api/v1/filings/?filing_year=2026&page_size=2", {}, None),
        "doj_press.json": ("https://www.justice.gov/api/v1/press_releases.json?pagesize=3", {}, None),
        "doj_corporate_crime.html": ("https://www.justice.gov/corporate-crime/corporate-crime-case-database", {}, None),
        "cpr_browse.html": ("https://corporate-prosecution-registry.com/browse/", {}, None),
        "hhs_leie_head.csv": ("https://oig.hhs.gov/exclusions/downloadables/UPDATED.csv", {"Range": "bytes=0-20000"}, None),
        "echo_downloads_page.html": ("https://echo.epa.gov/tools/data-downloads", {}, None),
    }
    report = {}
    (out / "small").mkdir(parents=True, exist_ok=True)
    for name, (url, headers, body) in calls.items():
        resp = http.fetch(url, headers=headers, data=body, retries=1, max_bytes=400_000)
        (out / "small" / name).write_bytes(resp.body)
        report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body)}
    # Follow the first USAspending recipient to its detail record (parent links live there).
    try:
        first = json.loads((out / "small" / "usaspending_recipient_search.json").read_text())["results"]
        for i, row in enumerate(first[:3]):
            resp = http.fetch(f"https://api.usaspending.gov/api/v2/recipient/{row['id']}/", retries=1)
            (out / "small" / f"usaspending_recipient_detail_{i}.json").write_bytes(resp.body)
            report[f"usaspending_recipient_detail_{i}.json"] = {"status": resp.status, "id": row["id"]}
    except Exception as err:  # noqa: BLE001 - a sample run records failures and keeps going
        report["usaspending_recipient_detail"] = {"error": str(err)}
    return report


def sec(out: Path, tmp: Path) -> dict:
    """A few whole filer records, the ticker list, and the member listing of the bulk file."""
    import os

    if not os.environ.get("SEC_CONTACT_EMAIL", "").strip():
        return {"error": "SEC_CONTACT_EMAIL not set"}
    report = {}
    (out / "sec").mkdir(parents=True, exist_ok=True)
    calls = {
        "company_tickers.json": "https://www.sec.gov/files/company_tickers.json",
        "company_tickers_exchange.json": "https://www.sec.gov/files/company_tickers_exchange.json",
        "submissions_wells_fargo.json": "https://data.sec.gov/submissions/CIK0000072971.json",
        "submissions_boeing.json": "https://data.sec.gov/submissions/CIK0000012927.json",
        "submissions_tyson.json": "https://data.sec.gov/submissions/CIK0000100493.json",
    }
    for name, url in calls.items():
        resp = http.fetch(url, retries=1)
        body = resp.body
        if name.startswith("submissions_") and resp.status == 200:
            # Keep everything except the long filing arrays, which are trimmed to 5 entries.
            data = json.loads(body)
            recent = data.get("filings", {}).get("recent", {})
            for key, value in list(recent.items()):
                if isinstance(value, list):
                    recent[key] = value[:5]
            body = json.dumps(data, indent=1).encode()
        elif name.startswith("company_tickers") and resp.status == 200:
            data = json.loads(body)
            if isinstance(data, dict) and "data" in data:
                data["data"] = data["data"][:40]
            elif isinstance(data, dict):
                data = {k: data[k] for k in list(data)[:40]}
            body = json.dumps(data, indent=1).encode()
        (out / "sec" / name).write_bytes(body)
        report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body)}
    meta = http.download("https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip", tmp / "sec_submissions.zip")
    with zipfile.ZipFile(tmp / "sec_submissions.zip") as archive:
        infos = archive.infolist()
        main_files = [i for i in infos if "-submissions-" not in i.filename]
        report["bulk"] = {"bytes": meta["bytes"], "members": len(infos), "filer_files": len(main_files),
                          "unzipped_bytes": sum(i.file_size for i in infos),
                          "first_names": [i.filename for i in infos[:8]]}
        kinds: dict[str, int] = {}
        states: dict[str, int] = {}
        with_ein = with_former = with_ticker = 0
        for n, info in enumerate(main_files):
            if n >= 20000:
                break
            data = json.loads(archive.read(info))
            kinds[data.get("entityType") or ""] = kinds.get(data.get("entityType") or "", 0) + 1
            st = (data.get("addresses", {}).get("business", {}) or {}).get("stateOrCountry") or ""
            states[st] = states.get(st, 0) + 1
            with_ein += bool(data.get("ein"))
            with_former += bool(data.get("formerNames"))
            with_ticker += bool(data.get("tickers"))
        report["bulk"]["first_20000"] = {"entity_types": kinds, "with_ein": with_ein, "with_former_names": with_former,
                                         "with_ticker": with_ticker,
                                         "top_states": sorted(states.items(), key=lambda kv: -kv[1])[:15]}
    return report


AGENCY_PAGES = [
    ("doj_press_p0.json", "https://www.justice.gov/api/v1/press_releases.json?pagesize=50&sort=date&direction=DESC", 900_000),
    ("doj_press_p1.json", "https://www.justice.gov/api/v1/press_releases.json?pagesize=50&page=1&sort=date&direction=DESC", 900_000),
    ("doj_press_fields.json", "https://www.justice.gov/api/v1/press_releases.json?pagesize=50&sort=date&direction=DESC&fields=title,date,url,uuid,component,topic,number", 400_000),
    ("sec_litigation_releases.html", "https://www.sec.gov/enforcement-litigation/litigation-releases", 600_000),
    ("sec_litigation_releases_p1.html", "https://www.sec.gov/enforcement-litigation/litigation-releases?page=1", 600_000),
    ("sec_litigation_rss.xml", "https://www.sec.gov/enforcement-litigation/litigation-releases/rss", 400_000),
    ("sec_admin_proceedings.html", "https://www.sec.gov/enforcement-litigation/administrative-proceedings", 600_000),
    ("sec_admin_proceedings_rss.xml", "https://www.sec.gov/enforcement-litigation/administrative-proceedings/rss", 400_000),
    ("fed_enforcementactions.csv", "https://www.federalreserve.gov/supervisionreg/files/enforcementactions.csv", 600_000),
    ("occ_easearch.html", "https://apps.occ.gov/EASearch/", 300_000),
    ("occ_easearch_results.html", "https://apps.occ.gov/EASearch/?Search=bank&Category=&ItemsPerPage=50&Sort=&AutoCompleteSelection=", 600_000),
    ("cfpb_enforcement_actions.html", "https://www.consumerfinance.gov/enforcement/actions/", 600_000),
    ("cfpb_enforcement_actions_p2.html", "https://www.consumerfinance.gov/enforcement/actions/?page=2", 600_000),
    ("doj_ccdb_p0.html", "https://www.justice.gov/corporate-crime/corporate-crime-case-database", 900000),
    ("doj_ccdb_p1.html", "https://www.justice.gov/corporate-crime/corporate-crime-case-database?page=1", 900000),
    ("doj_atr_filings.html", "https://www.justice.gov/atr/antitrust-case-filings", 900000),
    ("doj_atr_filings_alpha.html", "https://www.justice.gov/atr/antitrust-case-filings-alpha", 900000),
    ("doj_fcpa_actions.html", "https://www.justice.gov/criminal/criminal-fraud/related-enforcement-actions", 900000),
    ("doj_fcpa_2024.html", "https://www.justice.gov/criminal/criminal-fraud/case/related-enforcement-actions/2024", 900000),
    ("doj_civil_fraud.html", "https://www.justice.gov/civil/fraud-section-press-releases", 600000),
    ("doj_press_body_p0.json", "https://www.justice.gov/api/v1/press_releases.json?pagesize=20&sort=date&direction=DESC&fields=title,date,url,uuid,component,topic,teaser,body", 900000),
    ("doj_press_topic_fca.json", "https://www.justice.gov/api/v1/press_releases.json?pagesize=20&sort=date&direction=DESC&parameters[topic]=False%20Claims%20Act&fields=title,date,url,uuid,topic", 300000),
    ("doj_press_title_inc.json", "https://www.justice.gov/api/v1/press_releases.json?pagesize=20&sort=date&direction=DESC&parameters[title]=Inc.&fields=title,date,url,uuid,topic", 300000),
    ("doj_press_title_agrees.json", "https://www.justice.gov/api/v1/press_releases.json?pagesize=50&sort=date&direction=DESC&parameters[title]=agrees%20to%20pay&fields=title,date,url,uuid,topic,component", 300000),
    ("doj_press_comp_atr.json", "https://www.justice.gov/api/v1/press_releases.json?pagesize=20&sort=date&direction=DESC&parameters[component]=Antitrust%20Division&fields=title,date,url,uuid,component", 300000),
    ("ofac_enforcement.html", "https://ofac.treasury.gov/civil-penalties-and-enforcement-information", 600_000),
    ("ofac_enforcement_2025.html", "https://ofac.treasury.gov/civil-penalties-and-enforcement-information/2025-enforcement-information", 600_000),
    ("ofac_enforcement_2008.html", "https://ofac.treasury.gov/civil-penalties-and-enforcement-information/2008-enforcement-information", 600_000),
    ("ofac_enforcement_2016.html", "https://ofac.treasury.gov/civil-penalties-and-enforcement-information/2016-enforcement-information", 600_000),
    ("ofac_enforcement_2020.html", "https://ofac.treasury.gov/civil-penalties-and-enforcement-information/2020-enforcement-information", 600_000),
    ("cpsc_recalls_2026.json", "https://www.saferproducts.gov/RestWebServices/Recall?format=json&RecallDateStart=2026-09-01", 900_000),
    ("openfda_drug_enforcement.json", "https://api.fda.gov/drug/enforcement.json?limit=20&sort=report_date:desc", 300_000),
    ("openfda_device_enforcement.json", "https://api.fda.gov/device/enforcement.json?limit=20&sort=report_date:desc", 300_000),
    ("openfda_food_enforcement.json", "https://api.fda.gov/food/enforcement.json?limit=20&sort=report_date:desc", 300_000),
    ("fda_warning_letters.json", "https://www.fda.gov/files/api/datatables/static/warning-letters.json", 700_000),
    ("fda_warning_letters_page.html", "https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/compliance-actions-and-activities/warning-letters", 400_000),
    ("cftc_enforcement.html", "https://www.cftc.gov/LawRegulation/EnforcementActions/index.htm", 600_000),
    ("fincen_enforcement.html", "https://www.fincen.gov/news/enforcement-actions/", 600_000),
    ("bis_penalties.html", "https://www.bis.gov/enforcement/penalties", 600_000),
    ("eeoc_newsroom.html", "https://www.eeoc.gov/newsroom/search", 400_000),
    ("phmsa_enforcement.html", "https://primis.phmsa.dot.gov/comm/reports/enforce/Enforcement.html", 300_000),
    ("federal_register_cfpb.json", "https://www.federalregister.gov/api/v1/documents.json?per_page=5&conditions%5Bagencies%5D%5B%5D=consumer-financial-protection-bureau", 200_000),
    ("dol_enfxfr_catalog.html", "https://enfxfr.dol.gov/data_catalog/", 100_000),
]


REGISTER_PAGES = [
    ("usaspending_recipients.json", "https://api.usaspending.gov/api/v2/recipient/", b'{"limit":25,"page":1,"order":"desc","sort":"amount"}'),
    ("usaspending_recipient_search.json", "https://api.usaspending.gov/api/v2/recipient/", b'{"limit":10,"page":1,"keyword":"lockheed"}'),
    ("usaspending_bulk_listing.json", "https://api.usaspending.gov/api/v2/bulk_download/list_monthly_files/", b'{"agency":"all","fiscal_year":2026,"type":"contracts"}'),
    ("fdic_institutions.json", "https://banks.data.fdic.gov/api/institutions?limit=25&offset=0&sort_by=ASSET&sort_order=DESC", None),
    ("fdic_institutions_csv.csv", "https://banks.data.fdic.gov/api/institutions?limit=25&format=csv&fields=NAME,CERT,FED_RSSD,ADDRESS,CITY,STALP,ZIP,ACTIVE,RSSDHCR,NAMEHCR,CITYHCR,STALPHCR,ESTYMD,ENDEFYMD", None),
    ("fmcsa_census.json", "https://data.transportation.gov/resource/az4n-8mr2.json?$limit=25&$where=legal_name%20like%20%27%25%20INC%27", None),
    ("fmcsa_census_count.json", "https://data.transportation.gov/resource/az4n-8mr2.json?$select=count(*)", None),
    ("irs_eo1_head.csv", "https://www.irs.gov/pub/irs-soi/eo1.csv", None),
    ("irs_eo_page.html", "https://www.irs.gov/charities-non-profits/exempt-organizations-business-master-file-extract-eo-bmf", None),
    ("cms_nursing_penalties.json", "https://data.cms.gov/provider-data/api/1/datastore/query/g6vv-u9sr/0?limit=25", None),
    ("cms_nursing_providers.json", "https://data.cms.gov/provider-data/api/1/datastore/query/4pq5-n9py/0?limit=5", None),
    ("wikidata_cik_brands.json", "https://query.wikidata.org/sparql?format=json&query=SELECT%20%3Fc%20%3FcLabel%20%3Fcik%20%3Falt%20WHERE%20%7B%3Fc%20wdt%3AP5531%20%3Fcik.%20OPTIONAL%20%7B%3Fc%20skos%3AaltLabel%20%3Falt.%20FILTER(LANG(%3Falt)%3D%22en%22)%7D%20SERVICE%20wikibase%3Alabel%20%7Bbd%3AserviceParam%20wikibase%3Alanguage%20%22en%22.%7D%7D%20LIMIT%2060", None),
    ("openfda_drug_enforcement.json", "https://api.fda.gov/drug/enforcement.json?limit=10&sort=report_date:desc", None),
    ("hhs_oig_cmp.html", "https://oig.hhs.gov/fraud/enforcement/?type=cmp-and-affirmative-exclusions", None),
    ("cftc_enf_rss.xml", "https://www.cftc.gov/RSS/RSSENF/rssenf.xml", None),
    ("openfda_device_enforcement.json", "https://api.fda.gov/device/enforcement.json?limit=10&sort=report_date:desc", None),
    ("openfda_food_enforcement.json", "https://api.fda.gov/food/enforcement.json?limit=10&sort=report_date:desc", None),
    ("openfda_drug_skip.json", "https://api.fda.gov/drug/enforcement.json?limit=5&skip=20000", None),
    ("openfda_download_index.json", "https://api.fda.gov/download.json", None),
    ("nhtsa_recalls_campaign.json", "https://api.nhtsa.gov/recalls/campaignNumber?campaignNumber=23V838000", None),
    ("nhtsa_datasets_page.html", "https://www.nhtsa.gov/nhtsa-datasets-and-apis", None),
    ("nhtsa_flat_rcl.zip.head", "https://static.nhtsa.gov/odi/ffdd/rcl/FLAT_RCL_POST_2010.zip", None),
    ("cftc_enf_page.html", "https://www.cftc.gov/LawRegulation/EnforcementActions/index.htm", None),
    ("cftc_press_enf.html", "https://www.cftc.gov/PressRoom/PressReleases?field_press_release_types_value=Enforcement", None),
    ("nrc_actions_index.html", "https://www.nrc.gov/reading-rm/doc-collections/enforcement/actions/index.html", None),
    ("nrc_actions_reactors.html", "https://www.nrc.gov/reading-rm/doc-collections/enforcement/actions/reactors/index.html", None),
    ("nrc_actions_materials.html", "https://www.nrc.gov/reading-rm/doc-collections/enforcement/actions/materials/index.html", None),
    ("bis_violations.html", "https://www.bis.gov/enforcement/oee/violations", None),
    ("eeoc_newsroom.html", "https://www.eeoc.gov/newsroom/search?keys=settle", None),
    ("nlrb_recent_filings.html", "https://www.nlrb.gov/reports/graphs-data/recent-filings", None),
    ("nlrb_recent_csv.csv", "https://www.nlrb.gov/reports/graphs-data/recent-filings?f%5B0%5D=case_type%3AC&s%5B0%5D=Open&csv=1", None),
    ("ofccp_foia_library.html", "https://www.dol.gov/agencies/ofccp/foia/library", None),
    ("phmsa_enforcement.html", "https://primis.phmsa.dot.gov/comm/reports/enforce/Enforcement.html", None),
    ("phmsa_cases_open.html", "https://primis.phmsa.dot.gov/comm/reports/enforce/CasesOpen_opid_0.html", None),
    ("fedreg_consent_decrees.json", "https://www.federalregister.gov/api/v1/documents.json?per_page=20&order=newest&conditions%5Bterm%5D=%22consent+decree%22&conditions%5Bagencies%5D%5B%5D=justice-department", None),
    ("nydfs_enforcement.html", "https://www.dfs.ny.gov/industry_guidance/enforcement_actions", None),
    ("txag_releases.html", "https://www.texasattorneygeneral.gov/news/releases", None),
    ("fca_fines_2025.html", "https://www.fca.org.uk/news/news-stories/2025-fines", None),
    ("hhs_oig_cia.html", "https://oig.hhs.gov/compliance/corporate-integrity-agreements/cia-documents.asp", None),
    ("hhs_oig_enforcement_p2.html", "https://oig.hhs.gov/fraud/enforcement/?type=cmp-and-affirmative-exclusions&page=2", None),
    ("opensanctions_index.json", "https://data.opensanctions.org/datasets/latest/index.json", None),
    ("ncua_quarterly.html", "https://ncua.gov/analysis/credit-union-corporate-call-report-data/quarterly-data", None),
    ("cms_datasets_index.json", "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items?show-reference-ids=false", None),
    ("cms_hospital_general.json", "https://data.cms.gov/provider-data/api/1/datastore/query/xubh-q36u/0?limit=5", None),
    ("cms_nursing_ownership.json", "https://data.cms.gov/provider-data/api/1/datastore/query/y2hd-n93e/0?limit=5", None),
    ("fmcsa_census_big.json", "https://data.transportation.gov/resource/az4n-8mr2.json?$limit=25&$where=power_units%20%3E%20100&$order=power_units%20DESC", None),
    ("fmcsa_census_bigcount.json", "https://data.transportation.gov/resource/az4n-8mr2.json?$select=count(*)&$where=power_units%20%3E%3D%2010", None),
    ("usaspending_parents.json", "https://api.usaspending.gov/api/v2/recipient/?", None),
    ("wikidata_ticker_aliases.json", "https://query.wikidata.org/sparql?format=json&query=SELECT%20%3Fc%20%3FcLabel%20%3Fcik%20(GROUP_CONCAT(DISTINCT%20%3Falt%3Bseparator%3D%22%7C%22)%20AS%20%3Falts)%20WHERE%20%7B%3Fc%20wdt%3AP5531%20%3Fcik%3B%20wdt%3AP414%20%3Fex.%20OPTIONAL%20%7B%3Fc%20skos%3AaltLabel%20%3Falt.%20FILTER(LANG(%3Falt)%3D%22en%22)%7D%20SERVICE%20wikibase%3Alabel%20%7Bbd%3AserviceParam%20wikibase%3Alanguage%20%22en%22.%7D%7D%20GROUP%20BY%20%3Fc%20%3FcLabel%20%3Fcik%20LIMIT%2040", None),
]


def registers(out: Path, tmp: Path) -> dict:
    """First rows of the company registers and clean agency feeds found in the 2026-11-28 probe."""
    dest = out / "registers"
    dest.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, url, body in REGISTER_PAGES:
        try:
            headers = {"Content-Type": "application/json"} if body else {}
            if name == "irs_eo1_head.csv":
                headers["Range"] = "bytes=0-20000"
            resp = http.fetch(url, timeout=60, retries=1, max_bytes=400_000, headers=headers, data=body)
            (dest / name).write_bytes(resp.body[:400_000])
            report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body),
                            "content_type": resp.headers.get("Content-Type"),
                            "content_range": resp.headers.get("Content-Range")}
        except Exception as err:  # noqa: BLE001
            report[name] = {"url": url, "error": str(err)[:300]}
    url = "https://www.askebsa.dol.gov/FOIA%20Files/2023/Latest/F_5500_2023_Latest.zip"
    try:
        http.download(url, tmp / "f5500.zip")
        with zipfile.ZipFile(tmp / "f5500.zip") as archive:
            for info in archive.infolist():
                with archive.open(info) as handle:
                    lines, total = [], 0
                    for raw in handle:
                        total += 1
                        if total <= 40:
                            lines.append(raw)
                (dest / f"f5500_{Path(info.filename).name}").write_bytes(b"".join(lines))
                report[f"f5500_{info.filename}"] = {"url": url, "rows": total, "bytes": info.file_size}
    except Exception as err:  # noqa: BLE001
        report["f5500"] = {"url": url, "error": str(err)[:300]}
    return report


def agencies(out: Path, tmp: Path) -> dict:
    """Raw first bytes of each candidate agency source, plus the head of each MSHA open-data file."""
    dest = out / "agencies"
    dest.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, url, cap in AGENCY_PAGES:
        try:
            resp = http.fetch(url, timeout=60, retries=1, max_bytes=cap)
            (dest / name).write_bytes(resp.body)
            report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body), "final_url": resp.url,
                            "content_type": resp.headers.get("Content-Type")}
        except Exception as err:  # noqa: BLE001
            report[name] = {"url": url, "error": str(err)[:300]}
    for member in ("Mines", "AssessedViolations", "Violations", "Controllers", "ControllerOperatorHistory"):
        url = f"https://arlweb.msha.gov/OpenGovernmentData/DataSets/{member}.zip"
        try:
            meta = http.download(url, tmp / f"msha_{member}.zip")
            with zipfile.ZipFile(tmp / f"msha_{member}.zip") as archive:
                for info in archive.infolist():
                    with archive.open(info) as handle:
                        lines, total = [], 0
                        for raw in handle:
                            total += 1
                            if total <= 80:
                                lines.append(raw)
                    (dest / f"msha_{Path(info.filename).name}").write_bytes(b"".join(lines))
                    report[f"msha_{info.filename}"] = {"url": url, "zip_bytes": meta["bytes"],
                                                       "bytes": info.file_size, "lines_total": total}
        except Exception as err:  # noqa: BLE001
            report[f"msha_{member}"] = {"url": url, "error": str(err)[:300]}
    return report


KEYED_PAGES = [
    # (file, env var holding the key, url with {key})
    ("dol_datasets.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/datasets?X-API-KEY={key}"),
    ("dol_osha_inspection.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/get/OSHA/inspection/json?limit=25&X-API-KEY={key}"),
    ("dol_osha_inspection_meta.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/get/OSHA/inspection/json/metadata?X-API-KEY={key}"),
    ("dol_osha_violation.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/get/OSHA/violation/json?limit=25&X-API-KEY={key}"),
    ("dol_osha_violation_meta.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/get/OSHA/violation/json/metadata?X-API-KEY={key}"),
    ("dol_whd_enforcement.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/get/WHD/enforcement/json?limit=25&X-API-KEY={key}"),
    ("dol_whd_enforcement_meta.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/get/WHD/enforcement/json/metadata?X-API-KEY={key}"),
    ("dol_osha_inspection_sorted.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/get/OSHA/inspection/json?limit=25&sort_by=open_date&sort=desc&X-API-KEY={key}"),
    ("dol_osha_inspection_offset.json", "DOL_API_KEY", "https://apiprod.dol.gov/v4/get/OSHA/inspection/json?limit=5&offset=1000000&X-API-KEY={key}"),
    ("sam_exclusions.json", "SAM_API_KEY", "https://api.sam.gov/entity-information/v4/exclusions?api_key={key}&page=0&size=25&classification=Firm"),
    ("sam_exclusions_all.json", "SAM_API_KEY", "https://api.sam.gov/entity-information/v4/exclusions?api_key={key}&page=0&size=10"),
    ("sam_exclusions_extract.json", "SAM_API_KEY", "https://api.sam.gov/data-services/v1/extracts?api_key={key}&fileType=EXCLUSION"),
]


def keyed(out: Path, tmp: Path) -> dict:
    """Sources that need a key. The key is never written: it is cut out of every saved body and no URL is stored."""
    import os
    dest = out / "agencies"
    dest.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, env, url in KEYED_PAGES:
        key = os.environ.get(env, "").strip()
        if not key:
            report[name] = {"error": f"{env} is not set"}
            continue
        try:
            resp = http.fetch(url.format(key=key), timeout=90, retries=1, max_bytes=600_000)
            body = resp.body.replace(key.encode(), b"REDACTED")
            (dest / name).write_bytes(body)
            report[name] = {"status": resp.status, "bytes": len(body), "content_type": resp.headers.get("Content-Type")}
        except Exception as err:  # noqa: BLE001
            report[name] = {"error": str(err).replace(key, "REDACTED")[:300]}
    return report


COURT_PAGES = [
    # (file, path and query under the CourtListener REST root)
    ("cl_search_us_v_company.json", "search/?type=r&order_by=dateFiled%20desc&q=caseName%3A%28%22United%20States%20v.%22%20AND%20%28Inc%20OR%20Corp%20OR%20LLC%29%29"),
    ("cl_search_sec_v.json", "search/?type=r&order_by=dateFiled%20desc&q=caseName%3A%22Securities%20and%20Exchange%20Commission%20v.%22"),
    ("cl_search_ftc_v.json", "search/?type=r&order_by=dateFiled%20desc&q=caseName%3A%22Federal%20Trade%20Commission%20v.%22"),
    ("cl_search_party.json", "search/?type=r&q=party%3A%22Wells%20Fargo%20Bank%22%20AND%20caseName%3A%22United%20States%22"),
    ("cl_search_criminal.json", "search/?type=r&order_by=dateFiled%20desc&q=docketNumber%3Acr%20AND%20caseName%3A%28Inc%20OR%20Corp%20OR%20LLC%29"),
    ("cl_dockets.json", "dockets/?court=nysd&order_by=-date_filed&nature_of_suit__icontains=securities"),
    ("cl_parties.json", "parties/?docket__court=nysd"),
    ("cl_fjc.json", "fjc-integrated-database/?plaintiff__startswith=USA&order_by=-date_filed"),
]


def courts(out: Path, tmp: Path) -> dict:
    """CourtListener REST samples. The token travels in a header only and is cut out of anything saved."""
    import os
    dest = out / "courts"
    dest.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("COURTLISTENER_TOKEN", "").strip()
    if not token:
        return {"error": "COURTLISTENER_TOKEN is not set"}
    report = {}
    for name, path in COURT_PAGES:
        try:
            resp = http.fetch("https://www.courtlistener.com/api/rest/v4/" + path,
                              headers={"Authorization": "Token " + token}, timeout=90, retries=1, max_bytes=600_000)
            body = resp.body.replace(token.encode(), b"REDACTED")
            (dest / name).write_bytes(body)
            report[name] = {"status": resp.status, "bytes": len(body), "content_type": resp.headers.get("Content-Type")}
        except Exception as err:  # noqa: BLE001
            report[name] = {"error": str(err).replace(token, "REDACTED")[:300]}
    return report


GAP_PAGES = [
    ("doj_corporate_crime_db.html", "https://www.justice.gov/corporate-crime/corporate-crime-case-database"),
    ("doj_corporate_crime_db_p1.html", "https://www.justice.gov/corporate-crime/corporate-crime-case-database?page=1"),
    ("doj_fcpa_actions.html", "https://www.justice.gov/criminal/criminal-fraud/enforcement-actions"),
    ("sec_fcpa_cases.html", "https://www.sec.gov/enforce/sec-enforcement-actions-fcpa-cases"),
    ("ftc_cases_p0.html", "https://www.ftc.gov/legal-library/browse/cases-proceedings"),
    ("ftc_cases_p300.html", "https://www.ftc.gov/legal-library/browse/cases-proceedings?page=300"),
    ("ncua_orders.html", "https://ncua.gov/regulation-supervision/enforcement-actions/administrative-orders"),
    ("occ_easearch.html", "https://apps.occ.gov/EASearch/?Search=&Category=&ItemsPerPage=100&Sort=StartDateDescending&AutoCompleteSelection="),
    ("occ_easearch_p2.html", "https://apps.occ.gov/EASearch/?Search=&Category=&ItemsPerPage=100&Sort=StartDateDescending&AutoCompleteSelection=&CurrentPage=2"),
    ("ofccp_conciliation.html", "https://www.dol.gov/agencies/ofccp/foia/library/conciliation-agreements"),
    ("eeoc_newsroom.html", "https://www.eeoc.gov/newsroom/search?keys=&field_content_category_target_id=All&page=1"),
    ("nrc_actions_index.html", "https://www.nrc.gov/reading-rm/doc-collections/enforcement/actions/index.html"),
    ("nrc_actions_reactors.html", "https://www.nrc.gov/reading-rm/doc-collections/enforcement/actions/reactors/index.html"),
    ("bis_penalties.html", "https://www.bis.gov/enforcement/penalties"),
    ("cpsc_violations.html", "https://www.cpsc.gov/Recalls/violations"),
    ("ddtc_penalties.html", "https://www.pmddtc.state.gov/ddtc_public/ddtc_public?id=ddtc_kb_article_page&sys_id=384b968adb3cd30044f9ff621f961941"),
    ("ny_ag_press.html", "https://ag.ny.gov/press-releases?keys=settlement"),
    ("wa_ag_press.html", "https://www.atg.wa.gov/news/news-releases"),
    ("phmsa_civil_penalty.html", "https://primis.phmsa.dot.gov/comm/reports/enforce/CivilPenalty_opid_0.html"),
    ("fda_warning_letters_export.xlsx", "https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/compliance-actions-and-activities/warning-letters/datatables-data?page=0&length=100&start=3000"),
    ("fincen_enforcement.html", "https://www.fincen.gov/news/enforcement-actions/"),
    ("uk_cma_cases.json", "https://www.gov.uk/api/search.json?filter_format=cma_case&count=20&fields=title,link,public_timestamp,case_type,case_state,market_sector"),
    ("dol_enforcedata_catalog.html", "https://enforcedata.dol.gov/views/data_catalogs.php"),
    ("cpr_registry.html", "https://corporate-prosecution-registry.com/browse/"),
]


def gap(out: Path, tmp: Path) -> dict:
    """Whole pages of the sources the 2026-11-29 gap round found answering."""
    dest = out / "gap"
    dest.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, url in GAP_PAGES:
        try:
            resp = http.fetch(url, timeout=60, retries=1, max_bytes=900_000)
            (dest / name).write_bytes(resp.body)
            report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body),
                            "content_type": resp.headers.get("Content-Type")}
        except Exception as err:  # noqa: BLE001
            report[name] = {"url": url, "error": str(err)[:300]}
    return report


def gap2(out: Path, tmp: Path) -> dict:
    """DOL API dataset list (all pages, to find the OSHA and WHD table names) and a second
    try at the DOJ corporate crime case database. The DOL key is cut out of saved bodies."""
    import os
    dest = out / "gap"
    dest.mkdir(parents=True, exist_ok=True)
    report = {}
    key = os.environ.get("DOL_API_KEY", "").strip()
    for page in range(1, 6):
        name = f"dol_datasets_p{page}.json"
        if not key:
            report[name] = {"error": "DOL_API_KEY is not set"}
            continue
        try:
            resp = http.fetch(f"https://apiprod.dol.gov/v4/datasets?page={page}&X-API-KEY={key}", timeout=90, retries=1,
                              max_bytes=900_000)
            body = resp.body.replace(key.encode(), b"REDACTED")
            (dest / name).write_bytes(body)
            report[name] = {"status": resp.status, "bytes": len(body)}
        except Exception as err:  # noqa: BLE001
            report[name] = {"error": str(err).replace(key, "REDACTED")[:300]}
    pages = [("doj_corporate_crime_db.html", "https://www.justice.gov/corporate-crime/corporate-crime-case-database", {}),
             ("doj_corporate_crime_db_b.html", "https://www.justice.gov/corporate-crime/corporate-crime-case-database",
              {"Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-US,en;q=0.9"}),
             ("doj_corporate_crime_home.html", "https://www.justice.gov/corporate-crime", {}),
             ("doj_atr_cases.html", "https://www.justice.gov/atr/antitrust-case-filings-alpha", {"Accept": "text/html"}),
             ("occ_easearch_all.html", "https://apps.occ.gov/EASearch/?Search=bank&Category=&ItemsPerPage=50&Sort=StartDateDescending", {}),
             ("cpsc_violations.html", "https://www.cpsc.gov/Recalls/violations", {})]
    for name, url, headers in pages:
        try:
            resp = http.fetch(url, timeout=60, retries=2, max_bytes=900_000, headers=headers)
            (dest / name).write_bytes(resp.body)
            report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body)}
        except Exception as err:  # noqa: BLE001
            report[name] = {"url": url, "error": str(err)[:300]}
    return report


def dol(out: Path, tmp: Path) -> dict:
    """Which request shapes the DOL API accepts for the OSHA and WHD tables (it answered 500 and
    429 to the collectors). One call every 20 seconds; the key is cut out of anything saved."""
    import os
    import time
    dest = out / "gap"
    dest.mkdir(parents=True, exist_ok=True)
    key = os.environ.get("DOL_API_KEY", "").strip()
    if not key:
        return {"error": "DOL_API_KEY is not set"}
    from urllib.parse import quote

    def f(field, operator, value):
        return "filter_object=" + quote(json.dumps({"field": field, "operator": operator, "value": value}, separators=(",", ":")))

    calls = [
        ("dol_f_osha_violation_penalty_gt", "OSHA/violation/json", "limit=5&sort_by=issuance_date&sort=desc&" + f("initial_penalty", "gt", 100000)),
        ("dol_f_osha_inspection_in", "OSHA/inspection/json", "limit=5&" + f("activity_nr", "in", [11494119, 305489502])),
        ("dol_f_osha_inspection_eq", "OSHA/inspection/json", "limit=5&" + f("activity_nr", "eq", 305489502)),
        ("dol_f_whd_cmp_gt", "WHD/enforcement/json", "limit=5&sort_by=findings_end_date&sort=desc&" + f("cmp_assd", "gt", 50000)),
        ("dol_f_osha_violation_5000", "OSHA/violation/json", "limit=5000&sort_by=issuance_date&sort=desc"),
        ("dol_f_osha_violation_10000", "OSHA/violation/json", "limit=10000&sort_by=issuance_date&sort=desc"),
        ("dol_f_whd_offset", "WHD/enforcement/json", "limit=5&offset=300000"),
        ("dol_f_osha_inspection_sorted_nr", "OSHA/inspection/json", "limit=5&sort_by=activity_nr&sort=desc"),
        ("dol_f_osha_inspection_sorted_close", "OSHA/inspection/json", "limit=5&sort_by=close_case_date&sort=desc"),
    ]
    time.sleep(240)
    report = {}
    for i, (name, path, query) in enumerate(calls):
        if i:
            time.sleep(30)
        url = f"https://apiprod.dol.gov/v4/get/{path}?{query}{'&' if query else ''}X-API-KEY={key}"
        started = time.monotonic()
        try:
            resp = http.fetch(url, timeout=120, retries=0, max_bytes=300_000)
            body = resp.body.replace(key.encode(), b"REDACTED")
            (dest / (name + ".json")).write_bytes(body[:20_000])
            report[name] = {"status": resp.status, "bytes": len(body), "seconds": round(time.monotonic() - started, 1),
                            "retry_after": resp.headers.get("Retry-After"),
                            "rate_headers": {k: v for k, v in resp.headers.items() if "rate" in k.lower() or "limit" in k.lower()}}
        except Exception as err:  # noqa: BLE001
            report[name] = {"error": str(err).replace(key, "REDACTED")[:300]}
    return report


GAP5_PAGES = [
    ("doj_fcpa_2024.html", "https://www.justice.gov/criminal/criminal-fraud/case/related-enforcement-actions/2024"),
    ("doj_fcpa_chrono_2024.html", "https://www.justice.gov/criminal-fraud/related-enforcement-actions-chronological-list-2024"),
    ("doj_fcpa_a.html", "https://www.justice.gov/criminal/criminal-fraud/case/related-enforcement-actions/a"),
    ("nrc_reactors_b.html", "https://www.nrc.gov/documents-reports/document-collections/enforcement-documents/significant-enforcement-actions/reactor-licensees/b"),
    ("nrc_materials.html", "https://www.nrc.gov/reading-rm/doc-collections/enforcement/actions/materials/index.html"),
    ("occ_export_csv.csv", "https://apps.occ.gov/EASearch/Search/ExportToCsv"),
    ("occ_export_csv_q.csv", "https://apps.occ.gov/EASearch/Search/ExportToCsv?q=&startDteMin=01%2F01%2F2025&instOnly=true"),
    ("occ_export_json_q.json", "https://apps.occ.gov/EASearch/Search/ExportToJSON?q=&startDteMin=01%2F01%2F2025&instOnly=true"),
    ("occ_search_q.html", "https://apps.occ.gov/EASearch/?q=&startDteMin=01%2F01%2F2025&instOnly=true&pageSize=1000"),
    ("cpsc_violations_page.html", "https://www.cpsc.gov/Recalls/violations"),
    ("ncua_orders.html", "https://ncua.gov/regulation-supervision/enforcement-actions/administrative-orders"),
    ("fda_wl_xlsx_all.xlsx", "https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/compliance-actions-and-activities/warning-letters/datatables-data?page=0&length=10000&start=0"),
    ("bis_penalties.html", "https://www.bis.gov/enforcement/penalties"),
    ("wa_ag_press_p1.html", "https://www.atg.wa.gov/news/news-releases?page=1"),
]


def gap5(out: Path, tmp: Path) -> dict:
    """Follow-up pages named by the 2026-11-29 collector work (FCPA year lists, NRC, OCC export)."""
    import re
    dest = out / "gap"
    dest.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, url in GAP5_PAGES:
        try:
            resp = http.fetch(url, timeout=120, retries=1, max_bytes=900_000)
            (dest / name).write_bytes(resp.body)
            report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body),
                            "content_type": resp.headers.get("Content-Type")}
        except Exception as err:  # noqa: BLE001
            report[name] = {"url": url, "error": str(err)[:300]}
    try:   # the OCC search page names its script; the export parameters are in it
        page = http.fetch("https://apps.occ.gov/EASearch/", timeout=60, retries=1, max_bytes=300_000).body.decode("utf-8", "replace")
        for i, src in enumerate(re.findall(r'<script[^>]+src="([^"]+)"', page)[:6]):
            url = src if src.startswith("http") else "https://apps.occ.gov" + src
            resp = http.fetch(url, timeout=60, retries=1, max_bytes=900_000)
            (dest / f"occ_script_{i}.js").write_bytes(resp.body)
            report[f"occ_script_{i}.js"] = {"url": url, "status": resp.status, "bytes": len(resp.body)}
    except Exception as err:  # noqa: BLE001
        report["occ_scripts"] = {"error": str(err)[:300]}
    return report


def routes(out: Path, tmp: Path) -> dict:
    """First 200 KB of the most promising alternative routes from probe phase 6 (org lists only:
    this result is stored on a public branch)."""
    from . import probe
    from .routes import SAMPLE_ROUTES
    rows = {probe_id: (url, headers, body) for probe_id, _, url, headers, body in probe.PROBES}
    dest = out / "routes"
    dest.mkdir(parents=True, exist_ok=True)
    report = {}
    for probe_id in SAMPLE_ROUTES:
        url, headers, body = rows[probe_id]
        headers = {k: v for k, v in headers.items() if k.lower() != "range"}
        try:
            resp = probe.fetch_probe(probe_id, url, headers, body, timeout=90, max_bytes=200_000)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            ext = (".json" if "json" in ctype else ".xml" if "xml" in ctype or "rss" in ctype
                   else ".pdf" if "pdf" in ctype else ".html" if "html" in ctype else ".bin")
            (dest / (probe_id + ext)).write_bytes(resp.body)
            report[probe_id] = {"url": url, "status": resp.status, "bytes": len(resp.body),
                                "content_type": resp.headers.get("Content-Type"), "final_url": resp.url}
        except Exception as err:  # noqa: BLE001
            report[probe_id] = {"url": url, "error": str(err)[:300]}
    return report


def routes2(out: Path, tmp: Path) -> dict:
    """First 600 KB of the second-round routes (org lists only: stored on a public branch)."""
    from . import probe
    from .routes import SAMPLE_ROUTES_2
    rows = {probe_id: (url, headers, body) for probe_id, _, url, headers, body in probe.PROBES}
    dest = out / "routes2"
    dest.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, url in SAMPLE_ROUTES_2:
        headers, body, probe_id = {}, None, name
        if url.startswith("PROBE:"):
            probe_id = url[6:]
            url, headers, body = rows[probe_id]
            headers = {k: v for k, v in headers.items() if k.lower() != "range"}
        try:
            resp = probe.fetch_probe(probe_id, url, headers, body, timeout=120, max_bytes=600_000)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            ext = (".json" if "json" in ctype else ".xml" if "xml" in ctype or "rss" in ctype
                   else ".csv" if "csv" in ctype else ".html" if "html" in ctype else ".bin")
            (dest / (name + ext)).write_bytes(resp.body)
            report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body),
                            "content_type": resp.headers.get("Content-Type"), "final_url": resp.url}
        except Exception as err:  # noqa: BLE001
            report[name] = {"url": url, "error": str(err)[:300]}
        time.sleep(4)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="build/samples")
    parser.add_argument("--tmp", default="build/tmp")
    parser.add_argument("--only", nargs="*", default=["small", "echo", "gleif", "sec"])
    args = parser.parse_args(argv)
    out, tmp = Path(args.out), Path(args.tmp)
    out.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, fn in (("small", small_json), ("echo", echo), ("gleif", gleif), ("sec", sec), ("agencies", agencies), ("keyed", keyed),
                     ("registers", registers), ("courts", courts), ("gap", gap), ("gap2", gap2), ("dol", dol), ("gap5", gap5),
                     ("routes", routes), ("routes2", routes2)):
        if name not in args.only:
            continue
        try:
            report[name] = fn(out, tmp)
        except Exception as err:  # noqa: BLE001
            report[name] = {"error": str(err), "trace": traceback.format_exc()[-1500:]}
        print(name, "done" if "error" not in report[name] else f"FAILED: {report[name]['error']}", file=sys.stderr)
    (out / "report.json").write_text(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
