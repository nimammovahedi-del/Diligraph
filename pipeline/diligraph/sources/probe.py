"""Check that each public source answers from where the pipeline runs.

This does not ingest anything. It fetches a small slice of each source and records
status, type, size and the first characters, so collectors are written against what
the sources actually return today.

    PYTHONPATH=pipeline python -m diligraph.sources.probe --out build/probe.json
"""
from __future__ import annotations

import argparse
import http.client as httpclient
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from urllib.parse import urlsplit

from .. import config, http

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
    # --- phase 5: gap audit of 2026-11-29 (sources not yet tried) ---
    ("g_doj_corporate_crime_db", 5, "https://www.justice.gov/corporate-crime/corporate-crime-case-database", {}, None),
    ("g_doj_corporate_crime_api", 5, "https://www.justice.gov/api/v1/press_releases.json?parameters[component]=corporate-crime&pagesize=5", {}, None),
    ("g_doj_atr_cases_alpha", 5, "https://www.justice.gov/atr/antitrust-case-filings-alpha", {}, None),
    ("g_doj_fcpa_cases", 5, "https://www.justice.gov/criminal/criminal-fraud/enforcement-actions", {}, None),
    ("g_doj_fraud_cases", 5, "https://www.justice.gov/criminal/criminal-fraud/case", {}, None),
    ("g_sec_fcpa_cases", 5, "https://www.sec.gov/enforce/sec-enforcement-actions-fcpa-cases", {}, None),
    ("g_sec_admin_archive_2015", 5, "https://www.sec.gov/enforcement-litigation/administrative-proceedings?year=2015&month=All", {}, None),
    ("g_sec_litrel_archive_2005", 5, "https://www.sec.gov/enforcement-litigation/litigation-releases?year=2005&month=All", {}, None),
    ("g_ftc_cases", 5, "https://www.ftc.gov/legal-library/browse/cases-proceedings?sort_by=field_date&page=1", {}, None),
    ("g_ftc_cases_api", 5, "https://www.ftc.gov/legal-library/browse/cases-proceedings?search=&field_mission%5B29%5D=29&items_per_page=100", {}, None),
    ("g_fincen_enforcement", 5, "https://www.fincen.gov/news-room/enforcement-actions", {}, None),
    ("g_ncua_enforcement", 5, "https://ncua.gov/regulation-supervision/enforcement-actions/administrative-orders", {}, None),
    ("g_occ_easearch", 5, "https://apps.occ.gov/EASearch/?Search=&Category=&ItemsPerPage=10&Sort=StartDateDescending&AutoCompleteSelection=", {}, None),
    ("g_occ_ea_api", 5, "https://apps.occ.gov/EASearch/Search/ExportToJSON?Search=&StartDateMinimum=01%2F01%2F2024", {}, None),
    ("g_fdic_edo", 5, "https://orders.fdic.gov/s/searchform", {}, None),
    ("g_nhtsa_civil_penalties", 5, "https://www.nhtsa.gov/laws-regulations/civil-penalty-settlement-agreements", {}, None),
    ("g_fmcsa_socrata_catalog", 5, "https://api.us.socrata.com/api/catalog/v1?domains=data.transportation.gov&q=enforcement&limit=20", {}, None),
    ("g_fra_socrata_catalog", 5, "https://api.us.socrata.com/api/catalog/v1?domains=data.transportation.gov&q=civil%20penalty&limit=20", {}, None),
    ("g_phmsa_enforcement", 5, "https://primis.phmsa.dot.gov/comm/reports/enforce/CivilPenalty_opid_0.html", {}, None),
    ("g_phmsa_hazmat", 5, "https://www.phmsa.dot.gov/hazmat/enforcement/enforcement-case-data", {}, None),
    ("g_faa_enforcement", 5, "https://www.faa.gov/about/office_org/headquarters_offices/agc/practice_areas/enforcement/reports", {}, None),
    ("g_dot_aviation_orders", 5, "https://www.transportation.gov/airconsumer/enforcement-orders", {}, None),
    ("g_state_ddtc", 5, "https://www.pmddtc.state.gov/ddtc_public/ddtc_public?id=ddtc_kb_article_page&sys_id=384b968adb3cd30044f9ff621f961941", {}, None),
    ("g_bis_export_violations", 5, "https://www.bis.gov/enforcement/penalties", {}, None),
    ("g_bis_dont_let_this", 5, "https://www.bis.doc.gov/index.php/enforcement/oee/penalties", {}, None),
    ("g_cpsc_penalties", 5, "https://www.cpsc.gov/Recalls/Civil-and-Criminal-Penalties", {}, None),
    ("g_cpsc_recalls_all", 5, "https://www.saferproducts.gov/RestWebServices/Recall?format=json&RecallDateStart=2000-01-01&RecallDateEnd=2000-12-31", {}, None),
    ("g_cpsc_violations", 5, "https://www.cpsc.gov/Recalls/violations", {}, None),
    ("g_fda_warning_export", 5, "https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/compliance-actions-and-activities/warning-letters/datatables-data?page=0&length=100&start=3000", {}, None),
    ("g_fda_debarment", 5, "https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/compliance-actions-and-activities/fda-debarment-list-drug-product-applications", {}, None),
    ("g_fda_dashboard_api", 5, "https://api-datadashboard.fda.gov/v1/complianceactions", {}, None),
    ("g_fda_tobacco", 5, "https://timp-ccid.fda.gov/", {}, None),
    ("g_osha_top_penalties", 5, "https://www.osha.gov/enforcement/toppenalties/bystate", {}, None),
    ("g_osha_svep", 5, "https://www.osha.gov/enforcement/svep", {}, None),
    ("g_osha_imis_search", 5, "https://www.osha.gov/ords/imis/establishment.search?p_logger=1&establishment=Amazon&State=all&officetype=all&Office=all&p_case=all&p_violations_exist=yes&startmonth=01&startday=01&startyear=2024&endmonth=12&endday=31&endyear=2024", {}, None),
    ("g_osha_news", 5, "https://www.osha.gov/news/newsreleases/enforcement", {}, None),
    ("g_dol_enfxfr_osha", 5, "https://enfxfr.dol.gov/data_catalog/OSHA/osha_inspection_20251101.csv.zip", RANGE, None),
    ("g_dol_enforcedata_catalog", 5, "https://enforcedata.dol.gov/views/data_catalogs.php", {}, None),
    ("g_dol_data_portal", 5, "https://data.dol.gov/get/datasets", {}, None),
    ("g_dol_whd_news", 5, "https://www.dol.gov/newsroom/releases/whd", {}, None),
    ("g_dol_ebsa_news", 5, "https://www.dol.gov/newsroom/releases/ebsa", {}, None),
    ("g_dol_ofccp_settlements", 5, "https://www.dol.gov/agencies/ofccp/foia/library/conciliation-agreements", {}, None),
    ("g_eeoc_newsroom", 5, "https://www.eeoc.gov/newsroom/search?keys=&field_content_category_target_id=All&page=1", {}, None),
    ("g_hhs_ocr_hipaa", 5, "https://www.hhs.gov/hipaa/for-professionals/compliance-enforcement/agreements/index.html", {}, None),
    ("g_hhs_ocr_breach", 5, "https://ocrportal.hhs.gov/ocr/breach/breach_report.jsf", {}, None),
    ("g_cms_hospital_hac", 5, "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items?show-reference-ids=false", RANGE, None),
    ("g_usda_aphis", 5, "https://www.aphis.usda.gov/awa/enforcement-actions", {}, None),
    ("g_usda_ams_paca", 5, "https://www.ams.usda.gov/rules-regulations/paca/disciplinary-actions", {}, None),
    ("g_ferc_penalties", 5, "https://www.ferc.gov/civil-penalties", {}, None),
    ("g_fcc_enforcement", 5, "https://www.fcc.gov/enforcement/orders", {}, None),
    ("g_fcc_edocs_api", 5, "https://www.fcc.gov/news-events/daily-digest", {}, None),
    ("g_nrc_enforcement", 5, "https://www.nrc.gov/reading-rm/doc-collections/enforcement/actions/index.html", {}, None),
    ("g_doe_enforcement", 5, "https://www.energy.gov/ea/enforcement-documents", {}, None),
    ("g_hud_enforcement", 5, "https://www.hud.gov/program_offices/enforcement", {}, None),
    ("g_ttb_actions", 5, "https://www.ttb.gov/fpo/administrative-actions", {}, None),
    ("g_finra_actions", 5, "https://www.finra.org/rules-guidance/oversight-enforcement/finra-disciplinary-actions-online", {}, None),
    ("g_pcaob_api", 5, "https://pcaobus.org/oversight/enforcement/enforcement-actions", {}, None),
    ("g_msrb", 5, "https://www.msrb.org/Enforcement-Actions", {}, None),
    ("g_cpr_registry", 5, "https://corporate-prosecution-registry.com/browse/", {}, None),
    ("g_usaspending_recipient", 5, "https://api.usaspending.gov/api/v2/recipient/?limit=2", {}, b'{"limit":2,"page":1,"keyword":"georgia-pacific"}'),
    ("g_gleif_api_fuzzy", 5, "https://api.gleif.org/api/v1/fuzzycompletions?field=entity.legalName&q=union%20carbide", {}, None),
    ("g_sec_exhibit21_fts", 5, "https://efts.sec.gov/LatestSearch/rest/search-index?q=%22Georgia-Pacific%22&forms=10-K", {}, None),
    ("g_state_ny_ag", 5, "https://ag.ny.gov/press-releases?keys=settlement", {}, None),
    ("g_state_ca_dfpi", 5, "https://dfpi.ca.gov/enforcement/actions-and-orders/", {}, None),
    ("g_state_wa_ag", 5, "https://www.atg.wa.gov/news/news-releases", {}, None),
    ("g_state_ma_ag", 5, "https://www.mass.gov/news?page=1&topicid=14626", {}, None),
    ("g_state_il_ag", 5, "https://illinoisattorneygeneral.gov/news/", {}, None),
    ("g_state_ca_calosha", 5, "https://www.dir.ca.gov/dosh/citation.html", {}, None),
    ("g_eu_comp_api", 5, "https://competition-cases.ec.europa.eu/api/search?caseInstrument=InstrumentAT&page=0&size=5", {}, None),
    ("g_uk_cma", 5, "https://www.gov.uk/api/search.json?filter_format=cma_case&count=5", {}, None),
    ("g_uk_ico", 5, "https://ico.org.uk/action-weve-taken/enforcement/", {}, None),
    ("g_uk_hse", 5, "https://resources.hse.gov.uk/convictions/default.asp", {}, None),
    ("g_canada_competition", 5, "https://open.canada.ca/data/api/3/action/package_search?q=enforcement+penalties&rows=5", {}, None),
]

from .routes import ROUTES, SPECIAL_ROUTES  # noqa: E402  (phase 6: alternative routes to blocked sources)

PROBES += [(probe_id, 6, url, headers, body) for probe_id, url, headers, body, _ in ROUTES]
NOTES: dict[str, str] = {probe_id: note for probe_id, _, _, _, note in ROUTES}


# --- special fetches used by some phase 6 rows ---------------------------------------

_CA_ISSUERS_OID = bytes.fromhex("06082b06010505073002")   # 1.3.6.1.5.5.7.48.2 id-ad-caIssuers


def aia_issuer_urls(der: bytes) -> list[str]:
    """CA Issuers URLs from a DER certificate's Authority Information Access extension.
    The access location follows the OID as a [6] uniformResourceIdentifier (tag 0x86)."""
    urls, i = [], der.find(_CA_ISSUERS_OID)
    while i != -1:
        j = i + len(_CA_ISSUERS_OID)
        if j + 1 < len(der) and der[j] == 0x86:
            length, start = der[j + 1], j + 2
            if length & 0x80:
                n = length & 0x7F
                length, start = int.from_bytes(der[j + 2:j + 2 + n], "big"), j + 2 + n
            urls.append(der[start:start + length].decode("ascii", "replace"))
        i = der.find(_CA_ISSUERS_OID, i + 1)
    return urls


def _to_pem(blob: bytes) -> str | None:
    if blob.lstrip().startswith(b"-----BEGIN CERTIFICATE"):
        return blob.decode("ascii", "replace")
    if blob[:1] == b"\x30":      # DER certificate (a PKCS#7 .p7c bundle is not handled)
        return ssl.DER_cert_to_PEM_cert(blob)
    return None


def fetch_with_aia(url: str, headers: dict, body: bytes | None, *, timeout: float = 45,
                   max_bytes: int = 200_000) -> http.Response:
    """Fetch a host that sends its leaf certificate without the intermediate. The leaf the
    server presents is read (not trusted), its AIA CA Issuers URL gives the intermediate,
    and the request is then made with full verification against the system roots plus
    that intermediate. Verification is never turned off."""
    parts = urlsplit(url)
    notes = []
    try:
        leaf_pem = ssl.get_server_certificate((parts.hostname, parts.port or 443), timeout=timeout)
        der = ssl.PEM_cert_to_DER_cert(leaf_pem)
        extra, seen = [], set()
        for _ in range(3):                      # follow at most three issuers up the chain
            issuers = [u for u in aia_issuer_urls(der) if u not in seen]
            if not issuers:
                break
            seen.add(issuers[0])
            got = http.fetch(issuers[0], timeout=timeout, retries=1, max_bytes=100_000)
            pem = _to_pem(got.body) if got.status == 200 else None
            notes.append(f"{issuers[0]} -> {got.status} {'ok' if pem else 'unusable'}")
            if not pem:
                break
            extra.append(pem)
            der = ssl.PEM_cert_to_DER_cert(pem)
        ctx = ssl.create_default_context()
        if extra:
            ctx.load_verify_locations(cadata="\n".join(extra))
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
        req_headers = {"User-Agent": config.user_agent(), "Accept-Encoding": "identity", **headers}
        http._pace(parts.netloc)
        req = urllib.request.Request(url, headers=req_headers, data=body)
        try:
            with opener.open(req, timeout=timeout) as resp:
                out = http.Response(resp.geturl(), resp.status, dict(resp.headers.items()), resp.read(max_bytes))
        except urllib.error.HTTPError as err:
            out = http.Response(url, err.code, dict(err.headers.items()) if err.headers else {}, err.read(2000))
    except (OSError, ValueError, ssl.SSLError) as err:
        out = http.Response(url, 0, {}, str(err).encode()[:2000])
    out.headers["X-Probe-AIA"] = "; ".join(notes) or "no CA Issuers URL found"
    return out


def fetch_keepalive(url: str, headers: dict, body: bytes | None, *, timeout: float = 45,
                    max_bytes: int = 200_000) -> http.Response:
    """One HTTP/1.1 request with Connection: keep-alive and gzip, the way an ordinary client
    sends it (urllib always sends Connection: close). Same honest User-Agent; no redirects
    are followed, the Location header is recorded instead."""
    parts = urlsplit(url)
    conn_cls = httpclient.HTTPSConnection if parts.scheme == "https" else httpclient.HTTPConnection
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    req_headers = {"User-Agent": config.user_agent(), "Accept-Encoding": "gzip, deflate",
                   "Connection": "keep-alive", **headers}
    http._pace(parts.netloc)
    conn = conn_cls(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("POST" if body else "GET", path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read(max_bytes)
        hdrs = dict(resp.getheaders())
        enc = (resp.getheader("Content-Encoding") or "").lower()
        if enc in ("gzip", "deflate"):
            try:
                raw = zlib.decompressobj(16 + zlib.MAX_WBITS if enc == "gzip" else zlib.MAX_WBITS).decompress(raw, max_bytes)
            except zlib.error:
                pass
        return http.Response(url, resp.status, hdrs, raw)
    except (OSError, httpclient.HTTPException) as err:
        return http.Response(url, 0, {}, str(err).encode()[:2000])
    finally:
        conn.close()


def fetch_commoncrawl(url: str, headers: dict, body: bytes | None, *, timeout: float = 45,
                      max_bytes: int = 200_000) -> http.Response:
    """Common Crawl index query against the newest crawl named in collinfo.json."""
    info = http.fetch("https://index.commoncrawl.org/collinfo.json", timeout=timeout, retries=1, max_bytes=200_000)
    try:
        latest = json.loads(info.body)[0]["id"]
    except (ValueError, LookupError, TypeError):
        return http.Response(url, info.status, info.headers, b"collinfo unreadable: " + info.body[:500])
    return http.fetch(url.replace("LATEST", latest), headers=headers, timeout=timeout, retries=1, max_bytes=max_bytes)


SPECIAL_FETCH = {"aia": fetch_with_aia, "keepalive": fetch_keepalive, "commoncrawl": fetch_commoncrawl}


def fetch_probe(probe_id: str, url: str, headers: dict, body: bytes | None, *,
                timeout: float = 45, max_bytes: int = 200_000) -> http.Response:
    special = SPECIAL_ROUTES.get(probe_id)
    if special:
        return SPECIAL_FETCH[special](url, headers, body, timeout=timeout, max_bytes=max_bytes)
    return http.fetch(url, headers=headers, data=body, timeout=timeout, retries=1, max_bytes=max_bytes)


def run(only: set[str] | None = None, phases: set[int] | None = None) -> list[dict]:
    results = []
    have_sec_contact = bool(os.environ.get("SEC_CONTACT_EMAIL", "").strip())
    for probe_id, phase, url, headers, body in PROBES:
        if only and probe_id not in only:
            continue
        if phases and phase not in phases:
            continue
        row: dict = {"id": probe_id, "phase": phase, "url": url}
        if probe_id in NOTES:
            row["about"] = NOTES[probe_id]
        if "sec.gov" in url and not have_sec_contact:
            row.update(status=None, note="skipped: SEC_CONTACT_EMAIL not set")
            results.append(row)
            continue
        started = time.monotonic()
        resp = fetch_probe(probe_id, url, headers, body)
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
            table_rows=resp.body.count(b"<tr"),
            links=resp.body.count(b"<a "),
        )
        for extra in ("Location", "X-Probe-AIA", "Server"):
            if resp.headers.get(extra):
                row[extra.lower().replace("-", "_")] = resp.headers[extra]
        results.append(row)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="build/probe.json")
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--phase", nargs="*", type=int, help="run only these phases (6 = alternative routes)")
    args = parser.parse_args(argv)
    results = run(set(args.only) if args.only else None, set(args.phase) if args.phase else None)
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
