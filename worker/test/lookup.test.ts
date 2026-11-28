import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import { handle } from "../src/app.ts";
import { extractEntry, SAFE_SLUG, tailShard } from "../src/lookup.ts";
import { chunked, FIXTURE_SITE, fixtureKeys, makeDeps, req } from "./helpers.ts";

const enc = new TextEncoder();

test("tail shard and slug pattern match export.py", async () => {
  for (const [slug, hh] of Object.entries(fixtureKeys.tail_shards)) assert.equal(await tailShard(slug), hh, slug);
  assert.equal(SAFE_SLUG.source, fixtureKeys.safe_slug_pattern);
});

test("lookup of a page-tier company returns the page JSON file unchanged", async () => {
  const deps = makeDeps();
  const res = await handle(req("/api/v1/lookup?slug=big-parent-inc"), deps);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("X-Diligentic-Tier"), "page");
  assert.equal(res.headers.get("Access-Control-Allow-Origin"), "*");
  const file = readFileSync(join(FIXTURE_SITE, "api/v1/company/big-parent-inc.json"), "utf8");
  assert.equal(await res.text(), file);
  assert.deepEqual(deps.assets.calls, ["/api/v1/company/big-parent-inc.json"]);
});

test("lookup of a tail-tier company cuts its object out of the bundle", async () => {
  for (const chunk of [0, 1, 7, 64]) {
    const deps = makeDeps({}, { chunk });
    // kelvin-kelvin-corp and bigfoot-hauling-llc share bundle 9c
    for (const slug of ["kelvin-kelvin-corp", "bigfoot-hauling-llc", "middling-widgets-corp", "possibly-maybe-corp"]) {
      const res = await handle(req(`/api/v1/lookup?slug=${slug}`), deps);
      assert.equal(res.status, 200, `${slug} chunk ${chunk}`);
      assert.equal(res.headers.get("X-Diligentic-Tier"), "tail");
      const bundle = JSON.parse(readFileSync(join(FIXTURE_SITE, `api/v1/tail/${fixtureKeys.tail_shards[slug]}.json`), "utf8"));
      assert.deepEqual(await res.json(), bundle[slug]);
    }
  }
  const deps = makeDeps();
  const c = (await (await handle(req("/api/v1/lookup?slug=possibly-maybe-corp"), deps)).json()) as { records: unknown[]; possible_matches: Array<{ grade: string }> };
  assert.deepEqual(c.records, []);
  assert.deepEqual(c.possible_matches.map((r) => r.grade), ["C"]);
});

test("extractEntry ignores look-alike keys that are not top-level entries", async () => {
  const slug = "acme";
  const tricky = JSON.stringify({
    aaa: { display_name: "A", note: '"acme":{"display_name":', by_source: { acme: { records: 1 } }, slug: "aaa" },
    acme: { display_name: "Acme", records: [{ title: "}{\"\\" }], slug: "acme" },
    zed: { display_name: "Z", slug: "zed" },
  });
  for (const size of [1, 3, 1000]) {
    const text = await extractEntry(chunked(enc.encode(tricky), size), slug);
    assert.deepEqual(JSON.parse(text ?? "null"), { display_name: "Acme", records: [{ title: '}{"\\' }], slug: "acme" });
  }
  assert.equal(await extractEntry(chunked(enc.encode(tricky), 5), "nope"), null);
  assert.equal(await extractEntry(chunked(enc.encode("{}"), 5), "acme"), null);
  // An entry whose own slug field disagrees is refused.
  assert.equal(await extractEntry(chunked(enc.encode('{"acme":{"display_name":"x","slug":"other"}}'), 4), "acme"), null);
});

test("extractEntry stops reading once the object is complete", async () => {
  let pulled = 0;
  const head = enc.encode('{"acme":{"display_name":"Acme","slug":"acme"},');
  const stream = new ReadableStream<Uint8Array>({
    pull(c) {
      pulled++;
      if (pulled === 1) c.enqueue(head);
      else c.enqueue(enc.encode(`"z${pulled}":{"display_name":"x","slug":"z"},`));
      if (pulled > 10000) c.close();
    },
  });
  assert.ok(await extractEntry(stream, "acme"));
  assert.ok(pulled < 5, `pulled ${pulled} chunks`);
});

test("lookup errors", async () => {
  const deps = makeDeps();
  const cases = [
    ["/api/v1/lookup", 400, "missing_slug"],
    ["/api/v1/lookup?slug=../etc/passwd", 400, "invalid_slug"],
    ["/api/v1/lookup?slug=Big-Parent", 400, "invalid_slug"],
    ["/api/v1/lookup?slug=no-such-company", 404, "not_found"],
    ["/api/v1/lookup?slug=quiet-parent", 404, "not_found"],
  ] as const;
  for (const [path, status, code] of cases) {
    const res = await handle(req(path), deps);
    assert.equal(res.status, status, path);
    assert.equal(((await res.json()) as { error: { code: string } }).error.code, code, path);
  }
});

test("lookup responses are cached per slug and version", async () => {
  const deps = makeDeps();
  await handle(req("/api/v1/lookup?slug=bigger-fish-co"), deps);
  await deps.ctx.drain();
  const n = deps.assets.calls.length;
  const res = await handle(req("/api/v1/lookup?slug=bigger-fish-co"), deps);
  assert.equal(res.headers.get("X-Cache"), "HIT");
  assert.equal(((await res.json()) as { slug: string }).slug, "bigger-fish-co");
  assert.equal(deps.assets.calls.length, n);
  deps.versionId = "next-deploy";
  const fresh = await handle(req("/api/v1/lookup?slug=bigger-fish-co"), deps);
  assert.equal(fresh.headers.get("X-Cache"), null);
});
