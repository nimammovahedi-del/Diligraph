import assert from "node:assert/strict";
import { createHash, createHmac } from "node:crypto";
import { test } from "node:test";

import { handle } from "../src/app.ts";
import { noteWebhookCount } from "../src/budget.ts";
import { parseSubscription, validateWebhookUrl } from "../src/webhooks.ts";
import { makeDeps, postJson, req, type TestDeps } from "./helpers.ts";

const SIGNING_KEY = "test-signing-key-not-a-real-secret";

test("webhook URL validation rejects unsafe targets", () => {
  const rejected = [
    "http://hooks.example.com/x",
    "ftp://hooks.example.com/x",
    "https://localhost/x",
    "https://LOCALHOST./x",
    "https://api.localhost/x",
    "https://printer.local/x",
    "https://intranet/x",
    "https://127.0.0.1/x",
    "https://127.1/x",
    "https://2130706433/x",
    "https://0x7f000001/x",
    "https://10.0.0.5/x",
    "https://10.255.255.255/x",
    "https://172.16.0.1/x",
    "https://172.31.255.1/x",
    "https://192.168.1.1/x",
    "https://169.254.169.254/latest/meta-data",
    "https://100.64.0.1/x",
    "https://0.0.0.0/x",
    "https://224.0.0.1/x",
    "https://[::1]/x",
    "https://[0:0:0:0:0:0:0:1]/x",
    "https://[::]/x",
    "https://[fe80::1]/x",
    "https://[fd00::1]/x",
    "https://[::ffff:127.0.0.1]/x",
    "https://[::ffff:10.0.0.1]/x",
    "https://[2001:db8::1]/x",
    "https://user:pass@hooks.example.com/x",
    "https://user@hooks.example.com/x",
    "https://hooks.example.com:8443/x",
    "https://hooks.example.com/x#frag",
    "https://hooks.example.com/a b",
    "https://hooks.example.com\\@evil.example/x",
    "https://metadata.google.internal/x",
    "https://router.home.arpa/x",
    "https://hooks.example.com/" + "a".repeat(2000),
    "",
    "not a url",
    42,
    null,
  ];
  for (const u of rejected) assert.equal(validateWebhookUrl(u).ok, false, String(u));
  for (const u of ["https://hooks.example.com/diligentic", "https://hooks.example.com:443/x?y=1", "https://8.8.8.8/x", "https://[2606:4700::1111]/x", "https://Example.COM/Path"]) {
    assert.equal(validateWebhookUrl(u).ok, true, u);
  }
  const r = validateWebhookUrl("https://Example.COM:443/Path");
  assert.deepEqual(r, { ok: true, url: "https://example.com/Path" });
});

test("subscription body validation", () => {
  assert.deepEqual(parseSubscription({ url: "https://h.example.com/x" }), { ok: true, url: "https://h.example.com/x", events: ["record.published", "record.updated", "record.withdrawn"], companies: null });
  assert.deepEqual(parseSubscription({ url: "https://h.example.com/x", events: ["record.withdrawn", "record.withdrawn"], companies: ["b-co", "a-co"] }), {
    ok: true,
    url: "https://h.example.com/x",
    events: ["record.withdrawn"],
    companies: ["a-co", "b-co"],
  });
  for (const body of [
    { url: "https://h.example.com/x", events: [] },
    { url: "https://h.example.com/x", events: ["everything"] },
    { url: "https://h.example.com/x", events: "record.updated" },
    { url: "https://h.example.com/x", companies: ["../x"] },
    { url: "https://h.example.com/x", companies: Array.from({ length: 51 }, (_, i) => `c${i}`) },
  ]) {
    assert.equal(parseSubscription(body).ok, false, JSON.stringify(body).slice(0, 80));
  }
});

async function keyFor(deps: TestDeps, ip = "198.51.100.20"): Promise<string> {
  const r = await handle(postJson("/api/v1/keys", {}, {}, ip), deps);
  return ((await r.json()) as { key: string }).key;
}

const sub = (key: string, body: unknown) => postJson("/api/v1/webhooks", body, { Authorization: `Bearer ${key}` });

test("webhooks need a key", async () => {
  const deps = makeDeps();
  for (const r of [req("/api/v1/webhooks"), postJson("/api/v1/webhooks", { url: "https://h.example.com/x" }), req("/api/v1/webhooks/wh_" + "a".repeat(22), { method: "DELETE" })]) {
    const res = await handle(r, deps);
    assert.equal(res.status, 401);
    assert.equal(((await res.json()) as { error: { code: string } }).error.code, "api_key_required");
  }
});

test("subscribe, list and unsubscribe; the signing secret is returned once and only hashed", async () => {
  const deps = makeDeps();
  const key = await keyFor(deps);
  const res = await handle(sub(key, { url: "https://hooks.example.com/dg", events: ["record.published"], companies: ["big-parent-inc"] }), deps);
  assert.equal(res.status, 201);
  const created = (await res.json()) as { id: string; signing_secret: string; url: string; events: string[]; companies: string[] };
  assert.match(created.id, /^wh_[A-Za-z0-9_-]{22}$/);
  const expected = "whsec_" + createHmac("sha256", SIGNING_KEY).update("diligentic-webhook-v1:" + created.id).digest("base64url");
  assert.equal(created.signing_secret, expected, "the delivery job can derive the same secret from the id");
  const row = deps.db.row<Record<string, unknown>>("SELECT * FROM webhook_subscription");
  assert.equal(row.secret_hash, createHash("sha256").update(created.signing_secret).digest("hex"));
  assert.ok(!JSON.stringify(row).includes(created.signing_secret));
  assert.equal(row.company_slugs, '["big-parent-inc"]');
  assert.equal(row.event_types, '["record.published"]');
  assert.equal(deps.db.row<{ webhook_count: number }>("SELECT webhook_count FROM api_key").webhook_count, 1);

  const list = await handle(req("/api/v1/webhooks", { headers: { Authorization: `Bearer ${key}` } }), deps);
  assert.equal(list.status, 200);
  assert.equal(list.headers.get("Access-Control-Allow-Origin"), "*");
  const listed = (await list.json()) as { webhooks: Array<Record<string, unknown>>; limit: number };
  assert.deepEqual(listed.webhooks, [
    { id: created.id, url: "https://hooks.example.com/dg", events: ["record.published"], companies: ["big-parent-inc"], created_at: "2026-12-01T12:00:00.000Z", disabled: false, fail_count: 0 },
  ]);
  assert.ok(!JSON.stringify(listed).includes("whsec_"));

  // another key cannot delete it
  const other = await keyFor(deps, "198.51.100.21");
  const foreign = await handle(req(`/api/v1/webhooks/${created.id}`, { method: "DELETE", headers: { Authorization: `Bearer ${other}` } }), deps);
  assert.equal(foreign.status, 404);
  const del = await handle(req(`/api/v1/webhooks/${created.id}`, { method: "DELETE", headers: { Authorization: `Bearer ${key}` } }), deps);
  assert.equal(del.status, 204);
  assert.equal(deps.db.rows("SELECT * FROM webhook_subscription").length, 0);
  assert.equal(deps.db.row<{ webhook_count: number }>("SELECT webhook_count FROM api_key WHERE key_hash = ?", createHash("sha256").update(key).digest("hex")).webhook_count, 0);
  const again = await handle(req(`/api/v1/webhooks/${created.id}`, { method: "DELETE", headers: { Authorization: `Bearer ${key}` } }), deps);
  assert.equal(again.status, 404);
});

test("at most five subscriptions per key, enforced in the database too", async () => {
  const deps = makeDeps();
  const key = await keyFor(deps);
  const ids: string[] = [];
  for (let i = 0; i < 5; i++) {
    const r = await handle(sub(key, { url: `https://hooks.example.com/${i}` }), deps);
    assert.equal(r.status, 201);
    ids.push(((await r.json()) as { id: string }).id);
  }
  const sixth = await handle(sub(key, { url: "https://hooks.example.com/6" }), deps);
  assert.equal(sixth.status, 409);
  assert.equal(((await sixth.json()) as { error: { code: string } }).error.code, "webhook_limit");
  assert.equal(deps.db.rows("SELECT * FROM webhook_subscription").length, 5);

  // Even when this isolate's cached count is stale (another isolate added some), the guarded
  // UPDATE inside the batch refuses the sixth row.
  deps.db.db.prepare("UPDATE api_key SET webhook_count = 5").run();
  noteWebhookCount(createHash("sha256").update(key).digest("hex"), -5);
  const raced = await handle(sub(key, { url: "https://hooks.example.com/7" }), deps);
  assert.equal(raced.status, 409);
  assert.equal(deps.db.rows("SELECT * FROM webhook_subscription").length, 5);

  const del = await handle(req(`/api/v1/webhooks/${ids[0]}`, { method: "DELETE", headers: { Authorization: `Bearer ${key}` } }), deps);
  assert.equal(del.status, 204);
  assert.equal((await handle(sub(key, { url: "https://hooks.example.com/8" }), deps)).status, 201);
});

test("invalid subscriptions and a missing signing key", async () => {
  const deps = makeDeps();
  const key = await keyFor(deps);
  const bad = await handle(sub(key, { url: "http://hooks.example.com/x" }), deps);
  assert.equal(bad.status, 400);
  const e = (await bad.json()) as { error: { code: string; message: string; status: number } };
  assert.deepEqual(e.error, { status: 400, code: "invalid_subscription", message: "url must use https." });
  const noKey = makeDeps({}, { signingKey: "" });
  noKey.signingKey = undefined;
  const k2 = await keyFor(noKey);
  assert.equal((await handle(sub(k2, { url: "https://hooks.example.com/x" }), noKey)).status, 503);
  assert.equal((await handle(req("/api/v1/webhooks", { method: "PUT", headers: { Authorization: `Bearer ${key}` } }), deps)).status, 405);
});

test("listing a key's webhooks uses the key index", () => {
  const deps = makeDeps();
  const plan = deps.db.rows<{ detail: string }>(
    "EXPLAIN QUERY PLAN SELECT sub_id FROM webhook_subscription WHERE key_hash = ?1 ORDER BY created_at, sub_id LIMIT 10",
    "x",
  );
  assert.match(plan.map((p) => p.detail).join(";"), /USING INDEX webhook_by_key/);
});
