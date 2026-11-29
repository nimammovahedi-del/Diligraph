# Diligently runtime Worker

(Identifiers such as `diligentic-worker`, `X-Diligentic-Tier`, the D1 database and the `diligentic.pages.dev` address keep the earlier name on purpose.)

**Hosting, 2026-11-28:** the site is deployed as a Cloudflare Pages project (`pages/wrangler.jsonc`, address `diligentic.pages.dev`). The data build bundles `worker/src` into `build/site/_worker.js` and copies `pages/_routes.json`, which limits the Worker to the API paths; everything else is a free static asset. `worker/wrangler.jsonc` remains for local tests (`npm run test:routing`) and describes the earlier workers.dev deployment.

One Cloudflare Worker (free plan, account "unvault") in front of the static site that
`pipeline/diligraph/export.py` writes to `build/site`. Static files are served by Cloudflare's
asset router without running the Worker. The Worker runs only for:

| Endpoint | What | Key | D1 per call |
| --- | --- | --- | --- |
| `GET /api/v1/search?q=` | Name search over the static search shards; up to 20 `{name, slug, tier, record_count, url, api_url}` | optional | 0 rows anonymous; 1 indexed row read with a key (cached per isolate for 5 min) |
| `GET /api/v1/lookup?slug=` | The company JSON, from `/api/v1/company/<slug>.json` or the tail bundle | optional | same as search |
| `POST /api/v1/keys` | Self-serve key, shown once, only its SHA-256 stored | no | 1 insert (2 rows written with its index) |
| `POST /api/v1/webhooks` | Store a subscription (cap 5 per key) | required | 1 read + batch (insert + counter update, about 4 rows written) |
| `GET /api/v1/webhooks` | List the key's subscriptions | required | 1 + at most 5 rows read through `webhook_by_key` |
| `DELETE /api/v1/webhooks/<id>` | Remove one | required | 1 read + batch (about 4 rows written) |
| `POST /mcp` | MCP server, Streamable HTTP, stateless JSON | optional | same as search |

Plus, for every isolate: one 1-row read of `usage_counter` on its first call of a UTC day, and
one batched write every `FLUSH_EVERY_CALLS` (100) calls or `FLUSH_INTERVAL_SECONDS` (60 s).
No AI, no outbound fetches: the only subrequests are to the `ASSETS` binding (and D1, Cache API).

All JSON responses: `Content-Type: application/json; charset=utf-8`; errors are always
`{"error": {"status": 404, "code": "not_found", "message": "..."}}`; GET endpoints send
`Access-Control-Allow-Origin: *` and `Cache-Control: public, max-age=300, s-maxage=3600`;
everything else `no-store`. Every Worker response carries `X-Served-By: diligentic-worker`
(the routing test uses it).

## What was verified, and where (2026-11-28)

Checked in the Cloudflare docs (developers.cloudflare.com) through the Cloudflare docs
search, and in the code of the installed Wrangler 4.169.0 / Miniflare:

- **Workers Free limits** (`/workers/platform/limits/`): 100,000 requests/day; 10 ms CPU per
  HTTP request; 128 MB memory; 50 external subrequests and 1,000 subrequests to Cloudflare
  services per request; 64 vars per Worker; static assets **20,000 files per Worker version,
  25 MiB per file**. (export.py already stops at 19,000 files and 20 MiB per file.)
- **Static assets are free** (`/workers/platform/pricing/`, `/workers/static-assets/billing-and-limitations/`):
  "Requests to static assets are free and unlimited". On the free plan, once the daily
  request limit is exceeded, requests matching `run_worker_first` get 429, while negative
  (`!/`) patterns keep serving assets.
- **`run_worker_first` as an array** (`/workers/static-assets/binding/#run_worker_first`,
  `/workers/wrangler/configuration/#assets`): patterns start with `/` or `!/`, `*` is a deep
  glob, negative patterns take precedence, at most 100 entries, Wrangler 4.20.0 or later.
  The routing decision diagram (`/workers/static-assets/routing/static-site-generation/`) shows
  that a request matching no rule and no file **still invokes the Worker** when one exists.
  Wrangler's `parseStaticRouting` and the asset router (`generateGlobOnlyRuleRegExp`: `*` becomes
  `.*`, the whole pathname must match; negatives are checked first) confirm this, and
  `test/routing.integration.ts` checks it against `wrangler dev`.
- **Workers Caching** (`/workers/cache/`): enabling `cache.enabled` bills every request,
  static assets included, as a Worker request. It is not enabled; do not enable it.
- **D1 Free** (`/d1/platform/pricing/`, changelog 2026-09-01): 5 million rows read/day,
  100,000 rows written/day, 5 GB total, 10 databases; since 2026-09-01 queries fail once a
  daily limit is reached, until 00:00 UTC. Index entries count as extra rows written.
- **Cache API** (`/workers/runtime-apis/cache/`): per data center; works on custom domains;
  **has no effect on `*.workers.dev`**. The Worker uses it opportunistically.
- **Rate Limiting binding** (`/workers/runtime-apis/bindings/rate-limit/`): GA, counts per
  Cloudflare location, approximate. The docs do not say it is included in the free plan, so
  it is not configured; the Worker uses `KEY_CREATE_LIMITER` only if you add it.
- **Version metadata binding** (`/workers/runtime-apis/bindings/version-metadata/`): used to
  key caches per deployed version, so a new data deploy never serves old cached answers.
- **MCP** (modelcontextprotocol.io/specification/versioning, `.../2026-07-28/basic/versioning`,
  `.../basic/transports/streamable-http`, `.../server/discover`, `.../changelog`): the current
  revision is **2026-07-28**, which removed `initialize`, `ping` and sessions, requires
  `_meta["io.modelcontextprotocol/protocolVersion"]` on every request plus the
  `MCP-Protocol-Version`, `Mcp-Method` and (for `tools/call`) `Mcp-Name` headers, requires
  `server/discover`, `resultType` on results and `ttlMs`/`cacheScope` on `tools/list`, and
  defines `-32020` HeaderMismatch and `-32022` UnsupportedProtocolVersion. The spec allows a
  "dual-era" server that also answers the legacy `initialize` handshake.

## Routing (wrangler.jsonc)

```
run_worker_first: /api/v1/search, /api/v1/lookup, /api/v1/keys, /api/v1/webhooks,
                  /api/v1/webhooks/*, /mcp,
                  !/*.*  !/c  !/c/*  !/t  !/t/*  !/search/*  !/api/v1/company/*  !/api/v1/tail/*
```

The negative rules send to the asset router (never the Worker) every path containing a dot
(all JSON and HTML files, `/wp-login.php`, `/.env`, `/favicon.ico`) and the static trees, so
missing files there are plain 404s at no cost. **Update 2026-11-28:** with `not_found_handling: "404-page"` the local routing test shows such a path now gets the static `404.html` without the Worker. Earlier note, **Known gap:** a dotless path outside these
(say `/admin`) that matches no file still invokes the Worker, which answers a JSON 404 and
counts it against the daily budget. Glob rules cannot express "everything except the API",
and 100 entries are not enough to enumerate it.

## Daily circuit breaker

Every Worker invocation is counted (Cloudflare bills refused ones too). Each isolate keeps
in-memory counters and adds them to the `usage_counter` row of the UTC day in one D1 batch
(`INSERT ... ON CONFLICT DO UPDATE ... RETURNING`) every 100 calls or 60 s; the batch also
adds each key's calls to `api_key.used_today`. The `RETURNING` totals tell the isolate what
all isolates have flushed. A call is refused with 429 and
`{"error": {"code": "daily_budget_exhausted", ...}}` (plus `Retry-After` until 00:00 UTC)
once `flushed total + this isolate's unflushed calls > DAILY_CALL_BUDGET` (default 50,000).
Keys: `used_today` (as read or flushed) + this isolate's unflushed calls against the key's
`daily_cap` (default 500). Key creation (per address 3/hour per isolate, 500/day overall) and
webhook changes are also refused once the day's estimated D1 writes reach
`DAILY_WRITE_BUDGET` (default 50,000 of the 100,000 free rows; flush writes are included).

Accuracy, honestly: the count is eventually consistent, not exact. Each isolate only learns
the others' calls when it flushes, so the true total can exceed the budget by up to about
100 calls per live isolate (plus calls since the last flush; a killed isolate loses up to
100 unflushed calls, which then never get counted). With the 50,000 default against
Cloudflare's 100,000/day hard limit this margin is very large. A new isolate starts with
one 1-row read, admitting its first call before it knows the total. Per-key caps can be
overshot the same way when one key is spread over many isolates; the key row is cached
5 minutes per isolate, so a revoked key keeps working up to 5 minutes. The per-address
limits are per isolate only (no storage at all), so they slow abuse rather than stop it. If
D1 fails, responses still succeed; counts are kept and retried after a 10 s back-off.

Alternatives rejected: the Cache API is per data center and does nothing on workers.dev;
KV free writes are 1,000/day; Durable Objects were ruled out; a D1 write per request would
spend the 100,000 free writes at 100,000 requests.

## CPU (10 ms per request on the free plan)

`npm run bench` (Node 22 V8, this sandbox; workerd uses the same engine, so read these as
orders of magnitude):

| Step | Median |
| --- | --- |
| `JSON.parse` of a 1 MiB search shard (`SEARCH_SHARD_BYTES`) | 2 to 6 ms (then memoised per isolate) |
| rank: binary search in the key-sorted shard + prefix run | 0.2 ms (2-letter query, 2,000-row cap: about 2 ms) |
| tail lookup, entry at the end of a 1 / 5 / 20 MiB bundle | 1.3 / 6 / 24 ms |

Search reads every row's key only in shards of at most 3,000 rows (substring matches);
larger shards answer exact and prefix matches only and say `"partial": true`. Tail lookups
cut the one object out of the stream and stop reading, but a bundle over about 5 MiB can
exceed 10 ms for slugs near its end. Recommendation for export.py (not changed here):
keep tail bundles under about 2 MiB (more than 256 bundles, or a smaller `TAIL_RECORD_CAP`)
and consider `SEARCH_SHARD_BYTES` of 256 KiB. MCP `get_company_record` parses page files up
to 3 MiB and links to larger ones instead.

## Search and lookup details

- Query key: NFKD, lower case, only `[a-z0-9]` kept, exactly `export.search_key` (tested
  against the Python output for awkward names). Shard: the longest listed shard that
  prefixes the key, as the site's own search box does; when the exporter split the key's
  range (for example `bi` into `bib`, `bigf`, ...), the child shards too, at most 5.
  Ranking: exact key, then prefix, then substring; one hit per slug; more records first.
- `url` is `/c/<slug>/` for page-tier and `/t/?s=<slug>` for tail-tier; `api_url` is the page
  JSON file or `/api/v1/lookup?slug=<slug>`.
- Lookup returns the page file byte-for-byte, or the tail object as the exporter wrote it,
  with `X-Diligentic-Tier`.

## MCP

`POST /mcp`, JSON responses only (no SSE), no sessions, no Durable Objects. Implemented
versions: **2026-07-28** (modern: `server/discover`, `tools/list`, `tools/call`; header/body
validation; `resultType`, `ttlMs`, `cacheScope`, `_meta` serverInfo) and the legacy
**2025-11-25, 2025-06-18, 2025-03-26** (`initialize`, `ping`, `tools/list`, `tools/call`,
notifications answered 202; no `Mcp-Session-Id` is issued). `ping` is legacy only because
2026-07-28 removed it. GET/DELETE answer 405. `Origin`, when present, must be the Worker's
own origin or listed in `ALLOWED_ORIGINS` (403 otherwise). Errors: -32700 parse, -32600
invalid request (and batches), -32601 unknown method (HTTP 404 in modern), -32602 invalid
params / unknown tool, -32020 header mismatch, -32022 unsupported version (with `supported`).

Tools: `search_companies(query)`, `get_company_record(slug)`, `list_top_companies(limit)`.
Every result (text and `structuredContent`) carries the fixed notice that matches are made
by name and location from public records, graded A/B (shown) or C (possible, unconfirmed).
`get_company_record` lists A/B records and, separately, possible matches labelled NOT
CONFIRMED; every record has `official_source_url` and its grade explained (export's
`GRADE_TEXT`); records before recorded ownership carry the exporter's label.

## Webhooks

The Worker only stores subscriptions; a GitHub Actions job will deliver. Body:
`{"url": "https://...", "events": ["record.published"], "companies": ["slug", ...]}`
(`events` from `record.published`, `record.updated`, `record.withdrawn`, default all;
`companies` optional, at most 50 slugs, absent = all). URL rules: https only, default port,
no credentials, no fragment, at most 2,000 characters, no IP literal in private, loopback,
link-local, CGNAT, multicast, documentation or reserved ranges (IPv4, IPv6, IPv4-mapped,
6to4, Teredo), no `localhost` or single-label names or internal suffixes (`.local`,
`.internal`, `.home.arpa`, ...). The Worker cannot resolve DNS, so **the delivery job must
resolve each host, refuse private addresses and connect to the address it checked**.

Signing: the secret is `whsec_` + base64url(HMAC-SHA256(WEBHOOK_SIGNING_KEY,
"diligraph-webhook-v1:" + id)), returned once at creation; D1 keeps only its SHA-256
(`secret_hash`). The delivery job, given the same `WEBHOOK_SIGNING_KEY`, derives each secret
from the id and can check it against `secret_hash`.

## Schema changes (db/runtime-d1.sql)

- `api_key.webhook_count`: the 5-per-key cap is checked from the key row already read for
  authentication, and enforced atomically by a guarded `UPDATE ... WHERE webhook_count < 5`
  in the same batch as the insert, instead of counting subscriptions on every request.
- `webhook_subscription`: `watch_kind`/`watch_value` replaced by `company_slugs` (JSON array
  or NULL) and `event_types` (JSON array), which is what the subscription needs to hold.
  `secret_hash` now holds the hash of the derived secret.
- New `usage_counter` (one row per UTC day, `WITHOUT ROWID` so an upsert is one row written)
  for the batched daily counters.
- `api_key.contact` is kept but never written (keys need no contact).
  `tests/test_schema.py` was updated for the new table.

## Tests

```
cd worker
npm ci
npm run typecheck      # src with Workers types, tests with Node types
npm test               # node --test, TypeScript run directly by Node 22.18+ (type stripping)
npm run test:routing   # starts `wrangler dev` (local workerd) on the fixture site
npm run fixture        # rebuild test/fixtures with the real exporter (CI checks it is current)
```

`test/fixtures/site` is a real `export.run` output (page_families=2, 23 families, a tiny
shard size so shards split) made by `scripts/make_fixture.py` from the Python test fixture
plus some awkward names; `search_keys.json` holds Python's `search_key` and `tail_shard`
results. Fakes: assets read from that directory, D1 is real SQLite (`node:sqlite`) with
`db/runtime-d1.sql`, the Cache API is a Map.

## First deploy

Not done by this change. With the site built into `build/site` (run the data build, or
download the `site` artifact of the "Data build" workflow into `build/site`):

```
cd worker
npm ci
export CLOUDFLARE_ACCOUNT_ID=...   # the unvault account (npx wrangler whoami lists it)
export CLOUDFLARE_API_TOKEN=...    # or: npx wrangler login
npx wrangler d1 create diligentic-runtime          # put the printed id in wrangler.jsonc
npx wrangler d1 execute diligentic-runtime --remote --file=../db/runtime-d1.sql
openssl rand -base64 32 | npx wrangler secret put WEBHOOK_SIGNING_KEY
npx wrangler deploy --dry-run --outdir dist       # check bindings and file count
npx wrangler deploy
```

Keep the same `WEBHOOK_SIGNING_KEY` as a GitHub Actions secret for the future delivery job.
For the Cache API to do anything, attach a custom domain (dashboard, or `routes` in
wrangler.jsonc); on `*.workers.dev` it is a no-op and everything still works.
