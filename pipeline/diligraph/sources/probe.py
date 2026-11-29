"""Check that each public source answers from where the pipeline runs.

This does not ingest anything. It fetches a small slice of each source and records
status, type, size and the first characters, so collectors are written against what
the sources actually return today.

    PYTHONPATH=pipeline python -m diligraph.sources.probe --out build/probe.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .. import http

RANGE = {"Range": "bytes=0-2047"}
JSON_POST = {"Content-Type": "application/json"}

# (id, phase, url, extra headers, POST body or None)
PROBES: list[tuple[str, int, str, dict, bytes | None]] = [
    # --- entity spine ---
    ("sec_company_tickers", 1, "https://www.sec.gov/files/company_tickers.json", RANGE, None),
    ("sec_submissions_one", 1, "https://data.sec.gov/submissions/CIK0000072971.json", {}, None),
    ("sec_bulk_submissions", 1, "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip", RANGE, None),
    ("sec_fulltext_search", 1, "https://efts.sec.gov/LATEST/search-index?q=%22subsidiaries%20of%20the%20registrant%22&forms=10-K", {}, None),
    ("gleif_api", 1, "https://api.gleif.org/api/v1/lei-records?filter%5Bentity.legalName%5D=Boeing&page%5Bsize%5D=1", {}, None),
    ("gleif_golden_copy_index", 1, "https://goldencopy.gleif.org/api/v2/golden-copies/publishes", {}, None),
    ("gleif_golden_lei2_latest", 1, "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/lei2/latest", {}, None),
    ("gleif_golden_rr_latest", 1, "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/rr/latest", {}, None),
    ("usaspending_recipient_search", 1, "https://api.usaspending.gov/api/v2/recipient/", JSON_POST,
     json.dumps({"keyword": "boeing", "limit": 2}).encode()),
    ("usaspending_autocomplete", 1, "https://api.usaspending.gov/api/v2/autocomplete/recipient/", JSON_POST,
     json.dumps({"search_text": "boeing", "limit": 2}).encode()),
    ("usaspending_bulk_listing", 2, "https://files.usaspending.gov/", RANGE, None),
    # --- first enforcement sets ---
    ("epa_echo_case_downloads", 1, "https://echo.epa.gov/files/echodownloads/case_downloads.zip", RANGE, None),
    ("epa_echo_frs_downloads", 1, "https://echo.epa.gov/files/echodownloads/frs_downloads.zip", RANGE, None),
    ("epa_echo_downloads_page", 1, "https://echo.epa.gov/tools/data-downloads", RANGE, None),
    ("dol_data_portal", 1, "https://data.dol.gov/", RANGE, None),
    ("dol_api_osha_inspection", 1, "https://apiprod.dol.gov/v4/get/OSHA/inspection/json?limit=1", {}, None),
    ("dol_old_enforcedata", 1, "https://enforcedata.dol.gov/views/data_catalogs.php", RANGE, None),
    ("dol_release_note", 1, "https://www.dol.gov/newsroom/releases/oasam/oasam20260218", RANGE, None),
    ("osha_establishment_search", 1, "https://www.osha.gov/ords/imis/establishment.html", RANGE, None),
    ("fastdol_dataset_page", 1, "https://www.fastdol.com/datasets/cross-agency-federal-violations", {}, None),
    ("fastdol_zenodo_search", 1, "https://zenodo.org/api/records?q=fastdol&size=3", {}, None),
    ("fastdol_huggingface_search", 1, "https://huggingface.co/api/datasets?search=fastdol&limit=5", {}, None),
    # --- later sources ---
    ("sam_exclusions_docs", 2, "https://open.gsa.gov/api/exclusions-api/", RANGE, None),
    ("sam_exclusions_api_nokey", 2, "https://api.sam.gov/entity-information/v4/exclusions?page=0&size=1", {}, None),
    ("nlrb_recent_filings", 2, "https://www.nlrb.gov/reports/graphs-data/recent-filings", RANGE, None),
    ("nlrb_case_search", 2, "https://www.nlrb.gov/search/case", RANGE, None),
    ("cfpb_enforcement_actions", 2, "https://www.consumerfinance.gov/enforcement/actions/", RANGE, None),
    ("ftc_cases", 2, "https://www.ftc.gov/legal-library/browse/cases-proceedings", RANGE, None),
    ("sec_litigation_releases", 2, "https://www.sec.gov/enforcement-litigation/litigation-releases", RANGE, None),
    ("doj_corporate_crime_db", 2, "https://www.justice.gov/corporate-crime/corporate-crime-case-database", RANGE, None),
    ("doj_press_api", 2, "https://www.justice.gov/api/v1/press_releases.json?pagesize=1", {}, None),
    ("hhs_leie_csv", 2, "https://oig.hhs.gov/exclusions/downloadables/UPDATED.csv", RANGE, None),
    ("corporate_prosecution_registry", 2, "https://corporate-prosecution-registry.com/browse/", RANGE, None),
    # --- more agencies (candidates, 2026-11-28) ---
    ("doj_press_api_page", 2, "https://www.justice.gov/api/v1/press_releases.json?pagesize=3&sort=date&direction=DESC", {}, None),
    ("federal_register_api", 2, "https://www.federalregister.gov/api/v1/documents.json?per_page=1", {}, None),
    ("sec_admin_proceedings", 2, "https://www.sec.gov/enforcement-litigation/administrative-proceedings", RANGE, None),
    ("sec_litigation_rss", 2, "https://www.sec.gov/enforcement-litigation/litigation-releases/rss", RANGE, None),
    ("sec_enforcement_actions_data", 2, "https://www.sec.gov/files/enforcement-actions.json", RANGE, None),
    ("fed_enforcement_csv", 2, "https://www.federalreserve.gov/supervisionreg/files/enforcementactions.csv", RANGE, None),
    ("fed_enforcement_page", 2, "https://www.federalreserve.gov/supervisionreg/enforcementactions.htm", RANGE, None),
    ("occ_enforcement_search", 2, "https://apps.occ.gov/EASearch/", RANGE, None),
    ("occ_enforcement_export", 2, "https://apps.occ.gov/EASearch/Search/ExportToExcel?Search=&Category=&ItemsPerPage=10&Sort=", RANGE, None),
    ("fdic_orders", 2, "https://orders.fdic.gov/s/", RANGE, None),
    ("ofac_enforcement", 2, "https://ofac.treasury.gov/civil-penalties-and-enforcement-information", RANGE, None),
    ("cpsc_recalls_api", 2, "https://www.saferproducts.gov/RestWebServices/Recall?format=json&RecallDateStart=2026-10-01", {}, None),
    ("cpsc_penalties", 2, "https://www.cpsc.gov/Recalls/Civil-and-Criminal-Penalties", RANGE, None),
    ("nhtsa_recalls_flat", 2, "https://static.nhtsa.gov/odi/ffdd/rcl/FLAT_RCL.zip", RANGE, None),
    ("nhtsa_civil_penalties", 2, "https://www.nhtsa.gov/laws-regulations/civil-penalty-settlement-agreements", RANGE, None),
    ("openfda_drug_enforcement", 2, "https://api.fda.gov/drug/enforcement.json?limit=1", {}, None),
    ("fda_warning_letters", 2, "https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/compliance-actions-and-activities/warning-letters", RANGE, None),
    ("fda_warning_letters_export", 2, "https://www.fda.gov/files/api/datatables/static/warning-letters.json", RANGE, None),
    ("phmsa_enforcement", 2, "https://primis.phmsa.dot.gov/comm/reports/enforce/Enforcement.html", RANGE, None),
    ("phmsa_enforcement_cases", 2, "https://primis.phmsa.dot.gov/comm/reports/enforce/CaseList_opid_0.html", RANGE, None),
    ("msha_violations_zip", 2, "https://arlweb.msha.gov/OpenGovernmentData/DataSets/Violations.zip", RANGE, None),
    ("msha_assessed_zip", 2, "https://arlweb.msha.gov/OpenGovernmentData/DataSets/AssessedViolations.zip", RANGE, None),
    ("msha_mines_zip", 2, "https://arlweb.msha.gov/OpenGovernmentData/DataSets/Mines.zip", RANGE, None),
    ("dol_enfxfr_catalog", 2, "https://enfxfr.dol.gov/data_catalog/", RANGE, None),
    ("dol_enforcedata_summary", 2, "https://enforcedata.dol.gov/views/data_summary.php", RANGE, None),
    ("nlrb_cases_csv", 2, "https://www.nlrb.gov/reports/graphs-data/recent-filings?f%5B0%5D=case_type%3AC&format=csv", RANGE, None),
    ("fcc_enforcement", 2, "https://www.fcc.gov/enforcement/orders", RANGE, None),
    ("ferc_civil_penalties", 2, "https://www.ferc.gov/enforcement-legal/enforcement/civil-penalties", RANGE, None),
    ("cftc_enforcement", 2, "https://www.cftc.gov/LawRegulation/EnforcementActions/index.htm", RANGE, None),
    ("eeoc_newsroom", 2, "https://www.eeoc.gov/newsroom/search", RANGE, None),
    ("fmcsa_enforcement", 2, "https://ai.fmcsa.dot.gov/SMS/Tools/Downloads.aspx", RANGE, None),
    ("bis_export_violations", 2, "https://www.bis.gov/enforcement/penalties", RANGE, None),
    ("fincen_enforcement", 2, "https://www.fincen.gov/news-room/enforcement-actions", RANGE, None),
    ("usaspending_fapiis", 2, "https://www.cpars.gov/", RANGE, None),
    ("cfpb_enforcement_api", 2, "https://www.consumerfinance.gov/enforcement/actions/?format=json", RANGE, None),
    ("hhs_ocr_breach", 2, "https://ocrportal.hhs.gov/ocr/breach/breach_report.jsf", RANGE, None),
    ("cms_open_payments", 3, "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items?show-reference-ids=false", RANGE, None),
    ("lda_registrants", 3, "https://lda.senate.gov/api/v1/registrants/?page_size=1", {}, None),
    ("lda_gov_registrants", 3, "https://lda.gov/api/v1/registrants/?page_size=1", {}, None),
    # --- blind spot round, 2026-11-29: company registers for small and private firms ---
    ("reg_sba_ppp_dataset", 4, "https://data.sba.gov/api/3/action/package_show?id=ppp-foia", RANGE, None),
    ("reg_irs_eo_bmf", 4, "https://www.irs.gov/pub/irs-soi/eo1.csv", RANGE, None),
    ("reg_fdic_institutions", 4, "https://banks.data.fdic.gov/api/institutions?limit=2&fields=NAME,CERT,CITY,STALP,RSSDHCR,NAMEHCR", {}, None),
    ("reg_ncua_quarterly", 4, "https://ncua.gov/analysis/credit-union-corporate-call-report-data/quarterly-data", RANGE, None),
    ("reg_usaspending_recipients", 4, "https://api.usaspending.gov/api/v2/recipient/", JSON_POST, b'{"limit":2,"page":1}'),
    ("reg_usaspending_bulk_list", 4, "https://files.usaspending.gov/database_download/", RANGE, None),
    ("reg_dol_form5500", 4, "https://www.askebsa.dol.gov/FOIA%20Files/2023/Latest/F_5500_2023_Latest.zip", RANGE, None),
    ("reg_nppes_page", 4, "https://download.cms.gov/nppes/NPI_Files.html", RANGE, None),
    ("reg_cms_hospitals", 4, "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items/xubh-q36u", RANGE, None),
    ("reg_fmcsa_census", 4, "https://data.transportation.gov/resource/az4n-8mr2.json?$limit=2", {}, None),
    ("reg_wikidata_sparql", 4, "https://query.wikidata.org/sparql?format=json&query=SELECT%20%3Fc%20WHERE%20%7B%3Fc%20wdt%3AP5531%20%220000320193%22%7D", {}, None),
    ("reg_sec_form_d_sets", 4, "https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets", RANGE, None),
    ("reg_opencorporates", 4, "https://api.opencorporates.com/v0.4/companies/search?q=acme&per_page=1", {}, None),
    ("reg_ffiec_nic", 4, "https://www.ffiec.gov/npw/FinancialReport/ReturnAttributesActiveZipFileCSV", RANGE, None),
    ("reg_epa_frs_orgs", 4, "https://ordsext.epa.gov/FLA/www3/state_files/national_combined.zip", RANGE, None),
    # --- more enforcement sources ---
    ("enf_occ_export_csv", 4, "https://apps.occ.gov/EASearch/Search/ExportToCsv?Search=&Category=&ItemsPerPage=10&Sort=&AutoCompleteSelection=", RANGE, None),
    ("enf_occ_export_json", 4, "https://apps.occ.gov/EASearch/Search/ExportToJSON?Search=&Category=&ItemsPerPage=10&Sort=&AutoCompleteSelection=", RANGE, None),
    ("enf_fdic_orders_api", 4, "https://orders.fdic.gov/s/searchform", RANGE, None),
    ("enf_fdic_edo_csv", 4, "https://www.fdic.gov/bank-examinations/enforcement-decisions-and-orders", RANGE, None),
    ("enf_nlrb_cases", 4, "https://www.nlrb.gov/reports/graphs-data/recent-filings", RANGE, None),
    ("enf_nlrb_data", 4, "https://www.nlrb.gov/advanced-search", RANGE, None),
    ("enf_cms_nursing_penalties", 4, "https://data.cms.gov/provider-data/api/1/datastore/query/g6vv-u9sr/0?limit=2", {}, None),
    ("enf_cms_hospital_hac", 4, "https://data.cms.gov/provider-data/api/1/datastore/query/yq43-i98g/0?limit=2", {}, None),
    ("enf_phmsa_cases", 4, "https://primis.phmsa.dot.gov/comm/reports/enforce/Enforcement.html", RANGE, None),
    ("enf_phmsa_csv", 4, "https://primis.phmsa.dot.gov/comm/reports/enforce/documents/CPF_Cases.txt", RANGE, None),
    ("enf_nrc_actions", 4, "https://www.nrc.gov/reading-rm/doc-collections/enforcement/actions/index.html", RANGE, None),
    ("enf_cftc_actions", 4, "https://www.cftc.gov/LawRegulation/EnforcementActions/index.htm", RANGE, None),
    ("enf_cftc_press_rss", 4, "https://www.cftc.gov/RSS/RSSENF/rssenf.xml", RANGE, None),
    ("enf_bis_export_violations", 4, "https://www.bis.gov/enforcement/oee/violations", RANGE, None),
    ("enf_eeoc_newsroom", 4, "https://www.eeoc.gov/newsroom/search?keys=settle", RANGE, None),
    ("enf_fsis_recalls_api", 4, "https://www.fsis.usda.gov/fsis/api/recall/v/1", RANGE, None),
    ("enf_openfda_drug", 4, "https://api.fda.gov/drug/enforcement.json?limit=1", {}, None),
    ("enf_openfda_device", 4, "https://api.fda.gov/device/enforcement.json?limit=1", {}, None),
    ("enf_openfda_food", 4, "https://api.fda.gov/food/enforcement.json?limit=1", {}, None),
    ("enf_nhtsa_recalls_api", 4, "https://api.nhtsa.gov/recalls/recallsByVehicle?make=honda&model=accord&modelYear=2012", {}, None),
    ("enf_nhtsa_recalls_flat", 4, "https://static.nhtsa.gov/odi/ffdd/rcl/FLAT_RCL.zip", RANGE, None),
    ("enf_dot_aviation_orders", 4, "https://www.transportation.gov/airconsumer/enforcement-orders", RANGE, None),
    ("enf_faa_enforcement", 4, "https://www.faa.gov/about/office_org/headquarters_offices/agc/practice_areas/enforcement/reports", RANGE, None),
    ("enf_hud_fheo", 4, "https://www.hud.gov/program_offices/fair_housing_equal_opp/enforcement", RANGE, None),
    ("enf_hhs_ocr_resolutions", 4, "https://www.hhs.gov/hipaa/for-professionals/compliance-enforcement/agreements/index.html", RANGE, None),
    ("enf_hhs_oig_cmp", 4, "https://oig.hhs.gov/fraud/enforcement/?type=cmp-and-affirmative-exclusions", RANGE, None),
    ("enf_hhs_oig_cia", 4, "https://oig.hhs.gov/compliance/corporate-integrity-agreements/cia-documents.asp", RANGE, None),
    ("enf_ferc_civil_penalties", 4, "https://www.ferc.gov/enforcement-legal/enforcement/civil-penalties", RANGE, None),
    ("enf_fcc_edocs_api", 4, "https://www.fcc.gov/news-events/daily-digest", RANGE, None),
    ("enf_ttb_actions", 4, "https://www.ttb.gov/fpa/administrative-actions", RANGE, None),
    ("enf_atf_none", 4, "https://www.justice.gov/api/v1/press_releases.json?pagesize=1&parameters[title]=pleads%20guilty&fields=title", {}, None),
    ("enf_finra_monthly", 4, "https://www.finra.org/rules-guidance/oversight-enforcement/disciplinary-actions", RANGE, None),
    ("enf_pcaob_actions", 4, "https://pcaobus.org/oversight/enforcement/enforcement-actions", RANGE, None),
    ("enf_fedreg_api_consent", 4, "https://www.federalregister.gov/api/v1/documents.json?per_page=2&conditions%5Bterm%5D=%22consent+decree%22&conditions%5Bagencies%5D%5B%5D=justice-department", {}, None),
    ("enf_epa_echo_rest", 4, "https://echodata.epa.gov/echo/case_rest_services.get_cases?output=JSON&p_case_category=CAA&responseset=2", RANGE, None),
    ("enf_osha_bulk_catalog", 4, "https://enforcedata.dol.gov/views/data_catalogs.php", RANGE, None),
    ("enf_osha_bulk_zip", 4, "https://enfxfr.dol.gov/data_catalog/OSHA/osha_inspection_20261127.csv.zip", RANGE, None),
    ("enf_whd_bulk_zip", 4, "https://enfxfr.dol.gov/data_catalog/WHD/whd_whisard_20261127.csv.zip", RANGE, None),
    ("enf_ofccp", 4, "https://www.dol.gov/agencies/ofccp/foia/library", RANGE, None),
    ("enf_state_ny_dfs", 4, "https://www.dfs.ny.gov/industry_guidance/enforcement_actions", RANGE, None),
    ("enf_state_ca_ag", 4, "https://oag.ca.gov/news/search?keys=settlement", RANGE, None),
    ("enf_state_tx_ag", 4, "https://www.texasattorneygeneral.gov/news/releases", RANGE, None),
    ("enf_state_naag", 4, "https://www.naag.org/news-resources/multistate-settlements-database/", RANGE, None),
    # --- courts and international ---
    ("court_courtlistener_search", 4, "https://www.courtlistener.com/api/rest/v4/search/?q=%22consent+decree%22&type=r&page_size=1", {}, None),
    ("court_cl_bulk", 4, "https://storage.courtlistener.com/bulk-data/", RANGE, None),
    ("court_govinfo_uscourts", 4, "https://www.govinfo.gov/bulkdata/json/USCOURTS", RANGE, None),
    ("intl_uk_fca_fines", 4, "https://www.fca.org.uk/news/news-stories/2025-fines", RANGE, None),
    ("intl_eu_comp_cases", 4, "https://competition-cases.ec.europa.eu/search?caseInstrument=InstrumentAT", RANGE, None),
    ("intl_uk_companies_house", 4, "https://download.companieshouse.gov.uk/en_output.html", RANGE, None),
    ("intl_world_bank_debarred", 4, "https://apigwext.worldbank.org/dvsvc/v1.0/json/APPLICATION/ADOBE_EXPRNCE_MGR/FIRM/SANCTIONED_FIRM", RANGE, None),
    ("intl_opensanctions", 4, "https://data.opensanctions.org/datasets/latest/index.json", RANGE, None),
    ("oth_violationtracker", 4, "https://violationtracker.goodjobsfirst.org/", RANGE, None),
    ("oth_hf_fastdol", 4, "https://huggingface.co/api/datasets/FastDOLz/cross-agency-federal-violations", {}, None),
]


def run(only: set[str] | None = None) -> list[dict]:
    results = []
    have_sec_contact = bool(os.environ.get("SEC_CONTACT_EMAIL", "").strip())
    for probe_id, phase, url, headers, body in PROBES:
        if only and probe_id not in only:
            continue
        row: dict = {"id": probe_id, "phase": phase, "url": url}
        if "sec.gov" in url and not have_sec_contact:
            row.update(status=None, note="skipped: SEC_CONTACT_EMAIL not set")
            results.append(row)
            continue
        started = time.monotonic()
        resp = http.fetch(url, headers=headers, data=body, timeout=45, retries=1, max_bytes=200_000)
        text = resp.body[:600].decode("utf-8", "replace")
        row.update(
            status=resp.status,
            final_url=resp.url,
            content_type=resp.headers.get("Content-Type"),
            content_length=resp.headers.get("Content-Length"),
            content_range=resp.headers.get("Content-Range"),
            last_modified=resp.headers.get("Last-Modified"),
            bytes_read=len(resp.body),
            seconds=round(time.monotonic() - started, 2),
            head=" ".join(text.split())[:400],
        )
        results.append(row)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="build/probe.json")
    parser.add_argument("--only", nargs="*")
    args = parser.parse_args(argv)
    results = run(set(args.only) if args.only else None)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                               "results": results}, indent=1))
    for row in results:
        print(json.dumps({k: row.get(k) for k in ("id", "status", "content_type", "content_length", "bytes_read", "note")}))
    ok = sum(1 for r in results if r.get("status") in (200, 206))
    print(f"{ok} of {len(results)} sources answered", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
