"""Record matching: link record defendants and respondents to canonical entities, graded.

    stats = match.run(con)          # after resolve; families.run afterwards

Who is matched
--------------
record_party rows with role 'defendant' or 'respondent' of any source (facilities are
corroborating evidence only): ECHO defendants/respondents, and the one 'respondent' party of
each HHS-OIG LEIE exclusion and FastDOL violation-summary record. Skipped and counted by reason, in this order:
``record_withdrawn`` (the source removed the record), ``manual_decision`` (a record_match
row for the party exists whose decided_by does not start with 'rule:'; it is left alone),
``empty_key``, ``placeholder`` (UNKNOWN, N/A, OWNER/OPERATOR, rule:v11 "LEGAL BUSINESS NAME NOT
AVAILABLE" ...), ``government``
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
  agencies (VETERANS AFFAIRS, POSTAL SERVICE, rule:v11 the word USPS, NASA, ...); a name ending in
  ADMINISTRATION.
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
  (rule:v10) A name ending in the national-bank form "N.A." (``_NA_FORM``: ", N.A.", " NA") with a
  word containing BANK, or the word TRUST, is never a person ("CITIBANK, N.A." was skipped as
  ``initial`` before; "JONES, N.A." still is).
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
National banks (rule:v10, ``national_association_key``): the key drops a trailing form N.A./NA
but keeps the words NATIONAL ASSOCIATION, so "CITIBANK, N.A." (key CITIBANK) and "Citibank,
National Association" (key CITIBANK NATIONAL ASSOCIATION) never met. For a party whose name ends
in the form N.A./NA after a comma or space, the strict pass also takes the rows of key + "
NATIONAL ASSOCIATION"; for a key ending in NATIONAL ASSOCIATION, the rows of the key without
those two words; in both cases only when the remaining key has a significant word. The rows
are added to the party key (so they serve every party with that key), carry "via N.A. =
National Association" and are graded like any strict row; brand aliases take no part.
``stats["national_association_rows"]`` counts them.
Spacing pass (rule:v9, ``_spacing_candidates``), only for parties for which the strict and the
weak pass found nothing: the match key with all spaces removed, when it has 8+ characters
(``SPACING_MIN_CHARS``), equals the space-free name key of name rows (any source and kind but
brand aliases) that all resolve to exactly one family ("EI DUPONT DE NEMOURS" / "E I DU PONT DE
NEMOURS", "EXXONMOBIL" / "EXXON MOBIL"). Several families: no candidate. The rows are graded by
the one-family rules below with the least distinctive reading (fewest significant words, then
fewest words) of the party key and of the matched entity keys, so the grade is never better
than either spelling would get; evidence starts "matched ignoring spacing" and names the
variant ("via spacing variant '...'"); outcomes ``<grade>:spacing_one_family``,
``stats["spacing_variants"]`` (parties by one_family / several_families, rule:v10 with up to
``SPACING_EXAMPLES`` ``several_families_examples`` naming the colliding rows). Only the squashed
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
the name's valid_from (within or after the period the name was used: a renamed company is
the same legal entity); otherwise at most C. (rule:v10) One family: a qualifying former name
gives B only when the key would reach B through a current name too (2+ significant words; or
2+ words and an established family; or one significant word with ``_single_word_ok`` and an
event date not after the name's valid_to), else C ("the name is not distinctive": a brand
such as CHRYSLER passes to other companies); an undated former name (no valid_from, no
valid_to) gives B (0.70) when the key has 2+ significant words and the family is established
(``_substance``), since no other family carries the key (EIDP's "E. I. du Pont de Nemours
and Company"; ``former_name_only["former_only_undated_established"]``).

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
     row, and the entity is substantial: its canonical group has a ticker, (rule:v10) any
     entity of its family has a ticker (a listed parent), or its family has 5+ entities
     (``ESTABLISHED_FAMILY_SIZE``). Uniqueness is given: only one family carries the key in
     any name row at all. SEC filing types are not stored, so "annual report filer" cannot
     be tested. An entity with no recorded parent and no ticker (Chevron U.S.A. Inc., CSX
     Transportation Inc, Atlantic Richfield Co: their GLEIF/SEC records state no parent) is
     not established and stays C with one significant word.
     (rule:v12) Only with member support (``_member_support`` below); without it C.
  B  (rule:v3) established single-word name: one token of 2+ characters not on GENERIC
     (3M, BASF), matched through a legal name row, and ``_single_word_ok``: a ticker in the
     entity's merged group, (rule:v10) a ticker anywhere in its family, or a family of
     ``SINGLE_WORD_FAMILY_SIZE`` (25)+ entities
  D  the key is a single GENERIC word (``generic_single_word``)
  C  everything else (single-token or generic name)
2-5 strict candidate families (rule:v10: families set aside as contradicted under
``SET_ASIDE_CONTRA`` do not count toward the 5 for the one-substantial rule): A for the one
corroborated family (``_one_corroborated``, "Company registers" below); else (rule:v10,
``_former_holder``) B (0.70) for the family that held the key through a dated former name at
the case date, no row for the others, when: valid_from <= event date <= valid_to (both
known); it is a single entity, not contradicted, incorporated in one US state J; the key has
2+ words; every other family is uncorroborated, matched through a current name (or set aside
as contradicted) and either has an entity incorporated in J (a state registry holds one name
once at a time, so it took the name later) or ends in a legal form other than the party's
while the former name ends in the party's form ("GENERAL MOTORS CORPORATION" in 2005 ->
Motors Liquidation, former GENERAL MOTORS CORP 1994-2009, US-DE; GENERAL MOTORS COMPANY and
GENERAL MOTORS LLC are US-DE too). Evidence "this one held the name at the case date";
outcome ``B:several_families_former_holder``. Else B (0.70) for one family only, and no row
for the others (rule:v3, ``_one_substantial``), when exactly one family is substantial
(``_substance``: a ticker in a candidate's merged group, rule:v10 a ticker held by any entity
of the family, or 5+ entities; a family contradicted under ``SET_ASIDE_CONTRA`` does not
count), it is not contradicted and matched through a current name (a single-word key also
needs a significant word and ``_single_word_ok``), and every other family is set aside for one
of these reasons:
  ``duplicate``  a single entity with no ticker, matched through its primary legal name, with no
                 HQ-state conflict with the substantial one (``resolve.hq_compatible``,
                 registered-agent tolerance included; rule:v10: or all its HQ states are HQ
                 states of entities of the substantial family), not register-only, and stating
                 no EIN that differs from every EIN of the substantial family;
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
  ``qualifier``  (rule:v10) a family contradicted as ``parenthetical`` (its name carries a
                 qualifier the party lacks: "Citibank (Arizona)" for "CITIBANK, N.A.");
  ``stale_affiliate`` (rule:v10) an uncorroborated family every candidate of which has an
                 open-ended GLEIF parent link too weak to follow (``families.FOLLOW_MIN_CONFIDENCE``,
                 a lapsed registration) whose parent is in the substantial family (KOCH
                 RESOURCES, LLC, formerly Koch Industries, LLC, under Koch Industries);
  ``adr``        (rule:v10) a single SEC entity, not register-only, whose matched name ends in
                 "/ADR": a depositary-receipt filing for a foreign issuer is never the party;
  ``retired``    (rule:v9) a single entity, no ticker, matched only through former names that
                 all have a valid_to before the record's event date (the name had passed to the
                 other company by then: Pharmacia's former name MONSANTO CO, Motors Liquidation's
                 GENERAL MOTORS CORP). An undated former name, or a case before its end, blocks.
Evidence: "N candidate families, one substantial (why); " then, for each reason used, "N
same-named single filings treated as duplicates (ids)", "N same-named register entities
elsewhere not taken as the party (ids)", "N non-US namesake families set aside (ids)", "N
families whose name carries a qualifier the party lacks (ids)", "N families with a lapsed
GLEIF parent link into this one (ids)", "N depositary-receipt filings set aside (ids)", "N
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
  (rule:v10) Same-state namesakes: such a register entity not folded at its city, with one
  known HQ state that is the HQ state of an entity of exactly one remaining SEC/GLEIF family,
  whose legal-form group equals that family's best row's (both stated) and which states no
  differing EIN, is folded into it too; evidence "N same-named register entries in the same
  state, same legal form, treated as duplicates (ids)"
  (``party_outcomes["register_namesakes_folded_same_state"]``). A state registry does not hold
  the same name twice, so an identical name and form in the state is the family's own
  registration far more often than another firm (FMCSA UNION CARBIDE CORPORATION, Houston TX,
  beside Union Carbide's Seadrift TX filer).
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

Curated name pins (rule:v11)
----------------------------
``curated/name_pins.json`` (``load_pins``) lists party name keys checked by hand: {"key": match key,
"id": "lei:<LEI>" or "cik:<CIK>", "name": the entity's legal name (for the reader), "note": why this
name is that entity, "from"/"to": optional ISO dates}. Entities are named by public identifier only.
Each key is pinned at most once. The identifier is looked up in entity_identifier and followed
through ``entity_canon`` to the surviving entity, which must be active and not a government body;
otherwise the pin does nothing and is listed in ``stats["pins_unresolved"]``. A pin applies to a
party whose match key equals its key, after the skips above, and, when it has dates, only to a
record whose event_date lies within from..to (both included; an undated record only when the pin
has no dates). The party is graded by the normal rules first, on scratch counters: when they give an
A to any entity (address or identifier corroboration) the normal result is kept
(``stats["pins_yielded_to_corroborated"]``). Otherwise the normal result is dropped and one row is
written for the pinned entity: grade B, method 'name_only', confidence 0.75, evidence "curated name
pin: <note> ('<key>' = <legal name> [<entity>], <id>)", outcome ``B:name_pin``. This holds whether
or not the normal rules found candidates, so a pin also serves as an alias. The compiled-employer-list
cap still applies: a pin row of such a record is held at C (``C:name_pin_compiled_list``,
``stats["pins_held_by_compiled_list"]``). ``stats["pins_applied"]`` counts B pin rows per key.

Member support for established names (rule:v12, ``_member_support``)
-------------------------------------------------------------------
The ``established`` B (one family, 2+ tokens of which at most one is significant: a common word
plus GENERIC words such as "MARATHON INDUSTRIES") rested on the family being listed or large. That
let any small member of a large family take a common name: an NHTSA recall of "Marathon
Industries" (a trailer maker; recall parties carry no address) went to Ford through a member of
that name. The B now also needs the matched name row's own entity (``raw``: the entity carrying the
row, before merging into its survivor) to be one of, first that holds:
  ``top``          the family's top itself (raw = canonical = top; a merged duplicate's name does not
                   count here, since a Form 5500 or FMCSA namesake merged by EIN is not the top's name);
  ``ticker``       an entity with its own ticker;
  ``family_name``  named after the family: the key's significant word is a word of the top's name key
                   (all key words when none is significant): PPG INDUSTRIES under PPG, NISSAN NORTH
                   AMERICA under Nissan Motor, SHELL OIL CO (SEC) under Shell USA;
  ``heads_group``  (raw = canonical) the direct parent of ``MEMBER_GROUP_MIN`` (3)+ entities: an operating
                   group of its own, not a small subsidiary;
  ``same_state``   a facility or the party's own address in the record is in the raw entity's HQ state;
  ``industry``     the source names a business of a known industry (``SOURCE_SIC``: NHTSA recalls and
                   investigations, SIC 37xx, 3011, 3647, 5012, 5013) and the raw entity's SIC fits.
Otherwise C (0.40, +0.10 corroborated) with evidence "... but the name is not distinctive and the
member carrying it, <name> [id] is not the family's top and does not carry the family's name ...".
A date inside the ownership window is not taken as support (it does not tell namesakes apart).
Single-word names (the v3/v10 rule) are left as they were: a single significant token through a
subsidiary is mostly a coined bank or brand name (CITIBANK under Citigroup). Stats:
``v12_moved_B_to_C_by_source`` / ``v12_moved_B_to_C`` (parties this rule held at C), ``v12_support``
(B kept, by reason), ``v12_examples`` (up to ``V12_EXAMPLES``: record, key, entity, family top, size).
The reverse check (the same party name at other addresses across a source) is reported by the
build probes (``parties_by_source``), not used to grade.

Row values
----------
entity_id = the canonical entity; role 'respondent' (the subject of the record; the schema
has no 'defendant' role); method 'identifier' / 'name_address' when corroborated that way
(identifier wins), else 'name_only'; decided_by 'rule:v12'; evidence = one readable line;
owner_at_event = ``Ownership.top_at(entity, record.event_date)``.
Event predates recorded ownership (rule:v4): an A/B row whose event_date is before
``Ownership.owned_since(entity)`` (the latest valid_from on the chain to the top) gets the
evidence prefix ``PREDATES_TAG`` and is counted in
``stats["ab_event_predates_recorded_ownership"]``. The record still counts on the current
family (OxyChem cases from before Berkshire's 2026 purchase stay on Berkshire, flagged).
confidence: A identifier 0.97, A address 0.90; B 0.80 (0.70 through a former name or one
substantial family among several, 0.75 established name or curated name pin);
C one family 0.40 (+0.10 corroborated); C several strict families 0.60/n (+0.10
corroborated); C weak pass 0.25/n.

Re-runs
-------
Rows of decided_by 'rule:*' are diffed against the new decisions: identical rows (all
columns but decided_at) are kept with their decided_at, others deleted, new ones
inserted. Rows written by anyone else are never touched.
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import families, normalize, resolve

DECIDED_BY = "rule:v12"
# rule:v7: company registers (Form 5500 sponsors, exempt organisations, FDIC institutions).
# rule:v8: CMS hospitals and nursing homes, FMCSA motor carriers; Wikidata brand aliases.
# rule:v9: register namesakes elsewhere no longer hide one substantial family; spacing variants.
# rule:v10: substance at family level, more set-asides, same-state register namesakes, N.A.,
# dated former-name holders.
# rule:v11: curated name pins (curated/name_pins.json); Postal Service and placeholder skips.
# rule:v12: an established (non-distinctive) name reaches B only through the family's own name or
# with a second signal (``_member_support``); otherwise C.
# Sources whose records name a business of a known industry: SIC prefixes of a member that fits.
SOURCE_SIC = {"nhtsa_recalls": ("37", "3011", "3647", "5012", "5013"),
              "nhtsa_investigations": ("37", "3011", "3647", "5012", "5013")}
V12_EXAMPLES = 25
MEMBER_GROUP_MIN = 3     # rule:v12: a member that is the direct parent of this many entities is an operating group
V12_UNSUPPORTED = "the name is not distinctive and the member carrying it,"
PINS_PATH = Path(__file__).resolve().parent / "curated" / "name_pins.json"
PIN_SCHEMES = ("lei", "cik")
PIN_CONFIDENCE = 0.75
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
SINGLE_WORD_FAMILY_SIZE = 25    # rule:v10: a single significant word may reach B in a family this big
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
                          r"OWNER OPERATOR|OWNER AND OPERATOR|RESPONSIBLE PARTY|VARIOUS|ET AL|JOHN DOE|JANE DOE|"
                          r"(?:LEGAL )?(?:BUSINESS )?NAME NOT AVAILABLE)$")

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
    ("federal_agency", re.compile(r"\b(?:VETERANS AFFAIRS|VETERANS ADMINISTRATION|POSTAL SERVICE|USPS|FOREST SERVICE|"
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
    if _NA_FORM.search(upper) and any("BANK" in w or w == "TRUST" for w in words):
        return None                 # rule:v10: "CITIBANK, N.A." is a national bank, not "Smith, N. A."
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


def _substance(f: dict, top: str, tickers: dict, family_size, fam_tickers=None) -> str | None:
    """Why a candidate family is substantial: a ticker in a candidate's merged group, (rule:v10) a
    ticker held by any entity of the family, or ESTABLISHED_FAMILY_SIZE+ entities; else None."""
    t = _ticker_in(f, tickers)
    if t:
        return f"ticker {t}"
    if fam_tickers and fam_tickers.get(top):
        return f"ticker {fam_tickers[top]} in the family"
    if family_size.get(top, 1) >= ESTABLISHED_FAMILY_SIZE:
        return f"family of {family_size[top]} entities"
    return None


def _single_word_ok(f: dict, top: str, tickers: dict, family_size, fam_tickers=None) -> bool:
    """(rule:v10) A single significant word may reach B through a family that has a ticker (in a
    candidate's group or anywhere in the family) or SINGLE_WORD_FAMILY_SIZE+ entities."""
    return bool(_ticker_in(f, tickers) or (fam_tickers or {}).get(top)
                or family_size.get(top, 1) >= SINGLE_WORD_FAMILY_SIZE)


FOREIGN_CONTRA = ("non_us_affiliate", "gleif_other_name_non_us")
# (rule:v10) contradiction codes that set a family aside beside one substantial family
SET_ASIDE_CONTRA = FOREIGN_CONTRA + ("parenthetical",)
_ADR = re.compile(r"/\s*ADR\s*/?\s*$", re.I)


def _set_aside_contra(f: dict) -> bool:
    return bool(f["contra"]) and f["contra"][0] in SET_ASIDE_CONTRA


def _family_states(fam_loc: dict, top: str) -> set:
    """US HQ states of every entity of a family (merged duplicates included)."""
    return {k[2:4] for k in fam_loc.get(top, {}) if k.startswith("c:")}


def _one_substantial(fams, tokens, significant, tickers, family_size, group_hq, eins=None, register_only=None,
                     fam_loc=None, event_date=None, party_state=None, group_us=None, fam_tickers=None,
                     stale_tops=None):
    """(substantial top, {other top: why}) when exactly one candidate family is substantial
    (``_substance``) and every other family is set aside for one of these reasons (see the
    module doc, "Several families, one substantial"):
    ``duplicate``  a same-named single filing of it: a single-entity family, no ticker, matched
                   through its primary legal name, no HQ-state conflict with the substantial one
                   (registered-agent tolerance allowed; rule:v10: or an HQ state that some entity
                   of the substantial family has), not register-only, and no EIN that differs from
                   every EIN of the substantial family;
    ``register``   (rule:v9) a register-only single entity (no SEC/GLEIF entity), wherever it is
                   located, unless it is corroborated, or it states an EIN none of the
                   substantial family's EINs equals while its HQ state is unknown or not an HQ
                   state of the substantial family, or the party's own address is in its HQ
                   state and in no HQ state of the substantial family; the key must have 2+ words with a significant one, or be a single
                   significant word (``_single_word_ok``), or (2+ GENERIC words only) have a
                   ticker in the substantial family and be matched there through a legal name;
    ``foreign``    (rule:v9) contradicted as a non-US affiliate or through a GLEIF other name of a
                   non-US entity, when the substantial family is US;
    ``qualifier``  (rule:v10) contradicted by a parenthetical qualifier the party lacks;
    ``stale_affiliate`` (rule:v10) every candidate of the family has an open-ended stale GLEIF
                   parent link (not followed, ``families.FOLLOW_MIN_CONFIDENCE``) into the
                   substantial family;
    ``adr``        (rule:v10) a single SEC depositary-receipt filing (legal name ending "/ADR");
    ``retired``    (rule:v9) a single entity, no ticker, matched only through former names that
                   all ended (valid_to) before the record's event date.
    Families of the ``foreign``/``qualifier`` kinds are not counted as substantial."""
    eins = eins or {}
    fam_loc = fam_loc or {}
    group_us = group_us or {}
    stale_tops = stale_tops or (lambda c: set())

    subs = [t for t, f in fams.items() if _substance(f, t, tickers, family_size, fam_tickers)
            and not _set_aside_contra(f)]
    if len(subs) != 1:
        return None
    top = subs[0]
    f = fams[top]
    if f["contra"] or f["basis"] != "current":
        return None
    if len(tokens) == 1 and not (significant and _single_word_ok(f, top, tickers, family_size, fam_tickers)):
        return None
    is_reg = register_only or (lambda c: False)
    dom_register = all(is_reg(c) for c in f["cands"])
    dom_us = any(group_us.get(c, False) for c in f["cands"])
    dom_eins = set().union(*(eins.get(c, set()) for c in f["cands"]))
    dom_states = _family_states(fam_loc, top)
    dom_row = f["cands"][f["best"]]["row"]
    family_ticker = _ticker_in(f, tickers) or (fam_tickers or {}).get(top)
    key_ok = (len(tokens) >= 2 and bool(significant)) or (len(tokens) == 1 and bool(significant)) or (
        len(tokens) >= 2 and family_ticker is not None and dom_row[2] == "legal")
    out: dict[str, str] = {}
    for t in sorted(x for x in fams if x != top):
        o = fams[t]
        best = o["best"]
        row = o["cands"][best]["row"]
        single = family_size.get(t, 1) == 1 and len(o["cands"]) == 1 and not _ticker_in(o, tickers)
        if o["contra"] and o["contra"][0] in FOREIGN_CONTRA and dom_us:
            out[t] = "foreign"
            continue
        if o["contra"] and o["contra"][0] == "parenthetical":
            out[t] = "qualifier"
            continue
        if not o["corroborated"] and all(top in stale_tops(c) for c in o["cands"]):
            out[t] = "stale_affiliate"
            continue
        if single and not is_reg(best) and _ADR.search(row[3] or ""):
            out[t] = "adr"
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
        o_states = {a[0] for a in group_hq.get(best, ()) if a[0]}
        if not (any(resolve.hq_compatible(a[0], b[0], a[1], b[1])
                    for a in group_hq.get(best, [(None, None)]) for b in group_hq.get(f["best"], [(None, None)]))
                or (o_states and o_states <= dom_states)):
            return None
        if _ein_conflict(eins.get(best, set()), dom_eins):
            return None
        if is_reg(best):
            return None
        out[t] = "duplicate"
    return top, out


def _former_holder(fams, tokens, party_form, event_date, group_hq) -> str | None:
    """(rule:v10) The top of the one family that holds the key through a dated former name in use
    at the record's event date (valid_from <= event date <= valid_to, both known), when it is a
    single entity, not contradicted and incorporated in a US state J, the key has 2+ words, and
    every other family is uncorroborated, matched through a current name (or set aside as
    contradicted, ``SET_ASIDE_CONTRA``), and either has an entity incorporated in J (one state
    registry does not hold one name twice at a time, so then the other holder took the name
    later) or ends in a legal form other than the party's while the former name ends in the
    party's form. "GENERAL MOTORS CORPORATION" in 2005 -> Motors Liquidation (former GENERAL
    MOTORS CORP 1994-2009, US-DE), not the GENERAL MOTORS COMPANY of 2009 (US-DE)."""
    if not event_date or len(tokens) < 2:
        return None
    held = []
    for t, f in fams.items():
        if f["basis"] == "current" or f["contra"] or len(f["cands"]) != 1:
            continue
        c = f["cands"][f["best"]]
        rows = [r for r in c["rows"] if r[2] == "former" and r[4] and r[5] and r[4] <= event_date <= r[5]]
        if rows:
            held.append((t, rows[0]))
    if len(held) != 1:
        return None
    top, frow = held[0]
    jurs = {j for _h, j in group_hq.get(fams[top]["best"], ()) if j and len(j) == 5 and j.startswith("US-")}
    if len(jurs) != 1:
        return None
    jur = jurs.pop()
    f_form = legal_form(frow[3])
    for t, o in fams.items():
        if t == top or _set_aside_contra(o):
            continue
        if o["corroborated"] or o["basis"] != "current":
            return None
        same_state = any(j == jur for c in o["cands"] for _h, j in group_hq.get(c, ()))
        o_form = legal_form(o["cands"][o["best"]]["row"][3])
        other_form = bool(party_form and f_form and o_form and f_form[1] == party_form[1]
                          and o_form[1] != party_form[1])
        if not (same_state or other_form):
            return None
    return top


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


def _register_duplicates(fams, register_only, group_src, tickers, eins, ent_loc, fam_loc, ent,
                         same_state: set | None = None) -> dict:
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
    same_state = same_state if same_state is not None else set()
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
    # rule:v10: same-state namesakes. A register entity as above, not folded at its HQ city, whose
    # HQ state is the HQ state of an entity of exactly one remaining SEC/GLEIF family, with the
    # same legal-form group on both sides (both stated) and no differing EIN, is folded into it.
    states_of = {t: {k[2:4] for k in fam_loc.get(t, {}) if k.startswith("c:")} for t in fams}
    for t in reversed(order):
        f = fams[t]
        if t in dropped or len(f["cands"]) != 1 or f["contra"] or not all(register_only(c) for c in f["cands"]):
            continue
        canon = f["best"]
        row = f["cands"][canon]["row"]
        if canon in tickers or not row[10]:
            continue
        st = {k[2:4] for k in ent_loc.get(canon, ()) if k.startswith("c:")}
        mine = legal_form(row[3])
        if len(st) != 1 or not mine:
            continue
        targets = []
        for x in order:
            g = fams[x]
            if x == t or x in dropped or all(register_only(c) for c in g["cands"]) or not st & states_of[x]:
                continue
            theirs = legal_form(g["cands"][g["best"]]["row"][3])
            if not theirs or theirs[1] != mine[1]:
                continue
            if _ein_conflict(eins.get(canon, set()), set().union(*(eins.get(c, set()) for c in g["cands"]))):
                continue
            targets.append(x)
        if len(targets) == 1:
            dropped[t] = canon
            same_state.add(t)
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
SPACING_EXAMPLES = 12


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
    examples: list[str] = []
    for ck, rows in sorted(found.items(), key=lambda kv: (-len(need[kv[0]]), kv[0])):
        tops = {own.top(r[0]) for r in rows}
        if len(tops) != 1:
            counts["several_families"] += len(need[ck])
            if len(examples) < SPACING_EXAMPLES:     # rule:v10: say which families collide
                names = sorted({f"{_short(r[5], 40)} [{r[1]} {r[7]} {r[2]}]" for r in rows})[:4]
                examples.append(f"{' / '.join(sorted(need[ck]))}: {len(tops)} families: {'; '.join(names)}")
            continue
        for key in need[ck]:
            out[key] = rows
            counts["one_family"] += 1
    out_counts: dict = dict(sorted(counts.items()))
    if examples:
        out_counts["several_families_examples"] = examples
    return out, out_counts


NA_VIA = "N.A. = National Association"
_NA_FORM = re.compile(r"(?:,|\s)\s*N\.?\s?A\.?\s*$", re.I)


def national_association_key(name: str, key: str) -> str | None:
    """(rule:v10) The other spelling of a national bank's name key: "CITIBANK, N.A." (key CITIBANK)
    -> "CITIBANK NATIONAL ASSOCIATION"; "X BANK NATIONAL ASSOCIATION" -> "X BANK". Only for a
    name that ends in the form N.A./NA (after a comma or space) or in the words NATIONAL
    ASSOCIATION, and whose remaining key has a significant word; NA anywhere else is a word and
    is left alone."""
    tokens = key.split()
    if len(tokens) >= 3 and tokens[-2:] == ["NATIONAL", "ASSOCIATION"]:
        stem = " ".join(tokens[:-2])
        return stem if name_profile(stem)[1] else None
    plain = normalize._DBA.sub("", _upper(name or "")).strip()
    if _NA_FORM.search(plain) and name_profile(key)[1] and not key.endswith(" NA"):
        return f"{key} NATIONAL ASSOCIATION"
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


def load_pins(path=None) -> list[dict]:
    """The curated name pins (``curated/name_pins.json``): a list of {key, id, name, note, from?, to?}."""
    with open(path or PINS_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def index_pins(entries: list[dict]) -> dict[str, dict]:
    """key -> pin, with the identifier split into scheme and value. A key may be pinned once; the
    identifier must be an LEI or a CIK."""
    out: dict[str, dict] = {}
    for p in entries:
        key = p["key"]
        if key in out:
            raise ValueError(f"name pin key {key!r} given twice")
        scheme, _, value = (p.get("id") or "").partition(":")
        if scheme not in PIN_SCHEMES or not value:
            raise ValueError(f"name pin {key!r}: id must be lei:<LEI> or cik:<CIK>, got {p.get('id')!r}")
        out[key] = dict(p, scheme=scheme, value=value)
    return out


def pin_applies(pin: dict, event_date: str | None) -> bool:
    """A pin with no dates applies to every record; one with from/to only to dated records inside
    the window (both ends included)."""
    lo, hi = pin.get("from"), pin.get("to")
    if not lo and not hi:
        return True
    if not event_date:
        return False
    day = event_date[:10]
    return (not lo or day >= lo) and (not hi or day <= hi)


def run(con, own: families.Ownership | None = None, pins: list[dict] | None = None) -> dict:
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
    # rule:v10: a national bank's form "N.A." (dropped from the key) = "NATIONAL ASSOCIATION" (kept)
    alt: dict[str, set] = defaultdict(set)
    for _rid, _seq, pname, pkey, _ev in parties:
        a_key = national_association_key(pname, pkey)
        if a_key:
            alt[a_key].add(pkey)
    na_keys = 0
    if alt:
        con.execute("DELETE FROM temp.mk")
        con.executemany("INSERT OR IGNORE INTO temp.mk VALUES (?)", ((k,) for k in alt))
        for akey, canon, raw, kind, vf, vt, nm, src, primary in con.execute("""
                SELECT k.key, coalesce(c.canon_id, n.entity_id), n.entity_id, n.name_kind, n.valid_from, n.valid_to,
                       n.name, n.source_id, n.name_norm = e.name_norm
                FROM temp.mk k JOIN entity_name n ON n.name_norm = k.key JOIN entity e ON e.entity_id = n.entity_id
                LEFT JOIN temp.canon c ON c.entity_id = n.entity_id"""):
            if src in ALIAS_SOURCES:
                continue
            for pkey in alt[akey]:
                strict[pkey].append((canon, raw, kind, vf, vt, nm, NA_VIA, src, bool(primary)))
                na_keys += 1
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
    # rule:v10: a ticker held by any entity of a candidate family (its top, a parent, a sibling)
    fam_tickers: dict[str, str] = {}
    for canon, value in con.execute("""
            SELECT coalesce(c.canon_id, i.entity_id), min(i.value) FROM entity_identifier i
            LEFT JOIN temp.canon c ON c.entity_id = i.entity_id WHERE i.scheme = 'ticker' GROUP BY 1
            ORDER BY 1"""):
        t = own.top(canon)
        if t in cand_tops and t not in fam_tickers:
            fam_tickers[t] = value

    def stale_tops(canon: str) -> set:
        """Tops of the parents of open-ended links not followed (stale GLEIF records)."""
        return {own.top(l[0]) for l in own.ignored.get(canon, ()) if l[3] is None}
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

    # rule:v11: curated name pins, resolved to the surviving active entity carrying the identifier
    pins = index_pins(load_pins() if pins is None else pins)
    pin_target: dict[str, tuple[str, str]] = {}      # key -> (canonical entity id, legal name)
    pins_unresolved: dict[str, str] = {}
    for pkey, pin in sorted(pins.items()):
        found = sorted(con.execute("""
            SELECT DISTINCT coalesce(c.canon_id, i.entity_id), e.legal_name FROM entity_identifier i
            LEFT JOIN temp.canon c ON c.entity_id = i.entity_id
            JOIN entity e ON e.entity_id = coalesce(c.canon_id, i.entity_id)
            WHERE i.scheme = ? AND i.value = ? AND e.status = 'active' AND coalesce(e.entity_kind, '') <> 'government'""",
            (pin["scheme"], pin["value"])))
        if found:
            pin_target[pkey] = tuple(found[0])
        else:
            pins_unresolved[pkey] = pin["id"]
    pins_applied: Counter = Counter()
    pins_capped: Counter = Counter()
    pin_yielded: Counter = Counter()

    # ---- rule:v12 facts of the member that carries a matched name (looked up only when needed)
    facts_cache: dict[str, dict] = {}
    top_tokens: dict[str, set] = {}
    v12_examples: list[dict] = []
    heads: Counter = Counter()          # canonical entity -> entities whose next step up is it

    def member_facts(eid: str) -> dict:
        f = facts_cache.get(eid)
        if f is None:
            row = con.execute("SELECT legal_name, hq_state, sic FROM entity WHERE entity_id = ?", (eid,)).fetchone()
            srcs, ticker = set(), None
            for scheme, value, src in con.execute(
                    "SELECT scheme, value, source_id FROM entity_identifier WHERE entity_id = ?", (eid,)):
                srcs.add(src)
                if scheme == "ticker":
                    ticker = min(ticker or value, value)
            f = facts_cache[eid] = {"name": (row[0] if row else eid) or eid,
                                    "state": ((row[1] if row else None) or "").strip().upper(),
                                    "sic": ((row[2] if row else None) or "").strip(), "ticker": ticker,
                                    "register_only": bool(srcs) and srcs <= REGISTER_SOURCES}
        return f

    def member_support(key, tokens, significant, raw, canon, top, record_id) -> tuple[str, str] | None:
        """rule:v12 (``_member_support`` in the docstring): (code, text) of why an established name may be
        taken as the member ``raw`` (the entity whose name row matched), or None."""
        if raw == canon == top:
            return "top", "the family's top entity"
        rf = member_facts(raw)
        if rf["ticker"]:
            return "ticker", f"a member with its own ticker {rf['ticker']}"
        if top not in top_tokens:
            top_tokens[top] = set(normalize.name_key(member_facts(top)["name"]).split())
        fam_words = top_tokens[top]
        if (significant and significant[0] in fam_words) or (not significant and set(tokens) <= fam_words):
            return "family_name", f"a member named after the family ({_short(member_facts(top)['name'], 50)})"
        if raw == canon:
            if not heads:
                heads.update(Counter(own.next.values()))
                heads["__built__"] = 1
            if heads.get(canon, 0) >= MEMBER_GROUP_MIN:
                return "heads_group", f"a member that heads its own group of {heads[canon]} companies"
        states = {lk[2:4] for lk, _t in fac_loc.get(record_id, ()) if lk.startswith("c:")}
        if rf["state"] and rf["state"] in states:
            return "same_state", f"a member in the state of a site or address in the record ({rf['state']})"
        fit = SOURCE_SIC.get(record_id.split(":", 1)[0])
        if fit and rf["sic"] and rf["sic"].startswith(fit):
            return "industry", f"a member whose industry (SIC {rf['sic']}) fits the record"
        return None

    def decide(record_id, name, key, event_date, outcome, former, contra_stats, substantial_set_aside, skipped):
        """The normal grading of one party: (chosen [(top, grade, confidence, evidence)], fams, dup_note).
        The counters are parameters so that a pinned party can be graded on scratch counters."""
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
            return [], {}, ""
        rows = [r for r in rows if ent.get(r[0], {}).get("kind") != "government"]
        if not rows:
            skipped["government_entity"] += 1
            return [], {}, ""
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
            in_state: set = set()
            dropped = _register_duplicates(fams, register_only, group_src, tickers, eins, ent_loc, fam_loc, ent,
                                           in_state)
            if dropped:
                for t in dropped:
                    del fams[t]
                outcome["register_namesakes_folded"] += 1
                place = sorted(c for t, c in dropped.items() if t not in in_state)
                state = sorted(c for t, c in dropped.items() if t in in_state)
                if place:
                    dup_note += (f"; {len(place)} same-named register entr{'y' if len(place) == 1 else 'ies'} "
                                 f"at the same HQ treated as duplicates ({', '.join(place)})")
                if state:
                    outcome["register_namesakes_folded_same_state"] += 1
                    dup_note += (f"; {len(state)} same-named register entr{'y' if len(state) == 1 else 'ies'} "
                                 f"in the same state, same legal form, treated as duplicates ({', '.join(state)})")
        n = len(fams)
        if pass_name == "weak":
            if n > MAX_CANDIDATES:
                outcome["D:too_many_candidates"] += 1
                return [], {}, ""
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
                return [], {}, ""
            canon = f["best"]
            row_kind = f["cands"][canon]["row"][2]
            # rule:v10: a ticker anywhere in the family establishes it too
            established = _substance(f, top, {canon: tickers[canon]} if canon in tickers else {}, family_size,
                                     fam_tickers)
            single_ok = bool(significant) and _single_word_ok(f, top, tickers, family_size, fam_tickers)
            frow = f["cands"][canon]["row"]
            if f["contra"]:
                grade, conf = "C", 0.40 + (0.10 if f["corroborated"] else 0)
                why = f"one candidate family, but {f['contra'][1]}"
                contra_stats[f"capped_C:{f['contra'][0]}"] += 1
            elif basis == "former_ok" and (
                    len(significant) >= 2 or (len(tokens) >= 2 and established) or
                    (len(tokens) == 1 and single_ok and (not frow[5] or not event_date or event_date <= frow[5]))):
                grade, conf, why = "B", 0.70, "one candidate family, matched through a former name in use or retired by the case date"
            elif basis == "former_ok":
                # rule:v10: a name that is not distinctive may since have passed to another company
                grade, conf, why = "C", 0.40 + (0.10 if f["corroborated"] else 0), \
                    "one candidate family, former name, but the name is not distinctive"
            elif basis == "former_bad" and not frow[4] and not frow[5] and len(significant) >= 2 and established:
                # rule:v10: an undated former name of the same legal entity, established family,
                # distinctive name, and no other family carries the key
                grade, conf = "B", 0.70
                why = f"one candidate family, undated former name of an established family ({established})"
                former["former_only_undated_established"] += 1
            elif basis == "former_bad":
                grade, conf, why = "C", 0.40 + (0.10 if f["corroborated"] else 0), \
                    "one candidate family, former name not in use at the case date (or undated)"
            elif f["corroborated"] and len(tokens) >= 2:
                grade = "A"
                conf = 0.97 if f["ident"] else 0.90
                why = "one candidate family, corroborated"
            elif len(significant) >= 2:
                grade, conf, why = "B", 0.80, f"one candidate family, distinctive name ({' '.join(significant)})"
            elif (len(tokens) == 1 and row_kind == "legal" and single_ok) or \
                    (len(tokens) >= 2 and row_kind == "legal" and established):
                single = len(tokens) == 1
                label = "established single-word name" if single else "established name"
                because = _substance(f, top, tickers, family_size, fam_tickers) if single else established
                # rule:v12: the name is not distinctive, so the family being large is not enough: the
                # matched member must carry the family's own name, or something else must point to it
                # (a single significant word, CITIBANK under Citigroup, is left to the v10 rule)
                support = (("single_word", "") if single else
                           member_support(key, tokens, significant, frow[7], canon, top, record_id))
                if support:
                    grade, conf = "B", 0.75
                    why = (f"one candidate family, {label}: no other family carries the key '{key}', "
                           f"and {because}" + ("" if single else f"; carried by {support[1]}"))
                    contra_stats["B:established_single_word" if single else "B:established_name"] += 1
                    if not single:
                        contra_stats[f"v12_support:{support[0]}"] += 1
                else:
                    grade, conf = "C", 0.40 + (0.10 if f["corroborated"] else 0)
                    why = (f"one candidate family, {label} ({because}), but {V12_UNSUPPORTED} "
                           f"{_short(member_facts(frow[7])['name'], 60)} [{frow[7]}] is not the family's top "
                           f"and does not carry the family's name, and no address, industry or ticker confirms it")
                    src = record_id.split(":", 1)[0]
                    contra_stats[f"v12_moved_to_C:{src}"] += 1
                    if len(v12_examples) < V12_EXAMPLES:
                        v12_examples.append({"record_id": record_id, "key": key, "rule": label,
                                             "entity": frow[7], "entity_name": member_facts(frow[7])["name"],
                                             "canonical": canon, "family_top": top,
                                             "family_size": family_size.get(top, 1)})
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
                return [], {}, ""
            tops = sorted(fams)
            # rule:v10: families set aside as contradicted do not count toward MAX_CANDIDATES here
            n_eff = sum(1 for f in fams.values() if not _set_aside_contra(f))
            winner = _one_corroborated(fams, tokens, significant, fam_loc, register_only) if n <= MAX_CANDIDATES else None
            holder = None if winner or n_eff > MAX_CANDIDATES else _former_holder(
                fams, tokens, party_form, event_date, group_hq)
            dominant = None if winner or holder else _one_substantial(
                fams, tokens, significant, tickers, family_size, group_hq, eins, register_only, fam_loc=fam_loc,
                event_date=event_date, party_state=own_state.get(record_id), group_us=group_us,
                fam_tickers=fam_tickers, stale_tops=stale_tops)
            if winner:
                f = fams[winner]
                others = [t for t in tops if t != winner]
                outcome["A:several_families_one_corroborated"] += 1
                chosen.append((winner, "A", 0.85, (
                    f"{n} candidate families, only this one corroborated; the other {len(others)} located "
                    f"elsewhere ({', '.join(fams[o]['best'] for o in others)}): {name_text(f)}; {corr_text(f)}")))
                tops = []
            elif holder:
                f = fams[holder]
                others = [t for t in tops if t != holder]
                outcome["B:several_families_former_holder"] += 1
                chosen.append((holder, "B", 0.70, (
                    f"{n} candidate families, this one held the name at the case date; the other {len(others)} "
                    f"share its state of incorporation or differ in legal form "
                    f"({', '.join(fams[o]['best'] for o in others)}): {name_text(f)}; {corr_text(f)}")))
                tops = []
            elif dominant and n_eff <= MAX_CANDIDATES:
                top, others = dominant
                f = fams[top]
                outcome["B:several_families_one_substantial"] += 1
                parts = []
                for why, label in (("duplicate", "same-named single filings treated as duplicates"),
                                   ("register", "same-named register entities elsewhere not taken as the party"),
                                   ("foreign", "non-US namesake families set aside"),
                                   ("qualifier", "families whose name carries a qualifier the party lacks"),
                                   ("stale_affiliate", "families with a lapsed GLEIF parent link into this one"),
                                   ("adr", "depositary-receipt filings set aside"),
                                   ("retired", "families matched only through a former name retired before the "
                                               "case date")):
                    ids = sorted(fams[o]["best"] for o, w in others.items() if w == why)
                    if ids:
                        parts.append(f"{len(ids)} {label} ({', '.join(ids)})")
                        substantial_set_aside[why] += len(ids)
                chosen.append((top, "B", 0.70, (
                    f"{n} candidate families, one substantial ({_substance(f, top, tickers, family_size, fam_tickers)}); "
                    f"{'; '.join(parts)}: {name_text(f)}; {corr_text(f)}")))
                tops = []
            elif n > MAX_CANDIDATES:
                tops = [t for t in tops if fams[t]["corroborated"]]
                if not tops or len(tops) > MAX_CANDIDATES:
                    outcome["D:too_many_candidates"] += 1
                    return [], {}, ""
                outcome["C:many_families_corroborated_subset"] += 1
            else:
                outcome["C:several_families"] += 1
            for top in tops:
                f = fams[top]
                conf = round(0.60 / n + (0.10 if f["corroborated"] else 0), 3)
                note = f"; {f['contra'][1]}" if f["contra"] else ""
                chosen.append((top, "C", conf, f"{n} candidate families: {name_text(f)}; {corr_text(f)}{note}"))
        return chosen, fams, dup_note

    for record_id, seq, name, key, event_date in parties:
        pin = pins.get(key)
        target = pin_target.get(key) if pin and pin_applies(pin, event_date) else None
        pinned = False
        if target:
            scratch = (Counter(), Counter(), Counter(), Counter(), Counter())
            chosen, fams, dup_note = decide(record_id, name, key, event_date, *scratch)
            if any(g == "A" for _t, g, _c, _e in chosen):
                # the normal rules corroborate the party (address or identifier): they win
                for real, tmp in zip((outcome, former, contra_stats, substantial_set_aside, skipped), scratch):
                    real.update(tmp)
                pin_yielded[key] += 1
            else:
                pinned = True
        else:
            chosen, fams, dup_note = decide(record_id, name, key, event_date, outcome, former, contra_stats,
                                            substantial_set_aside, skipped)
        if pinned:
            entity_id, legal = target
            out = [(entity_id, "B", PIN_CONFIDENCE, "name_only",
                    f"curated name pin: {pin['note']} ('{key}' = {_short(legal, 60)} [{entity_id}], {pin['id']})")]
        else:
            out = [(fams[top]["best"], grade, conf, fams[top]["method"], evidence + dup_note)
                   for top, grade, conf, evidence in chosen]
        for entity_id, grade, conf, method, evidence in out:
            # A compiled employer list names many franchisees and local namesakes of famous
            # brands (a "McDonald's" there is usually a franchise owner, not the corporation),
            # so a name-only match from it is never better than a possible match.
            if grade == "B" and record_id.startswith(NAME_ONLY_CAPPED_PREFIXES):
                grade, conf = "C", min(conf, 0.50)
                evidence = "[compiled employer list: name-only match held as possible] " + evidence
                outcome["capped_C:compiled_list_name_only"] += 1
                if pinned:
                    pins_capped[key] += 1
                    outcome["C:name_pin_compiled_list"] += 1
            elif pinned:
                pins_applied[key] += 1
                outcome["B:name_pin"] += 1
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
    stats["contradictions"] = dict(sorted((k, v) for k, v in contra_stats.items()
                                          if not k.startswith(("v12_moved_to_C:", "v12_support:"))))
    stats["v12_moved_B_to_C_by_source"] = dict(sorted((k.split(":", 1)[1], v) for k, v in contra_stats.items()
                                                      if k.startswith("v12_moved_to_C:")))
    stats["v12_moved_B_to_C"] = sum(stats["v12_moved_B_to_C_by_source"].values())
    stats["v12_support"] = dict(sorted((k.split(":", 1)[1], v) for k, v in contra_stats.items()
                                       if k.startswith("v12_support:")))
    stats["v12_examples"] = v12_examples
    stats["brand_aliases"] = alias_stats
    stats["one_substantial_set_aside"] = dict(sorted(substantial_set_aside.items()))
    stats["spacing_variants"] = spacing_stats
    stats["national_association_rows"] = na_keys
    stats["strict_keys_with_candidates"] = len(strict)
    stats["weak_names_with_candidates"] = len(weak)
    stats["pins_applied"] = dict(sorted(pins_applied.items()))
    stats["pins_held_by_compiled_list"] = dict(sorted(pins_capped.items()))
    stats["pins_yielded_to_corroborated"] = dict(sorted(pin_yielded.items()))
    stats["pins_unresolved"] = {"count": len(pins_unresolved), "keys": pins_unresolved}
    stats["rows_written"] = written
    stats["changes"] = {"deleted": max(deleted, 0), "inserted": max(inserted, 0)}
    return stats
