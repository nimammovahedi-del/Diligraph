// Checks wrangler.jsonc: the Worker runs only for the API paths, everything the exporter
// writes is served from static assets, and nothing account-specific or secret is in it.
// routing.integration.ts checks the same against the real asset router in `wrangler dev`.

import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { test } from "node:test";

import { WORKER_PATHS } from "../src/app.ts";
import { FIXTURE_SITE, REPO } from "./helpers.ts";
import { config, decide } from "./wrangler-config.ts";

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n);
    return statSync(p).isDirectory() ? files(p) : [p];
  });
}

const rules: string[] = config.assets.run_worker_first;

test("the positive run_worker_first rules are exactly the Worker's endpoints", () => {
  assert.deepEqual(rules.filter((r) => r.startsWith("/")), WORKER_PATHS);
  assert.ok(rules.length <= 100);
});

test("API paths invoke the Worker", () => {
  for (const p of ["/api/v1/search", "/api/v1/lookup", "/api/v1/keys", "/api/v1/webhooks", "/api/v1/webhooks/wh_abcdefghijklmnopqrstuv", "/mcp"]) {
    assert.equal(decide(p, rules), "worker", p);
  }
});

test("every file the exporter writes, and its URLs, are served from assets without the Worker", () => {
  // _headers is a rules file read by Cloudflare at deploy time; it is not served.
  const all = files(FIXTURE_SITE).map((f) => "/" + relative(FIXTURE_SITE, f).split("\\").join("/")).filter((f) => f !== "/_headers");
  assert.ok(all.length > 280);
  const urls = new Set<string>();
  for (const f of all) {
    urls.add(f);
    if (f.endsWith("/index.html")) {
      urls.add(f.slice(0, -"index.html".length)); // /c/x/ and /
      if (f !== "/index.html") urls.add(f.slice(0, -"/index.html".length)); // /c/x (redirects to /c/x/)
    }
  }
  for (const u of urls) {
    const d = decide(u, rules);
    if (u === "/") assert.equal(d, "fallback", "/ matches index.html, so the Worker does not run");
    else assert.equal(d, "assets", u);
  }
  // Missing files under the static trees and anything with a dot never reach the Worker.
  for (const p of ["/companies", "/companies/", "/method/", "/docs/", "/assets/nope", "/c/nope/", "/c/nope", "/t/", "/search/zz.json", "/api/v1/company/nope.json", "/api/v1/tail/zz.json", "/wp-login.php", "/.env", "/favicon.ico", "/api/v1/search.json", "/mcp.json"]) {
    assert.equal(decide(p, rules), "assets", p);
  }
  // Known gap: a dotless path outside these trees with no file reaches the Worker (404 JSON).
  assert.equal(decide("/admin", rules), "fallback");
});

test("assets, D1 and account settings", () => {
  assert.equal(config.assets.directory, "../build/site");
  assert.equal(config.assets.binding, "ASSETS");
  assert.equal(config.account_id, undefined, "account_id comes from CLOUDFLARE_ACCOUNT_ID");
  assert.equal(config.cache, undefined, "Workers Caching would bill static asset requests");
  assert.equal(config.d1_databases[0].binding, "DB");
  assert.match(config.d1_databases[0].database_id, /^[0-9a-f-]{36}$/);
  assert.match(config.compatibility_date, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(config.vars.DAILY_CALL_BUDGET, "50000");
  assert.equal(config.vars.KEY_DAILY_CAP, "500");
  assert.equal(config.vars.WEBHOOK_SIGNING_KEY, undefined, "secrets are not vars");
});

test("no email address or secret-looking value in the worker sources and config", () => {
  const root = join(REPO, "worker");
  const mine = ["wrangler.jsonc", "package.json", "README.md", ...readdirSync(join(root, "src")).map((f) => `src/${f}`), ...readdirSync(join(root, "test")).filter((f) => f.endsWith(".ts")).map((f) => `test/${f}`)];
  for (const f of mine) {
    const text = readFileSync(join(root, f), "utf8");
    assert.equal(/[\w.+-]+@[\w-]+\.[a-z]{2,}\b/i.test(text.replace(/@cloudflare\/workers-types|@types\/node/g, "").replace(/:\/\/[^\s"'@\/]*@/g, "://") /* URL credentials in webhook tests */), false, `email-like text in ${f}`);
    assert.equal(/\b(sk|pk|ghp|xox[bp])_[A-Za-z0-9]{16,}/.test(text), false, `token-like text in ${f}`);
  }
});
