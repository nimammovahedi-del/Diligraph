import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import { handle } from "../src/app.ts";
import { candidates, rank, searchKey, shardsFor, SUBSTRING_SCAN_MAX, type Manifest, type ShardRow } from "../src/search.ts";
import { FIXTURE_SITE, fixtureKeys, makeDeps, ORIGIN, req } from "./helpers.ts";

const manifest = JSON.parse(readFileSync(join(FIXTURE_SITE, "search", "manifest.json"), "utf8")) as Manifest;
const shard = (p: string) => JSON.parse(readFileSync(join(FIXTURE_SITE, "search", `${p}.json`), "utf8")) as ShardRow[];

test("searchKey agrees with export.search_key on awkward names", () => {
  for (const [name, { key }] of Object.entries(fixtureKeys.keys)) {
    assert.equal(searchKey(name), key, JSON.stringify(name));
  }
});

test("every name in every real shard is found again through the Worker's shard choice", () => {
  // The exporter files each row under a prefix of its key; the Worker must pick a shard
  // list containing that row for the row's own key.
  for (const p of manifest.shards) {
    for (const row of shard(p)) {
      const key = searchKey(row[0]);
      assert.ok(key.startsWith(p), `${row[0]} in shard ${p}`);
      const { shards } = shardsFor(key, manifest);
      assert.ok(shards.includes(p), `${row[0]} (key ${key}) not reachable: ${shards}`);
    }
  }
});

test("shard choice: longest listed prefix, and split children when the key is short", () => {
  assert.deepEqual(manifest.max_prefix, 4);
  assert.deepEqual(shardsFor("bigparent", manifest).shards, ["bigp"]);
  // "bi" was split by the exporter and has no shard of its own: read the children.
  assert.deepEqual(shardsFor("big", manifest).shards, ["bigf", "bigg", "bigk", "bigp"]);
  assert.deepEqual(shardsFor("bi", manifest), { shards: ["bib", "bigf", "bigg", "bigk", "bigp"], partial: false });
  assert.deepEqual(shardsFor("zz", manifest).shards, []);
  const many: Manifest = { shards: ["ab", "aba", "abb", "abc", "abd", "abe", "abf"], max_prefix: 3, min_query: 2 };
  assert.deepEqual(shardsFor("ab", many), { shards: ["ab", "aba", "abb", "abc", "abd"], partial: true });
});

test("ranking: exact, then prefix, then substring; best per slug; record count breaks ties", () => {
  const rows: ShardRow[] = [
    ["Acme Widgets", "acme-widgets", "tail", 1],
    ["Acme", "acme", "page", 2],
    ["Acme Holdings", "acme-holdings", "page", 9],
    ["Bacme Corp", "bacme", "tail", 50],
    ["ACME INC", "acme", "page", 2],
    ["Unrelated", "x", "tail", 99],
  ];
  const out = rank(rows, "acme");
  assert.deepEqual(out.map((o) => [o.row[1], o.match]), [
    ["acme", "exact"],
    ["acme-holdings", "prefix"],
    ["acme-widgets", "prefix"],
    ["bacme", "substring"],
  ]);
  assert.equal(rank(Array.from({ length: 50 }, (_, i) => [`Acme ${i}`, `a${i}`, "tail", i] as ShardRow), "acme").length, 20);
});

test("GET /api/v1/search returns ranked hits with page and data URLs", async () => {
  const deps = makeDeps();
  const res = await handle(req("/api/v1/search?q=Big%20Parent"), deps);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("Access-Control-Allow-Origin"), "*");
  assert.match(res.headers.get("Cache-Control") ?? "", /public, max-age=\d+/);
  const body = (await res.json()) as { results: Array<Record<string, unknown>>; key: string; notice: string };
  assert.equal(body.key, "bigparent");
  assert.deepEqual(body.results[0], {
    name: "Big Parent Inc",
    slug: "big-parent-inc",
    tier: "page",
    record_count: 3,
    records_confirmed: 3,
    url: `${ORIGIN}/c/big-parent-inc/`,
    api_url: `${ORIGIN}/api/v1/company/big-parent-inc.json`,
  });
  assert.match(body.notice, /name and location/);

  const tail = (await (await handle(req("/api/v1/search?q=bigger"), deps)).json()) as { results: Array<Record<string, unknown>> };
  assert.deepEqual(tail.results.map((r) => [r.slug, r.tier, r.url, r.api_url]), [
    ["bigger-fish-co", "tail", `${ORIGIN}/t/?s=bigger-fish-co`, `${ORIGIN}/api/v1/lookup?slug=bigger-fish-co`],
  ]);

  const big = (await (await handle(req("/api/v1/search?q=big"), deps)).json()) as { results: Array<{ slug: string }> };
  // Big Parent appears once though two of its names match; most records first.
  assert.deepEqual(big.results.map((r) => r.slug), ["big-parent-inc", "bigfoot-hauling-llc", "bigger-fish-co"]);

  const uni = (await (await handle(req("/api/v1/search?q=" + encodeURIComponent("SOCIÉTÉ générale")), deps)).json()) as { results: Array<{ slug: string }> };
  assert.equal(uni.results[0]?.slug, "societe-generale-energie-sa");
  const wide = (await (await handle(req("/api/v1/search?q=" + encodeURIComponent("ｆｕｌｌｗｉｄｔｈ")), deps)).json()) as { results: Array<{ slug: string }> };
  assert.equal(wide.results[0]?.slug, "fullwidth-holdings");
  const former = (await (await handle(req("/api/v1/search?q=old%20big%20oil"), deps)).json()) as { results: Array<{ name: string }> };
  assert.equal(former.results[0]?.name, "Old Big Oil Corp");
});

test("search errors are consistent JSON objects", async () => {
  const deps = makeDeps();
  for (const [path, status, code] of [
    ["/api/v1/search", 400, "missing_query"],
    ["/api/v1/search?q=a", 400, "query_too_short"],
    ["/api/v1/search?q=%21%21", 400, "query_too_short"],
    ["/api/v1/search?q=" + "x".repeat(201), 400, "query_too_long"],
  ] as const) {
    const res = await handle(req(path), deps);
    assert.equal(res.status, status, path);
    assert.deepEqual(((await res.json()) as { error: { code: string } }).error.code, code);
    assert.equal(res.headers.get("Content-Type"), "application/json; charset=utf-8");
  }
  const post = await handle(req("/api/v1/search?q=big", { method: "POST" }), deps);
  assert.equal(post.status, 405);
  assert.equal(post.headers.get("Allow"), "GET, HEAD");
  const pre = await handle(req("/api/v1/search?q=big", { method: "OPTIONS" }), deps);
  assert.equal(pre.status, 204);
  assert.equal(pre.headers.get("Access-Control-Allow-Origin"), "*");
});

test("anonymous search reads no D1 rows; results come from the Cache API on repeat", async () => {
  const deps = makeDeps();
  for (let i = 0; i < 10; i++) await handle(req("/api/v1/search?q=middling"), deps);
  await deps.ctx.drain();
  // The only D1 statement is the circuit breaker's once-per-isolate-day sync of usage_counter.
  assert.deepEqual(deps.db.log, ["SELECT calls, writes, keys_created FROM usage_counter WHERE day = ?1"]);
  const assetReads = deps.assets.calls.length;
  const again = await handle(req("/api/v1/search?q=MIDDLING!"), deps); // same key, same cache entry
  assert.equal(again.headers.get("X-Cache"), "HIT");
  assert.equal(deps.assets.calls.length, assetReads);
  assert.equal(again.headers.get("Access-Control-Allow-Origin"), "*");
});

test("real shards are sorted by the Worker's key, so exact and prefix matches are one run", () => {
  for (const p of manifest.shards) {
    const keys = shard(p).map((r) => searchKey(r[0]));
    assert.deepEqual(keys, [...keys].sort(), p);
  }
});

test("large shards: binary search for the prefix run, no full substring scan", () => {
  const rows: ShardRow[] = [];
  for (let i = 0; i < 20000; i++) rows.push([`Ab ${String(i).padStart(5, "0")} Co`, `s${i}`, "tail", i % 7]);
  rows.sort((a, b) => (searchKey(a[0]) < searchKey(b[0]) ? -1 : 1));
  const c = candidates(rows, searchKey("ab 1234"));
  assert.deepEqual(c.rows.map((r) => r[0]).sort(), ["Ab 12340 Co", "Ab 12341 Co", "Ab 12342 Co", "Ab 12343 Co", "Ab 12344 Co", "Ab 12345 Co", "Ab 12346 Co", "Ab 12347 Co", "Ab 12348 Co", "Ab 12349 Co"]);
  assert.equal(c.partial, true, "substring matches were not searched in a large shard");
  const small = rows.slice(0, SUBSTRING_SCAN_MAX);
  const s = candidates(small, searchKey("0001"));
  assert.equal(s.partial, false);
  assert.ok(rank(s.rows, "0001").some((h) => h.match === "substring"));
});
