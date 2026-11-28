// Self-serve API keys. A key is shown once; D1 stores only its SHA-256 hash.

import { countKeyCall, loadKey, reserveKeyCreation, reserveWrites, type Refusal } from "./budget.ts";
import { clientIp, error, json, readJsonBody, secondsUntilUtcMidnight } from "./http.ts";
import type { Deps } from "./types.ts";

export const KEY_PREFIX = "dg_";
const KEY_SHAPE = /^dg_[A-Za-z0-9_-]{43}$/;
const LABEL_MAX = 60;
/** Rows a key creation writes: the row and its primary-key index. */
export const KEY_CREATE_WRITES = 2;

export function base64url(bytes: Uint8Array): string {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export async function sha256Hex(text: string): Promise<string> {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return [...d].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export function newKey(): string {
  return KEY_PREFIX + base64url(crypto.getRandomValues(new Uint8Array(32)));
}

/** The key from `Authorization: Bearer <key>` or `X-API-Key`, "" when none, null when malformed. */
export function presentedKey(request: Request): string | null {
  const auth = request.headers.get("Authorization");
  const raw = auth !== null ? auth.replace(/^Bearer\s+/i, "") : request.headers.get("X-API-Key");
  if (raw === null || raw.trim() === "") return "";
  const key = raw.trim();
  return KEY_SHAPE.test(key) ? key : null;
}

export function cleanLabel(value: unknown): string {
  const text = typeof value === "string" ? value : "";
  // Printable text only; never treated as contact data.
  const cleaned = text.replace(/[\u0000-\u001f\u007f<>]/g, "").trim().slice(0, LABEL_MAX);
  return cleaned || "self-serve key";
}

export type Caller = { kind: "anonymous" } | { kind: "key"; hash: string; webhookCount: number };

const bearer = { "WWW-Authenticate": 'Bearer realm="diligentic"' };

/**
 * Identify the caller. A key is optional unless `required`; a key that is presented but
 * unknown, malformed or revoked is always an error (never silently downgraded).
 * Costs at most one 1-row D1 read (cached per isolate for a few minutes).
 */
export async function authenticate(deps: Deps, request: Request, required: boolean): Promise<{ ok: true; caller: Caller } | { ok: false; response: Response }> {
  const key = presentedKey(request);
  if (key === null) return { ok: false, response: error(401, "invalid_api_key", "The API key is malformed.", bearer) };
  if (key === "") {
    if (required) return { ok: false, response: error(401, "api_key_required", "This endpoint needs an API key. Create one with POST /api/v1/keys.", bearer) };
    return { ok: true, caller: { kind: "anonymous" } };
  }
  const hash = await sha256Hex(key);
  let usage;
  try {
    usage = await loadKey(deps, hash);
  } catch {
    return { ok: false, response: error(503, "keys_unavailable", "API keys cannot be checked right now. Try again later, or call without a key.") };
  }
  if (!usage || usage.revoked) return { ok: false, response: error(401, "invalid_api_key", "The API key is not valid.", bearer) };
  const refused = countKeyCall(usage);
  if (refused) return { ok: false, response: tooMany(deps, refused) };
  return { ok: true, caller: { kind: "key", hash, webhookCount: usage.webhookCount } };
}

export function tooMany(deps: Deps, r: Refusal, retryAfter?: number): Response {
  return error(429, r.code, r.message, { "Retry-After": String(retryAfter ?? secondsUntilUtcMidnight(deps.now())) });
}

export async function createKey(deps: Deps, request: Request): Promise<Response> {
  const body = await readJsonBody(request, 1024);
  if (!body.ok) return body.response;
  const label = cleanLabel((body.value as { label?: unknown } | null)?.label);
  const ip = clientIp(request);
  if (deps.keyLimiter) {
    const { success } = await deps.keyLimiter.limit({ key: `keys:${ip}` });
    if (!success) return tooMany(deps, { code: "key_creation_throttled", message: "Too many API keys were created from this address. Try again later." }, 60);
  }
  const throttled = reserveKeyCreation(deps, ip);
  if (throttled) return tooMany(deps, throttled, throttled.code === "key_creation_throttled" ? 3600 : undefined);
  const noWrites = reserveWrites(deps, KEY_CREATE_WRITES);
  if (noWrites) return tooMany(deps, noWrites);
  const key = newKey();
  const hash = await sha256Hex(key);
  const createdAt = new Date(deps.now()).toISOString();
  try {
    await deps.db
      .prepare("INSERT INTO api_key (key_hash, label, daily_cap, created_at) VALUES (?1, ?2, ?3, ?4)")
      .bind(hash, label, deps.config.keyDailyCap, createdAt)
      .run();
  } catch {
    return error(503, "keys_unavailable", "The key could not be created. Try again later.");
  }
  return json(
    {
      key,
      label,
      daily_cap: deps.config.keyDailyCap,
      created_at: createdAt,
      note: "Store this key now: it is shown only once and cannot be recovered. Send it as 'Authorization: Bearer <key>'.",
    },
    201,
  );
}
