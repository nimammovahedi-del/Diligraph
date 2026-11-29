"""Record matching: link record defendants and respondents to canonical entities, graded.

    stats = match.run(con)          # after resolve; families.run afterwards

Who is matched
--------------
record_party rows with role 'defendant' or 'respondent' of any source (facilities are
corroborating evidence only): ECHO defendants/respondents, and the one 'respondent' party of
each HHS-OIG LEIE exclusion and FastDOL violation-summary record. Skipped and counted by reason, in this order:
``record_withdrawn`` (the source removed the record), ``manual_decision`` (a record_match
row for the party exists whose decided_by does not start with 'rule:'; it is left alone),
``empty_key``, ``placeholder`` (UNKNOWN, N/A, OWNER/OPERATOR ...), ``government``
(``government_reason``), ``person`` (``person_reason``) and ``government_entity`` (every
candidate entity has entity_kind 'government').

The match key is ``normalize.name_key`` of the name as written with a trailing "ET AL"
removed (equal to record_party.name_norm for almost every defendant).

Government test (``government_reason``), on the upper-case ASCII name with punctuation
read as spaces; the first pattern that hits names the reason:
  "<CITY|TOWN|VILLAGE|COUNTY|BOROUGH|TOWNSHIP|PARISH|STATE|COMMONWEALTH|DISTRICT|PORT|
  TERRITORY|GOVERNMENT|PROVINCE|REPUBLIC|MUNICIPALITY> OF" (also "NEW YORK, CITY OF");
  "<DEPARTMENT|DEPT|BUREAU|AGENCY|MINISTRY|OFFICE> OF"; the words AUTHORITY, COMMISSION,
  COMMISSIONERS, MUNICIPAL, MUNICIPALITY, MUNICIPIO, AUTORIDAD, GOBIERNO, TOWNSHIP,
  BOROUGH, GOVERNMENT, GOVT; "BOARD OF <EDUCATION|SUPERVISORS|...>"; "<SCHOOL|SANITARY|
  WATER|SEWER|UTILITY|IRRIGATION|FIRE|PARK|TRANSIT|...> DISTRICT"; a name ending in COUNTY,
  CITY or PARISH; PUBLIC SCHOOLS / PUBLIC WORKS; UNITED STATES (the whole name, or followed by
  a department/service/military word); US/U.S. + ARMY, NAVY, DEPARTMENT...;
  ARMY, NAVY, NAVAL, AIR FORCE, MARINE CORPS, NATIONAL GUARD, COAST GUARD, AFB; TRIBE,
  TRIBAL, PUEBLO, RANCHERIA, BAND OF, INDIAN COMMUNITY/RESERVATION, NATION; named federal
  agencies (VETERANS AFFAIRS, POSTAL SERVICE, NASA, ...); a name ending in ADMINISTRATION.
  Never for a name whose last word is a company legal form (INC, CORP, CO, COMPANY, LLC,
  LTD, LP, LLP, PLC...; ``GOV_EXEMPT_FORMS``), so "UNITED STATES STEEL CORP" and
  "PUBLIC SERVICE CO" are not caught. Acronyms (PRASA) are not caught:
  they are single-token names and can reach at most grade C.

Person test (``person_reason``). Only names with no organisation marker word (legal forms
such as INC/CORP/LLC/CO/COMPANY, and business words such as OIL, CHEMICAL, INDUSTRIES,
SERVICES, BANK, ...; ``ORG_MARKERS``) can be persons. Then the first that hits:
  ``title_or_suffix``  a token MR, MRS, MS, MISS, DR, JR, SR, II, III, IV, ESQ
  ``spouse_or_estate`` ET UX, ET VIR, ESTATE OF, TRUSTEE
  ``last_comma_first`` "SMITH, JOHN" or "SMITH, JOHN A." (at most 4 words)
  ``initial``          2-4 words, one of them a single letter, another of 3+ letters
  ``first_name``       2-3 words and the first is a common US first name (``FIRST_NAMES``)
A company named like a person without a legal-form word ("A O SMITH") is skipped too:
that loses a match, never makes a wrong one.

Candidates
----------
Strict pass: entity_name rows (legal, former, trading, as_written; any source) whose
name_norm equals the match key, each resolved to its canonical entity through
``entity_canon`` (a merged SEC duplicate and its GLEIF survivor give one candidate).
Candidates are grouped by family (current top parent, ``families.Ownership``).
Weak pass, only when the strict pass found nothing: (a) loose key: ``normalize.loose_key``
of the match key equals ``loose_key`` of an entity name key, the loose key having 2+
words; (b) trading names: a key from ``normalize.trading_names`` of the name as written
(the part after d/b/a, a/k/a, f/k/a), 2+ words, equals an entity name key exactly.
Spacing pass (rule:v9, ``_spacing_candidates``), only for parties for which the strict and the
weak pass found nothing: the match key with all spaces removed, when it has 8+ characters
(``SPACING_MIN_CHARS``), equals the space-free name key of name rows (any source and kind but
brand aliases) that all resolve to exactly one family ("EI DUPONT DE NEMOURS" / "E I DU PONT DE
NEMOURS", "EXXONMOBIL" / "EXXON MOBIL"). Several families: no candidate. The rows are graded by
the one-family rules below with the least distinctive reading (fewest significant words, then
fewest words) of the party key and of the matched entity keys, so the grade is never better
than either spelling would get; evidence starts "matched ignoring spacing" and names the
variant ("via spacing variant '...'"); outcomes ``<grade>:spacing_one_family``,
``stats["spacing_variants"]`` (parties by one_family / several_families). Only the squashed
keys these parties need are looked up (one pass over entity_name; memory grows with the hits).

Corroboration (per candidate family)
------------------------------------
* address: a facility party of the same record has the same state and city as the HQ of
  any entity of the family (merged duplicates included), or the same 5-digit zip as such
  an HQ. (rule:v6) For sources in ``OWN_ADDRESS_SOURCES`` (LEIE, FastDOL), whose party states
  its own address, the party's own city/state/zip is tested the same way (after facilities;
  ECHO parties carry no address, so ECHO is unchanged). Only US HQs (hq_state a two-letter code) take part. City words are compared in
  upper case with ST/MT/FT read as SAINT/MOUNT/FORT.
* identifier: an identifier in identifiers_json of any party of the record (other than the
  named_in_* flags) equals an entity_identifier (same scheme and value) of the family.
  ECHO gives only FRS ids and no entity carries an FRS id yet, so this cannot fire today.

Distinctive name (``name_profile``)
-----------------------------------
Tokens of the match key. A token is significant when it has 2+ characters, is not all
digits and is not in ``GENERIC`` (a small list of geographic, connective, legal-form and
industry-descriptor words: AMERICAN, NATIONAL, GENERAL, UNITED, OIL, CHEMICAL,
INDUSTRIES, SERVICES, ...). Distinctive = 2+ significant tokens. Government-like names
never get here (skipped above).

Former names
------------
A candidate family is matched "through a former name only" when every matching name row
of the family is name_kind 'former'. Such a match qualifies (at most B) when the record
has an event_date, the name row has at least one date, and the event date is not before
the name's valid_from (within or after the period the name was used); otherwise at most C.

Contradictions (rule:v2)
------------------------
For each matched name row, ``contradiction`` checks, in order (first hit wins):
* ``parenthetical``: the row's name carries a part in parentheses (other than an empty one or
  a bare legal form) whose key is not also in parentheses in the party's name
  ("BP EXPLORATION (CASPIAN SEA) LIMITED" vs "BP EXPLORATION (ALASKA) INC.").
* For a non-US entity only (no entity of its canonical group has a US HQ state or a
  jurisdiction starting with US; ``is_us``):
  ``gleif_other_name_non_us``: the row is a GLEIF name other than the entity's primary
  legal name (other, trading, transliterated or alternative-language rows);
  ``non_us_affiliate``: the party and the row do not agree on legal form, i.e. not both
  end in a form word of the same group (``legal_form``: INC=INCORPORATED, CORP=CORPORATION,
  CO=COMPANY, LLC, LP ... / LTD=LIMITED, PLC, GMBH, AG, SA, BV, NV, KG ...; a non-Latin name
  is its own group). A party with no form word never agrees. So "TOYOTA X CORP" may match
  a foreign "Toyota X Corporation", but "HERMAN MILLER INC." never a UK "Herman Miller
  Limited" and "SOLVAY INTEROX" no non-US entity at all. ECHO parties are US enforcement
  targets, so a non-US entity is only accepted when the party names its exact form.
A candidate entity takes its best row (uncontradicted first, then current over qualifying
former over other former). A contradicted entity cannot be better than C; the evidence
says why. US entities are never contradicted on form (a party "ACME LTD" against a US
"ACME INC" is not tested).

Grades (D = not written)
------------------------
One strict candidate family (best entity and its best row as below):
  C  the entity is contradicted (above)
  B  former-only but qualifying (whether or not corroborated)
  C  former-only, not qualifying
  A  corroborated (address or identifier) and 2+ tokens in the key
  B  not corroborated, current name, distinctive
  B  ``established``: 2+ tokens (all or all-but-one GENERIC), matched through a legal name
     row, and the entity is substantial: its canonical group has a ticker, or its family
     has 5+ entities (``ESTABLISHED_FAMILY_SIZE``). Uniqueness is given: only one family
     carries the key in any name row at all. SEC filing types are not stored, so "annual
     report filer" cannot be tested.
  B  (rule:v3) established single-word name: one token of 2+ characters not on GENERIC
     (3M, BASF), matched through a legal name row, and a ticker in the entity's merged group
  D  the key is a single GENERIC word (``generic_single_word``)
  C  everything else (single-token or generic name)
2-5 strict candidate families: A for the one corroborated family (``_one_corroborated``,
"Company registers" below); else B (0.70) for one family only, and no row for the others
(rule:v3, ``_one_substantial``), when exactly one family is substantial (a ticker in a
candidate's merged group, or 5+ entities; a family contradicted as ``non_us_affiliate`` or
``gleif_other_name_non_us`` does not count), it is not contradicted and matched through a
current name (a single-word key also needs a significant word and a ticker there), and every
other family is set aside for one of these reasons:
  ``duplicate``  a single entity with no ticker, matched through its primary legal name, with no
                 HQ-state conflict with the substantial one (``resolve.hq_compatible``,
                 registered-agent tolerance included), not register-only, and stating no EIN
                 that differs from every EIN of the substantial family;
  ``register``   (rule:v9) a register-only single entity (family of one, no ticker), wherever it
                 is located and through any name row, when the substantial family is not itself
                 register-only, the key has 2+ words with a significant one, or is one
                 significant word (ticker, above), or is 2+ GENERIC words only with a ticker in
                 the substantial family and a legal-name match there ("GENERAL ELECTRIC"); and
                 none of: the register entity is corroborated (address or identifier); it states
                 an EIN none of the substantial family's EINs equals AND its HQ state is unknown
                 or is not the HQ state of any entity of the substantial family (two EINs are two
                 legal entities; an identical name in a state where the big family has no entity
                 is likely another firm, while in the same state an identical name is almost
                 always an affiliate, since a state registry refuses a second identical name);
                 the party states its own address (``OWN_ADDRESS_SOURCES``) in the register
                 entity's HQ state and no entity of the substantial family has its HQ there. A
                 register namesake adds no evidence against the listed company beyond these, so
                 this restores the grade the party had before the registers were added;
  ``foreign``    (rule:v9) a family contradicted as a non-US affiliate or through a GLEIF other
                 name of a non-US entity (it can never be better than C), when the substantial
                 family has a US entity;
  ``retired``    (rule:v9) a single entity, no ticker, matched only through former names that
                 all have a valid_to before the record's event date (the name had passed to the
                 other company by then: Pharmacia's former name MONSANTO CO, Motors Liquidation's
                 GENERAL MOTORS CORP). An undated former name, or a case before its end, blocks.
Evidence: "N candidate families, one substantial (why); " then, for each reason used, "N
same-named single filings treated as duplicates (ids)", "N same-named register entities
elsewhere not taken as the party (ids)", "N non-US namesake families set aside (ids)", "N
families matched only through a former name retired before the case date (ids)";
``stats["one_substantial_set_aside"]`` counts the set-aside families by reason. Otherwise C
for each (best entity per family); D when the key is a single GENERIC word. More than 5: C
only for the corroborated families, when there are 1-5 of them; otherwise D
(``too_many_candidates``).
Weak pass: C for each family when 1-5 families; otherwise D (``too_many_candidates``).

Within one family the entity written is the best candidate: not contradicted first, then
corroborated by its own HQ, then matched through a current (non-former) name, then active
over inactive, then the family top, then the smallest id. One party gives at most one
row per family. ``stats["contradictions"]`` counts the caps by code,
``uncontradicted_member_preferred`` (a family where a contradicted candidate was passed
over for an uncontradicted one) and ``B:established_name``.

Company registers (rule:v7)
---------------------------
Form 5500 sponsors (``dol_form5500``), exempt organisations (``irs_eo_bmf``), FDIC
institutions and holding companies (``fdic_institutions``) and, since rule:v8, CMS hospitals and
nursing homes (``cms_providers``) and FMCSA motor carriers (``fmcsa_census``) are candidates
like any entity (``REGISTER_SOURCES``). A canonical group whose identifiers all come from these
sources is "register-only". They add
many single-entity families, so three rules keep them from making wrong matches and from
turning existing A/B matches into C:
* Same-place namesakes (``_register_duplicates``, strict pass, 2+ families): a register-only
  family of one entity, no ticker, matched through its primary legal name and not
  contradicted, is folded into another candidate family that has an entity with its HQ city and
  state, states no different EIN and does not differ in legal form (kept: not register-only
  first, then FDIC, IRS, 5500, then active, then smaller id). It gets no row; the kept row's
  evidence ends "N same-named register entries at the same HQ treated as duplicates (ids)"
  (``party_outcomes["register_namesakes_folded"]``). Grading then goes on with the families
  left (one left: the one-family rules).
* One corroborated family (``_one_corroborated``, 2-5 families): A (0.85) for the only
  corroborated family when it is not contradicted, matched through a current name, its key
  has 2+ words with a significant one, and every other family is register-only,
  uncorroborated and has a known US HQ (it is somewhere else). No row for the others.
  (rule:v9) When the corroborated family is one register-only entity corroborated by an
  address (a facility of the record or the party's own address at its HQ), the other families
  may also be SEC/GLEIF families, uncorroborated with a known US HQ: the party is at the
  register entity, not at the listed namesake, so the register entity keeps its A. Otherwise
  namesakes from SEC/GLEIF keep the C-for-each rule.
* Contradiction ``register_hq_state_differs``: for a party that states its own address
  (``OWN_ADDRESS_SOURCES``), a register-only family that is not corroborated and whose HQ
  states all differ from the party's state is capped at C (a small firm or nonprofit of the
  same name in another state is likely another one).
* ``_one_substantial`` never treats a register-only entity as a duplicate filing of the
  substantial family, nor a single entity that states an EIN none of the substantial family's
  EINs equals. (rule:v9) It sets register-only namesakes aside under the ``register`` rule above
  instead: before rule:v9 any register namesake elsewhere turned the listed company's B into
  C for each (General Electric, Boeing, UPS, Wells Fargo).
Same-named register entities that did not merge and are not at the same place therefore give
C for each, A for the one corroborated, or B for one substantial listed family under the
``register`` rule; never a silent B for a register entity itself.

Brand aliases (rule:v8)
-----------------------
``wikidata_brands`` adds English Wikidata labels and aliases as 'trading' name rows of SEC
entities (wikidata_brands.py). A trading row is a current name: it is a strict candidate like
a legal row, it is never "primary", and the single-word and ``established`` B rules need a
legal row, so on its own an alias gives at most: C for a single-word alias; B (0.80) for an
alias with 2+ significant words; A only with address or identifier corroboration. Because an
alias is not stated by any register, ``_restrict_aliases`` keeps an alias row only when (1) every
name row of any source carrying the same key, or the same key with spaces removed, resolves to
the alias's own canonical group (unique across the whole entity table, so an alias never adds a
second candidate and never turns another entity's A/B into C) and (2) that group has a ticker. Otherwise the alias rows are
dropped for that key and the other rows are graded as before. Alias rows never take part in
the weak pass (loose key, d/b/a parts). Evidence names them "via Wikidata brand alias";
``stats["brand_aliases"]`` counts kept and dropped keys.

Row values
----------
entity_id = the canonical entity; role 'respondent' (the subject of the record; the schema
has no 'defendant' role); method 'identifier' / 'name_address' when corroborated that way
(identifier wins), else 'name_only'; decided_by 'rule:v9'; evidence = one readable line;
owner_at_event = ``Ownership.top_at(entity, record.event_date)``.
Event predates recorded ownership (rule:v4): an A/B row whose event_date is before
``Ownership.owned_since(entity)`` (the latest valid_from on the chain to the top) gets the
evidence prefix ``PREDATES_TAG`` and is counted in
``stats["ab_event_predates_recorded_ownership"]``. The record still counts on the current
family (OxyChem cases from before Berkshire's 2026 purchase stay on Berkshire, flagged).
confidence: A identifier 0.97, A address 0.90; B 0.80 (0.70 through a former name or one
substantial family among several, 0.75 established name);
C one family 0.40 (+0.10 corroborated); C several strict families 0.60/n (+0.10
corroborated); C weak pass 0.25/n.

Re-runs
-------
Rows of decided_by 'rule:*' are diffed against the new decisions: identical rows (all
columns but decided_at) are kept with their decided_at, others deleted, new ones
inserted. Rows written by anyone else are never touched.
"""
from __future__ import annotations

import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone

from . import families, normalize, resolve

DECIDED_BY = "rule:v9"
# rule:v7: company registers (Form 5500 sponsors, exempt organisations, FDIC institutions).
# rule:v8: CMS hospitals and nursing homes, FMCSA motor carriers; Wikidata brand aliases.
# rule:v9: register namesakes elsewhere no longer hide one substantial family; spacing variants.
REGISTER_SOURCES = frozenset(("dol_form5500", "irs_eo_bmf", "fdic_institutions", "cms_providers", "fmcsa_census"))
# Keep order when same-place register namesakes are folded into another family: FDIC, IRS, 5500,
# CMS, FMCSA.
REGISTER_RANK = {"fdic_institutions": 0, "irs_eo_bmf": 1, "dol_form5500": 2, "cms_providers": 3, "fmcsa_census": 4}
# rule:v8: name rows from these sources are brand aliases (trading names that no register states),
# restricted by ``_restrict_aliases``.
ALIAS_SOURCES = frozenset(("wikidata_brands",))
ALIAS_VIA = "Wikidata brand alias"
# rule:v6: sources whose parties state their own address (one party per record): that address
# corroborates like a facility of the record (leie: HHS-OIG LEIE; violations: FastDOL summaries).
OWN_ADDRESS_SOURCES = ("hhs_oig_leie", "fastdol_cross_agency", "dol_osha", "dol_whd", "sam_exclusions",
                       "msha_assessed", "frb_enforcement", "occ_enforcement",
                       "cms_nursing_penalties", "openfda_enforcement", "hhs_oig_enforcement", "nlrb_cases")
# Roles that name the company a record is about. CPSC recalls name the recalling firm by its
# part in the supply chain.
PARTY_ROLES = ("defendant", "respondent", "manufacturer", "importer", "distributor", "retailer")
_ROLE_SQL = ", ".join(f"'{r}'" for r in PARTY_ROLES)
NAME_ONLY_CAPPED_PREFIXES = ("fastdol_cross_agency:",)
# evidence prefix on A/B rows whose event_date is before the date the chain to the top is
# recorded from (families.Ownership.owned_since): the record counts on the current family
# but the current owner may not have owned the entity at the time.
PREDATES_TAG = "[event predates recorded ownership: chain to top since"
MAX_CANDIDATES = 5
ESTABLISHED_FAMILY_SIZE = 5
ROLE = "respondent"
US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM "
    "NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR VI GU AS MP".split())
FLAG_KEYS = ("named_in_complaint", "named_in_settlement")

GENERIC = frozenset("""
A AN AND OF THE FOR AT BY ON IN TO
AMERICA AMERICAN AMERICAS NATIONAL INTERNATIONAL UNITED GENERAL US USA GLOBAL WORLD FIRST NEW
NORTH SOUTH EAST WEST NORTHERN SOUTHERN EASTERN WESTERN CENTRAL MIDWEST MIDWESTERN NORTHEAST
NORTHWEST SOUTHEAST SOUTHWEST PACIFIC ATLANTIC GULF COAST CONTINENTAL STATE STATES CITY COUNTY
INC INCORPORATED CORP CORPORATION CO COMPANY LLC LC LLP LP LTD LIMITED PLC NA SA AG NV BV GMBH SE
HOLDINGS HOLDING GROUP TRUST PARTNERS PARTNERSHIP ASSOCIATES ASSOCIATION ENTERPRISES INDUSTRIES
INDUSTRIAL SERVICES SERVICE SYSTEMS SOLUTIONS TECHNOLOGIES PRODUCTS MANAGEMENT DEVELOPMENT
PROPERTIES PROPERTY REALTY INVESTMENTS INVESTMENT CAPITAL RESOURCES VENTURES MANUFACTURING
CONSTRUCTION CONTRACTORS CONTRACTING ENGINEERING ENVIRONMENTAL ENERGY OIL GAS PETROLEUM FUEL FUELS
CHEMICAL CHEMICALS ELECTRIC ELECTRICAL POWER WATER STEEL METAL METALS MATERIALS PLASTICS PAPER
FOOD FOODS FARM FARMS DAIRY MOTOR MOTORS AUTO AUTOMOTIVE TRUCKING TRANSPORT TRANSPORTATION
LOGISTICS SUPPLY DISTRIBUTION DISTRIBUTORS HOMES BUILDERS MINING COAL REFINING PLANT WORKS MILL
MILLS LABORATORIES SONS BROTHERS MARINE AIR UTILITIES UTILITY WASTE DISPOSAL RECYCLING SALES
TRADING EQUIPMENT MACHINE MACHINERY TOOL TOOLS PRODUCTION PROCESSING PACKAGING CONCRETE SAND
GRAVEL LUMBER TIMBER CHEMICO PHARMACEUTICALS HEALTH CARE MEDICAL HOSPITAL ONE
""".split())

ORG_MARKERS = (GENERIC - frozenset("A AN AND OF THE FOR AT BY ON IN TO FIRST NEW ONE NORTH SOUTH EAST WEST "
                                   "CITY COUNTY STATE STATES".split())) | normalize.LEGAL_FORMS | frozenset("""
BANK BANCORP FUND FUNDS FOUNDATION UNIVERSITY COLLEGE CHURCH CLUB SCHOOL INSTITUTE CENTER CENTRE
ASSN INTL MFG SVCS LABS ENTERPRISE STATION STORES STORE MARKET RESTAURANT HOTEL MOTEL INN APARTMENTS
CLEANERS CLEANING FARMING RANCH ORCHARDS NURSERY GARDENS ESTATES VILLAGE PARK CORPS PLLC PC PA
REFINERY CHEMICALS CORPORATE COOPERATIVE COOP AUTHORITY DISTRICT SHOP GARAGE PLATING FINISHING
""".split())

FIRST_NAMES = frozenset("""
JAMES JOHN ROBERT MICHAEL WILLIAM DAVID RICHARD JOSEPH THOMAS CHARLES CHRISTOPHER DANIEL MATTHEW
ANTHONY DONALD STEVEN PAUL ANDREW JOSHUA KENNETH KEVIN BRIAN GEORGE TIMOTHY RONALD EDWARD JASON
JEFFREY RYAN JACOB GARY NICHOLAS ERIC JONATHAN STEPHEN LARRY JUSTIN SCOTT BRANDON BENJAMIN SAMUEL
GREGORY FRANK RAYMOND ALEXANDER PATRICK JACK DENNIS JERRY TYLER AARON JOSE HENRY ADAM DOUGLAS PETER
NATHAN ZACHARY KYLE WALTER HAROLD JEREMY ETHAN CARL KEITH ROGER GERALD CHRISTIAN TERRY SEAN ARTHUR
AUSTIN NOAH LAWRENCE JESSE JOE BRYAN BILLY JORDAN ALBERT DYLAN BRUCE WILLIE GABRIEL ALAN JUAN LOUIS
RUSSELL RALPH ROY EUGENE RANDY VINCENT PHILIP BOBBY JOHNNY BRADLEY CARLOS LUIS MARY PATRICIA JENNIFER
LINDA ELIZABETH BARBARA SUSAN JESSICA SARAH KAREN NANCY LISA BETTY MARGARET SANDRA ASHLEY KIMBERLY
EMILY DONNA MICHELLE DOROTHY CAROL AMANDA MELISSA DEBORAH STEPHANIE REBECCA SHARON LAURA CYNTHIA
KATHLEEN AMY SHIRLEY ANGELA HELEN ANNA BRENDA PAMELA NICOLE EMMA SAMANTHA KATHERINE CHRISTINE DEBRA
RACHEL CATHERINE CAROLYN JANET MARIA HEATHER DIANE VIRGINIA JULIE JOYCE VICTORIA KELLY CHRISTINA
LAUREN JOAN EVELYN JUDITH MEGAN CHERYL ANDREA HANNAH MARTHA JACQUELINE FRANCES GLORIA TERESA KATHRYN
SARA JANICE JEAN ALICE MADISON DORIS ABIGAIL JULIA JUDY DIANA BEVERLY DENISE MARILYN AMBER DANIELLE
BRITTANY ROSE THERESA KAYLA NATALIE LORI JIM BOB BILL TOM MIKE DAVE DAN STEVE JEFF TONY RICK DON KEN
RON JAY
""".split())

_PLACEHOLDER = re.compile(r"^(?:UNKNOWN|UNK|NA|N A|NONE|NULL|NOT AVAILABLE|NOT APPLICABLE|TBD|"
                          r"UNKNOWN (?:OWNER|OPERATOR|DEFENDANT|PARTY|RESPONDENT|COMPANY)|OWNER|OPERATOR|"
                          r"OWNER OPERATOR|OWNER AND OPERATOR|RESPONSIBLE PARTY|VARIOUS|ET AL|JOHN DOE|JANE DOE)$")

_GOV_PATTERNS = [
    ("place_of", re.compile(r"\b(?:CITY|TOWN|VILLAGE|COUNTY|BOROUGH|TOWNSHIP|PARISH|STATE|COMMONWEALTH|DISTRICT|"
                            r"PORT|TERRITORY|GOVERNMENT|PROVINCE|REPUBLIC|MUNICIPALITY) OF\b")),
    ("department_of", re.compile(r"\b(?:DEPARTMENT|DEPT|BUREAU|AGENCY|MINISTRY|OFFICE) OF\b")),
    ("public_body_word", re.compile(r"\b(?:AUTHORITY|COMMISSION|COMMISSIONERS|MUNICIPAL|MUNICIPALITY|MUNICIPIO|"
                                    r"AUTORIDAD|GOBIERNO|TOWNSHIP|BOROUGH|GOVERNMENT|GOVT)\b")),
    ("board_of", re.compile(r"\bBOARD OF (?:EDUCATION|SUPERVISORS|TRUSTEES|COMMISSIONERS|PUBLIC|WATER|HEALTH|"
                            r"COUNTY|SELECTMEN|ALDERMEN|REGENTS)\b")),
    ("special_district", re.compile(r"\b(?:SCHOOL|SANITARY|SANITATION|WATER|SEWER|SEWERAGE|UTILITY|UTILITIES|"
                                    r"IRRIGATION|DRAINAGE|FIRE|PARK|PARKS|LEVEE|CONSERVANCY|IMPROVEMENT|"
                                    r"CONSERVATION|HOSPITAL|TRANSIT|WASTEWATER|RECLAMATION|AIRPORT|HARBOR|"
                                    r"COLLEGE|SPECIAL|PUBLIC UTILITY|FLOOD CONTROL|SERVICE) DISTRICT\b")),
    ("county_city_tail", re.compile(r"\b(?:COUNTY|CITY|PARISH)$")),
    ("public_works", re.compile(r"\bPUBLIC (?:SCHOOLS|WORKS)\b")),
    ("united_states", re.compile(r"^(?:THE )?UNITED STATES(?: OF AMERICA)?$|\bUNITED STATES (?:OF AMERICA|GOVERNMENT|"
                                 r"DEPARTMENT|DEPT|ARMY|NAVY|AIR FORCE|MARINE|COAST GUARD|POSTAL|FOREST|FISH|BUREAU)\b")),
    ("us_federal", re.compile(r"^U ?S ?A? (?:ARMY|NAVY|AIR FORCE|DEPARTMENT|DEPT|POSTAL|FOREST|FISH|BUREAU|GENERAL "
                              r"SERVICES|VETERANS|COAST GUARD|ENVIRONMENTAL|DOE|DOD|EPA|GOVERNMENT)\b")),
    ("military", re.compile(r"\b(?:ARMY|NAVY|NAVAL|AIR FORCE|MARINE CORPS|NATIONAL GUARD|COAST GUARD|AFB)\b")),
    ("tribal", re.compile(r"\b(?:TRIBE|TRIBES|TRIBAL|PUEBLO|RANCHERIA|BAND OF|INDIAN COMMUNITY|"
                          r"INDIAN RESERVATION|NATION)\b")),
    ("federal_agency", re.compile(r"\b(?:VETERANS AFFAIRS|VETERANS ADMINISTRATION|POSTAL SERVICE|FOREST SERVICE|"
                                  r"NATIONAL PARK SERVICE|ENVIRONMENTAL PROTECTION AGENCY|GENERAL SERVICES "
                                  r"ADMINISTRATION|NASA|NATIONAL AERONAUTICS|TENNESSEE VALLEY AUTHORITY|"
                                  r"BUREAU OF RECLAMATION)\b")),
    ("administration_tail", re.compile(r"\bADMINISTRATION$")),
]
# A name ending in one of these legal forms is never treated as a government body
# ("UNITED STATES STEEL CORP", "AUTHORITY BRANDS LLC").
GOV_EXEMPT_FORMS = frozenset("INC INCORPORATED CORP CORPORATION CO COMPANY LLC LC LLP LP LTD LIMITED PLC LLLP PLLC".split())
_PERSON_TITLES = frozenset("MR MRS MS MISS DR JR SR II III IV ESQ".split())
_SPOUSE = re.compile(r"\b(?:ET UX|ET VIR|ESTATE OF|TRUSTEE|TRUSTEES)\b")
_LAST_FIRST = re.compile(r"^[A-Z'\-]+ ?, ?[A-Z'\-]+(?: [A-Z'\-]+)?(?: [A-Z]\.?)?$")
_ET_AL = re.compile(r",?\s*\bET\.?\s*AL\.?\s*$", re.I)
_WORD = re.compile(r"[A-Z0-9]+")
_CITY_ABBR = {"ST": "SAINT", "STE": "SAINTE", "MT": "MOUNT", "FT": "FORT", "PT": "PORT"}


def _upper(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).upper()


def _plain(name: str) -> str:
    """Upper-case ASCII words separated by single spaces (punctuation read as space)."""
    return " ".join(_WORD.findall(_upper(name).replace("'", "")))


def government_reason(name: str) -> str | None:
    plain = _plain(name)
    if plain.rsplit(" ", 1)[-1] in GOV_EXEMPT_FORMS:
        return None
    for label, pattern in _GOV_PATTERNS:
        if pattern.search(plain):
            return label
    return None


def person_reason(name: str) -> str | None:
    upper = normalize._DBA.sub("", _upper(name)).strip()   # the part before d/b/a, a/k/a ...
    words = _WORD.findall(upper.replace("'", ""))
    if not words or any(w in ORG_MARKERS for w in words) or "&" in upper:
        return None
    if any(w in _PERSON_TITLES for w in words):
        return "title_or_suffix"
    if _SPOUSE.search(" ".join(words)):
        return "spouse_or_estate"
    if "," in upper and len(words) <= 4 and _LAST_FIRST.match(re.sub(r"\s+", " ", upper)):
        return "last_comma_first"
    alpha = [w for w in words if w.isalpha()]
    if 2 <= len(words) <= 4 and len(alpha) == len(words):
        if any(len(w) == 1 for w in words) and any(len(w) >= 3 for w in words):
            return "initial"
        if len(words) <= 3 and words[0] in FIRST_NAMES:
            return "first_name"
    return None


# Legal-form words, by group. A party and an entity "agree on form" when the last form word
# of each name falls in the same group (INC = INCORPORATED, LTD = LIMITED, ...).
US_FORMS = {"INC": "inc", "INCORPORATED": "inc", "CORP": "corp", "CORPORATION": "corp", "CO": "co",
            "COMPANY": "co", "LLC": "llc", "LC": "llc", "LP": "lp", "LLP": "llp", "LLLP": "lllp", "PLLC": "pllc",
            "PC": "pc", "NA": "na"}
FOREIGN_FORMS = {"LIMITED": "ltd", "LTD": "ltd", "PLC": "plc", "GMBH": "gmbh", "AG": "ag", "SA": "sa", "SAS": "sa",
                 "SAU": "sa", "SAB": "sa", "SARL": "sarl", "SRL": "srl", "SPA": "spa", "BV": "bv", "NV": "nv",
                 "SE": "se", "KG": "kg", "KGAA": "kg", "AB": "ab", "ASA": "as", "OY": "oy", "OYJ": "oy", "KK": "kk",
                 "PTY": "pty", "PTE": "pte", "BHD": "bhd", "ULC": "ulc", "CV": "cv", "SL": "sl", "LTDA": "ltda",
                 "SPRL": "sprl", "BVBA": "bvba", "APS": "aps", "SRO": "sro", "KFT": "kft", "ZRT": "zrt", "PJSC": "jsc",
                 "OJSC": "jsc", "JSC": "jsc", "OOO": "ooo", "SAPI": "sa", "EIRL": "eirl", "LDA": "lda", "SCA": "sca"}
_FORM_PASS = frozenset({"HOLDINGS", "HOLDING", "GROUP", "TRUST", "AND", "DE", "THE"})


def legal_form(name: str) -> tuple[str, str] | None:
    """('us'|'foreign', group) from the last legal-form word at the end of the name (parts in
    parentheses and after d/b/a ignored); ('foreign', 'script') for a name written in a
    non-Latin script; None when the name ends in no form word."""
    if non_latin(name):
        return ("foreign", "script")
    for token in reversed(normalize._tokens(name)):
        if token in FOREIGN_FORMS:
            return ("foreign", FOREIGN_FORMS[token])
        if token in US_FORMS:
            return ("us", US_FORMS[token])
        if token not in _FORM_PASS:
            return None
    return None


def non_latin(name: str) -> bool:
    """True when the name has letters that are not Latin even after removing accents."""
    text = unicodedata.normalize("NFKD", name or "")
    return any(ch.isalpha() and ord(ch) > 0x24F and not unicodedata.combining(ch) for ch in text)


def parentheticals(name: str) -> set[str]:
    """Name keys of the parts in parentheses, ignoring empty ones and bare legal forms."""
    out = set()
    for inner in re.findall(r"\(([^)]*)\)", name or ""):
        key = normalize.name_key(inner)
        if key and not all(t in normalize.LEGAL_FORMS or t in US_FORMS or t in FOREIGN_FORMS for t in key.split()):
            out.add(key)
    return out


def is_us(hq_state: str | None, jurisdiction: str | None) -> bool:
    return (hq_state or "").upper() in US_STATES or (jurisdiction or "").upper().startswith("US")


def contradiction(party_parens: set[str], party_form, row_name: str, row_kind: str, row_source: str,
                  row_primary: bool, entity_us: bool) -> tuple[str, str] | None:
    """(code, text) when the matched name row contradicts the party, else None. See module doc."""
    extra = parentheticals(row_name) - party_parens
    if extra:
        return ("parenthetical", f"entity name carries the qualifier '({sorted(extra)[0]})' that the party name lacks")
    if entity_us:
        return None
    if row_source == "gleif_lei" and not (row_kind == "legal" and row_primary):
        return ("gleif_other_name_non_us", "matched through a GLEIF other/transliterated name of a non-US entity")
    entity_form = legal_form(row_name)
    # A US-style form (INC, CORP, LLC ...) shared with a non-US entity is not enough: the US
    # company of the same name is the likelier party (S.C. Johnson & Son, Inc. vs its Makati
    # affiliate of the same name). Only a shared foreign form is accepted.
    if party_form and entity_form and party_form[1] == entity_form[1] and party_form[0] == "foreign":
        return None
    return ("non_us_affiliate", "name matches a non-US affiliate (entity form "
            f"{entity_form[1] if entity_form else 'none'}, party form {party_form[1] if party_form else 'none'})")


def form_differs(party_name: str, entity_name: str) -> bool:
    a, b = legal_form(party_name), legal_form(entity_name)
    return bool(a and b and a[1] != b[1])


def _row_key(row: tuple) -> tuple:
    """Sort key for candidate name rows: None sorts first, never compared with a string."""
    return tuple((x is not None, x) if not isinstance(x, (int, float)) else (True, x) for x in row)


def _ticker_in(f: dict, tickers: dict) -> str | None:
    return next((tickers[e] for e in sorted(f["cands"]) if e in tickers), None)


def _substance(f: dict, top: str, tickers: dict, family_size) -> str | None:
    t = _ticker_in(f, tickers)
    if t:
        return f"ticker {t}"
    if family_size.get(top, 1) >= ESTABLISHED_FAMILY_SIZE:
        return f"family of {family_size[top]} entities"
    return None


FOREIGN_CONTRA = ("non_us_affiliate", "gleif_other_name_non_us")


def _family_states(fam_loc: dict, top: str) -> set:
    """US HQ states of every entity of a family (merged duplicates included)."""
    return {k[2:4] for k in fam_loc.get(top, {}) if k.startswith("c:")}


def _one_substantial(fams, tokens, significant, tickers, family_size, group_hq, eins=None, register_only=None,
                     fam_loc=None, event_date=None, party_state=None, group_us=None):
    """(substantial top, {other top: why}) when exactly one candidate family is substantial (a
    ticker in a candidate's merged group, or 5+ entities) and every other family is set aside
    for one of these reasons (see the module doc, "Several families, one substantial"):
    ``duplicate``  a same-named single filing of it: a single-entity family, no ticker, matched
                   through its primary legal name, no HQ-state conflict with the substantial one
                   (registered-agent tolerance allowed), not register-only, and no EIN that
                   differs from every EIN of the substantial family;
    ``register``   (rule:v9) a register-only single entity (no SEC/GLEIF entity), wherever it is
                   located, unless it is corroborated, or it states an EIN none of the
                   substantial family's EINs equals while its HQ state is unknown or not an HQ
                   state of the substantial family, or the party's own address is in its HQ
                   state and in no HQ state of the substantial family; the key must have 2+
                   words with a significant one, or be a single significant word with a ticker,
                   or (2+ GENERIC words only) have a ticker in the substantial family and be
                   matched there through a legal name row;
    ``foreign``    (rule:v9) a family contradicted as a non-US affiliate or through a GLEIF other
                   name of a non-US entity, when the substantial family is US;
    ``retired``    (rule:v9) a single entity, no ticker, matched only through former names that
                   all ended (valid_to) before the record's event date.
    Contradicted families of the ``foreign`` kind are not counted as substantial."""
    eins = eins or {}
    fam_loc = fam_loc or {}
    group_us = group_us or {}

    def foreign(t):
        c = fams[t]["contra"]
        return bool(c) and c[0] in FOREIGN_CONTRA

    subs = [t for t, f in fams.items() if _substance(f, t, tickers, family_size) and not foreign(t)]
    if len(subs) != 1:
        return None
    top = subs[0]
    f = fams[top]
    if f["contra"] or f["basis"] != "current":
        return None
    if len(tokens) == 1 and not (significant and _ticker_in(f, tickers)):
        return None
    is_reg = register_only or (lambda c: False)
    dom_register = all(is_reg(c) for c in f["cands"])
    dom_us = any(group_us.get(c, False) for c in f["cands"])
    dom_eins = set().union(*(eins.get(c, set()) for c in f["cands"]))
    dom_states = _family_states(fam_loc, top)
    dom_row = f["cands"][f["best"]]["row"]
    key_ok = (len(tokens) >= 2 and bool(significant)) or (len(tokens) == 1 and bool(significant)) or (
        len(tokens) >= 2 and _ticker_in(f, tickers) is not None and dom_row[2] == "legal")
    out: dict[str, str] = {}
    for t in sorted(x for x in fams if x != top):
        o = fams[t]
        best = o["best"]
        row = o["cands"][best]["row"]
        single = family_size.get(t, 1) == 1 and len(o["cands"]) == 1 and not _ticker_in(o, tickers)
        if foreign(t) and dom_us:
            out[t] = "foreign"
            continue
        if single and all(is_reg(c) for c in o["cands"]):
            if dom_register or not key_ok or o["corroborated"]:
                return None
            states = {hq for hq, _j in group_hq.get(best, ()) if hq}
            if _ein_conflict(eins.get(best, set()), dom_eins) and (not states or not states & dom_states):
                return None
            if party_state and party_state in states and party_state not in dom_states:
                return None
            out[t] = "register"
            continue
        if single and event_date and o["basis"] != "current" and all(
                r[2] == "former" and r[5] and r[5] < event_date for c in o["cands"].values() for r in c["rows"]):
            out[t] = "retired"
            continue
        if not single or not row[10]:
            return None
        if not any(resolve.hq_compatible(a[0], b[0], a[1], b[1])
                   for a in group_hq.get(best, [(None, None)]) for b in group_hq.get(f["best"], [(None, None)])):
            return None
        if _ein_conflict(eins.get(best, set()), dom_eins):
            return None
        if is_reg(best):
            return None
        out[t] = "duplicate"
    return top, out


def _ein_conflict(a: set, b: set) -> bool:
    """Both sides state EINs and none is shared: two different legal entities."""
    return bool(a and b and not (a & b))


def _one_corroborated(fams, tokens, significant, fam_loc, register_only) -> str | None:
    """(rule:v7) The top of the one corroborated family among 2-5, when it is not contradicted,
    matched through a current name, its key has 2+ words with a significant one, and every other
    family is uncorroborated with a known US HQ (so it is located elsewhere) and is a
    register-only family (Form 5500 / IRS / FDIC / CMS / FMCSA entities only). (rule:v9) When the
    corroborated family is itself one register-only entity corroborated by an address, the other
    families may also be SEC/GLEIF families (uncorroborated, located elsewhere): the party is at
    the register entity's HQ, not at the listed namesake's. Otherwise namesakes from SEC or GLEIF
    keep the earlier rule (C for each)."""
    hits = [t for t, f in fams.items() if f["corroborated"]]
    if len(hits) != 1:
        return None
    top = hits[0]
    f = fams[top]
    if f["contra"] or f["basis"] != "current" or len(tokens) < 2 or not significant:
        return None
    reg_winner = len(f["cands"]) == 1 and all(register_only(c) for c in f["cands"]) and bool(f["loc"])
    for t, o in fams.items():
        if t == top:
            continue
        if not fam_loc.get(t):
            return None
        if not reg_winner and not all(register_only(c) for c in o["cands"]):
            return None
    return top


def _register_duplicates(fams, register_only, group_src, tickers, eins, ent_loc, fam_loc, ent) -> dict:
    """(rule:v7) Same-place register namesakes. A family is folded into another candidate family
    (no row of its own; returned as {top: entity id}) when it is one register-only entity (Form
    5500, IRS or FDIC, nothing from SEC/GLEIF), without a ticker, matched through its primary
    legal name and not contradicted, and the other family has an entity whose HQ is in the same
    city and state, does not state a different EIN (``_ein_conflict``) and does not differ in
    legal form. The family kept is the one ranked first: not register-only, then FDIC, IRS,
    5500, then active, then smaller top id. So a bank that appears in FDIC and in the 5500
    sponsors, or a GLEIF company that also sponsors a plan at its HQ, gives one candidate."""
    def rank(t):
        f = fams[t]
        reg = all(register_only(c) for c in f["cands"])
        src = min((REGISTER_RANK.get(x, 9) for c in f["cands"] for x in group_src.get(c, ())), default=9)
        return (reg, src if reg else 0, ent.get(f["best"], {}).get("status") != "active", t)

    order = sorted(fams, key=rank)
    dropped: dict[str, str] = {}
    for t in reversed(order):
        f = fams[t]
        if len(f["cands"]) != 1 or f["contra"] or not all(register_only(c) for c in f["cands"]):
            continue
        canon = f["best"]
        row = f["cands"][canon]["row"]
        if canon in tickers or not row[10]:
            continue
        cities = {k for k in ent_loc.get(canon, ()) if k.startswith("c:")}
        if not cities:
            continue
        for x in order:
            if x == t or x in dropped:
                continue
            if rank(x) > rank(t):
                break
            g = fams[x]
            if not cities & set(fam_loc.get(x, {})):
                continue
            if _ein_conflict(eins.get(canon, set()), set().union(*(eins.get(c, set()) for c in g["cands"]))):
                continue
            if form_differs(row[3], g["cands"][g["best"]]["row"][3]):
                continue
            dropped[t] = canon
            break
    if len(dropped) == len(fams):
        dropped.pop(order[0], None)
    return dropped


def _restrict_aliases(con, strict: dict) -> dict:
    """(rule:v8) Drop brand-alias rows (``ALIAS_SOURCES``) from the strict candidates, in place,
    unless the alias is unique across the whole entity table and its entity is listed: every
    name row of any source and kind whose key equals the alias key, or equals it once spaces are
    removed ("E I DU PONT DE NEMOURS" / "E I DUPONT DE NEMOURS"), resolves to the alias's own
    canonical group, and that group has a ticker. Returns counts by outcome."""
    out: Counter = Counter()
    keyed = [k for k, rows in strict.items() if any(r[7] in ALIAS_SOURCES for r in rows)]
    if not keyed:
        return {}
    canons = sorted({r[0] for k in keyed for r in strict[k] if r[7] in ALIAS_SOURCES})
    con.execute("DROP TABLE IF EXISTS temp.ma")
    con.execute("CREATE TEMP TABLE ma (entity_id TEXT PRIMARY KEY)")
    con.executemany("INSERT INTO temp.ma VALUES (?)", ((c,) for c in canons))
    listed = {r[0] for r in con.execute("""
        SELECT DISTINCT coalesce(c.canon_id, i.entity_id) FROM entity_identifier i
        LEFT JOIN temp.canon c ON c.entity_id = i.entity_id
        WHERE i.scheme = 'ticker' AND coalesce(c.canon_id, i.entity_id) IN (SELECT entity_id FROM temp.ma)""")}
    con.execute("DROP TABLE temp.ma")
    con.execute("DROP TABLE IF EXISTS temp.mak")
    con.execute("CREATE TEMP TABLE mak (ck TEXT PRIMARY KEY)")
    con.executemany("INSERT OR IGNORE INTO temp.mak VALUES (?)", ((k.replace(" ", ""),) for k in keyed))
    groups: dict[str, set] = defaultdict(set)
    for ck, canon in con.execute("""
            SELECT replace(n.name_norm, ' ', ''), coalesce(c.canon_id, n.entity_id) FROM entity_name n
            LEFT JOIN temp.canon c ON c.entity_id = n.entity_id
            WHERE replace(n.name_norm, ' ', '') IN (SELECT ck FROM temp.mak)"""):
        groups[ck].add(canon)
    con.execute("DROP TABLE temp.mak")
    for key in keyed:
        rows = strict[key]
        alias_groups = {r[0] for r in rows if r[7] in ALIAS_SOURCES}
        if len(groups[key.replace(" ", "")] | {r[0] for r in rows}) > 1:
            why = "dropped:key_on_another_entity"
        elif not alias_groups <= listed:
            why = "dropped:no_ticker"
        else:
            out["kept"] += 1
            continue
        out[why] += 1
        kept = [r for r in rows if r[7] not in ALIAS_SOURCES]
        if kept:
            strict[key] = kept
        else:
            del strict[key]
    return dict(sorted(out.items()))


SPACING_MIN_CHARS = 8


def _spacing_candidates(con, own, parties) -> tuple[dict, dict]:
    """(rule:v9) Candidate rows for party keys that found nothing, through the key with spaces
    removed ("EI DUPONT DE NEMOURS" / "E I DU PONT DE NEMOURS", "EXXONMOBIL" / "EXXON MOBIL"): a
    squashed key of 8+ characters that equals the squashed name key of name rows (brand aliases
    excluded) resolving to exactly one family. Only the squashed keys these parties need are
    looked up (one pass over entity_name; memory grows with the hits only). Returns
    ({party key: rows}, counts)."""
    need: dict[str, set] = defaultdict(set)
    for p in parties:
        sq = p[3].replace(" ", "")
        if len(sq) >= SPACING_MIN_CHARS:
            need[sq].add(p[3])
    out: dict[str, list] = {}
    counts: Counter = Counter()
    if not need:
        return out, {}
    con.execute("DROP TABLE IF EXISTS temp.msq")
    con.execute("CREATE TEMP TABLE msq (ck TEXT PRIMARY KEY)")
    con.executemany("INSERT INTO temp.msq VALUES (?)", ((k,) for k in need))
    found: dict[str, list] = defaultdict(list)
    for ck, canon, raw, kind, vf, vt, nm, norm, src, primary in con.execute("""
            SELECT replace(n.name_norm, ' ', ''), coalesce(c.canon_id, n.entity_id), n.entity_id, n.name_kind,
                   n.valid_from, n.valid_to, n.name, n.name_norm, n.source_id, n.name_norm = e.name_norm
            FROM entity_name n JOIN entity e ON e.entity_id = n.entity_id
            LEFT JOIN temp.canon c ON c.entity_id = n.entity_id
            WHERE replace(n.name_norm, ' ', '') IN (SELECT ck FROM temp.msq)"""):
        if src in ALIAS_SOURCES:
            continue
        found[ck].append((canon, raw, kind, vf, vt, nm, f"spacing variant '{norm}'", src, bool(primary)))
    con.execute("DROP TABLE temp.msq")
    for ck, rows in found.items():
        if len({own.top(r[0]) for r in rows}) != 1:
            counts["several_families"] += len(need[ck])
            continue
        for key in need[ck]:
            out[key] = rows
            counts["one_family"] += 1
    return out, dict(sorted(counts.items()))


def match_key(name: str) -> str:
    return normalize.name_key(_ET_AL.sub("", name or ""))


def name_profile(key: str) -> tuple[list[str], list[str]]:
    tokens = key.split()
    significant = [t for t in tokens if len(t) >= 2 and not t.isdigit() and t not in GENERIC]
    return tokens, significant


def skip_reason(name: str, key: str) -> str | None:
    if not key:
        return "empty_key"
    if _PLACEHOLDER.match(key) or len(key) < 2:
        return "placeholder"
    if government_reason(name):
        return "government"
    if person_reason(name):
        return "person"
    return None


def _zip5(value: str | None) -> str | None:
    value = (value or "").strip()
    return value[:5] if len(value) >= 5 and value[:5].isdigit() else None


def _city(value: str | None) -> str | None:
    words = [_CITY_ABBR.get(w, w) for w in _WORD.findall(_upper(value or ""))]
    return " ".join(words) or None


def _loc_keys(state, city, postal) -> list[str]:
    """'c:OH|AKRON' and 'z:44301' for a US address (interned: there are many repeats)."""
    out = []
    state = (state or "").strip().upper()
    if state not in US_STATES:
        return out
    c = _city(city)
    if c:
        out.append(sys.intern(f"c:{state}|{c}"))
    z = _zip5(postal)
    if z:
        out.append(sys.intern(f"z:{z}"))
    return out


def _former_ok(event_date, valid_from, valid_to) -> bool:
    if not event_date or not (valid_from or valid_to):
        return False
    return valid_from is None or event_date >= valid_from


def _ensure_schema(con) -> None:
    cols = {r[1] for r in con.execute("PRAGMA table_info(record_match)")}
    if "evidence" not in cols:
        con.execute("ALTER TABLE record_match ADD COLUMN evidence TEXT")


def _short(text: str | None, n: int = 70) -> str:
    text = text or ""
    return text if len(text) <= n else text[: n - 1] + "…"


def run(con, own: families.Ownership | None = None) -> dict:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _ensure_schema(con)
    if own is None:
        own = families.prepare(con)
    skipped: Counter = Counter()
    skip_detail: Counter = Counter()
    outcome: Counter = Counter()
    stats: dict = {}

    manual = {(r[0], r[1]) for r in con.execute(
        "SELECT DISTINCT record_id, party_seq FROM record_match WHERE decided_by NOT LIKE 'rule:%'")}

    # ---- parties
    parties = []          # (record_id, seq, name, key, event_date)
    name_cache: dict[str, tuple] = {}
    considered = 0
    for record_id, seq, name, event_date, withdrawn in con.execute(f"""
            SELECT p.record_id, p.party_seq, p.name_as_written, r.event_date, r.withdrawn_at
            FROM record_party p JOIN record r ON r.record_id = p.record_id
            WHERE p.role IN ({_ROLE_SQL}) ORDER BY p.record_id, p.party_seq"""):
        considered += 1
        if withdrawn:
            skipped["record_withdrawn"] += 1
            continue
        if (record_id, seq) in manual:
            skipped["manual_decision"] += 1
            continue
        cached = name_cache.get(name)
        if cached is None:
            key = match_key(name)
            reason = skip_reason(name, key)
            detail = None
            if reason == "government":
                detail = government_reason(name)
            elif reason == "person":
                detail = person_reason(name)
            cached = name_cache[name] = (key, reason, detail)
        key, reason, detail = cached
        if reason:
            skipped[reason] += 1
            if detail:
                skip_detail[f"{reason}:{detail}"] += 1
            continue
        parties.append((record_id, seq, name, key, event_date))
    stats["parties_considered"] = considered

    # ---- strict candidates, per key
    con.execute("DROP TABLE IF EXISTS temp.mk")
    con.execute("CREATE TEMP TABLE mk (key TEXT PRIMARY KEY)")
    con.executemany("INSERT OR IGNORE INTO temp.mk VALUES (?)", ((p[3],) for p in parties))
    strict: dict[str, list[tuple]] = defaultdict(list)
    for key, canon, raw, kind, vf, vt, nm, src, primary in con.execute("""
            SELECT k.key, coalesce(c.canon_id, n.entity_id), n.entity_id, n.name_kind, n.valid_from, n.valid_to, n.name,
                   n.source_id, n.name_norm = e.name_norm
            FROM temp.mk k JOIN entity_name n ON n.name_norm = k.key JOIN entity e ON e.entity_id = n.entity_id
            LEFT JOIN temp.canon c ON c.entity_id = n.entity_id"""):
        strict[key].append((canon, raw, kind, vf, vt, nm, ALIAS_VIA if src in ALIAS_SOURCES else "strict", src,
                            bool(primary)))
    alias_stats = _restrict_aliases(con, strict)

    # ---- weak candidates, per party name, only when the strict pass found nothing
    weak: dict[str, list[tuple]] = {}
    loose_cache: dict[str, list[tuple]] = {}
    for name in sorted({p[2] for p in parties if p[3] not in strict}):
        key = name_cache[name][0]
        rows: list[tuple] = []
        lk = normalize.loose_key(key)
        if len(lk.split()) >= 2:
            if lk not in loose_cache:
                found = []
                for canon, raw, kind, vf, vt, nm, norm, src, primary in con.execute("""
                        SELECT coalesce(c.canon_id, n.entity_id), n.entity_id, n.name_kind, n.valid_from, n.valid_to,
                               n.name, n.name_norm, n.source_id, n.name_norm = e.name_norm
                        FROM entity_name n JOIN entity e ON e.entity_id = n.entity_id
                        LEFT JOIN temp.canon c ON c.entity_id = n.entity_id
                        WHERE n.name_norm = ? OR (n.name_norm >= ? AND n.name_norm < ?)""",
                        (lk, lk + " ", lk + "!")):
                    if src in ALIAS_SOURCES:      # rule:v8: brand aliases only ever match exactly
                        continue
                    if norm != key and normalize.loose_key(norm) == lk:
                        found.append((canon, raw, kind, vf, vt, nm, f"loose key '{lk}'", src, bool(primary)))
                loose_cache[lk] = found
            rows.extend(loose_cache[lk])
        for tk in normalize.trading_names(name):
            if len(tk.split()) < 2 or tk == key:
                continue
            for canon, raw, kind, vf, vt, nm, src, primary in con.execute("""
                    SELECT coalesce(c.canon_id, n.entity_id), n.entity_id, n.name_kind, n.valid_from, n.valid_to, n.name,
                           n.source_id, n.name_norm = e.name_norm
                    FROM entity_name n JOIN entity e ON e.entity_id = n.entity_id
                    LEFT JOIN temp.canon c ON c.entity_id = n.entity_id WHERE n.name_norm = ?""", (tk,)):
                if src not in ALIAS_SOURCES:
                    rows.append((canon, raw, kind, vf, vt, nm, f"trading name '{tk}'", src, bool(primary)))
        if rows:
            weak[name] = rows

    # ---- rule:v9 spacing variants, only for parties with no strict or weak candidate
    spaced, spacing_stats = _spacing_candidates(con, own, [p for p in parties if p[3] not in strict and
                                                           p[2] not in weak])

    # ---- canonical entity facts
    canon_ids = ({r[0] for rows in strict.values() for r in rows} | {r[0] for rows in weak.values() for r in rows}
                 | {r[0] for rows in spaced.values() for r in rows})
    con.execute("DROP TABLE IF EXISTS temp.mc")
    con.execute("CREATE TEMP TABLE mc (entity_id TEXT PRIMARY KEY)")
    con.executemany("INSERT INTO temp.mc VALUES (?)", ((c,) for c in canon_ids))
    ent = {r[0]: {"name": r[1], "status": r[2], "kind": r[3]} for r in con.execute(
        "SELECT e.entity_id, e.legal_name, e.status, e.entity_kind FROM entity e JOIN temp.mc USING (entity_id)")}
    cand_tops = {own.top(c) for c in canon_ids}
    # US-ness and tickers of each candidate's canonical group (the survivor and its merged duplicates)
    group_us: dict[str, bool] = {}
    group_hq: dict[str, list[tuple]] = defaultdict(list)    # canon -> [(hq_state, jurisdiction)] of the group
    for canon, hq_state, jurisdiction in con.execute("""
            SELECT m.entity_id, e.hq_state, e.jurisdiction FROM temp.mc m JOIN entity e ON e.entity_id = m.entity_id
            UNION ALL
            SELECT c.canon_id, e.hq_state, e.jurisdiction FROM temp.canon c JOIN temp.mc m ON m.entity_id = c.canon_id
            JOIN entity e ON e.entity_id = c.entity_id"""):
        group_us[canon] = group_us.get(canon, False) or is_us(hq_state, jurisdiction)
        group_hq[canon].append((hq_state, jurisdiction))
    tickers: dict[str, str] = {}
    for canon, value in con.execute("""
            SELECT coalesce(c.canon_id, i.entity_id), min(i.value) FROM entity_identifier i
            LEFT JOIN temp.canon c ON c.entity_id = i.entity_id
            WHERE i.scheme = 'ticker' AND coalesce(c.canon_id, i.entity_id) IN (SELECT entity_id FROM temp.mc)
            GROUP BY 1"""):
        tickers[canon] = value
    family_size = Counter(t for t, _ in own.tops.values())
    # rule:v7: EINs and identifier sources of each candidate's canonical group
    eins: dict[str, set] = defaultdict(set)
    group_src: dict[str, set] = defaultdict(set)
    for canon, scheme, value, src in con.execute("""
            SELECT m.entity_id, i.scheme, i.value, i.source_id FROM temp.mc m
            JOIN entity_identifier i ON i.entity_id = m.entity_id
            UNION ALL
            SELECT c.canon_id, i.scheme, i.value, i.source_id FROM temp.canon c
            JOIN temp.mc m ON m.entity_id = c.canon_id JOIN entity_identifier i ON i.entity_id = c.entity_id"""):
        group_src[canon].add(src)
        if scheme == "ein":
            eins[canon].add(value)

    def register_only(canon: str) -> bool:
        src = group_src.get(canon)
        return bool(src) and src <= REGISTER_SOURCES

    # ---- locations of every entity in a candidate family (merged duplicates included)
    fam_loc: dict[str, dict] = defaultdict(dict)     # top -> loc key -> entity id (first by id)
    ent_loc: dict[str, set] = defaultdict(set)       # canon -> loc keys
    for eid, canon, city, state, postal in con.execute("""
            SELECT e.entity_id, coalesce(c.canon_id, e.entity_id), e.hq_city, e.hq_state, e.hq_postal
            FROM entity e LEFT JOIN temp.canon c ON c.entity_id = e.entity_id
            WHERE e.hq_state IS NOT NULL AND length(e.hq_state) = 2 ORDER BY e.entity_id"""):
        top = own.top(canon)
        if top not in cand_tops:
            continue
        for lk in _loc_keys(state, city, postal):
            fam_loc[top].setdefault(lk, eid)
            ent_loc[canon].add(lk)

    def hq_text(eid: str) -> str:
        legal, city, state, postal = con.execute(
            "SELECT legal_name, hq_city, hq_state, hq_postal FROM entity WHERE entity_id = ?", (eid,)).fetchone()
        return f"HQ of {_short(legal, 60)} [{eid}] {city or ''}, {state} {postal or ''}".rstrip()

    # ---- facility locations and stated identifiers, per record with candidates
    need_records = {p[0] for p in parties if p[3] in strict or p[2] in weak or p[3] in spaced}
    con.execute("DROP TABLE IF EXISTS temp.mr")
    con.execute("CREATE TEMP TABLE mr (record_id TEXT PRIMARY KEY)")
    con.executemany("INSERT INTO temp.mr VALUES (?)", ((r,) for r in need_records))
    fac_loc: dict[str, list] = defaultdict(list)
    for rid, fname, city, state, postal in con.execute("""
            SELECT p.record_id, p.name_as_written, p.addr_city, p.addr_state, p.addr_postal
            FROM record_party p JOIN temp.mr USING (record_id) WHERE p.role = 'facility'
            ORDER BY p.record_id, p.party_seq"""):
        for lk in _loc_keys(state, city, postal):
            fac_loc[rid].append((lk, f"facility '{_short(fname, 50)}' at {city or ''}, {state} {postal or ''}".rstrip()))
    # rule:v6: sources whose parties carry their own address corroborate with it (after any facility)
    own_state: dict[str, str] = {}
    for rid, city, state, postal in con.execute(f"""
            SELECT p.record_id, p.addr_city, p.addr_state, p.addr_postal
            FROM record_party p JOIN temp.mr USING (record_id) JOIN record r ON r.record_id = p.record_id
            WHERE p.role IN ({_ROLE_SQL})
              AND r.source_id IN ({','.join('?' * len(OWN_ADDRESS_SOURCES))})
            ORDER BY p.record_id, p.party_seq""", OWN_ADDRESS_SOURCES):
        for lk in _loc_keys(state, city, postal):
            fac_loc[rid].append((lk, f"party's own address {city or ''}, {state} {postal or ''}".rstrip()))
        st = (state or "").strip().upper()
        if st in US_STATES:
            own_state.setdefault(rid, st)
    ident_top: dict[str, dict] = defaultdict(dict)   # record -> top -> text
    for rid, scheme, value, canon in con.execute(f"""
            SELECT p.record_id, j.key, j.value, coalesce(c.canon_id, i.entity_id)
            FROM record_party p JOIN temp.mr USING (record_id),
                 json_each(CASE WHEN json_valid(p.identifiers_json) THEN p.identifiers_json ELSE '{{}}' END) j
            JOIN entity_identifier i ON i.scheme = j.key AND i.value = j.value
            LEFT JOIN temp.canon c ON c.entity_id = i.entity_id
            WHERE p.identifiers_json IS NOT NULL
              AND j.key NOT IN ({','.join('?' * len(FLAG_KEYS))}) AND j.type = 'text'""", FLAG_KEYS):
        ident_top[rid].setdefault(own.top(canon), (canon, f"stated {scheme}={value} = identifier of [{canon}]"))

    # ---- decide
    con.execute("DROP TABLE IF EXISTS temp.new_match")
    con.execute("""CREATE TEMP TABLE new_match (record_id TEXT, party_seq INTEGER, entity_id TEXT, role TEXT,
                   method TEXT, grade TEXT, confidence REAL, owner_at_event TEXT, decided_by TEXT,
                   decided_at TEXT, evidence TEXT, PRIMARY KEY (record_id, party_seq, entity_id, role))""")
    new_rows: list[tuple] = []
    written = 0
    by_grade: Counter = Counter()
    predates: Counter = Counter()
    owned_since: dict = {}
    by_method: Counter = Counter()
    former: Counter = Counter()
    contra_stats: Counter = Counter()
    substantial_set_aside: Counter = Counter()
    for record_id, seq, name, key, event_date in parties:
        rows = strict.get(key)
        pass_name = "strict"
        if not rows:
            rows = weak.get(name)
            pass_name = "weak"
        if not rows:
            rows = spaced.get(key)
            pass_name = "spacing"
        if not rows:
            outcome["no_candidate"] += 1
            continue
        rows = [r for r in rows if ent.get(r[0], {}).get("kind") != "government"]
        if not rows:
            skipped["government_entity"] += 1
            continue
        tokens, significant = name_profile(key)
        if pass_name == "spacing":
            # never better than the normal rules: the least distinctive reading of the party key and
            # of the entity keys it equals once spaces are removed
            for norm in sorted({r[6].split("'")[1] for r in rows}):
                t2, s2 = name_profile(norm)
                if (len(s2), len(t2)) < (len(significant), len(tokens)):
                    tokens, significant = t2, s2
        generic_single = len(tokens) == 1 and not significant
        party_parens = parentheticals(name)
        party_form = legal_form(name)
        rank = {"current": 0, "former_ok": 1, "former_bad": 2}

        fams: dict[str, dict] = {}
        for canon, raw, kind, vf, vt, nm, via, src, primary in rows:
            primary = bool(primary and kind == "legal")
            top = own.top(canon)
            f = fams.setdefault(top, {"cands": {}})
            c = f["cands"].setdefault(canon, {"rows": []})
            if kind == "former":
                b = "former_ok" if _former_ok(event_date, vf, vt) else "former_bad"
            else:
                b = "current"
            contra = contradiction(party_parens, party_form, nm, kind, src, primary, group_us.get(canon, False))
            c["rows"].append((contra is not None, rank[b], kind, nm, vf, vt, via, raw, b, contra, primary))
        for f in fams.values():
            for c in f["cands"].values():
                c["row"] = min(c["rows"], key=lambda r: _row_key(r[:8]))
                c["basis"], c["contra"] = c["row"][8], c["row"][9]

        # corroboration per family and per entity
        flocs = fac_loc.get(record_id, [])
        for top, f in fams.items():
            f["ident"] = ident_top.get(record_id, {}).get(top)
            f["loc"] = None
            for lk, ftext in flocs:
                hit = fam_loc.get(top, {}).get(lk)
                if hit:
                    f["loc"] = (hit, f"{ftext} = {hq_text(hit)}")
                    break
            f["corroborated"] = bool(f["ident"] or f["loc"])
            for canon, c in f["cands"].items():
                own_locs = ent_loc.get(canon, set())
                c["corroborated"] = any(lk in own_locs for lk, _ in flocs) or bool(f["ident"] and f["ident"][0] == canon)
            f["best"] = min(f["cands"], key=lambda e: (
                f["cands"][e]["contra"] is not None, not f["cands"][e]["corroborated"],
                f["cands"][e]["basis"] != "current", ent.get(e, {}).get("status") != "active", e != top, e))
            best = f["cands"][f["best"]]
            f["basis"], f["contra"] = best["basis"], best["contra"]
            if best["contra"] is None and any(c["contra"] for c in f["cands"].values()):
                contra_stats["uncontradicted_member_preferred"] += 1
            f["method"] = "identifier" if f["ident"] else "name_address" if f["loc"] else "name_only"
            # rule:v7: a register-only family (Form 5500 / IRS / FDIC entities, no SEC or GLEIF
            # entity) whose HQ states all differ from the state of the party's own address
            pst = own_state.get(record_id)
            if pst and f["contra"] is None and not f["corroborated"] and all(register_only(c) for c in f["cands"]):
                states = {hq for c in f["cands"] for hq, _j in group_hq.get(c, ()) if hq}
                if states and pst not in states:
                    f["contra"] = ("register_hq_state_differs",
                                   f"register entity HQ in {'/'.join(sorted(states))}, party's own address in {pst}")

        def name_text(f) -> str:
            _flag, _r, kind, nm, vf, vt, via, raw, _b, contra, _p = f["cands"][f["best"]]["row"]
            label = "former name" if kind == "former" else f"{kind} name"
            text = f"{label} '{_short(nm, 60)}'"
            if kind == "former":
                text += f" (used {vf or '?'} to {vt or '?'}; case dated {event_date or '?'})"
            if via != "strict":
                text += f" via {via}"
            text += f" of [{f['best']}]"
            if raw != f["best"]:
                text += f" (merged duplicate [{raw}])"
            return text

        def corr_text(f) -> str:
            if f["ident"]:
                return f["ident"][1]
            if f["loc"]:
                return f["loc"][1]
            return "no address or identifier corroboration"

        chosen: list[tuple[str, str, float, str]] = []   # (top, grade, confidence, evidence)
        dup_note = ""
        if pass_name == "strict" and len(fams) > 1:
            dropped = _register_duplicates(fams, register_only, group_src, tickers, eins, ent_loc, fam_loc, ent)
            if dropped:
                for t in dropped:
                    del fams[t]
                outcome["register_namesakes_folded"] += 1
                dup_note = (f"; {len(dropped)} same-named register entr{'y' if len(dropped) == 1 else 'ies'} "
                            f"at the same HQ treated as duplicates ({', '.join(sorted(dropped.values()))})")
        n = len(fams)
        if pass_name == "weak":
            if n > MAX_CANDIDATES:
                outcome["D:too_many_candidates"] += 1
                continue
            for top in sorted(fams):
                f = fams[top]
                note = f"; {f['contra'][1]}" if f["contra"] else ""
                chosen.append((top, "C", round(0.25 / n, 3), f"weak pass, {n} candidate famil{'y' if n == 1 else 'ies'}: "
                                                              f"{name_text(f)}; {corr_text(f)}{note}"))
            outcome["C:weak_pass"] += 1
        elif n == 1:
            top, f = next(iter(fams.items()))
            basis = f["basis"]
            if basis == "former_bad":
                former["former_only_not_qualifying"] += 1
            elif basis == "former_ok":
                former["former_only_qualifying"] += 1
            if generic_single:
                outcome["D:generic_single_word"] += 1
                continue
            canon = f["best"]
            row_kind = f["cands"][canon]["row"][2]
            established = tickers.get(canon) and f"ticker {tickers[canon]}" or (
                family_size.get(top, 1) >= ESTABLISHED_FAMILY_SIZE and f"family of {family_size[top]} entities")
            if f["contra"]:
                grade, conf = "C", 0.40 + (0.10 if f["corroborated"] else 0)
                why = f"one candidate family, but {f['contra'][1]}"
                contra_stats[f"capped_C:{f['contra'][0]}"] += 1
            elif basis == "former_ok":
                grade, conf, why = "B", 0.70, "one candidate family, matched through a former name in use or retired by the case date"
            elif basis == "former_bad":
                grade, conf, why = "C", 0.40 + (0.10 if f["corroborated"] else 0), \
                    "one candidate family, former name not in use at the case date (or undated)"
            elif f["corroborated"] and len(tokens) >= 2:
                grade = "A"
                conf = 0.97 if f["ident"] else 0.90
                why = "one candidate family, corroborated"
            elif len(significant) >= 2:
                grade, conf, why = "B", 0.80, f"one candidate family, distinctive name ({' '.join(significant)})"
            elif len(tokens) == 1 and significant and row_kind == "legal" and tickers.get(canon):
                grade, conf = "B", 0.75
                why = (f"one candidate family, established single-word name: no other family carries the key "
                       f"'{key}', and ticker {tickers[canon]}")
                contra_stats["B:established_single_word"] += 1
            elif len(tokens) >= 2 and row_kind == "legal" and established:
                grade, conf = "B", 0.75
                why = (f"one candidate family, established name: no other family carries the key '{key}', "
                       f"and {established}")
                contra_stats["B:established_name"] += 1
            else:
                grade, conf = "C", 0.40 + (0.10 if f["corroborated"] else 0)
                why = ("one candidate family, single-word name" if len(tokens) == 1 else
                       f"one candidate family, name not distinctive (significant: {' '.join(significant) or 'none'})")
            if pass_name == "spacing":
                why = f"matched ignoring spacing; {why}"
                outcome[f"{grade}:spacing_one_family"] += 1
            else:
                outcome[f"{grade}:strict_one_family"] += 1
            chosen.append((top, grade, conf, f"{why}: {name_text(f)}; {corr_text(f)}"))
        else:
            if generic_single:
                outcome["D:generic_single_word"] += 1
                continue
            tops = sorted(fams)
            winner = _one_corroborated(fams, tokens, significant, fam_loc, register_only) if n <= MAX_CANDIDATES else None
            dominant = None if winner else _one_substantial(
                fams, tokens, significant, tickers, family_size, group_hq, eins, register_only, fam_loc=fam_loc,
                event_date=event_date, party_state=own_state.get(record_id), group_us=group_us)
            if winner:
                f = fams[winner]
                others = [t for t in tops if t != winner]
                outcome["A:several_families_one_corroborated"] += 1
                chosen.append((winner, "A", 0.85, (
                    f"{n} candidate families, only this one corroborated; the other {len(others)} located "
                    f"elsewhere ({', '.join(fams[o]['best'] for o in others)}): {name_text(f)}; {corr_text(f)}")))
                tops = []
            elif dominant and n <= MAX_CANDIDATES:
                top, others = dominant
                f = fams[top]
                outcome["B:several_families_one_substantial"] += 1
                parts = []
                for why, label in (("duplicate", "same-named single filings treated as duplicates"),
                                   ("register", "same-named register entities elsewhere not taken as the party"),
                                   ("foreign", "non-US namesake families set aside"),
                                   ("retired", "families matched only through a former name retired before the "
                                               "case date")):
                    ids = sorted(fams[o]["best"] for o, w in others.items() if w == why)
                    if ids:
                        parts.append(f"{len(ids)} {label} ({', '.join(ids)})")
                        substantial_set_aside[why] += len(ids)
                chosen.append((top, "B", 0.70, (
                    f"{n} candidate families, one substantial ({_substance(f, top, tickers, family_size)}); "
                    f"{'; '.join(parts)}: {name_text(f)}; {corr_text(f)}")))
                tops = []
            elif n > MAX_CANDIDATES:
                tops = [t for t in tops if fams[t]["corroborated"]]
                if not tops or len(tops) > MAX_CANDIDATES:
                    outcome["D:too_many_candidates"] += 1
                    continue
                outcome["C:many_families_corroborated_subset"] += 1
            else:
                outcome["C:several_families"] += 1
            for top in tops:
                f = fams[top]
                conf = round(0.60 / n + (0.10 if f["corroborated"] else 0), 3)
                note = f"; {f['contra'][1]}" if f["contra"] else ""
                chosen.append((top, "C", conf, f"{n} candidate families: {name_text(f)}; {corr_text(f)}{note}"))

        for top, grade, conf, evidence in chosen:
            evidence += dup_note
            f = fams[top]
            # A compiled employer list names many franchisees and local namesakes of famous
            # brands (a "McDonald's" there is usually a franchise owner, not the corporation),
            # so a name-only match from it is never better than a possible match.
            if grade == "B" and record_id.startswith(NAME_ONLY_CAPPED_PREFIXES):
                grade, conf = "C", min(conf, 0.50)
                evidence = "[compiled employer list: name-only match held as possible] " + evidence
                outcome["capped_C:compiled_list_name_only"] += 1
            entity_id = f["best"]
            method = f["method"]
            if grade in ("A", "B") and event_date:
                if entity_id not in owned_since:
                    owned_since[entity_id] = own.owned_since(entity_id)
                since = owned_since[entity_id]
                if since and event_date < since:
                    predates[grade] += 1
                    evidence = f"{PREDATES_TAG} {since}] {evidence}"
            new_rows.append((record_id, seq, entity_id, ROLE, method, grade, conf,
                             own.top_at(entity_id, event_date), DECIDED_BY, now, _short(evidence, 400)))
            by_grade[grade] += 1
            by_method[f"{grade}:{method}"] += 1
        if len(new_rows) >= 20000:
            con.executemany("INSERT INTO temp.new_match VALUES (?,?,?,?,?,?,?,?,?,?,?)", new_rows)
            written += len(new_rows)
            new_rows = []

    # ---- write as a difference
    with con:
        con.executemany("INSERT INTO temp.new_match VALUES (?,?,?,?,?,?,?,?,?,?,?)", new_rows)
        written += len(new_rows)
        new_rows = []
        deleted = con.execute("""
            DELETE FROM record_match WHERE decided_by LIKE 'rule:%' AND NOT EXISTS (
              SELECT 1 FROM temp.new_match n WHERE n.record_id = record_match.record_id
                AND n.party_seq = record_match.party_seq AND n.entity_id = record_match.entity_id
                AND n.role = record_match.role AND n.method IS record_match.method AND n.grade IS record_match.grade
                AND n.confidence IS record_match.confidence AND n.owner_at_event IS record_match.owner_at_event
                AND n.decided_by IS record_match.decided_by AND n.evidence IS record_match.evidence)""").rowcount
        inserted = con.execute("""
            INSERT INTO record_match (record_id, party_seq, entity_id, role, method, grade, confidence,
                                      owner_at_event, decided_by, decided_at, evidence)
            SELECT * FROM temp.new_match n WHERE NOT EXISTS (
              SELECT 1 FROM record_match m WHERE m.record_id = n.record_id AND m.party_seq = n.party_seq
                AND m.entity_id = n.entity_id AND m.role = n.role)""").rowcount
        for t in ("mk", "mc", "mr", "new_match"):
            con.execute(f"DROP TABLE IF EXISTS temp.{t}")

    stats["parties_matchable"] = len(parties)
    stats["parties_with_no_candidate"] = outcome["no_candidate"]
    stats["skipped"] = dict(sorted(skipped.items()))
    stats["skipped_detail"] = dict(sorted(skip_detail.items()))
    stats["party_outcomes"] = dict(sorted(outcome.items()))
    stats["matches_by_grade"] = dict(sorted(by_grade.items()))
    stats["ab_event_predates_recorded_ownership"] = dict(sorted(predates.items()))
    stats["matches_by_grade_method"] = dict(sorted(by_method.items()))
    stats["former_name_only"] = dict(sorted(former.items()))
    stats["contradictions"] = dict(sorted(contra_stats.items()))
    stats["brand_aliases"] = alias_stats
    stats["one_substantial_set_aside"] = dict(sorted(substantial_set_aside.items()))
    stats["spacing_variants"] = spacing_stats
    stats["strict_keys_with_candidates"] = len(strict)
    stats["weak_names_with_candidates"] = len(weak)
    stats["rows_written"] = written
    stats["changes"] = {"deleted": max(deleted, 0), "inserted": max(inserted, 0)}
    return stats
