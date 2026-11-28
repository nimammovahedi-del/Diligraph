-- The only tables that live in Cloudflare D1 (unvault account). Every runtime
-- query is a single primary-key or unique-index lookup: at most 1 row read, except
-- listing a key's webhooks (at most 5 rows through webhook_by_key).
-- Apply with: wrangler d1 execute diligraph-runtime --remote --file=db/runtime-d1.sql
CREATE TABLE api_key (
  key_hash       TEXT PRIMARY KEY,           -- sha256 of the key; the key itself is never stored
  label          TEXT NOT NULL,
  contact        TEXT,                       -- unused: keys are self-serve and carry no contact
  daily_cap      INTEGER NOT NULL DEFAULT 500,
  used_today     INTEGER NOT NULL DEFAULT 0, -- batched: the Worker adds its counts every flush
  used_day       TEXT,                       -- UTC day (YYYY-MM-DD) used_today belongs to
  webhook_count  INTEGER NOT NULL DEFAULT 0, -- live subscriptions, kept so the cap costs no extra read
  created_at     TEXT NOT NULL,
  revoked_at     TEXT
);
CREATE TABLE webhook_subscription (
  sub_id         TEXT PRIMARY KEY,
  key_hash       TEXT NOT NULL REFERENCES api_key(key_hash),
  target_url     TEXT NOT NULL,              -- https only, public host, validated by the Worker
  secret_hash    TEXT NOT NULL,              -- sha256 of the signing secret returned once at creation
  company_slugs  TEXT,                       -- JSON array of company slugs; NULL = every company
  event_types    TEXT NOT NULL,              -- JSON array, e.g. ["record.published"]
  created_at     TEXT NOT NULL,
  disabled_at    TEXT,                       -- set by the delivery job after repeated failures
  fail_count     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX webhook_by_key ON webhook_subscription(key_hash);
-- One row per UTC day: Worker calls, estimated D1 rows written and keys created, added in
-- batches by each Worker isolate (never one write per request). Read by the circuit breaker.
CREATE TABLE usage_counter (
  day            TEXT PRIMARY KEY,
  calls          INTEGER NOT NULL DEFAULT 0,
  writes         INTEGER NOT NULL DEFAULT 0,
  keys_created   INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
