"""Phase 6 of the source check: other lawful routes to enforcement records whose agency
pages refuse the build runners (403, bot challenge, TLS error, connection refused).

Each row is (id, url, extra headers, POST body or None, note). The note says what the
route would give: agency, which list, organisations or persons, rough size, and the
licence when the source is a third party. Every row is one polite request (two for the
Common Crawl rows, which first read the list of crawls). Nothing here solves or works
around a bot challenge: the rows try official alternative endpoints, government-wide
copies (Federal Register, govinfo, regulations.gov, data.gov), public web archives,
a certificate chain fix done properly, and ordinary request headers with our own
User-Agent.

Route types are visible in the id: r_wb_ (Wayback raw capture), r_wba_ (Wayback
availability API), r_cdx_ (Wayback CDX index of a section), r_cc_ (Common Crawl index),
r_arc_ (other archives), r_ckan_ (catalog.data.gov), r_fr_ (Federal Register API),
r_regs_ (regulations.gov), r_gi_ (govinfo), r_shape_ (request headers), r_tls_
(certificate fix), r_occ_ (OCC host or endpoint), r_3p_ (open third-party
compilations), r_st_ (state attorneys general); the rest are other official endpoints.
"""
from __future__ import annotations

import json
from urllib.parse import quote

RANGE = {"Range": "bytes=0-2047"}
JSON_POST = {"Content-Type": "application/json"}
# Ordinary browser-like Accept headers. The User-Agent stays our own (set by http.fetch).
BROWSERISH = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
              "Accept-Language": "en-US,en;q=0.9"}
DEMO = "api_key=DEMO_KEY"   # api.data.gov demo key: about 30 requests an hour per IP, shared by these rows


def wb(url: str) -> str:
    """Wayback raw capture nearest to 2026; `id_` returns the original bytes, no banner."""
    return "https://web.archive.org/web/2026id_/" + url


def wba(url: str) -> str:
    return "https://archive.org/wayback/available?url=" + quote(url, safe="")


def cdx(prefix: str, limit: int = 50) -> str:
    return ("https://web.archive.org/cdx/search/cdx?url=" + quote(prefix, safe="/:") + "*"
            f"&output=json&limit={limit}&filter=statuscode:200&collapse=urlkey")


def cc(prefix: str, limit: int = 20) -> str:
    """LATEST is replaced by the newest crawl id read from collinfo.json at run time."""
    return f"https://index.commoncrawl.org/LATEST-index?url={quote(prefix, safe='/:')}*&output=json&limit={limit}"


def ckan(q: str) -> str:
    return f"https://catalog.data.gov/api/3/action/package_search?q={quote(q)}&rows=10"


def fr(agency: str, term: str, doc_type: str = "") -> str:
    url = ("https://www.federalregister.gov/api/v1/documents.json?per_page=20&order=newest"
           f"&conditions%5Bagencies%5D%5B%5D={agency}&conditions%5Bterm%5D={quote(term)}")
    if doc_type:
        url += f"&conditions%5Btype%5D%5B%5D={doc_type}"
    return url


def regs(kind: str, agency: str, term: str) -> str:
    return (f"https://api.regulations.gov/v4/{kind}?filter%5BagencyId%5D={agency}"
            f"&filter%5BsearchTerm%5D={quote(term)}&page%5Bsize%5D=25&sort=-lastModifiedDate&{DEMO}")


def socrata(domain: str, q: str) -> str:
    return f"https://api.us.socrata.com/api/catalog/v1?domains={domain}&q={quote(q)}&limit=20"


# Blocked pages: (short name, url, note). Each gets a Wayback raw-capture row.
BLOCKED_PAGES = [
    ("fcc_orders", "https://www.fcc.gov/enforcement/orders", "FCC Enforcement Bureau orders list (forfeitures, consent decrees; mostly companies, some individuals; thousands)"),
    ("ferc_penalties", "https://www.ferc.gov/enforcement-legal/enforcement/civil-penalties", "FERC civil penalty and settlement list (energy companies; ~200 since 2007)"),
    ("faa_reports", "https://www.faa.gov/about/office_org/headquarters_offices/agc/practice_areas/enforcement/reports", "FAA quarterly enforcement reports of closed civil penalty cases against entities (airlines, repair stations)"),
    ("faa_press", "https://www.faa.gov/newsroom/press_releases", "FAA press releases incl. proposed civil penalties against companies"),
    ("dot_orders", "https://www.transportation.gov/airconsumer/enforcement-orders", "DOT aviation consumer protection consent orders (airlines, ticket agents; ~40 a year)"),
    ("pcaob_actions", "https://pcaobus.org/oversight/enforcement/enforcement-actions", "PCAOB settled and adjudicated disciplinary orders (audit firms and individual auditors; ~500)"),
    ("hhs_ocr_agreements", "https://www.hhs.gov/hipaa/for-professionals/compliance-enforcement/agreements/index.html", "HHS OCR HIPAA resolution agreements and civil money penalties (covered entities; ~150)"),
    ("hhs_breach", "https://ocrportal.hhs.gov/ocr/breach/breach_report.jsf", "HHS OCR breach portal, breaches under investigation (covered entities; ~800 open)"),
    ("fdic_orders", "https://orders.fdic.gov/s/", "FDIC enforcement decisions and orders search (banks and individuals; thousands)"),
    ("nhtsa_penalties", "https://www.nhtsa.gov/laws-regulations/civil-penalty-settlement-agreements", "NHTSA civil penalty settlements and consent orders (vehicle and equipment makers; ~100)"),
    ("phmsa_enforce", "https://primis.phmsa.dot.gov/comm/reports/enforce/Enforcement.html", "PHMSA pipeline enforcement reports by operator (operators; thousands of cases)"),
    ("phmsa_data", "https://primis.phmsa.dot.gov/enforcement-data/", "PHMSA new enforcement data site (cases closed, civil penalties by operator)"),
    ("phmsa_hazmat", "https://www.phmsa.dot.gov/hazmat/enforcement/enforcement-case-data", "PHMSA hazmat enforcement case data (shippers and carriers)"),
    ("fsis_qer", "https://www.fsis.usda.gov/inspection/regulatory-enforcement/quarterly-enforcement-reports", "FSIS quarterly enforcement reports: suspensions, withdrawals, civil penalties (meat and poultry establishments)"),
    ("ams_paca", "https://www.ams.usda.gov/paca-releases", "AMS PACA enforcement releases: firms barred from the produce trade (firms, with responsibly connected persons)"),
    ("osha_estab", "https://www.osha.gov/ords/imis/establishment.html", "OSHA establishment search form (inspections by employer)"),
    ("osha_news", "https://www.osha.gov/news/newsreleases", "OSHA enforcement news releases (employers cited; ~300 a year)"),
    ("osha_top", "https://www.osha.gov/enforcement/toppenalties/bystate", "OSHA top penalties by state (employers)"),
    ("dol_news", "https://www.dol.gov/newsroom/releases", "DOL newsroom (OSHA, WHD, EBSA, OFCCP settlements; employers)"),
    ("cfpb_actions", "https://www.consumerfinance.gov/enforcement/actions/", "CFPB enforcement actions (companies; ~350)"),
    ("occ_easearch", "https://apps.occ.gov/EASearch/", "OCC enforcement action search (banks and individuals; ~20,000)"),
    ("doj_ccdb", "https://www.justice.gov/corporate-crime/corporate-crime-case-database", "DOJ corporate crime case database (companies; resolutions since 2023)"),
    ("doj_atr", "https://www.justice.gov/atr/antitrust-case-filings-alpha", "DOJ Antitrust case filings, alphabetical (companies and individuals; thousands)"),
    ("doj_civil_fraud", "https://www.justice.gov/civil/fraud-section-press-releases", "DOJ Civil Division fraud section press releases (False Claims Act settlements; companies)"),
    ("ca_ag", "https://oag.ca.gov/news", "California AG press releases (settlements; mostly companies)"),
    ("tx_ag", "https://www.texasattorneygeneral.gov/news/releases", "Texas AG press releases"),
    ("il_ag", "https://illinoisattorneygeneral.gov/news/", "Illinois AG press releases"),
    ("ma_ag", "https://www.mass.gov/orgs/office-of-the-attorney-general", "Massachusetts AG office page with news"),
    ("fl_ag", "https://www.myfloridalegal.com/newsrelease", "Florida AG news releases"),
    ("pa_ag", "https://www.attorneygeneral.gov/taking-action/press-releases/", "Pennsylvania AG press releases"),
    ("nj_ag", "https://www.njoag.gov/news/", "New Jersey AG news"),
    ("oh_ag", "https://www.ohioattorneygeneral.gov/Media/News-Releases", "Ohio AG news releases"),
    ("mi_ag", "https://www.michigan.gov/ag/news/press-releases", "Michigan AG press releases"),
    ("co_ag", "https://coag.gov/press-releases/", "Colorado AG press releases"),
    ("naag_db", "https://www.naag.org/news-resources/research-data/multistate-settlements-database/", "NAAG multistate settlements database page (companies; 1980s to now; NAAG terms unknown)"),
    ("bsee_penalties", "https://www.bsee.gov/civil-penalties-program", "BSEE civil penalties paid by offshore operators (companies; ~1,000 since 1998)"),
    ("cpsc_penalties", "https://www.cpsc.gov/Recalls/Civil-and-Criminal-Penalties", "CPSC civil and criminal penalties (companies; ~150)"),
    ("atf_inspections", "https://www.atf.gov/firearms/tools-and-services-firearms-industry/current-licensees/compliance-inspection-results", "ATF FFL compliance inspection results and monthly XLSX (licensees, mostly businesses)"),
    ("fsa_actions", "https://studentaid.gov/data-center/enforcement/actions", "Education FSA enforcement actions: fines, terminations (schools)"),
    ("cms_hpt", "https://www.cms.gov/priorities/key-initiatives/hospital-price-transparency/enforcement-actions", "CMS hospital price transparency civil money penalties (hospitals)"),
]

ROUTES: list[tuple[str, str, dict, bytes | None, str]] = []

# --- 3. web archives -------------------------------------------------------------------
for name, url, note in BLOCKED_PAGES:
    ROUTES.append((f"r_wb_{name}", wb(url), {}, None, "Wayback raw capture: " + note))

for name, url in [
    ("fcc_orders", "https://www.fcc.gov/enforcement/orders"),
    ("ferc_penalties", "https://www.ferc.gov/enforcement-legal/enforcement/civil-penalties"),
    ("dot_orders", "https://www.transportation.gov/airconsumer/enforcement-orders"),
    ("hhs_ocr_agreements", "https://www.hhs.gov/hipaa/for-professionals/compliance-enforcement/agreements/index.html"),
    ("ttb_actions", "https://www.ttb.gov/fpo/administrative-actions"),
    ("fhfa_scp", "https://www.fhfa.gov/suspended-counterparty-program"),
]:
    ROUTES.append((f"r_wba_{name}", wba(url), {}, None,
                   "Wayback availability API: timestamp and URL of the newest capture (tells how fresh the archive copy is)"))

for name, prefix, note in [
    ("fcc_orders", "www.fcc.gov/enforcement/orders", "FCC orders list captures incl. ?page=N variants"),
    ("fcc_docs", "docs.fcc.gov/public/attachments/DA-", "FCC bureau-level document PDFs (DA- numbers; EB orders among them)"),
    ("dot_airconsumer", "www.transportation.gov/airconsumer/", "DOT aviation enforcement order detail pages"),
    ("faa_proposes", "www.faa.gov/newsroom/faa-proposes", "FAA proposed civil penalty press releases (companies)"),
    ("pcaob_orders", "assets.pcaobus.org/pcaob-dev/docs/default-source/enforcement/decisions/documents/", "PCAOB order PDFs (file names name firms and persons)"),
    ("hhs_agreements", "www.hhs.gov/hipaa/for-professionals/compliance-enforcement/agreements/", "HHS OCR resolution agreement detail pages (covered entities)"),
    ("nhtsa_press", "www.nhtsa.gov/press-releases/", "NHTSA press releases incl. civil penalty consent orders"),
    ("phmsa_cases", "primis.phmsa.dot.gov/comm/reports/enforce/CaseDetail_cpf_", "PHMSA pipeline case detail pages (operators)"),
    ("osha_news", "www.osha.gov/news/newsreleases/", "OSHA news release detail pages (employers)"),
    ("doj_atr_case", "www.justice.gov/atr/case/", "DOJ Antitrust case pages"),
    ("doj_ccdb", "www.justice.gov/corporate-crime/corporate-crime-case-database", "DOJ corporate crime database incl. ?page=N"),
    ("cfpb_actions", "www.consumerfinance.gov/enforcement/actions/", "CFPB enforcement action pages (companies)"),
    ("fdic_press_2026", "www.fdic.gov/news/press-releases/2026/", "FDIC 2026 press releases (monthly enforcement action lists)"),
    ("ca_ag_press", "oag.ca.gov/news/press-releases/", "California AG press release pages"),
]:
    ROUTES.append((f"r_cdx_{name}", cdx(prefix), {}, None, "Wayback CDX index: " + note))

ROUTES += [
    ("r_cc_collinfo", "https://index.commoncrawl.org/collinfo.json", {}, None, "Common Crawl list of crawls and index endpoints"),
    ("r_cc_fcc", cc("www.fcc.gov/enforcement/"), {}, None, "Common Crawl captures of FCC enforcement pages (WARC offsets on data.commoncrawl.org)"),
    ("r_cc_ferc", cc("www.ferc.gov/enforcement-legal/"), {}, None, "Common Crawl captures of FERC enforcement pages"),
    ("r_cc_dot", cc("www.transportation.gov/airconsumer/"), {}, None, "Common Crawl captures of DOT aviation enforcement pages"),
    ("r_cc_hhs", cc("www.hhs.gov/hipaa/for-professionals/compliance-enforcement/"), {}, None, "Common Crawl captures of HHS OCR enforcement pages"),
    ("r_cc_nhtsa", cc("www.nhtsa.gov/laws-regulations/"), {}, None, "Common Crawl captures of NHTSA penalty pages"),
    ("r_arc_eot_2024", "https://eotarchive.org/data/data-2024/", {}, None, "End of Term 2024 dataset page (WARC/CDX bucket of .gov sites as of the 2024-25 transition)"),
    ("r_arc_eot_ia_search", "https://archive.org/advancedsearch.php?q=%22end+of+term+2024%22&fl%5B%5D=identifier&fl%5B%5D=title&rows=10&output=json", {}, None, "Internet Archive items of the End of Term 2024 crawl"),
    ("r_arc_loc_fcc", "https://webarchive.loc.gov/all/2026/https://www.fcc.gov/enforcement/orders", {}, None, "Library of Congress web archive replay of the FCC orders list"),
]

# --- 1. other official endpoints of the same agency -------------------------------------
FERC_SEARCH = {
    "searchText": "stipulation and consent agreement", "searchFullText": True, "searchDescription": True,
    "dateSearches": [{"dateType": "filed_date", "startDate": "2024-01-01", "endDate": "2026-11-29"}],
    "availability": None, "affiliations": [], "categories": [], "libraryReasons": [], "accessionNumber": None,
    "eFiling": False, "docketSearches": [{"docketNumber": "IN", "subDocketNumbers": []}],
    "resultsPerPage": 20, "curPage": 1, "classTypes": [], "sortBy": "", "groupBy": "NONE",
    "idolResultID": "", "allDates": False,
}
EDOCS_RSS = "https://api2.fcc.gov/api/exp/v1.0.0/edocspublic/rss"
EDOCS_API = "https://api-prod.fcc.gov/api/exp/v1/edocspublic"

ROUTES += [
    # FCC
    ("r_fcc_edocs_rss_eb", f"{EDOCS_RSS}/bureaus/EB", {}, None, "FCC EDOCS RSS, Enforcement Bureau documents (official feed on api2.fcc.gov; companies mostly)"),
    ("r_fcc_edocs_rss_nal", f"{EDOCS_RSS}/docTypes/NAL", {}, None, "FCC EDOCS RSS, notices of apparent liability (proposed forfeitures)"),
    ("r_fcc_edocs_rss_order", f"{EDOCS_RSS}/docTypes/Order", {}, None, "FCC EDOCS RSS, orders (incl. forfeiture orders and consent decrees)"),
    ("r_fcc_edocs_api_docs", f"{EDOCS_API}/documents?bureau=EB&limit=20", {}, None, "FCC EDOCS public API documents (api-prod.fcc.gov; parameter names guessed)"),
    ("r_fcc_edocs_api_tags", f"{EDOCS_API}/tags", {}, None, "FCC EDOCS public API tag list (names the filter values)"),
    ("r_fcc_docs_attach", "https://docs.fcc.gov/public/attachments/", RANGE, None, "FCC document file host (order PDFs live here)"),
    ("r_fcc_hraunfoss", "https://hraunfoss.fcc.gov/edocs_public/", RANGE, None, "FCC legacy EDOCS file host"),
    ("r_fcc_ecfs_api", "https://publicapi.fcc.gov/ecfs/filings?q=forfeiture&limit=2&" + DEMO, {}, None, "FCC ECFS public API (filings in enforcement dockets; api.data.gov key)"),
    ("r_fcc_socrata", socrata("opendata.fcc.gov", "enforcement"), {}, None, "FCC open data portal catalog search (Socrata)"),
    ("r_fcc_json", "https://www.fcc.gov/enforcement/orders?_format=json", {}, None, "FCC Drupal page as JSON"),
    ("r_gi_fcc_rss", "https://www.govinfo.gov/rss/gpo-fcc.xml", {}, None, "govinfo RSS of FCC publications (FCC Record)"),
    # FERC
    ("r_ferc_elib_search", "https://elibrary.ferc.gov/eLibraryWebAPI/api/Search/AdvancedSearch", JSON_POST,
     json.dumps(FERC_SEARCH).encode(), "FERC eLibrary search API, IN (enforcement) dockets, stipulations and consent agreements (companies; ~20 a year)"),
    ("r_ferc_elib_classes", "https://elibrary.ferc.gov/eLibraryWebAPI/api/Search/GetClassTypes", {}, None, "FERC eLibrary class/type vocabulary (reachability of the eLibrary API host)"),
    ("r_ferc_elib_backup", "https://elibrary-backup.ferc.gov/", RANGE, None, "FERC eLibrary backup host"),
    ("r_ferc_json", "https://www.ferc.gov/enforcement-legal/enforcement/civil-penalties?_format=json", {}, None, "FERC Drupal page as JSON"),
    # FAA / DOT / FRA / FMCSA
    ("r_faa_file_host", "https://www.faa.gov/sites/faa.gov/files/2022-08/20151218-boeing-settlement-agreement.pdf", RANGE, None, "FAA file path (settlement PDF): is the file area blocked as well as the pages?"),
    ("r_dot_json", "https://www.transportation.gov/airconsumer/enforcement-orders?_format=json", {}, None, "DOT Drupal page as JSON"),
    ("r_dot_socrata", socrata("data.transportation.gov", "aviation enforcement"), {}, None, "data.transportation.gov catalog: aviation enforcement"),
    ("r_dot_socrata_pen", socrata("data.transportation.gov", "penalty"), {}, None, "data.transportation.gov catalog: penalty datasets (FMCSA, FRA, PHMSA)"),
    ("r_fra_report_fy2025", "https://railroads.dot.gov/sites/fra.dot.gov/files/2026-06/FY2025%20Annual%20Enforcement%20Report.pdf", RANGE, None, "FRA annual enforcement report FY2025: civil penalty settlements by railroad (companies; ~700 railroads)"),
    ("r_fra_report_fy2024", "https://railroads.dot.gov/sites/fra.dot.gov/files/2025-01/Federal%20Railroad%20Administration%20Annual%20Enforcement%20Report%20Fiscal%20Year%202024_0.pdf", RANGE, None, "FRA annual enforcement report FY2024"),
    ("r_uscg_psix", "https://cgmix.uscg.mil/PSIX/PSIXSearch.aspx", RANGE, None, "Coast Guard PSIX vessel search (deficiencies and detentions by vessel and operator)"),
    # PCAOB
    ("r_pcaob_asset_pdf", "https://assets.pcaobus.org/pcaob-dev/docs/default-source/enforcement/decisions/documents/105-2026-013-kccw.pdf", RANGE, None, "PCAOB order PDF host (assets.pcaobus.org): reachable when pcaobus.org is not?"),
    ("r_pcaob_sitemap", "https://pcaobus.org/sitemap.xml", RANGE, None, "PCAOB sitemap"),
    ("r_pcaob_filter", "https://pcaobus.org/oversight/enforcement/enforcement-actions?enforcementordertypes=Settled%20Disciplinary%20Order", {}, None, "PCAOB settled orders filter view"),
    # HHS OCR
    ("r_hhs_breach_hip", "https://ocrportal.hhs.gov/ocr/breach/breach_report_hip.jsf", {}, None, "HHS OCR breach portal, older HIPAA view"),
    ("r_hhs_breach_front", "https://ocrportal.hhs.gov/ocr/breach/breach_frontpage.jsf", RANGE, None, "HHS OCR breach portal front page (host reachability)"),
    ("r_hhs_rss", "https://www.hhs.gov/rss/news.xml", {}, None, "HHS press release RSS (OCR HIPAA settlements announced here)"),
    ("r_hhs_healthdata", socrata("healthdata.gov", "hipaa breach"), {}, None, "healthdata.gov catalog: HIPAA breach datasets"),
    # FDIC (TLS fix rows are below)
    ("r_fdic_api_host", "https://api.fdic.gov/banks/institutions?limit=1&fields=NAME,CERT", {}, None, "FDIC public API host (to join FDIC orders to certificate numbers)"),
    # NHTSA
    ("r_nhtsa_inv_flat", "https://static.nhtsa.gov/odi/ffdd/inv/FLAT_INV.zip", RANGE, None, "NHTSA defect investigations flat file (manufacturers; ~5,000 investigations; static host answered before)"),
    ("r_nhtsa_json", "https://www.nhtsa.gov/laws-regulations/civil-penalty-settlement-agreements?_format=json", {}, None, "NHTSA Drupal page as JSON"),
    # PHMSA (new Gatsby site: page-data.json holds the table data)
    ("r_phmsa_pd_closed", "https://primis.phmsa.dot.gov/enforcement-data/page-data/cases/closed/page-data.json", {}, None, "PHMSA cases closed, Gatsby JSON (operators)"),
    ("r_phmsa_pd_resolved", "https://primis.phmsa.dot.gov/enforcement-data/page-data/civil-penalties/cases-resolved/page-data.json", {}, None, "PHMSA civil penalty cases resolved, Gatsby JSON (operators; 2002-2026)"),
    ("r_phmsa_pd_app", "https://primis.phmsa.dot.gov/enforcement-data/page-data/app-data.json", {}, None, "PHMSA enforcement data Gatsby app data"),
    ("r_phmsa_closed_2025", "https://primis.phmsa.dot.gov/enforcement-data/cases/closed?closed_yr=2025", {}, None, "PHMSA listing of cases closed in 2025 (operators)"),
    # USDA
    ("r_fsis_qer_pdf", "https://www.fsis.usda.gov/sites/default/files/media_file/documents/qer-q1-fy2024-tables.pdf", RANGE, None, "FSIS quarterly enforcement report tables PDF (establishments)"),
    ("r_fsis_datasets", "https://www.fsis.usda.gov/science-data/data-sets-visualizations", RANGE, None, "FSIS data sets page"),
    ("r_ams_paca_search", "http://apps.mrp.usda.gov/public_search", RANGE, None, "PACA licensee search incl. formal complaints (firms)"),
    ("r_aphis_summaries", "https://www.aphis.usda.gov/mission/enforcement-summaries", {}, None, "APHIS enforcement summaries (counts by year)"),
    ("r_usda_oalj", "https://oaljdecisions.dm.usda.gov/", RANGE, None, "USDA administrative law judge decisions (PACA, AWA, HPA; firms and persons)"),
    # OSHA / DOL
    ("r_osha_news_rss", "https://www.osha.gov/news/newsreleases.xml", {}, None, "OSHA news release RSS (employers cited)"),
    ("r_dol_releases_rss", "https://www.dol.gov/rss/releases.xml", {}, None, "DOL national and regional news release RSS"),
    ("r_dol_enfxfr_osha_dir", "https://enfxfr.dol.gov/data_catalog/OSHA/", RANGE, None, "DOL enforcement bulk directory, OSHA (inspections, violations; millions of rows)"),
    ("r_dol_json", "https://www.dol.gov/newsroom/releases?_format=json", {}, None, "DOL Drupal newsroom as JSON"),
    # CFPB
    ("r_cfpb_actions_feed", "https://www.consumerfinance.gov/enforcement/actions/feed/", {}, None, "CFPB enforcement actions RSS (companies)"),
    ("r_cfpb_news_feed", "https://www.consumerfinance.gov/about-us/newsroom/feed/", {}, None, "CFPB newsroom RSS"),
    ("r_cfpb_wagtail_api", "https://www.consumerfinance.gov/api/v2/pages/?type=v1.EnforcementActionPage&limit=5", {}, None, "CFPB Wagtail pages API (may be closed)"),
    # DOJ
    ("r_doj_ccdb_json", "https://www.justice.gov/corporate-crime/corporate-crime-case-database?_format=json", {}, None, "DOJ corporate crime database, Drupal JSON form"),
    ("r_doj_atr_cases", "https://www.justice.gov/atr/antitrust-case-filings", {}, None, "DOJ Antitrust case filings (non-alpha view)"),
    # Others named in the brief
    ("r_bsee_incs", "https://www.data.bsee.gov/Company/INCs/Default.aspx", RANGE, None, "BSEE incidents of noncompliance query (offshore operators)"),
    ("r_bsee_rawdata", "https://www.data.bsee.gov/Main/RawData.aspx", {}, None, "BSEE data center raw data downloads (INC files)"),
    ("r_atf_policy", "https://www.atf.gov/rules-and-regulations/enhanced-regulatory-enforcement-policy", {}, None, "ATF revoked FFL final notices (licensees, mostly businesses)"),
    ("r_atf_xlsx", "https://www.atf.gov/media/18956/download", RANGE, None, "ATF monthly inspection results XLSX (Dec 2024)"),
    ("r_cms_hpt_data", "https://data.cms.gov/data-api/v1/slug?path=/provider-characteristics/hospitals-and-other-facilities/hospital-price-transparency-enforcement-activities-and-outcomes", {}, None, "data.cms.gov dataset id of hospital price transparency enforcement (hospitals)"),
    ("r_cms_data_json", "https://data.cms.gov/data.json", RANGE, None, "data.cms.gov catalog (dataset ids incl. enforcement files)"),
    ("r_fhfa_scp", "https://www.fhfa.gov/suspended-counterparty-program", {}, None, "FHFA suspended counterparty list (firms and persons)"),
    ("r_ttb_oic", "https://www.ttb.gov/about-ttb/offers-in-compromise", {}, None, "TTB offers in compromise (alcohol and tobacco companies; URL guessed)"),
    ("r_naag_wp_json", "https://www.naag.org/wp-json/wp/v2/pages?slug=multistate-settlements-database", {}, None, "NAAG WordPress API for the database page (names the embedded data source)"),
    ("r_naag_antitrust", "https://www.naag.org/issues/antitrust/state-antitrust-litigation-and-settlement-database/", {}, None, "NAAG state antitrust litigation database page"),
]

# --- 2. cross-government copies ----------------------------------------------------------
ROUTES += [
    ("r_fr_ferc_show_cause", fr("federal-energy-regulatory-commission", "order to show cause"), {}, None, "Federal Register FERC show cause and penalty notices"),
    ("r_fr_fcc_forfeiture", fr("federal-communications-commission", "forfeiture"), {}, None, "Federal Register FCC forfeiture items (few; rules mostly)"),
    ("r_fr_faa_penalty", fr("federal-aviation-administration", "civil penalty"), {}, None, "Federal Register FAA civil penalty items"),
    ("r_fr_phmsa_penalty", fr("pipeline-and-hazardous-materials-safety-administration", "civil penalty"), {}, None, "Federal Register PHMSA civil penalty items"),
    ("r_fr_nhtsa_penalty", fr("national-highway-traffic-safety-administration", "civil penalty"), {}, None, "Federal Register NHTSA civil penalty items"),
    ("r_fr_hhs_hipaa", fr("health-and-human-services-department", "HIPAA civil money penalty"), {}, None, "Federal Register HHS HIPAA penalty items"),
    ("r_fr_cpsc_settlement", fr("consumer-product-safety-commission", "settlement agreement", "NOTICE"), {}, None, "Federal Register CPSC provisional settlement agreements (companies; every CPSC civil penalty is published here)"),
    ("r_fr_dea_decision", fr("drug-enforcement-administration", "decision and order"), {}, None, "Federal Register DEA registrant decisions (pharmacies, distributors, practitioners)"),
    ("r_fr_hud_mrb", fr("housing-and-urban-development-department", "Mortgagee Review Board"), {}, None, "Federal Register HUD Mortgagee Review Board actions (lenders)"),
    ("r_fr_agencies", "https://www.federalregister.gov/api/v1/agencies", RANGE, None, "Federal Register agency slugs (to confirm the slugs above)"),
    ("r_regs_dot_ost_docs", regs("documents", "DOT-OST", "consent order"), {}, None, "regulations.gov DOT-OST consent orders (airline enforcement orders are posted in DOT-OST dockets)"),
    ("r_regs_dot_ost_dockets", regs("dockets", "DOT-OST", "enforcement"), {}, None, "regulations.gov DOT-OST enforcement dockets"),
    ("r_regs_faa_docs", regs("documents", "FAA", "civil penalty"), {}, None, "regulations.gov FAA civil penalty documents"),
    ("r_regs_nhtsa_docs", regs("documents", "NHTSA", "consent order"), {}, None, "regulations.gov NHTSA consent orders"),
    ("r_regs_phmsa_docs", regs("documents", "PHMSA", "consent agreement"), {}, None, "regulations.gov PHMSA consent agreements"),
    ("r_regs_fmcsa_docs", regs("documents", "FMCSA", "imminent hazard"), {}, None, "regulations.gov FMCSA imminent hazard orders (carriers)"),
    ("r_gi_collections", "https://api.govinfo.gov/collections?" + DEMO, {}, None, "govinfo API collections (FR, USCOURTS, CFR)"),
    ("r_gi_uscourts_published", "https://api.govinfo.gov/published/2026-10-01?collection=USCOURTS&pageSize=10&offsetMark=%2A&" + DEMO, {}, None, "govinfo USCOURTS opinions published since 2026-10-01"),
    ("r_gi_search", "https://api.govinfo.gov/search?" + DEMO, JSON_POST,
     json.dumps({"query": "collection:(USCOURTS) AND \"consent decree\"", "pageSize": 10, "offsetMark": "*"}).encode(),
     "govinfo search API: court documents naming consent decrees"),
]
for name, q, note in [
    ("fcc", "fcc enforcement", "FCC enforcement datasets"),
    ("ferc", "ferc enforcement civil penalties", "FERC enforcement datasets"),
    ("faa", "faa enforcement actions", "FAA enforcement datasets"),
    ("aviation", "aviation consumer protection enforcement", "DOT aviation enforcement datasets"),
    ("hipaa", "hipaa breach", "HHS breach datasets"),
    ("phmsa", "phmsa enforcement", "PHMSA enforcement datasets"),
    ("nhtsa", "nhtsa civil penalty", "NHTSA penalty datasets"),
]:
    ROUTES.append((f"r_ckan_{name}", ckan(q), {}, None, f"catalog.data.gov CKAN search: {note} (resource URLs may sit on other hosts)"))

# --- 4. certificate fix (handled in probe.fetch_with_aia) --------------------------------
ROUTES += [
    ("r_tls_fdic_orders", "https://orders.fdic.gov/s/", RANGE, None, "FDIC orders with the missing intermediate fetched from the certificate's AIA CA Issuers URL (verification stays on)"),
    ("r_tls_fdic_search", "https://orders.fdic.gov/s/searchform", {}, None, "FDIC orders search form, same certificate fix"),
]

# --- 5. request shape: same honest User-Agent, ordinary Accept headers ------------------
SHAPE_TARGETS = [
    ("fcc_orders", "https://www.fcc.gov/enforcement/orders"),
    ("ferc_penalties", "https://www.ferc.gov/enforcement-legal/enforcement/civil-penalties"),
    ("doj_ccdb", "https://www.justice.gov/corporate-crime/corporate-crime-case-database"),
    ("hhs_ocr", "https://www.hhs.gov/hipaa/for-professionals/compliance-enforcement/agreements/index.html"),
    ("nhtsa_penalties", "https://www.nhtsa.gov/laws-regulations/civil-penalty-settlement-agreements"),
    ("dot_orders", "https://www.transportation.gov/airconsumer/enforcement-orders"),
    ("pcaob", "https://pcaobus.org/oversight/enforcement/enforcement-actions"),
    ("osha_news", "https://www.osha.gov/news/newsreleases"),
    ("cfpb", "https://www.consumerfinance.gov/enforcement/actions/"),
    ("faa_reports", "https://www.faa.gov/about/office_org/headquarters_offices/agc/practice_areas/enforcement/reports"),
    ("tx_ag", "https://www.texasattorneygeneral.gov/news/releases"),
    ("occ_easearch", "https://apps.occ.gov/EASearch/"),
]
for name, url in SHAPE_TARGETS:
    ROUTES.append((f"r_shape_ka_{name}", url, BROWSERISH, None,
                   "HTTP/1.1 keep-alive with gzip and browser-like Accept headers, our own User-Agent"))
for name, url in (SHAPE_TARGETS[0], SHAPE_TARGETS[2]):
    ROUTES.append((f"r_shape_hdr_{name}", url, BROWSERISH, None,
                   "browser-like Accept and Accept-Language only (urllib, Connection: close), our own User-Agent"))

# OCC: does the host or the endpoint refuse?
ROUTES += [
    ("r_occ_root", "https://apps.occ.gov/", RANGE, None, "OCC apps host root"),
    ("r_occ_robots", "https://apps.occ.gov/robots.txt", {}, None, "OCC apps robots.txt (cheapest request to the host)"),
    ("r_occ_http_export", "http://apps.occ.gov/EASearch/Search/ExportToCsv", RANGE, None, "OCC export over plain http"),
    ("r_occ_http_search", "http://apps.occ.gov/EASearch/", RANGE, None, "OCC search page over plain http"),
    ("r_occ_export_q", "https://apps.occ.gov/EASearch/Search/ExportToCsv?q=&startDteMin=01%2F01%2F2026", RANGE, None, "OCC CSV export, q= form with start date"),
    ("r_occ_export_excel", "https://apps.occ.gov/EASearch/Search/ExportToExcel?q=&startDteMin=01%2F01%2F2026", RANGE, None, "OCC Excel export, q= form"),
    ("r_occ_search_q", "https://apps.occ.gov/EASearch/?q=&startDteMin=01%2F01%2F2026&pageSize=100", {}, None, "OCC HTML search, q= form (banks and individuals; ~100 per page)"),
    ("r_occ_www_ea", "https://www.occ.gov/topics/laws-and-regulations/enforcement-actions/index-enforcement-actions.html", {}, None, "OCC www enforcement actions page (different host from apps.)"),
]

# --- 6. open third-party compilations (licence checked per hit: CC0, CC BY, PD, ODbL only) ---
ROUTES += [
    ("r_3p_hf_cc0", "https://huggingface.co/api/datasets?search=enforcement&filter=license:cc0-1.0&limit=20", {}, None, "Hugging Face datasets 'enforcement' with CC0 licence tag"),
    ("r_3p_hf_ccby", "https://huggingface.co/api/datasets?search=enforcement&filter=license:cc-by-4.0&limit=20", {}, None, "Hugging Face datasets 'enforcement' with CC BY 4.0 tag"),
    ("r_3p_zenodo_enf", "https://zenodo.org/api/records?q=%22enforcement%20actions%22%20penalties&size=10", {}, None, "Zenodo records on enforcement actions (licence field in each record)"),
    ("r_3p_zenodo_ag", "https://zenodo.org/api/records?q=%22attorney%20general%22%20settlements&size=10", {}, None, "Zenodo state AG settlement datasets (licence per record)"),
    ("r_3p_dataverse_enf", "https://dataverse.harvard.edu/api/search?q=enforcement%20penalties&type=dataset&per_page=10", {}, None, "Harvard Dataverse enforcement datasets (licence per dataset; many CC0 by default)"),
    ("r_3p_dataverse_ag", "https://dataverse.harvard.edu/api/search?q=%22attorney%20general%22%20settlement&type=dataset&per_page=10", {}, None, "Harvard Dataverse AG settlement datasets"),
    ("r_3p_gh_cc0", "https://api.github.com/search/repositories?q=enforcement+penalties+license:cc0-1.0&per_page=10", {"Accept": "application/vnd.github+json"}, None, "GitHub repos about enforcement penalties under CC0"),
    ("r_3p_gh_ccby", "https://api.github.com/search/repositories?q=enforcement+dataset+license:cc-by-4.0&per_page=10", {"Accept": "application/vnd.github+json"}, None, "GitHub repos of enforcement datasets under CC BY 4.0"),
]

# State attorneys general: feeds and APIs beside the press pages
ROUTES += [
    ("r_st_ca_feed", "https://oag.ca.gov/news/feed", {}, None, "California AG press RSS"),
    ("r_st_ca_privacy", "https://oag.ca.gov/privacy/privacy-enforcement-actions", {}, None, "California AG privacy enforcement actions (companies; ~40)"),
    ("r_st_fl", "https://www.myfloridalegal.com/newsrelease", {}, None, "Florida AG news releases"),
    ("r_st_pa", "https://www.attorneygeneral.gov/taking-action/press-releases/", {}, None, "Pennsylvania AG press releases"),
    ("r_st_pa_feed", "https://www.attorneygeneral.gov/feed/", {}, None, "Pennsylvania AG WordPress RSS"),
    ("r_st_nj", "https://www.njoag.gov/news/", {}, None, "New Jersey AG news"),
    ("r_st_nj_feed", "https://www.njoag.gov/feed/", {}, None, "New Jersey AG WordPress RSS"),
    ("r_st_oh", "https://www.ohioattorneygeneral.gov/Media/News-Releases", {}, None, "Ohio AG news releases"),
    ("r_st_mi", "https://www.michigan.gov/ag/news/press-releases", {}, None, "Michigan AG press releases"),
    ("r_st_co", "https://coag.gov/press-releases/", {}, None, "Colorado AG press releases"),
    ("r_st_co_wpjson", "https://coag.gov/wp-json/wp/v2/posts?per_page=20", {}, None, "Colorado AG WordPress posts API"),
]

# Rows fetched by a special handler in probe.py instead of plain http.fetch.
SPECIAL_ROUTES: dict[str, str] = {
    "r_tls_fdic_orders": "aia",
    "r_tls_fdic_search": "aia",
    **{f"r_shape_ka_{name}": "keepalive" for name, _ in SHAPE_TARGETS},
    **{probe_id: "commoncrawl" for probe_id, url, *_ in ROUTES if "index.commoncrawl.org/LATEST-index" in url},
}

# Pages saved whole (first 200 KB) by `sample.py --only routes`. That result goes to a public
# branch, so only routes that list organisations (not persons) are named here.
SAMPLE_ROUTES = [
    "r_fcc_edocs_rss_eb", "r_fcc_edocs_rss_order", "r_fcc_edocs_api_docs", "r_ferc_elib_search",
    "r_fr_cpsc_settlement", "r_regs_dot_ost_docs", "r_wb_dot_orders", "r_wb_ferc_penalties",
    "r_wb_fcc_orders", "r_wb_hhs_ocr_agreements", "r_wb_hhs_breach", "r_wb_nhtsa_penalties",
    "r_phmsa_pd_resolved", "r_wb_phmsa_enforce", "r_wb_doj_ccdb", "r_wb_cfpb_actions",
    "r_wb_cms_hpt", "r_wb_fsa_actions", "r_wb_bsee_penalties", "r_bsee_rawdata", "r_wb_fsis_qer",
    "r_wb_ams_paca", "r_fra_report_fy2025", "r_osha_news_rss", "r_cdx_dot_airconsumer",
]


# Second round (2026-11-29): bigger samples the collector builders asked for. Each is (id, url).
# Public branch: organisation lists only. Saved by `sample.py --only routes2` (first 600 KB).
SAMPLE_ROUTES_2 = [
    ("s2_ferc_penalties_2025", "https://web.archive.org/web/2026id_/https://www.ferc.gov/civil-penalties/all-civil-penalty-actions-2025"),
    ("s2_ferc_penalties_2026", "https://web.archive.org/web/2026id_/https://www.ferc.gov/civil-penalties/all-civil-penalty-actions-2026"),
    ("s2_ferc_penalties_all", "https://web.archive.org/web/2026id_/https://www.ferc.gov/enforcement-legal/enforcement/civil-penalties/all-civil-penalty-actions"),
    ("s2_ferc_cdx", "https://web.archive.org/cdx/search/cdx?url=www.ferc.gov/civil-penalties*&output=json&limit=80&filter=statuscode:200&collapse=urlkey"),
    ("s2_bsee_incs_zip", "https://www.data.bsee.gov/Company/Files/INCSRawData.zip"),
    ("s2_bsee_incs_page", "https://www.data.bsee.gov/Company/INCs/Default.aspx"),
    ("s2_ca_privacy", "https://oag.ca.gov/privacy/privacy-enforcement-actions"),
    ("s2_ca_feed", "https://oag.ca.gov/news/feed"),
    ("s2_pa_feed", "https://www.attorneygeneral.gov/feed/"),
    ("s2_oh_news", "https://www.ohioattorneygeneral.gov/Media/News-Releases"),
    ("s2_faa_cdx", "https://web.archive.org/cdx/search/cdx?url=www.faa.gov/newsroom/faa-proposes*&output=json&limit=50&filter=statuscode:200&collapse=urlkey"),
    ("s2_dol_rss", "https://www.dol.gov/rss/releases.xml"),
    ("s2_osha_news_wb", "https://web.archive.org/web/2026id_/https://www.osha.gov/news/newsreleases"),
    ("s2_cms_hpt", "https://data.cms.gov/data-api/v1/slug?path=/provider-characteristics/hospitals-and-other-facilities/hospital-price-transparency-enforcement-activities-and-outcomes"),
    ("s2_phmsa_closed", "PROBE:r_phmsa_pd_closed"),
    ("s2_nhtsa_inv", "PROBE:r_nhtsa_inv_flat"),
    ("s2_occ_export", "PROBE:r_occ_export_q"),
]
