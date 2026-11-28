// Request routing. wrangler.jsonc sends only these paths to the Worker
// (assets.run_worker_first); every other path is served from static assets without
// invoking it. Anything else that still reaches the Worker gets a JSON 404.

import { anonAllowed, countCall, maybeFlush } from "./budget.ts";
import { CACHE_PUBLIC, CORS_GET, clientIp, error, json, readJsonBody, withHeaders } from "./http.ts";
import { authenticate, createKey, tooMany } from "./keys.ts";
import { findCompany, SAFE_SLUG } from "./lookup.ts";
import { corsFor, handleRpc, INVALID_REQUEST, originAllowed, PARSE_ERROR } from "./mcp.ts";
import { search, searchKey } from "./search.ts";
import type { Deps } from "./types.ts";
import { createWebhook, deleteWebhook, listWebhooks } from "./webhooks.ts";

/** The paths wrangler.jsonc routes to the Worker. Kept here so a test can compare. */
export const WORKER_PATHS = ["/api/v1/search", "/api/v1/lookup", "/api/v1/keys", "/api/v1/webhooks", "/api/v1/webhooks/*", "/mcp"];

const SERVED_BY = { "X-Served-By": "diligentic-worker" };

export async function handle(request: Request, deps: Deps): Promise<Response> {
  let res: Response;
  try {
    res = await route(request, deps);
  } catch (e) {
    console.error("unhandled", e instanceof Error ? e.stack ?? e.message : String(e));
    res = error(500, "internal_error", "Something went wrong. Try again later.");
  }
  try {
    maybeFlush(deps);
  } catch {
    // counting must never break a response
  }
  return withHeaders(res, SERVED_BY);
}

function methodNotAllowed(allow: string, cors: Record<string, string> = {}): Response {
  return error(405, "method_not_allowed", `Use ${allow}.`, { Allow: allow, ...cors });
}

function preflight(allow: string, cors: Record<string, string>): Response {
  return new Response(null, { status: 204, headers: { ...cors, "Access-Control-Allow-Methods": allow, Allow: allow } });
}

async function route(request: Request, deps: Deps): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname;
  const method = request.method.toUpperCase();

  const isGetRoute = path === "/api/v1/search" || path === "/api/v1/lookup";
  const refused = countCall(deps);
  if (method === "OPTIONS") {
    if (isGetRoute || path === "/api/v1/webhooks") return preflight("GET, HEAD, OPTIONS", CORS_GET);
    if (path === "/mcp") {
      const cors = corsFor(request, deps.config.allowedOrigins);
      if (!cors["Access-Control-Allow-Origin"]) return error(403, "origin_not_allowed", "This origin may not call the MCP endpoint.");
      return preflight("POST, OPTIONS", cors);
    }
    return new Response(null, { status: 204, headers: { Allow: "POST" } });
  }
  if (refused) return tooMany(deps, refused, undefined);

  if (isGetRoute) {
    if (method !== "GET" && method !== "HEAD") return methodNotAllowed("GET, HEAD", CORS_GET);
    const res = path === "/api/v1/search" ? await searchRoute(request, url, deps) : await lookupRoute(request, url, deps);
    const out = withHeaders(res, CORS_GET);
    return method === "HEAD" ? new Response(null, out) : out;
  }
  if (path === "/api/v1/keys") {
    if (method !== "POST") return methodNotAllowed("POST");
    return createKey(deps, request);
  }
  if (path === "/api/v1/webhooks" || path.startsWith("/api/v1/webhooks/")) {
    const sub = path === "/api/v1/webhooks" ? null : decodeURIComponent(path.slice("/api/v1/webhooks/".length));
    const allowed = sub === null ? ["GET", "POST"] : ["DELETE"];
    if (!allowed.includes(method)) return methodNotAllowed(allowed.join(", "), sub === null ? CORS_GET : {});
    const auth = await authenticate(deps, request, true);
    if (!auth.ok) return withHeaders(auth.response, method === "GET" ? CORS_GET : {});
    if (auth.caller.kind !== "key") return error(401, "api_key_required", "This endpoint needs an API key.");
    if (sub !== null) return deleteWebhook(deps, auth.caller.hash, sub);
    if (method === "GET") return withHeaders(await listWebhooks(deps, auth.caller.hash), CORS_GET);
    return createWebhook(deps, request, auth.caller.hash, auth.caller.webhookCount);
  }
  if (path === "/mcp") return mcpRoute(request, deps);
  return error(404, "not_found", "No such API endpoint. See /api/v1/index.json.");
}

async function optionalCaller(deps: Deps, request: Request): Promise<Response | null> {
  const auth = await authenticate(deps, request, false);
  if (!auth.ok) return auth.response;
  if (auth.caller.kind === "anonymous" && !anonAllowed(deps, clientIp(request))) {
    return error(429, "rate_limited", "Too many requests from this address. Slow down, or use an API key.", { "Retry-After": "60" });
  }
  return null;
}

function cacheKey(deps: Deps, url: URL, kind: string, value: string): Request {
  // Normalised, versioned key: one entry per deployed data version, host and query key.
  const k = new URL(`https://cache.diligentic.internal/${kind}`);
  k.searchParams.set("v", deps.versionId);
  k.searchParams.set("h", url.host);
  k.searchParams.set("q", value);
  return new Request(k.toString());
}

async function cached(deps: Deps, key: Request): Promise<Response | null> {
  if (!deps.cache) return null;
  try {
    const hit = await deps.cache.match(key);
    return hit ? withHeaders(hit, { "X-Cache": "HIT" }) : null;
  } catch {
    return null;
  }
}

function store(deps: Deps, key: Request, res: Response): Response {
  if (!deps.cache || res.status !== 200) return res;
  const copy = res.clone();
  deps.ctx.waitUntil(deps.cache.put(key, copy).catch(() => {}));
  return res;
}

async function searchRoute(request: Request, url: URL, deps: Deps): Promise<Response> {
  const q = url.searchParams.get("q");
  if (q === null || q.trim() === "") return error(400, "missing_query", "Give a company name as ?q=.");
  const denied = await optionalCaller(deps, request);
  if (denied) return denied;
  const key = cacheKey(deps, url, "search", searchKey(q).slice(0, 200));
  const hit = await cached(deps, key);
  if (hit) return hit;
  const r = await search(deps.assets, q, url.origin, deps.versionId, deps.now());
  if (!r.ok) return error(r.status, r.code, r.message);
  const { key: k, results, partial } = r.value;
  const body = {
    key: k,
    count: results.length,
    results: results.map(({ match: _m, ...h }) => h),
    partial,
    notice: "Matches are made by name and location from public records; grade A/B records are shown, grade C matches are possible and unconfirmed.",
  };
  return store(deps, key, json(body, 200, { "Cache-Control": CACHE_PUBLIC }));
}

async function lookupRoute(request: Request, url: URL, deps: Deps): Promise<Response> {
  const slug = url.searchParams.get("slug");
  if (slug === null || slug === "") return error(400, "missing_slug", "Give a company slug as ?slug=.");
  if (!SAFE_SLUG.test(slug)) return error(400, "invalid_slug", "A slug is lower-case letters, digits, '-' and '_' (as returned by search).");
  const denied = await optionalCaller(deps, request);
  if (denied) return denied;
  const key = cacheKey(deps, url, "lookup", slug);
  const hit = await cached(deps, key);
  if (hit) return hit;
  const found = await findCompany(deps.assets, slug);
  if (!found) return error(404, "not_found", `No company with slug "${slug}".`, { "Cache-Control": "public, max-age=300" });
  const headers = {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": CACHE_PUBLIC,
    "X-Content-Type-Options": "nosniff",
    "X-Diligentic-Tier": found.tier,
  };
  const res = found.response ? new Response(found.response.body, { status: 200, headers }) : new Response(found.text ?? "", { status: 200, headers });
  return store(deps, key, res);
}

async function mcpRoute(request: Request, deps: Deps): Promise<Response> {
  const cors = corsFor(request, deps.config.allowedOrigins);
  if (!originAllowed(request, deps.config.allowedOrigins)) {
    return new Response(JSON.stringify({ jsonrpc: "2.0", error: { code: INVALID_REQUEST, message: "Origin not allowed." } }), { status: 403, headers: { "Content-Type": "application/json" } });
  }
  if (request.method.toUpperCase() !== "POST") return methodNotAllowed("POST", cors);
  const accept = request.headers.get("Accept");
  if (accept !== null && !/application\/json|\*\/\*|application\/\*/i.test(accept)) {
    return error(406, "not_acceptable", "This MCP server answers with application/json; include it in Accept.", cors);
  }
  const auth = await authenticate(deps, request, false);
  if (!auth.ok) return withHeaders(auth.response, cors);
  if (auth.caller.kind === "anonymous" && !anonAllowed(deps, clientIp(request))) {
    return error(429, "rate_limited", "Too many requests from this address. Slow down, or use an API key.", { "Retry-After": "60", ...cors });
  }
  const body = await readJsonBody(request, 64 * 1024);
  if (!body.ok) {
    const status = body.response.status;
    if (status === 400) {
      return new Response(JSON.stringify({ jsonrpc: "2.0", id: null, error: { code: PARSE_ERROR, message: "Parse error: the body is not valid JSON." } }), { status: 400, headers: { "Content-Type": "application/json", ...cors } });
    }
    return withHeaders(body.response, cors);
  }
  return handleRpc(deps, request, body.value);
}
