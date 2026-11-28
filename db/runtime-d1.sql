-- The only tables that live in Cloudflare D1 (unvault account). Every runtime
-- query is a single primary-key or unique-index lookup: at most 1 row read.
CREATE TABLE api_key (
  key_hash       TEXT PRIMARY KEY,           -- sha256 of the key; the key itself is never stored
  label          TEXT NOT NULL,
  contact        TEXT,
  daily_cap      INTEGER NOT NULL DEFAULT 500,
  used_today     INTEGER NOT NULL DEFAULT 0,
  used_day       TEXT,
  created_at     TEXT NOT NULL,
  revoked_at     TEXT
);
CREATE TABLE webhook_subscription (
  sub_id         TEXT PRIMARY KEY,
  key_hash       TEXT NOT NULL REFERENCES api_key(key_hash),
  target_url     TEXT NOT NULL,
  secret_hash    TEXT NOT NULL,              -- for signing deliveries
  watch_kind     TEXT NOT NULL,              -- family, agency, all
  watch_value    TEXT,
  created_at     TEXT NOT NULL,
  disabled_at    TEXT,
  fail_count     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX webhook_by_key ON webhook_subscription(key_hash);
