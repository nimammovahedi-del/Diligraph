// End-to-end check against the real asset router: runs `wrangler dev` (local workerd, no
// network, no Cloudflare account) with wrangler.jsonc pointed at the fixture site, then
// checks which requests the Worker answered (it stamps X-Served-By on every response).
//
//   npm run test:routing
//
// Needs the wrangler devDependency installed (it brings workerd). Not part of `npm test`
// because it starts a server; CI runs it as a separate step.

import assert from "node:assert/strict";
import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";

import { config } from "./wrangler-config.ts";
import { FIXTURE_SITE, REPO } from "./helpers.ts";

const WORKER = join(REPO, "worker");
const WRANGLER = join(WORKER, "node_modules", ".bin", "wrangler");
const PORT = 8700 + Math.floor(Math.random() * 200);
const BASE = `http://127.0.0.1:${PORT}`;
let dir = "";
let proc: ChildProcess | undefined;
let log = "";

before(async () => {
  dir = mkdtempSync(join(tmpdir(), "diligentic-routing-"));
  const cfg = {
    ...config,
    $schema: undefined,
    main: join(WORKER, "src", "index.ts"),
    assets: { ...config.assets, directory: FIXTURE_SITE },
    vars: { ...config.vars, ANON_PER_MINUTE: "10000" },
  };
  writeFileSync(join(dir, "wrangler.json"), JSON.stringify(cfg, null, 1));
  writeFileSync(join(dir, ".dev.vars"), "WEBHOOK_SIGNING_KEY=local-test-key-not-a-secret\n");
  const env = { ...process.env, WRANGLER_SEND_METRICS: "false", CI: "1", NO_COLOR: "1" };
  const d1 = spawnSync(WRANGLER, ["d1", "execute", "DB", "--local", "--config", join(dir, "wrangler.json"), "--persist-to", join(dir, "state"), "--file", join(REPO, "db", "runtime-d1.sql")], { env, encoding: "utf8" });
  assert.equal(d1.status, 0, d1.stderr + d1.stdout);
  proc = spawn(WRANGLER, ["dev", "--config", join(dir, "wrangler.json"), "--persist-to", join(dir, "state"), "--port", String(PORT), "--ip", "127.0.0.1", "--show-interactive-dev-session=false"], { env, cwd: dir });
  proc.stdout?.on("data", (b) => (log += b));
  proc.stderr?.on("data", (b) => (log += b));
  const deadline = Date.now() + 60_000;
  for (;;) {
    try {
      const r = await fetch(`${BASE}/api/v1/index.json`);
      if (r.status === 200) break;
    } catch {
      // not up yet
    }
    if (Date.now() > deadline) throw new Error("wrangler dev did not start:\n" + log);
    await new Promise((r) => setTimeout(r, 300));
  }
});

after(() => {
  proc?.kill("SIGTERM");
  if (dir) rmSync(dir, { recursive: true, force: true });
});

async function servedBy(path: string, init: RequestInit = {}): Promise<{ status: number; worker: boolean }> {
  const r = await fetch(BASE + path, { redirect: "manual", ...init });
  await r.arrayBuffer();
  return { status: r.status, worker: r.headers.get("X-Served-By") === "diligentic-worker" };
}

test("static files and static paths never invoke the Worker", async () => {
  const paths = [
    "/", "/index.html", "/c/big-parent-inc/", "/c/big-parent-inc", "/t/", "/t", "/t/?s=bigger-fish-co",
    "/api/v1/index.json", "/api/v1/companies.json", "/api/v1/company/big-parent-inc.json", "/api/v1/tail/9c.json",
    "/search/manifest.json", "/search/bigp.json",
    // missing files: answered by the asset router, still without the Worker
    "/c/no-such/", "/c", "/api/v1/company/no-such.json", "/search/zz.json", "/wp-login.php", "/.env", "/favicon.ico",
  ];
  for (const p of paths) {
    for (const mode of ["navigate", "cors"]) {
      const r = await servedBy(p, { headers: { "Sec-Fetch-Mode": mode } });
      assert.equal(r.worker, false, `${p} (${mode}) was handled by the Worker (status ${r.status})`);
    }
  }
  assert.equal((await servedBy("/api/v1/company/big-parent-inc.json")).status, 200);
  assert.equal((await servedBy("/c/no-such/")).status, 404);
});

test("API paths invoke the Worker", async () => {
  const s = await fetch(`${BASE}/api/v1/search?q=big`);
  assert.equal(s.headers.get("X-Served-By"), "diligentic-worker");
  assert.equal(s.status, 200);
  const body = (await s.json()) as { results: Array<{ slug: string }> };
  assert.equal(body.results[0]?.slug, "big-parent-inc");
  const l = await fetch(`${BASE}/api/v1/lookup?slug=kelvin-kelvin-corp`);
  assert.equal(l.status, 200);
  assert.equal(((await l.json()) as { slug: string }).slug, "kelvin-kelvin-corp");
  const k = await fetch(`${BASE}/api/v1/keys`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  assert.equal(k.status, 201, await k.clone().text());
  const { key } = (await k.json()) as { key: string };
  const w = await fetch(`${BASE}/api/v1/webhooks`, { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${key}` }, body: JSON.stringify({ url: "https://hooks.example.com/x" }) });
  assert.equal(w.status, 201, await w.clone().text());
  const list = await fetch(`${BASE}/api/v1/webhooks`, { headers: { Authorization: `Bearer ${key}` } });
  assert.equal(((await list.json()) as { webhooks: unknown[] }).webhooks.length, 1);
  const m = await fetch(`${BASE}/mcp`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/call", "Mcp-Name": "get_company_record" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "get_company_record", arguments: { slug: "big-parent-inc" }, _meta: { "io.modelcontextprotocol/protocolVersion": "2026-07-28" } } }),
  });
  assert.equal(m.status, 200);
  const out = (await m.json()) as { result: { structuredContent: { records: Array<{ official_source_url: string }> } } };
  assert.equal(out.result.structuredContent.records.length, 3);
  for (const p of ["/mcp", "/api/v1/webhooks/wh_x"]) assert.equal((await servedBy(p)).worker, true, p);
  // with not_found_handling "404-page", a dotless unknown path gets the static 404 page, not the Worker
  const gap = await servedBy("/admin");
  assert.deepEqual(gap, { status: 404, worker: false });
});
