import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";

import { handle } from "../src/app.ts";
import { cleanLabel, presentedKey } from "../src/keys.ts";
import { makeDeps, postJson, req, type TestDeps } from "./helpers.ts";

async function newKey(deps: TestDeps, ip = "198.51.100.7", body: unknown = {}): Promise<Response> {
  return handle(postJson("/api/v1/keys", body, {}, ip), deps);
}

test("key creation returns the key once and stores only its SHA-256 hash", async () => {
  const deps = makeDeps();
  const res = await newKey(deps, undefined, { label: "  my <b>tool</b>\n" });
  assert.equal(res.status, 201);
  assert.equal(res.headers.get("Cache-Control"), "no-store");
  const body = (await res.json()) as { key: string; label: string; daily_cap: number };
  assert.match(body.key, /^dg_[A-Za-z0-9_-]{43}$/);
  assert.equal(body.label, "my btool/b");
  assert.equal(body.daily_cap, 500);
  const rows = deps.db.rows<Record<string, unknown>>("SELECT * FROM api_key");
  assert.equal(rows.length, 1);
  assert.equal(rows[0].key_hash, createHash("sha256").update(body.key).digest("hex"));
  assert.equal(rows[0].contact, null);
  assert.ok(!JSON.stringify(rows).includes(body.key.slice(3)), "the key itself is not stored");
  const second = (await (await newKey(deps)).json()) as { key: string };
  assert.notEqual(second.key, body.key);
});

test("key creation needs a JSON body type and is throttled per address without D1 writes", async () => {
  const deps = makeDeps({ keyCreatesPerIpPerHour: 2 });
  const plain = await handle(req("/api/v1/keys", { method: "POST", body: "{}", headers: { "Content-Type": "text/plain" } }), deps);
  assert.equal(plain.status, 415);
  assert.equal((await newKey(deps, "192.0.2.1")).status, 201);
  assert.equal((await newKey(deps, "192.0.2.1")).status, 201);
  const writesBefore = deps.db.log.filter((s) => s.startsWith("INSERT INTO api_key")).length;
  const third = await newKey(deps, "192.0.2.1");
  assert.equal(third.status, 429);
  assert.equal(((await third.json()) as { error: { code: string } }).error.code, "key_creation_throttled");
  assert.equal(third.headers.get("Retry-After"), "3600");
  assert.equal(deps.db.log.filter((s) => s.startsWith("INSERT INTO api_key")).length, writesBefore, "a refused attempt writes nothing");
  assert.equal((await newKey(deps, "192.0.2.2")).status, 201, "another address is not affected");
  deps.clock.t += 3600 * 1000;
  assert.equal((await newKey(deps, "192.0.2.1")).status, 201, "the next hour is allowed again");
  assert.equal((await handle(req("/api/v1/keys"), deps)).status, 405);
});

test("a daily cap on key creation protects the D1 write budget", async () => {
  const deps = makeDeps({ keyCreatesPerDay: 2, keyCreatesPerIpPerHour: 100 });
  assert.equal((await newKey(deps, "192.0.2.10")).status, 201);
  assert.equal((await newKey(deps, "192.0.2.11")).status, 201);
  const res = await newKey(deps, "192.0.2.12");
  assert.equal(res.status, 429);
  assert.equal(((await res.json()) as { error: { code: string } }).error.code, "key_creation_budget_exhausted");
});

test("the optional rate-limiting binding is consulted when configured", async () => {
  const deps = makeDeps();
  deps.keyLimiter = { limit: async () => ({ success: false }) };
  const res = await newKey(deps);
  assert.equal(res.status, 429);
  assert.equal(deps.db.rows("SELECT * FROM api_key").length, 0);
});

test("keys are optional for search; a presented key costs at most one indexed row read", async () => {
  const deps = makeDeps();
  const { key } = (await (await newKey(deps)).json()) as { key: string };
  await deps.ctx.drain();
  deps.db.log.length = 0;
  const auth = { headers: { Authorization: `Bearer ${key}` } };
  assert.equal((await handle(req("/api/v1/search?q=big", auth), deps)).status, 200);
  assert.deepEqual(deps.db.log, ["SELECT key_hash, daily_cap, used_today, used_day, webhook_count, revoked_at FROM api_key WHERE key_hash = ?1"]);
  const plan = deps.db.rows<{ detail: string }>("EXPLAIN QUERY PLAN SELECT key_hash, daily_cap, used_today, used_day, webhook_count, revoked_at FROM api_key WHERE key_hash = ?1", "x");
  assert.match(plan.map((p) => p.detail).join(";"), /USING INDEX sqlite_autoindex_api_key_1 \(key_hash=\?\)/);
  // cached per isolate: the next calls read nothing
  assert.equal((await handle(req("/api/v1/lookup?slug=big-parent-inc", { headers: { "X-API-Key": key } }), deps)).status, 200);
  assert.equal(deps.db.log.length, 1);
});

test("unknown, malformed or revoked keys are refused rather than downgraded", async () => {
  const deps = makeDeps();
  const { key } = (await (await newKey(deps)).json()) as { key: string };
  const bad = await handle(req("/api/v1/search?q=big", { headers: { Authorization: "Bearer dg_" + "A".repeat(43) } }), deps);
  assert.equal(bad.status, 401);
  assert.equal(bad.headers.get("WWW-Authenticate"), 'Bearer realm="diligentic"');
  assert.equal(((await bad.json()) as { error: { code: string } }).error.code, "invalid_api_key");
  assert.equal((await handle(req("/api/v1/search?q=big", { headers: { Authorization: "Bearer nope" } }), deps)).status, 401);
  deps.db.db.prepare("UPDATE api_key SET revoked_at = 'x'").run();
  assert.equal((await handle(req("/api/v1/search?q=big", { headers: { Authorization: `Bearer ${key}` } }), deps)).status, 401);
});

test("per-key daily cap", async () => {
  const deps = makeDeps({ keyDailyCap: 3 });
  const { key } = (await (await newKey(deps)).json()) as { key: string };
  const auth = { headers: { Authorization: `Bearer ${key}` } };
  for (let i = 0; i < 3; i++) assert.equal((await handle(req("/api/v1/search?q=big", auth), deps)).status, 200);
  const res = await handle(req("/api/v1/search?q=big", auth), deps);
  assert.equal(res.status, 429);
  assert.equal(((await res.json()) as { error: { code: string } }).error.code, "key_daily_cap");
  assert.ok(Number(res.headers.get("Retry-After")) > 0);
  // anonymous calls still work
  assert.equal((await handle(req("/api/v1/search?q=big"), deps)).status, 200);
});

test("presentedKey and cleanLabel", () => {
  const k = "dg_" + "a".repeat(43);
  assert.equal(presentedKey(new Request("https://x/", { headers: { Authorization: `Bearer ${k}` } })), k);
  assert.equal(presentedKey(new Request("https://x/", { headers: { "X-API-Key": k } })), k);
  assert.equal(presentedKey(new Request("https://x/")), "");
  assert.equal(presentedKey(new Request("https://x/", { headers: { "X-API-Key": "dg_short" } })), null);
  assert.equal(cleanLabel(undefined), "self-serve key");
  assert.equal(cleanLabel("x".repeat(100)).length, 60);
});
