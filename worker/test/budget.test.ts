import assert from "node:assert/strict";
import { test } from "node:test";

import { handle } from "../src/app.ts";
import { budgetSnapshot, configFrom, flush, resetBudgetState } from "../src/budget.ts";
import { makeDeps, postJson, req } from "./helpers.ts";

const UPSERT = /^INSERT INTO usage_counter/;

test("the global daily budget refuses API traffic with 429 and a plain JSON message", async () => {
  const deps = makeDeps({ dailyCallBudget: 5 });
  for (let i = 0; i < 5; i++) assert.equal((await handle(req("/api/v1/search?q=big"), deps)).status, 200, `call ${i}`);
  for (const r of [req("/api/v1/search?q=big"), req("/api/v1/lookup?slug=big-parent-inc"), postJson("/api/v1/keys", {}), postJson("/mcp", { jsonrpc: "2.0", id: 1, method: "ping" })]) {
    const res = await handle(r, deps);
    assert.equal(res.status, 429);
    assert.equal(res.headers.get("Content-Type"), "application/json; charset=utf-8");
    const body = (await res.json()) as { error: { status: number; code: string; message: string } };
    assert.equal(body.error.code, "daily_budget_exhausted");
    assert.equal(body.error.status, 429);
    assert.match(body.error.message, /resets at 00:00 UTC/);
    assert.equal(res.headers.get("Retry-After"), String(12 * 3600)); // clock is 12:00 UTC
  }
  // next UTC day: open again
  deps.clock.t += 12 * 3600 * 1000;
  assert.equal((await handle(req("/api/v1/search?q=big"), deps)).status, 200);
});

test("usage is written in batches, not once per request", async () => {
  const deps = makeDeps({ flushEveryCalls: 25, flushIntervalMs: 3600_000 });
  for (let i = 0; i < 100; i++) {
    await handle(req("/api/v1/search?q=middling"), deps);
    await deps.ctx.drain();
  }
  const upserts = deps.db.log.filter((s) => UPSERT.test(s)).length;
  // first call: a read-only sync; then one batch per 25 calls
  assert.equal(deps.db.log.filter((s) => s.startsWith("SELECT calls")).length, 1);
  assert.ok(upserts >= 3 && upserts <= 4, `upserts ${upserts}`);
  const row = deps.db.row<{ calls: number }>("SELECT calls FROM usage_counter WHERE day = '2026-12-01'");
  assert.ok(row.calls >= 75 && row.calls <= 100, `calls ${row.calls}`);
  assert.equal(budgetSnapshot().calls, 100);
});

test("a time-based flush picks up a quiet isolate's counts", async () => {
  const deps = makeDeps({ flushEveryCalls: 1000, flushIntervalMs: 60_000 });
  await handle(req("/api/v1/search?q=big"), deps);
  await deps.ctx.drain();
  for (let i = 0; i < 3; i++) await handle(req("/api/v1/search?q=big"), deps);
  await deps.ctx.drain();
  assert.equal(deps.db.log.filter((s) => UPSERT.test(s)).length, 0);
  deps.clock.t += 61_000;
  await handle(req("/api/v1/search?q=big"), deps);
  await deps.ctx.drain();
  assert.equal(deps.db.row<{ calls: number }>("SELECT calls FROM usage_counter").calls, 5);
});

test("each isolate sees the other isolates' flushed totals", async () => {
  const deps = makeDeps({ dailyCallBudget: 1000 });
  // Another isolate already flushed 998 calls today.
  deps.db.db.prepare("INSERT INTO usage_counter (day, calls) VALUES ('2026-12-01', 998)").run();
  assert.equal((await handle(req("/api/v1/search?q=big"), deps)).status, 200); // learns 998 after this call
  await deps.ctx.drain();
  assert.equal(budgetSnapshot().calls, 999);
  assert.equal((await handle(req("/api/v1/search?q=big"), deps)).status, 200);
  assert.equal((await handle(req("/api/v1/search?q=big"), deps)).status, 429);
});

test("per-key usage is flushed into api_key.used_today and survives a new isolate", async () => {
  const deps = makeDeps({ flushEveryCalls: 2, keyDailyCap: 4 });
  const { key } = (await (await handle(postJson("/api/v1/keys", {}), deps)).json()) as { key: string };
  const auth = { headers: { Authorization: `Bearer ${key}` } };
  for (let i = 0; i < 3; i++) {
    assert.equal((await handle(req("/api/v1/search?q=big", auth), deps)).status, 200);
    await deps.ctx.drain();
  }
  await flush(deps.db, deps.now);
  const row = deps.db.row<{ used_today: number; used_day: string }>("SELECT used_today, used_day FROM api_key");
  assert.deepEqual({ ...row }, { used_today: 3, used_day: "2026-12-01" });
  // A fresh isolate reads the key row and knows 3 of 4 calls are used.
  resetBudgetState();
  assert.equal((await handle(req("/api/v1/search?q=big", auth), deps)).status, 200);
  assert.equal((await handle(req("/api/v1/search?q=big", auth), deps)).status, 429);
  // On a new day the stored count does not apply.
  deps.clock.t += 24 * 3600 * 1000;
  resetBudgetState();
  assert.equal((await handle(req("/api/v1/search?q=big", auth), deps)).status, 200);
});

test("a failing D1 never fails a response, and the counts are kept for the next flush", async () => {
  const deps = makeDeps({ flushEveryCalls: 1 });
  deps.db.failing = true;
  assert.equal((await handle(req("/api/v1/search?q=big"), deps)).status, 200);
  await deps.ctx.drain();
  deps.db.failing = false;
  deps.clock.t += 61_000;
  await handle(req("/api/v1/search?q=big"), deps);
  await deps.ctx.drain();
  await handle(req("/api/v1/search?q=big"), deps);
  await deps.ctx.drain();
  assert.ok(deps.db.row<{ calls: number }>("SELECT calls FROM usage_counter").calls >= 2);
});

test("the write budget stops mutations before the free-tier write limit", async () => {
  const deps = makeDeps({ dailyWriteBudget: 5, keyCreatesPerIpPerHour: 100 });
  assert.equal((await handle(postJson("/api/v1/keys", {}, {}, "192.0.2.50"), deps)).status, 201); // 2 rows
  assert.equal((await handle(postJson("/api/v1/keys", {}, {}, "192.0.2.51"), deps)).status, 201); // 4 rows
  const res = await handle(postJson("/api/v1/keys", {}, {}, "192.0.2.52"), deps);
  assert.equal(res.status, 429);
  assert.equal(((await res.json()) as { error: { code: string } }).error.code, "daily_write_budget_exhausted");
  assert.equal((await handle(req("/api/v1/search?q=big"), deps)).status, 200, "reads keep working");
});

test("config defaults match the owner's budget", () => {
  const c = configFrom({});
  assert.equal(c.dailyCallBudget, 50000);
  assert.equal(c.keyDailyCap, 500);
  assert.equal(configFrom({ DAILY_CALL_BUDGET: "1200", KEY_DAILY_CAP: "-1" }).dailyCallBudget, 1200);
  assert.equal(configFrom({ KEY_DAILY_CAP: "-1" }).keyDailyCap, 500);
  assert.deepEqual(configFrom({ ALLOWED_ORIGINS: "https://a.example, https://b.example" }).allowedOrigins, ["https://a.example", "https://b.example"]);
});

test("anonymous callers get a soft per-address limit per isolate", async () => {
  const deps = makeDeps({ anonPerMinute: 2 });
  assert.equal((await handle(req("/api/v1/search?q=big", { ip: "192.0.2.80" }), deps)).status, 200);
  assert.equal((await handle(req("/api/v1/search?q=big", { ip: "192.0.2.80" }), deps)).status, 200);
  const r = await handle(req("/api/v1/search?q=big", { ip: "192.0.2.80" }), deps);
  assert.equal(r.status, 429);
  assert.equal(((await r.json()) as { error: { code: string } }).error.code, "rate_limited");
  assert.equal((await handle(req("/api/v1/search?q=big", { ip: "192.0.2.81" }), deps)).status, 200);
});
