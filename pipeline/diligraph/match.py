"""Record matching: link ECHO defendants and respondents to canonical entities, graded.

    stats = match.run(con)          # after resolve; families.run afterwards

Who is matched
--------------
record_party rows with role 'defendant' or 'respondent' (facilities are corroborating
evidence only). Skipped and counted by reason, in this order:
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

Corroboration (per candidate family)
------------------------------------
* address: a facility party of the same record has the same state and city as the HQ of
  any entity of the family (merged duplicates included), or the same 5-digit zip as such
  an HQ. Only US HQs (hq_state a two-letter code) take part. City words are compared in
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

Grades (D = not written)
------------------------
One strict candidate family:
  A  corroborated (address or identifier), 2+ tokens in the key, and not former-only
  B  former-only but qualifying (whether or not corroborated); or not corroborated,
     current name, distinctive
  D  the key is a single GENERIC word (``generic_single_word``)
  C  everything else (single-token or generic name, non-qualifying former name)
2-5 strict candidate families: C for each (best entity per family); D when the key is a
single GENERIC word. More than 5: C only for the corroborated families, when there are
1-5 of them; otherwise D (``too_many_candidates``).
Weak pass: C for each family when 1-5 families; otherwise D (``too_many_candidates``).

Within one family the entity written is the best candidate: corroborated by its own HQ
first, then matched through a current (non-former) name, then active over inactive, then
the family top, then the smallest id. One party gives at most one row per family.

Row values
----------
entity_id = the canonical entity; role 'respondent' (the subject of the record; the schema
has no 'defendant' role); method 'identifier' / 'name_address' when corroborated that way
(identifier wins), else 'name_only'; decided_by 'rule:v1'; evidence = one readable line;
owner_at_event = ``Ownership.top_at(entity, record.event_date)``.
confidence: A identifier 0.97, A address 0.90; B 0.80 (0.70 through a former name);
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

from . import families, normalize

DECIDED_BY = "rule:v1"
MAX_CANDIDATES = 5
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
    for record_id, seq, name, event_date, withdrawn in con.execute("""
            SELECT p.record_id, p.party_seq, p.name_as_written, r.event_date, r.withdrawn_at
            FROM record_party p JOIN record r ON r.record_id = p.record_id
            WHERE p.role IN ('defendant', 'respondent') ORDER BY p.record_id, p.party_seq"""):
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
    for key, canon, raw, kind, vf, vt, nm in con.execute("""
            SELECT k.key, coalesce(c.canon_id, n.entity_id), n.entity_id, n.name_kind, n.valid_from, n.valid_to, n.name
            FROM temp.mk k JOIN entity_name n ON n.name_norm = k.key
            LEFT JOIN temp.canon c ON c.entity_id = n.entity_id"""):
        strict[key].append((canon, raw, kind, vf, vt, nm, "strict"))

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
                for canon, raw, kind, vf, vt, nm, norm in con.execute("""
                        SELECT coalesce(c.canon_id, n.entity_id), n.entity_id, n.name_kind, n.valid_from, n.valid_to,
                               n.name, n.name_norm
                        FROM entity_name n LEFT JOIN temp.canon c ON c.entity_id = n.entity_id
                        WHERE n.name_norm = ? OR (n.name_norm >= ? AND n.name_norm < ?)""",
                        (lk, lk + " ", lk + "!")):
                    if norm != key and normalize.loose_key(norm) == lk:
                        found.append((canon, raw, kind, vf, vt, nm, f"loose key '{lk}'"))
                loose_cache[lk] = found
            rows.extend(loose_cache[lk])
        for tk in normalize.trading_names(name):
            if len(tk.split()) < 2 or tk == key:
                continue
            for canon, raw, kind, vf, vt, nm in con.execute("""
                    SELECT coalesce(c.canon_id, n.entity_id), n.entity_id, n.name_kind, n.valid_from, n.valid_to, n.name
                    FROM entity_name n LEFT JOIN temp.canon c ON c.entity_id = n.entity_id WHERE n.name_norm = ?""",
                    (tk,)):
                rows.append((canon, raw, kind, vf, vt, nm, f"trading name '{tk}'"))
        if rows:
            weak[name] = rows

    # ---- canonical entity facts
    canon_ids = {r[0] for rows in strict.values() for r in rows} | {r[0] for rows in weak.values() for r in rows}
    con.execute("DROP TABLE IF EXISTS temp.mc")
    con.execute("CREATE TEMP TABLE mc (entity_id TEXT PRIMARY KEY)")
    con.executemany("INSERT INTO temp.mc VALUES (?)", ((c,) for c in canon_ids))
    ent = {r[0]: {"name": r[1], "status": r[2], "kind": r[3]} for r in con.execute(
        "SELECT e.entity_id, e.legal_name, e.status, e.entity_kind FROM entity e JOIN temp.mc USING (entity_id)")}
    cand_tops = {own.top(c) for c in canon_ids}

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
    need_records = {p[0] for p in parties if p[3] in strict or p[2] in weak}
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
    by_method: Counter = Counter()
    former: Counter = Counter()
    for record_id, seq, name, key, event_date in parties:
        rows = strict.get(key)
        pass_name = "strict"
        if not rows:
            rows = weak.get(name)
            pass_name = "weak"
        if not rows:
            outcome["no_candidate"] += 1
            continue
        rows = [r for r in rows if ent.get(r[0], {}).get("kind") != "government"]
        if not rows:
            skipped["government_entity"] += 1
            continue
        tokens, significant = name_profile(key)
        generic_single = len(tokens) == 1 and not significant

        fams: dict[str, dict] = {}
        for canon, raw, kind, vf, vt, nm, via in rows:
            top = own.top(canon)
            f = fams.setdefault(top, {"cands": {}, "basis": "former_bad"})
            c = f["cands"].setdefault(canon, {"basis": "former_bad", "names": []})
            if kind == "former":
                b = "former_ok" if _former_ok(event_date, vf, vt) else "former_bad"
            else:
                b = "current"
            rank = {"current": 0, "former_ok": 1, "former_bad": 2}
            if rank[b] < rank[c["basis"]]:
                c["basis"] = b
            if rank[b] < rank[f["basis"]]:
                f["basis"] = b
            c["names"].append((rank[b], kind, nm, vf, vt, via, raw))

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
                not f["cands"][e]["corroborated"], f["cands"][e]["basis"] != "current",
                ent.get(e, {}).get("status") != "active", e != top, e))
            f["method"] = "identifier" if f["ident"] else "name_address" if f["loc"] else "name_only"

        def name_text(f) -> str:
            c = f["cands"][f["best"]]
            _r, kind, nm, vf, vt, via, raw = min(c["names"], key=lambda t: tuple("" if x is None else str(x) for x in t[1:]) if False else (t[0],) + tuple("" if x is None else str(x) for x in t[1:]))
            label = "former name" if kind == "former" else f"{kind} name"
            text = f"{label} '{_short(nm, 60)}'"
            if kind == "former":
                text += f" (used {vf or '?'} to {vt or '?'}; case dated {event_date or '?'})"
            if via != "strict":
                text += f" via {via}"
            return text + f" of [{f['best']}]"

        def corr_text(f) -> str:
            if f["ident"]:
                return f["ident"][1]
            if f["loc"]:
                return f["loc"][1]
            return "no address or identifier corroboration"

        chosen: list[tuple[str, str, float, str]] = []   # (top, grade, confidence, evidence)
        n = len(fams)
        if pass_name == "weak":
            if n > MAX_CANDIDATES:
                outcome["D:too_many_candidates"] += 1
                continue
            for top in sorted(fams):
                f = fams[top]
                chosen.append((top, "C", round(0.25 / n, 3),
                               f"weak pass, {n} candidate famil{'y' if n == 1 else 'ies'}: {name_text(f)}; {corr_text(f)}"))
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
            if basis == "former_ok":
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
            else:
                grade, conf = "C", 0.40 + (0.10 if f["corroborated"] else 0)
                why = ("one candidate family, single-word name" if len(tokens) == 1 else
                       f"one candidate family, name not distinctive (significant: {' '.join(significant) or 'none'})")
            chosen.append((top, grade, conf, f"{why}: {name_text(f)}; {corr_text(f)}"))
            outcome[f"{grade}:strict_one_family"] += 1
        else:
            if generic_single:
                outcome["D:generic_single_word"] += 1
                continue
            tops = sorted(fams)
            if n > MAX_CANDIDATES:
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
                chosen.append((top, "C", conf, f"{n} candidate families: {name_text(f)}; {corr_text(f)}"))

        for top, grade, conf, evidence in chosen:
            f = fams[top]
            entity_id = f["best"]
            method = f["method"]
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
    stats["matches_by_grade_method"] = dict(sorted(by_method.items()))
    stats["former_name_only"] = dict(sorted(former.items()))
    stats["strict_keys_with_candidates"] = len(strict)
    stats["weak_names_with_candidates"] = len(weak)
    stats["rows_written"] = written
    stats["changes"] = {"deleted": max(deleted, 0), "inserted": max(inserted, 0)}
    return stats
