// Model Context Protocol server over Streamable HTTP: stateless, one JSON response per POST,
// no SSE, no sessions, no Durable Objects.
//
// Dual-era, as the 2026-07-28 specification allows (basic/versioning, "Backward
// Compatibility with Initialization-Based Versions"):
//  * modern 2026-07-28: every request carries _meta["io.modelcontextprotocol/protocolVersion"]
//    and the MCP-Protocol-Version, Mcp-Method (and for tools/call Mcp-Name) headers;
//    server/discover, tools/list, tools/call. No initialize, no ping (removed in 2026-07-28).
//  * legacy 2025-11-25, 2025-06-18, 2025-03-26: initialize, ping, tools/list, tools/call,
//    without assigning a session (Mcp-Session-Id is optional for servers in those revisions).

import { findCompany } from "./lookup.ts";
import { assetJson, companyUrls, search } from "./search.ts";
import type { Deps } from "./types.ts";

export const MODERN_VERSIONS = ["2026-07-28"];
export const LEGACY_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26"];
export const SUPPORTED_VERSIONS = [...MODERN_VERSIONS, ...LEGACY_VERSIONS];
const META_VERSION = "io.modelcontextprotocol/protocolVersion";
const SERVER_INFO = { name: "diligentic", title: "Diligently", version: "1.0.0" };

export const NOTICE =
  "Diligently shows company families and the public records tied to any member. It matches records to companies by the name and location written in each record. " +
  "Grade A and B matches are shown as records; grade C matches are possible matches only, not confirmed, and may concern a different business. " +
  "Every record links to its official source, which is the authority. This is information, not legal advice.";

/** export.GRADE_TEXT */
export const GRADE_TEXT: Record<string, string> = {
  A: "A: the name matches and the record is corroborated by an address or identifier of the company.",
  B: "B: the name matches one company family only, without address confirmation.",
  C: "C: possible match, not confirmed; it may be a different business with the same name.",
};

const INSTRUCTIONS =
  "Use search_companies to find a company's slug, then get_company_record for the public records of its company family. " +
  "Always cite each record's official_source_url, keep possible matches (grade C) separate and call them unconfirmed. " + NOTICE;

export const MAX_RECORDS = 50;
export const MAX_POSSIBLE = 20;
/** Larger page files are not parsed inside the 10 ms CPU limit; the tool links to them instead. */
export const MAX_PARSE_BYTES = 3 * 1024 * 1024;

const TOOLS = [
  {
    name: "get_company_record",
    title: "Get the public records of a company family",
    description:
      "Public records (recalls, inspections, regulator actions, court cases and more) for one company family, each with its official source URL and match grade. " +
      "Confirmed matches (grades A and B) are listed under records; possible matches (grade C) are listed separately and are unconfirmed.",
    inputSchema: {
      type: "object",
      properties: { slug: { type: "string", description: "Company slug from search_companies, e.g. big-parent-inc", pattern: "^[a-z0-9][a-z0-9_-]{0,119}$" } },
      required: ["slug"],
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: "list_top_companies",
    title: "List companies with the most records",
    description: "Company families with their own page, ordered by number of confirmed (A/B) records, then total penalties.",
    inputSchema: {
      type: "object",
      properties: { limit: { type: "integer", minimum: 1, maximum: 100, default: 10, description: "How many companies to return (1-100)." } },
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: "search_companies",
    title: "Search companies by name",
    description: "Find company families by current or former name. Returns up to 20 matches with slug, tier and confirmed record count.",
    inputSchema: {
      type: "object",
      properties: { query: { type: "string", minLength: 2, maxLength: 200, description: "Company name or the start of it." } },
      required: ["query"],
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
];

type Id = string | number | null;

interface RpcRequest {
  jsonrpc?: unknown;
  id?: unknown;
  method?: unknown;
  params?: Record<string, unknown> & { _meta?: Record<string, unknown> };
}

// JSON-RPC and MCP error codes
export const PARSE_ERROR = -32700;
export const INVALID_REQUEST = -32600;
export const METHOD_NOT_FOUND = -32601;
export const INVALID_PARAMS = -32602;
export const INTERNAL_ERROR = -32603;
export const HEADER_MISMATCH = -32020;
export const UNSUPPORTED_VERSION = -32022;

const JSON_HEADERS = { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" };

function rpcError(id: Id, code: number, message: string, status: number, data?: unknown, headers: Record<string, string> = {}): Response {
  const err: Record<string, unknown> = { code, message };
  if (data !== undefined) err.data = data;
  return new Response(JSON.stringify({ jsonrpc: "2.0", id, error: err }), { status, headers: { ...JSON_HEADERS, ...headers } });
}

function rpcResult(id: Id, result: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify({ jsonrpc: "2.0", id, result }), { status: 200, headers: { ...JSON_HEADERS, ...headers } });
}

/** Decode the `=?base64?...?=` sentinel used for Mcp-Name and Mcp-Param-* values. */
export function decodeHeaderValue(v: string): string | null {
  const m = /^=\?base64\?([A-Za-z0-9+/=]*)\?=$/.exec(v);
  if (!m) return v;
  try {
    const bin = atob(m[1]);
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(Uint8Array.from(bin, (c) => c.charCodeAt(0)));
  } catch {
    return null;
  }
}

/** Origin check (DNS-rebinding protection): absent, same origin, or listed in ALLOWED_ORIGINS. */
export function originAllowed(request: Request, allowed: string[]): boolean {
  const origin = request.headers.get("Origin");
  if (origin === null) return true;
  if (allowed.includes("*") || allowed.includes(origin)) return true;
  return origin === new URL(request.url).origin;
}

export function corsFor(request: Request, allowed: string[]): Record<string, string> {
  const origin = request.headers.get("Origin");
  if (origin === null || !originAllowed(request, allowed)) return {};
  return {
    "Access-Control-Allow-Origin": origin,
    "Vary": "Origin",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Accept, Authorization, X-API-Key, MCP-Protocol-Version, Mcp-Method, Mcp-Name",
    "Access-Control-Max-Age": "86400",
  };
}

/** Handle one POST to /mcp whose body is already parsed. */
export async function handleRpc(deps: Deps, request: Request, body: unknown): Promise<Response> {
  const cors = corsFor(request, deps.config.allowedOrigins);
  if (Array.isArray(body)) return rpcError(null, INVALID_REQUEST, "Batch requests are not supported; send one JSON-RPC message per POST.", 400, undefined, cors);
  if (body === null || typeof body !== "object") return rpcError(null, INVALID_REQUEST, "The body must be a JSON-RPC 2.0 request object.", 400, undefined, cors);
  const msg = body as RpcRequest;
  const hasId = Object.prototype.hasOwnProperty.call(msg, "id");
  const id: Id = typeof msg.id === "string" || typeof msg.id === "number" ? msg.id : null;
  if (msg.jsonrpc !== "2.0" || typeof msg.method !== "string" || (hasId && id === null)) {
    if (!hasId && msg.jsonrpc === "2.0" && msg.method === undefined) {
      return rpcError(null, INVALID_REQUEST, "This server does not accept JSON-RPC responses from clients.", 400, undefined, cors);
    }
    return rpcError(id, INVALID_REQUEST, "Not a valid JSON-RPC 2.0 request.", 400, undefined, cors);
  }
  if (msg.params !== undefined && (msg.params === null || typeof msg.params !== "object" || Array.isArray(msg.params))) {
    return rpcError(id, INVALID_PARAMS, "params must be an object.", 400, undefined, cors);
  }
  const method = msg.method;
  const params = msg.params ?? {};
  if (!hasId) {
    // Notifications (notifications/initialized, notifications/cancelled, ...) need no answer.
    return new Response(null, { status: 202, headers: cors });
  }
  const headerVersion = request.headers.get("MCP-Protocol-Version");
  const metaVersion = params._meta && typeof params._meta === "object" ? params._meta[META_VERSION] : undefined;

  if (method !== "initialize" && metaVersion !== undefined) {
    return modern(deps, request, id, method, params, metaVersion, headerVersion, cors);
  }
  if (headerVersion !== null && MODERN_VERSIONS.includes(headerVersion)) {
    return rpcError(id, HEADER_MISMATCH, `MCP-Protocol-Version is ${headerVersion} but the request has no _meta["${META_VERSION}"].`, 400, undefined, cors);
  }
  return legacy(deps, request, id, method, params, headerVersion, cors);
}

async function modern(deps: Deps, request: Request, id: Id, method: string, params: Record<string, unknown>, metaVersion: unknown, headerVersion: string | null, cors: Record<string, string>): Promise<Response> {
  if (typeof metaVersion !== "string" || !MODERN_VERSIONS.includes(metaVersion)) {
    return rpcError(id, UNSUPPORTED_VERSION, "Unsupported protocol version", 400, { supported: SUPPORTED_VERSIONS, requested: metaVersion }, cors);
  }
  if (headerVersion === null) return rpcError(id, HEADER_MISMATCH, "Header mismatch: MCP-Protocol-Version header is missing.", 400, undefined, cors);
  if (headerVersion !== metaVersion) {
    return rpcError(id, HEADER_MISMATCH, `Header mismatch: MCP-Protocol-Version header value '${headerVersion}' does not match body value '${metaVersion}'`, 400, undefined, cors);
  }
  const mcpMethod = request.headers.get("Mcp-Method");
  if (mcpMethod === null) return rpcError(id, HEADER_MISMATCH, "Header mismatch: Mcp-Method header is missing.", 400, undefined, cors);
  if (mcpMethod !== method) return rpcError(id, HEADER_MISMATCH, `Header mismatch: Mcp-Method header value '${mcpMethod}' does not match body value '${method}'`, 400, undefined, cors);
  const meta = { "io.modelcontextprotocol/serverInfo": SERVER_INFO };
  switch (method) {
    case "server/discover":
      return rpcResult(id, { resultType: "complete", supportedVersions: SUPPORTED_VERSIONS, capabilities: { tools: {} }, instructions: INSTRUCTIONS, ttlMs: 3600000, cacheScope: "public", _meta: meta }, cors);
    case "tools/list":
      return rpcResult(id, { resultType: "complete", tools: TOOLS, ttlMs: 3600000, cacheScope: "public", _meta: meta }, cors);
    case "tools/call": {
      const nameHeader = request.headers.get("Mcp-Name");
      if (nameHeader === null) return rpcError(id, HEADER_MISMATCH, "Header mismatch: Mcp-Name header is missing.", 400, undefined, cors);
      const decoded = decodeHeaderValue(nameHeader);
      if (decoded === null || decoded !== params.name) {
        return rpcError(id, HEADER_MISMATCH, `Header mismatch: Mcp-Name header value '${nameHeader}' does not match body value '${String(params.name)}'`, 400, undefined, cors);
      }
      const out = await callTool(deps, request, params);
      if ("error" in out) return rpcError(id, out.error.code, out.error.message, 200, undefined, cors);
      return rpcResult(id, { resultType: "complete", ...out.result, _meta: meta }, cors);
    }
    default:
      return rpcError(id, METHOD_NOT_FOUND, `Method not found: ${method}`, 404, undefined, cors);
  }
}

async function legacy(deps: Deps, request: Request, id: Id, method: string, params: Record<string, unknown>, headerVersion: string | null, cors: Record<string, string>): Promise<Response> {
  if (method === "initialize") {
    const requested = params.protocolVersion;
    const version = typeof requested === "string" && LEGACY_VERSIONS.includes(requested) ? requested : LEGACY_VERSIONS[0];
    return rpcResult(id, { protocolVersion: version, capabilities: { tools: { listChanged: false } }, serverInfo: SERVER_INFO, instructions: INSTRUCTIONS }, cors);
  }
  // 2025-06-18 and later send the negotiated version on every request; 2025-03-26 did not.
  if (headerVersion !== null && !LEGACY_VERSIONS.includes(headerVersion)) {
    return rpcError(id, UNSUPPORTED_VERSION, "Unsupported protocol version", 400, { supported: SUPPORTED_VERSIONS, requested: headerVersion }, cors);
  }
  switch (method) {
    case "ping":
      return rpcResult(id, {}, cors);
    case "tools/list":
      return rpcResult(id, { tools: TOOLS }, cors);
    case "tools/call": {
      const out = await callTool(deps, request, params);
      if ("error" in out) return rpcError(id, out.error.code, out.error.message, 200, undefined, cors);
      return rpcResult(id, out.result, cors);
    }
    default:
      return rpcError(id, METHOD_NOT_FOUND, `Method not found: ${method}`, 200, undefined, cors);
  }
}

// ---------------------------------------------------------------- tools

type ToolOut = { result: { content: Array<{ type: "text"; text: string }>; structuredContent: Record<string, unknown>; isError: boolean } } | { error: { code: number; message: string } };

function toolResult(text: string, structured: Record<string, unknown>, isError = false): ToolOut {
  return { result: { content: [{ type: "text", text: `${text}\n\n${NOTICE}` }], structuredContent: { notice: NOTICE, ...structured }, isError } };
}

async function callTool(deps: Deps, request: Request, params: Record<string, unknown>): Promise<ToolOut> {
  const name = params.name;
  const args = params.arguments ?? {};
  if (typeof name !== "string") return { error: { code: INVALID_PARAMS, message: "params.name must be a tool name." } };
  if (args === null || typeof args !== "object" || Array.isArray(args)) return { error: { code: INVALID_PARAMS, message: "params.arguments must be an object." } };
  const a = args as Record<string, unknown>;
  const origin = new URL(request.url).origin;
  try {
    switch (name) {
      case "search_companies":
        return await toolSearch(deps, origin, a);
      case "get_company_record":
        return await toolRecord(deps, origin, a);
      case "list_top_companies":
        return await toolTop(deps, origin, a);
      default:
        return { error: { code: INVALID_PARAMS, message: `Unknown tool: ${name}` } };
    }
  } catch (e) {
    console.error("tool failed", name, e instanceof Error ? e.message : String(e));
    return toolResult("The data could not be read right now. Try again later.", { error: "unavailable" }, true);
  }
}

async function toolSearch(deps: Deps, origin: string, a: Record<string, unknown>): Promise<ToolOut> {
  if (typeof a.query !== "string") return { error: { code: INVALID_PARAMS, message: "query must be a string." } };
  const r = await search(deps.assets, a.query, origin, deps.versionId, deps.now());
  if (!r.ok) return toolResult(r.message, { error: r.code }, true);
  const { results } = r.value;
  const lines = results.map((h, i) => `${i + 1}. ${h.name} (slug: ${h.slug}; ${h.records_confirmed ?? h.record_count} confirmed records; ${h.url})`);
  const text = results.length ? `Companies matching "${a.query}":\n${lines.join("\n")}\nUse get_company_record with a slug for the records.` : `No company matches "${a.query}".`;
  return toolResult(text, { query: a.query, results: results.map(({ match: _m, ...h }) => h) });
}

interface Rec {
  record_id: string;
  grade: string;
  event_date: string | null;
  agency: string | null;
  source: string;
  title: string | null;
  status: string | null;
  penalty_usd: number | null;
  party_name: string | null;
  matched_entity?: string | null;
  official_url?: string;
  predates_recorded_ownership?: boolean;
}

interface Company {
  slug: string;
  display_name: string;
  tier: string;
  top_entity?: { name?: string; identifiers?: Record<string, string[]>; hq_city?: string | null; hq_state?: string | null };
  totals?: { record_count?: number; records_confirmed?: number; summaries?: number; penalty_total_usd?: number; possible_match_count?: number };
  records?: Rec[];
  records_not_shown?: number;
  possible_matches?: Rec[];
  possible_matches_not_shown?: number;
}

function shapeRecord(r: Rec, top: string) {
  return {
    record_id: r.record_id,
    grade: r.grade,
    grade_explained: GRADE_TEXT[r.grade] ?? "",
    date: r.event_date,
    agency: r.agency,
    source: r.source,
    title: r.title,
    status_in_source_words: r.status,
    penalty_usd: r.penalty_usd,
    named_party: r.party_name,
    matched_entity: r.matched_entity ?? null,
    official_source_url: r.official_url,
    ...(r.predates_recorded_ownership ? { ownership_note: `before recorded ownership by ${top}` } : {}),
  };
}

const okUrl = (r: Rec) => typeof r.official_url === "string" && /^https?:\/\//.test(r.official_url);

function recordLine(r: ReturnType<typeof shapeRecord>): string {
  const bits = [r.date ?? "undated", r.agency ?? "", r.title ?? r.record_id, r.status_in_source_words ?? "", r.penalty_usd ? `penalty $${r.penalty_usd}` : "", `grade ${r.grade}`, r.ownership_note ?? ""];
  return `- ${bits.filter(Boolean).join("; ")}\n  Official source: ${r.official_source_url}`;
}

async function toolRecord(deps: Deps, origin: string, a: Record<string, unknown>): Promise<ToolOut> {
  if (typeof a.slug !== "string") return { error: { code: INVALID_PARAMS, message: "slug must be a string." } };
  const found = await findCompany(deps.assets, a.slug);
  if (!found) return toolResult(`No company with slug "${a.slug}". Use search_companies to find the slug.`, { error: "not_found", slug: a.slug }, true);
  const urls = companyUrls(origin, a.slug, found.tier);
  let text = found.text;
  if (found.response) {
    if (found.bytes !== null && found.bytes > MAX_PARSE_BYTES) {
      await found.response.body?.cancel();
      return toolResult(`This company's record is too large to return here. Read it at ${urls.api_url} (page: ${urls.url}).`, { slug: a.slug, too_large: true, ...urls });
    }
    text = await found.response.text();
  }
  const c = JSON.parse(text ?? "{}") as Company;
  const top = c.display_name;
  const all = (c.records ?? []).filter(okUrl);
  const allPossible = (c.possible_matches ?? []).filter(okUrl);
  const records = all.slice(0, MAX_RECORDS).map((r) => shapeRecord(r, top));
  const possible = allPossible.slice(0, MAX_POSSIBLE).map((r) => shapeRecord(r, top));
  const recordsNotShown = (c.records_not_shown ?? 0) + (all.length - records.length);
  const possibleNotShown = (c.possible_matches_not_shown ?? 0) + (allPossible.length - possible.length);
  const t = c.totals ?? {};
  const structured = {
    company: {
      slug: c.slug,
      name: c.display_name,
      parent_company: c.top_entity?.name ?? null,
      identifiers: c.top_entity?.identifiers ?? {},
      headquarters: [c.top_entity?.hq_city, c.top_entity?.hq_state].filter(Boolean).join(", ") || null,
      tier: c.tier,
      ...urls,
    },
    totals: { confirmed_record_count: t.records_confirmed ?? t.record_count ?? 0, summaries: t.summaries ?? 0, penalty_total_usd: t.penalty_total_usd ?? 0, possible_match_count: t.possible_match_count ?? 0 },
    grades: GRADE_TEXT,
    records,
    records_not_shown: recordsNotShown,
    possible_matches: {
      label: "Possible matches (grade C): NOT CONFIRMED. They share a name with this company but may concern a different business, and are not counted in the totals.",
      items: possible,
      not_shown: possibleNotShown,
    },
  };
  const parts = [
    `${c.display_name}${c.top_entity?.name && c.top_entity.name !== c.display_name ? ` (parent: ${c.top_entity.name})` : ""}`,
    `Confirmed records (grades A and B): ${t.records_confirmed ?? t.record_count ?? 0}${t.summaries ? ` (+ ${t.summaries} summary rows, counted apart)` : ""}; total penalties $${t.penalty_total_usd ?? 0}. Page: ${urls.url}`,
    `Grades: ${GRADE_TEXT.A} ${GRADE_TEXT.B}`,
    "",
    "Records:",
    records.length ? records.map(recordLine).join("\n") : "None.",
  ];
  if (recordsNotShown) parts.push(`${recordsNotShown} more records are in ${urls.api_url}`);
  parts.push("", "Possible matches (grade C, NOT CONFIRMED; may be a different business; not counted above):", possible.length ? possible.map(recordLine).join("\n") : "None.");
  if (possibleNotShown) parts.push(`${possibleNotShown} more possible matches are not listed.`);
  return toolResult(parts.join("\n"), structured);
}

async function toolTop(deps: Deps, origin: string, a: Record<string, unknown>): Promise<ToolOut> {
  const raw = a.limit ?? 10;
  if (typeof raw !== "number" || !Number.isInteger(raw) || raw < 1 || raw > 100) return { error: { code: INVALID_PARAMS, message: "limit must be an integer from 1 to 100." } };
  const list = await assetJson<Array<{ slug: string; name: string; record_count: number; records_confirmed?: number; penalty_total_usd: number }>>(deps.assets, "/api/v1/companies.json", deps.versionId, deps.now());
  if (!Array.isArray(list)) return toolResult("The company list is not available right now.", { error: "unavailable" }, true);
  const top = list.slice(0, raw).map((c) => ({ ...c, ...companyUrls(origin, c.slug, "page") }));
  const text = top.map((c, i) => `${i + 1}. ${c.name} (slug: ${c.slug}): ${c.records_confirmed ?? c.record_count} confirmed records, total penalties $${c.penalty_total_usd}. ${c.url}`).join("\n");
  return toolResult(text || "No companies yet.", { companies: top });
}
