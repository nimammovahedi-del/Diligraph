-- Diligraph build database (SQLite). Built and updated by the scheduled job;
-- never queried by visitors. Public pages and API files are rendered from it.
PRAGMA foreign_keys = ON;

-- ---------- sources and captures ----------
CREATE TABLE source (
  source_id      TEXT PRIMARY KEY,           -- 'epa_echo_cases', 'sec_edgar', 'gleif_l1', ...
  name           TEXT NOT NULL,
  publisher      TEXT NOT NULL,
  home_url       TEXT NOT NULL,
  licence        TEXT NOT NULL,
  access         TEXT NOT NULL,              -- 'bulk', 'api', 'api_keyed', 'lane_export'
  refresh_cadence TEXT NOT NULL,             -- 'daily','weekly','monthly','quarterly'
  coverage_note  TEXT,
  known_gaps     TEXT,
  last_fetched_at TEXT,
  last_changed_at TEXT
);

CREATE TABLE capture (
  capture_id     INTEGER PRIMARY KEY,
  source_id      TEXT NOT NULL REFERENCES source(source_id),
  url            TEXT NOT NULL,
  sha256         TEXT NOT NULL,
  fetched_at     TEXT NOT NULL,
  bytes          INTEGER,
  UNIQUE (url, sha256)
);

-- ---------- entity spine ----------
CREATE TABLE entity (
  entity_id      TEXT PRIMARY KEY,           -- 'de_' + 10 base32 chars, never reused
  legal_name     TEXT NOT NULL,
  name_norm      TEXT NOT NULL,              -- normalised for matching
  entity_kind    TEXT NOT NULL DEFAULT 'company', -- company, fund, government, nonprofit, unknown
  jurisdiction   TEXT,                       -- 'US-DE'
  hq_state       TEXT,
  hq_city        TEXT,
  hq_postal      TEXT,
  sic            TEXT,
  naics          TEXT,
  status         TEXT NOT NULL DEFAULT 'active', -- active, inactive, merged
  merged_into    TEXT REFERENCES entity(entity_id),
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);
CREATE INDEX entity_name_norm ON entity(name_norm);
CREATE INDEX entity_state_name ON entity(hq_state, name_norm);

CREATE TABLE entity_identifier (
  scheme         TEXT NOT NULL,              -- cik, lei, uei, ein, frs, osha_estab, nlrb_party, fdic_cert, ticker,
                                             -- rssd (Federal Reserve RSSD id: FDIC institutions and holding companies)
                                             -- ccn (CMS Certification Number: Medicare-certified hospitals, nursing homes)
                                             -- usdot (USDOT number: FMCSA motor carriers)
  value          TEXT NOT NULL,
  entity_id      TEXT NOT NULL REFERENCES entity(entity_id),
  source_id      TEXT NOT NULL REFERENCES source(source_id),
  valid_from     TEXT,
  valid_to       TEXT,
  PRIMARY KEY (scheme, value, entity_id)
);
CREATE INDEX entity_identifier_entity ON entity_identifier(entity_id);

CREATE TABLE entity_name (
  entity_id      TEXT NOT NULL REFERENCES entity(entity_id),
  name           TEXT NOT NULL,
  name_norm      TEXT NOT NULL,
  name_kind      TEXT NOT NULL,              -- legal, former, trading, as_written
  valid_from     TEXT,
  valid_to       TEXT,
  source_id      TEXT NOT NULL REFERENCES source(source_id),
  PRIMARY KEY (entity_id, name_norm, name_kind)
);
CREATE INDEX entity_name_lookup ON entity_name(name_norm);

-- Every entity resolved to its survivor (pipeline/diligraph/resolve.py). A merge sets
-- status 'merged' and merged_into on the loser only; survivors are never merged, so one
-- hop is enough. merged_into on a row whose status is not 'merged' (GLEIF successor or
-- duplicate registrations) is NOT followed here.
CREATE VIEW entity_canon AS
SELECT entity_id,
       CASE WHEN status = 'merged' AND merged_into IS NOT NULL THEN merged_into ELSE entity_id END AS canon_id
FROM entity;

-- Dated ownership. "Owner at the time" = follow links valid on the event date.
CREATE TABLE ownership_link (
  link_id        INTEGER PRIMARY KEY,
  child_id       TEXT NOT NULL REFERENCES entity(entity_id),
  parent_id      TEXT NOT NULL REFERENCES entity(entity_id),
  link_kind      TEXT NOT NULL,              -- direct_parent, ultimate_parent, successor_of, branch_of
  start_date     TEXT,                       -- earliest date the link is evidenced
  end_date       TEXT,                       -- NULL = still evidenced at last refresh
  date_precision TEXT NOT NULL DEFAULT 'year', -- day, year, unknown
  source_id      TEXT NOT NULL REFERENCES source(source_id),
  evidence_url   TEXT,
  confidence     REAL NOT NULL,
  CHECK (child_id <> parent_id)
);
CREATE INDEX ownership_child ON ownership_link(child_id, start_date);
CREATE INDEX ownership_parent ON ownership_link(parent_id);

-- Family = today's top parent and everything under it. Rebuilt each run.
CREATE TABLE family (
  family_id      TEXT PRIMARY KEY,           -- 'df_' + top entity's suffix; stable while the top parent is
  top_entity_id  TEXT NOT NULL REFERENCES entity(entity_id),
  display_name   TEXT NOT NULL,
  slug           TEXT NOT NULL UNIQUE,       -- 'wells-fargo'
  tier           TEXT NOT NULL DEFAULT 'tail', -- 'page' = own static page, 'tail' = bundle file
  record_count   INTEGER NOT NULL DEFAULT 0,
  penalty_total_usd REAL NOT NULL DEFAULT 0
);
CREATE TABLE family_member (
  family_id      TEXT NOT NULL REFERENCES family(family_id),
  entity_id      TEXT NOT NULL REFERENCES entity(entity_id),
  depth          INTEGER NOT NULL,
  PRIMARY KEY (family_id, entity_id)
);
CREATE INDEX family_member_entity ON family_member(entity_id);

-- ---------- records ----------
CREATE TABLE record (
  record_id      TEXT PRIMARY KEY,           -- source_id || ':' || native id
  source_id      TEXT NOT NULL REFERENCES source(source_id),
  native_id      TEXT NOT NULL,
  record_type    TEXT NOT NULL,              -- enforcement, exclusion, contract, subsidy, lobbying,
                                             -- obligation (lane 1), inquiry (lane 2), prosecution_agreement,
                                             -- violation_summary (one employer row aggregating many records)
  agency         TEXT,
  title          TEXT,
  summary        TEXT,                       -- factual, from source fields only
  event_date     TEXT,                       -- when the conduct/action is dated
  resolved_date  TEXT,
  status         TEXT,                       -- source's own word, shown verbatim
  amount_usd     REAL,                       -- penalty, award or contract value
  amount_kind    TEXT,                       -- penalty, settlement, award, obligation
  name_as_written TEXT NOT NULL,
  addr_state     TEXT,
  addr_city      TEXT,
  addr_postal    TEXT,
  official_url   TEXT NOT NULL,              -- every row links to its official record
  capture_id     INTEGER REFERENCES capture(capture_id),
  extra_json     TEXT,                       -- source-specific fields
  first_seen_at  TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  withdrawn_at   TEXT,                       -- source removed it; kept, flagged
  UNIQUE (source_id, native_id)
);
CREATE INDEX record_event_date ON record(event_date);
CREATE INDEX record_source ON record(source_id);

-- A record can name several parties (co-defendants, facilities, a parent and a
-- subsidiary). Each party is matched on its own. party_seq 0 is the primary party
-- and repeats record.name_as_written.
CREATE TABLE record_party (
  record_id      TEXT NOT NULL REFERENCES record(record_id),
  party_seq      INTEGER NOT NULL,
  role           TEXT NOT NULL,              -- respondent, defendant, facility, contractor, registrant, client
  name_as_written TEXT NOT NULL,
  name_norm      TEXT NOT NULL,
  addr_street    TEXT,
  addr_city      TEXT,
  addr_state     TEXT,
  addr_postal    TEXT,
  sic            TEXT,
  naics          TEXT,
  identifiers_json TEXT,                     -- {"frs": "110000123456", "cik": "..."} as given by the source
  PRIMARY KEY (record_id, party_seq)
);
CREATE INDEX record_party_name ON record_party(name_norm);
CREATE INDEX record_party_state_name ON record_party(addr_state, name_norm);

CREATE TABLE record_match (
  record_id      TEXT NOT NULL REFERENCES record(record_id),
  party_seq      INTEGER NOT NULL DEFAULT 0,
  entity_id      TEXT NOT NULL REFERENCES entity(entity_id),
  role           TEXT NOT NULL DEFAULT 'respondent', -- respondent, parent_named, contractor, registrant, client
  method         TEXT NOT NULL,              -- identifier, name_address, name_state_industry, name_only, manual
  grade          TEXT NOT NULL,              -- A, B, C, D  (A/B on page, C labelled, D unpublished)
  confidence     REAL NOT NULL,
  owner_at_event TEXT REFERENCES entity(entity_id), -- top parent on event_date
  decided_by     TEXT NOT NULL,              -- 'rule:v3', 'audit:2026-12', 'manual'
  decided_at     TEXT NOT NULL,
  evidence       TEXT,                       -- why the rule decided so, one readable line (audit, page footnote)
  PRIMARY KEY (record_id, party_seq, entity_id, role),
  FOREIGN KEY (record_id, party_seq) REFERENCES record_party(record_id, party_seq)
);
CREATE INDEX record_match_entity ON record_match(entity_id, grade);

CREATE TABLE match_audit (
  audit_id       INTEGER PRIMARY KEY,
  record_id      TEXT NOT NULL,
  entity_id      TEXT NOT NULL,
  batch          TEXT NOT NULL,              -- '2026-12-a'
  reviewer_a     TEXT NOT NULL,              -- model name
  verdict_a      TEXT NOT NULL,              -- correct, wrong, unsure
  reviewer_b     TEXT NOT NULL,
  verdict_b      TEXT NOT NULL,
  final_verdict  TEXT NOT NULL,
  note           TEXT,
  audited_at     TEXT NOT NULL
);

-- ---------- replies and disputes ----------
CREATE TABLE reply (
  reply_id       INTEGER PRIMARY KEY,
  family_id      TEXT REFERENCES family(family_id),
  record_id      TEXT REFERENCES record(record_id),
  kind           TEXT NOT NULL,              -- dispute_match, company_reply, correction
  body           TEXT NOT NULL,
  submitted_by   TEXT,
  status         TEXT NOT NULL DEFAULT 'open', -- open, upheld, rejected, published
  received_at    TEXT NOT NULL,
  resolved_at    TEXT
);

-- ---------- dossiers (pre-written in batch) ----------
CREATE TABLE dossier (
  family_id      TEXT NOT NULL REFERENCES family(family_id),
  version        INTEGER NOT NULL,
  generated_at   TEXT NOT NULL,
  data_as_of     TEXT NOT NULL,
  input_hash     TEXT NOT NULL,              -- hash of the records it was written from; regenerate when it changes
  writer         TEXT NOT NULL,              -- model that drafted
  checker        TEXT NOT NULL,              -- model that verified each sentence
  status         TEXT NOT NULL,              -- draft, checked, published, stale
  PRIMARY KEY (family_id, version)
);
CREATE TABLE dossier_sentence (
  family_id      TEXT NOT NULL,
  version        INTEGER NOT NULL,
  section        TEXT NOT NULL,              -- overview, enforcement, obligations, inquiries, contracts, coverage
  seq            INTEGER NOT NULL,
  text           TEXT NOT NULL,
  record_ids     TEXT NOT NULL,              -- JSON array; every sentence cites at least one record
  check_verdict  TEXT NOT NULL,              -- supported, unsupported (unsupported sentences are dropped)
  PRIMARY KEY (family_id, version, section, seq),
  FOREIGN KEY (family_id, version) REFERENCES dossier(family_id, version)
);

-- ---------- change feed (drives "what's new" and webhooks) ----------
CREATE TABLE change_event (
  event_id       INTEGER PRIMARY KEY,
  build_id       TEXT NOT NULL,
  family_id      TEXT REFERENCES family(family_id),
  record_id      TEXT REFERENCES record(record_id),
  change_kind    TEXT NOT NULL,              -- record_added, record_changed, record_withdrawn,
                                             -- ownership_changed, dossier_updated, obligation_status_changed
  detail_json    TEXT,
  created_at     TEXT NOT NULL
);
CREATE INDEX change_event_family ON change_event(family_id, created_at);
CREATE INDEX change_event_build ON change_event(build_id);

CREATE TABLE build (
  build_id       TEXT PRIMARY KEY,           -- '2026-12-01T06:00Z'
  started_at     TEXT NOT NULL,
  finished_at    TEXT,
  static_file_count INTEGER,                 -- must stay under 19,000
  note           TEXT
);
