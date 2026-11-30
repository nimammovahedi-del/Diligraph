import assert from "node:assert/strict";
import { test } from "node:test";

import { handle } from "../src/app.ts";
import { GRADE_TEXT, NOTICE } from "../src/mcp.ts";
import { fixtureKeys, makeDeps, ORIGIN, req, type TestDeps } from "./helpers.ts";

const MODERN = "2026-07-28";
const clientMeta = { "io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientInfo": { name: "test", version: "1" }, "io.modelcontextprotocol/clientCapabilities": {} };

function mcp(body: unknown, headers: Record<string, string> = {}): Request {
  return req("/mcp", {
    method: "POST",
    body: typeof body === "string" ? body : JSON.stringify(body),
    headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", ...headers },
  });
}

function modern(method: string, params: Record<string, unknown> = {}, id: number | string = 1, extra: Record<string, string> = {}): Request {
  const headers: Record<string, string> = { "MCP-Protocol-Version": MODERN, "Mcp-Method": method, ...extra };
  if (method === "tools/call" && typeof params.name === "string" && !("Mcp-Name" in extra)) headers["Mcp-Name"] = params.name;
  return mcp({ jsonrpc: "2.0", id, method, params: { ...params, _meta: clientMeta } }, headers);
}

async function rpc(deps: TestDeps, r: Request): Promise<{ status: number; body: { id?: unknown; result?: Record<string, any>; error?: { code: number; message: string; data?: any } } }> {
  const res = await handle(r, deps);
  const text = await res.text();
  return { status: res.status, body: text ? JSON.parse(text) : {} };
}

test("legacy handshake: initialize, notifications/initialized, ping, tools/list", async () => {
  const deps = makeDeps();
  const init = await rpc(deps, mcp({ jsonrpc: "2.0", id: 0, method: "initialize", params: { protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "c", version: "1" } } }));
  assert.equal(init.status, 200);
  assert.equal(init.body.result?.protocolVersion, "2025-11-25");
  assert.deepEqual(init.body.result?.capabilities, { tools: { listChanged: false } });
  assert.equal(init.body.result?.serverInfo.name, "diligentic");
  const res = await handle(mcp({ jsonrpc: "2.0", id: 0, method: "initialize", params: { protocolVersion: "2025-06-18" } }), deps);
  assert.equal(res.headers.get("Mcp-Session-Id"), null, "stateless: no session");
  assert.equal(((await res.json()) as { result: { protocolVersion: string } }).result.protocolVersion, "2025-06-18");
  const old = await rpc(deps, mcp({ jsonrpc: "2.0", id: 0, method: "initialize", params: { protocolVersion: "2024-11-05" } }));
  assert.equal(old.body.result?.protocolVersion, "2025-11-25", "unknown requested version: server proposes its latest legacy one");

  const note = await handle(mcp({ jsonrpc: "2.0", method: "notifications/initialized" }, { "MCP-Protocol-Version": "2025-11-25" }), deps);
  assert.equal(note.status, 202);
  assert.equal(await note.text(), "");
  const ping = await rpc(deps, mcp({ jsonrpc: "2.0", id: "p", method: "ping" }, { "MCP-Protocol-Version": "2025-11-25" }));
  assert.deepEqual(ping.body, { jsonrpc: "2.0", id: "p", result: {} });
  const list = await rpc(deps, mcp({ jsonrpc: "2.0", id: 2, method: "tools/list" }, { "MCP-Protocol-Version": "2025-11-25" }));
  assert.deepEqual(list.body.result?.tools.map((t: { name: string }) => t.name), ["get_company_record", "list_top_companies", "search_companies"]);
  // a 2025-03-26 client sends no version header after initialize
  const bare = await rpc(deps, mcp({ jsonrpc: "2.0", id: 3, method: "tools/list" }));
  assert.equal(bare.status, 200);
  assert.equal(bare.body.result?.tools.length, 3);
});

test("modern 2026-07-28: server/discover and tools/list with per-request metadata", async () => {
  const deps = makeDeps();
  const d = await rpc(deps, modern("server/discover"));
  assert.equal(d.status, 200);
  assert.equal(d.body.result?.resultType, "complete");
  assert.deepEqual(d.body.result?.supportedVersions, ["2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26"]);
  assert.deepEqual(d.body.result?.capabilities, { tools: {} });
  assert.equal(d.body.result?._meta["io.modelcontextprotocol/serverInfo"].name, "diligentic");
  const l = await rpc(deps, modern("tools/list"));
  assert.equal(l.body.result?.resultType, "complete");
  assert.equal(typeof l.body.result?.ttlMs, "number");
  assert.equal(l.body.result?.cacheScope, "public");
  assert.deepEqual(l.body.result?.tools.map((t: { name: string }) => t.name), ["get_company_record", "list_top_companies", "search_companies"]);
  for (const t of l.body.result?.tools) assert.equal(t.inputSchema.type, "object");
  // ping was removed in 2026-07-28
  const ping = await rpc(deps, modern("ping"));
  assert.equal(ping.status, 404);
  assert.equal(ping.body.error?.code, -32601);
});

test("tools/call search_companies", async () => {
  const deps = makeDeps();
  for (const r of [modern("tools/call", { name: "search_companies", arguments: { query: "middling" } }), mcp({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "search_companies", arguments: { query: "middling" } } })]) {
    const { status, body } = await rpc(deps, r);
    assert.equal(status, 200);
    const out = body.result!;
    assert.equal(out.isError, false);
    assert.equal(out.structuredContent.notice, NOTICE);
    assert.deepEqual(out.structuredContent.results, [
      { name: "Middling Widgets Corp", slug: "middling-widgets-corp", tier: "tail", record_count: 1, records_confirmed: 1, url: `${ORIGIN}/t/?s=middling-widgets-corp`, api_url: `${ORIGIN}/api/v1/lookup?slug=middling-widgets-corp` },
    ]);
    assert.match(out.content[0].text, /middling-widgets-corp/);
    assert.ok(out.content[0].text.includes(NOTICE));
  }
  const short = await rpc(deps, modern("tools/call", { name: "search_companies", arguments: { query: "a" } }));
  assert.equal(short.body.result?.isError, true);
});

test("tools/call get_company_record: every record carries its official source, possible matches are separate", async () => {
  const deps = makeDeps();
  const { body } = await rpc(deps, modern("tools/call", { name: "get_company_record", arguments: { slug: "big-parent-inc" } }));
  const s = body.result!.structuredContent;
  assert.equal(body.result!.isError, false);
  assert.equal(s.notice, NOTICE);
  assert.match(NOTICE, /name and location/);
  assert.match(NOTICE, /grade C matches are possible matches only, not confirmed/);
  assert.deepEqual(s.grades, fixtureKeys.grade_text, "grade explanations are export.GRADE_TEXT");
  assert.deepEqual(GRADE_TEXT, fixtureKeys.grade_text);
  assert.equal(s.company.url, `${ORIGIN}/c/big-parent-inc/`);
  assert.equal(s.totals.confirmed_record_count, 3);
  assert.deepEqual(s.records.map((r: { grade: string }) => r.grade).sort(), ["A", "B", "B"]);
  for (const r of [...s.records, ...s.possible_matches.items]) {
    assert.match(r.official_source_url, /^https:\/\/echo\.epa\.gov\/enforcement-case-report\?id=\d+$/);
    assert.equal(r.grade_explained, fixtureKeys.grade_text[r.grade]);
  }
  assert.deepEqual(s.possible_matches.items.map((r: { grade: string }) => r.grade), ["C"]);
  assert.match(s.possible_matches.label, /NOT CONFIRMED/);
  const predates = s.records.find((r: { ownership_note?: string }) => r.ownership_note);
  assert.equal(predates.ownership_note, "before recorded ownership by Big Parent Inc");
  const text: string = body.result!.content[0].text;
  const [recordsPart, possiblePart] = text.split("Possible matches (grade C, NOT CONFIRMED");
  assert.equal((recordsPart.match(/Official source: https:/g) ?? []).length, 3);
  assert.equal((possiblePart.match(/Official source: https:/g) ?? []).length, 1);
  assert.ok(text.endsWith(NOTICE));

  const tail = await rpc(deps, modern("tools/call", { name: "get_company_record", arguments: { slug: "possibly-maybe-corp" } }));
  assert.deepEqual(tail.body.result?.structuredContent.records, []);
  assert.equal(tail.body.result?.structuredContent.possible_matches.items.length, 1);
  assert.equal(tail.body.result?.structuredContent.company.api_url, `${ORIGIN}/api/v1/lookup?slug=possibly-maybe-corp`);

  const missing = await rpc(deps, modern("tools/call", { name: "get_company_record", arguments: { slug: "nobody" } }));
  assert.equal(missing.status, 200);
  assert.equal(missing.body.result?.isError, true);
  assert.ok(missing.body.result?.content[0].text.includes(NOTICE));
});

test("tools/call list_top_companies", async () => {
  const deps = makeDeps();
  const { body } = await rpc(deps, modern("tools/call", { name: "list_top_companies", arguments: { limit: 1 } }));
  assert.deepEqual(body.result?.structuredContent.companies, [
    { slug: "big-parent-inc", name: "Big Parent Inc", record_count: 3, records_confirmed: 3, summaries: 0, penalty_total_usd: 1057.5, family_size: 2, url: `${ORIGIN}/c/big-parent-inc/`, api_url: `${ORIGIN}/api/v1/company/big-parent-inc.json` },
  ]);
  const all = await rpc(deps, modern("tools/call", { name: "list_top_companies", arguments: {} }));
  assert.equal(all.body.result?.structuredContent.companies.length, 2);
  for (const bad of [0, 101, 2.5, "3"]) {
    const r = await rpc(deps, modern("tools/call", { name: "list_top_companies", arguments: { limit: bad } }));
    assert.equal(r.body.error?.code, -32602, String(bad));
  }
});

test("JSON-RPC and MCP error codes", async () => {
  const deps = makeDeps();
  const parse = await rpc(deps, mcp("{not json"));
  assert.deepEqual([parse.status, parse.body.error?.code], [400, -32700]);
  const batch = await rpc(deps, mcp([{ jsonrpc: "2.0", id: 1, method: "ping" }]));
  assert.deepEqual([batch.status, batch.body.error?.code], [400, -32600]);
  const noVersion = await rpc(deps, mcp({ id: 1, method: "ping" }));
  assert.deepEqual([noVersion.status, noVersion.body.error?.code], [400, -32600]);
  const nullId = await rpc(deps, mcp({ jsonrpc: "2.0", id: null, method: "ping" }));
  assert.equal(nullId.body.error?.code, -32600);
  const legacyUnknown = await rpc(deps, mcp({ jsonrpc: "2.0", id: 1, method: "resources/list" }, { "MCP-Protocol-Version": "2025-11-25" }));
  assert.equal(legacyUnknown.body.error?.code, -32601);
  const modernUnknown = await rpc(deps, modern("resources/list"));
  assert.deepEqual([modernUnknown.status, modernUnknown.body.error?.code], [404, -32601]);
  const unknownTool = await rpc(deps, modern("tools/call", { name: "delete_everything", arguments: {} }));
  assert.equal(unknownTool.body.error?.code, -32602);
  const badArgs = await rpc(deps, modern("tools/call", { name: "get_company_record", arguments: { slug: 7 } }));
  assert.equal(badArgs.body.error?.code, -32602);

  const unsupported = await rpc(deps, mcp({ jsonrpc: "2.0", id: 9, method: "tools/list", params: { _meta: { "io.modelcontextprotocol/protocolVersion": "1900-01-01" } } }, { "MCP-Protocol-Version": "1900-01-01", "Mcp-Method": "tools/list" }));
  assert.equal(unsupported.status, 400);
  assert.deepEqual(unsupported.body.error, { code: -32022, message: "Unsupported protocol version", data: { supported: ["2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26"], requested: "1900-01-01" } });
  const legacyBadHeader = await rpc(deps, mcp({ jsonrpc: "2.0", id: 1, method: "tools/list" }, { "MCP-Protocol-Version": "2099-01-01" }));
  assert.deepEqual([legacyBadHeader.status, legacyBadHeader.body.error?.code], [400, -32022]);

  const mismatch = [
    modern("tools/list", {}, 1, { "MCP-Protocol-Version": "2025-11-25" }),
    modern("tools/list", {}, 1, { "Mcp-Method": "tools/call" }),
    mcp({ jsonrpc: "2.0", id: 1, method: "tools/list", params: { _meta: clientMeta } }, { "Mcp-Method": "tools/list" }),
    mcp({ jsonrpc: "2.0", id: 1, method: "tools/list", params: { _meta: clientMeta } }, { "MCP-Protocol-Version": MODERN }),
    modern("tools/call", { name: "search_companies", arguments: { query: "big" } }, 1, { "Mcp-Name": "get_company_record" }),
    mcp({ jsonrpc: "2.0", id: 1, method: "tools/list" }, { "MCP-Protocol-Version": MODERN }),
  ];
  for (const r of mismatch) {
    const out = await rpc(deps, r);
    assert.deepEqual([out.status, out.body.error?.code], [400, -32020]);
  }
  const b64 = await rpc(deps, modern("tools/call", { name: "search_companies", arguments: { query: "big" } }, 1, { "Mcp-Name": "=?base64?" + btoa("search_companies") + "?=" }));
  assert.equal(b64.status, 200, "base64-encoded Mcp-Name is decoded before comparing");
});

test("transport rules: POST only, Origin checked, JSON only", async () => {
  const deps = makeDeps();
  for (const method of ["GET", "DELETE", "PUT"]) {
    const res = await handle(req("/mcp", { method }), deps);
    assert.equal(res.status, 405, method);
    assert.equal(res.headers.get("Allow"), "POST");
  }
  const evil = await handle(mcp({ jsonrpc: "2.0", id: 1, method: "ping" }, { Origin: "https://evil.example" }), deps);
  assert.equal(evil.status, 403);
  const same = await handle(mcp({ jsonrpc: "2.0", id: 1, method: "ping" }, { Origin: ORIGIN }), deps);
  assert.equal(same.status, 200);
  assert.equal(same.headers.get("Access-Control-Allow-Origin"), ORIGIN);
  const listed = makeDeps({ allowedOrigins: ["https://inspector.example"] });
  assert.equal((await handle(mcp({ jsonrpc: "2.0", id: 1, method: "ping" }, { Origin: "https://inspector.example" }), listed)).status, 200);
  const pre = await handle(req("/mcp", { method: "OPTIONS", headers: { Origin: "https://inspector.example" } }), listed);
  assert.equal(pre.status, 204);
  assert.match(pre.headers.get("Access-Control-Allow-Headers") ?? "", /Mcp-Method/);
  const sse = await handle(mcp({ jsonrpc: "2.0", id: 1, method: "ping" }, { Accept: "text/event-stream" }), deps);
  assert.equal(sse.status, 406);
  const res = await handle(modern("tools/list"), deps);
  assert.equal(res.headers.get("Content-Type"), "application/json; charset=utf-8");
  const bad = await handle(mcp({ jsonrpc: "2.0", id: 1, method: "ping" }, { Authorization: "Bearer nope" }), deps);
  assert.equal(bad.status, 401, "a presented bad key is refused on /mcp too");
});
