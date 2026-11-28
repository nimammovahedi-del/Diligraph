// Webhook subscriptions. The Worker only stores them; a scheduled GitHub Actions job reads
// the table and delivers. Signing secrets are not stored: each is derived from the
// subscription id with HMAC-SHA256 under WEBHOOK_SIGNING_KEY (a Worker secret that the
// delivery job also holds), returned once at creation, and only its hash is kept.

import { noteWebhookCount, reserveWrites } from "./budget.ts";
import { error, json, readJsonBody } from "./http.ts";
import { base64url, sha256Hex, tooMany } from "./keys.ts";
import { SAFE_SLUG } from "./lookup.ts";
import type { Deps } from "./types.ts";

export const MAX_WEBHOOKS_PER_KEY = 5;
export const MAX_URL_LENGTH = 2000;
export const MAX_COMPANY_SLUGS = 50;
export const EVENT_TYPES = ["record.published", "record.updated", "record.withdrawn"] as const;
/** Rows a subscribe or unsubscribe writes: subscription row, its two indexes, the key's counter. */
export const WEBHOOK_MUTATION_WRITES = 4;
const SECRET_CONTEXT = "diligentic-webhook-v1:";
const SUB_ID = /^wh_[A-Za-z0-9_-]{22}$/;

// ---------------------------------------------------------------- URL validation

const BLOCKED_SUFFIXES = [".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".corp", ".home.arpa", ".arpa", ".onion", ".test", ".invalid", ".example"];

function ipv4Blocked(host: string): boolean | null {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const [a, b, c] = m.slice(1, 4).map(Number);
  return (
    a === 0 || a === 10 || a === 127 || a >= 224 ||
    (a === 100 && b >= 64 && b <= 127) ||
    (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168) ||
    (a === 192 && b === 0 && (c === 0 || c === 2)) ||
    (a === 198 && (b === 18 || b === 19)) ||
    (a === 198 && b === 51 && c === 100) ||
    (a === 203 && b === 0 && c === 113)
  );
}

function expandIpv6(addr: string): number[] | null {
  let s = addr;
  let tail: number[] = [];
  const v4 = /(\d+\.\d+\.\d+\.\d+)$/.exec(s);
  if (v4) {
    const p = v4[1].split(".").map(Number);
    tail = [(p[0] << 8) | p[1], (p[2] << 8) | p[3]];
    s = s.slice(0, -v4[1].length) + "0:0";
  }
  const halves = s.split("::");
  if (halves.length > 2) return null;
  const head = halves[0] ? halves[0].split(":") : [];
  const rest = halves.length === 2 && halves[1] ? halves[1].split(":") : [];
  const fill = 8 - head.length - rest.length;
  if (fill < 0 || (halves.length === 1 && fill !== 0)) return null;
  const parts = [...head, ...Array(halves.length === 2 ? fill : 0).fill("0"), ...rest].map((h) => parseInt(h, 16));
  if (parts.length !== 8 || parts.some((n) => !Number.isFinite(n) || n < 0 || n > 0xffff)) return null;
  if (tail.length) parts.splice(6, 2, ...tail);
  return parts;
}

/** Only global unicast (2000::/3) outside documentation space; IPv4-mapped checked as IPv4. */
function ipv6Blocked(host: string): boolean {
  const p = expandIpv6(host);
  if (!p) return true;
  if (p.slice(0, 5).every((x) => x === 0) && p[5] === 0xffff) {
    return ipv4Blocked(`${p[6] >> 8}.${p[6] & 255}.${p[7] >> 8}.${p[7] & 255}`) !== false;
  }
  if ((p[0] & 0xe000) !== 0x2000) return true; // ::, ::1, fc00::/7, fe80::/10, ff00::/8, 64:ff9b::/96 ...
  if (p[0] === 0x2001 && p[1] === 0x0db8) return true; // documentation
  if (p[0] === 0x2002) return true; // 6to4 can embed private IPv4
  if (p[0] === 0x2001 && p[1] === 0) return true; // Teredo
  return false;
}

/**
 * Check a webhook target. Returns the normalised URL or a reason. The Worker cannot resolve
 * DNS, so a public name that resolves to a private address must be caught again by the
 * delivery job at delivery time (resolve, check the address, connect to that address).
 */
export function validateWebhookUrl(input: unknown): { ok: true; url: string } | { ok: false; reason: string } {
  if (typeof input !== "string" || input.trim() === "") return { ok: false, reason: "url is required." };
  const raw = input.trim();
  if (raw.length > MAX_URL_LENGTH) return { ok: false, reason: `url must be at most ${MAX_URL_LENGTH} characters.` };
  if (/[\u0000- \u007f\\]/.test(raw)) return { ok: false, reason: "url must not contain spaces, control characters or backslashes." };
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    return { ok: false, reason: "url is not a valid absolute URL." };
  }
  if (u.protocol !== "https:") return { ok: false, reason: "url must use https." };
  if (u.username || u.password || /^https:\/\/[^/?#]*@/i.test(raw)) return { ok: false, reason: "url must not contain credentials." };
  if (u.port && u.port !== "443") return { ok: false, reason: "url must use the default https port." };
  if (u.hash) return { ok: false, reason: "url must not contain a fragment." };
  let host = u.hostname.toLowerCase();
  if (host.startsWith("[")) {
    if (ipv6Blocked(host.slice(1, -1))) return { ok: false, reason: "url must not point to a private, loopback, link-local or reserved address." };
  } else {
    if (host.endsWith(".")) host = host.slice(0, -1);
    const v4 = ipv4Blocked(host);
    if (v4 === true) return { ok: false, reason: "url must not point to a private, loopback, link-local or reserved address." };
    if (v4 === null) {
      if (host === "localhost" || !host.includes(".") || BLOCKED_SUFFIXES.some((s) => host.endsWith(s))) {
        return { ok: false, reason: "url must name a public host." };
      }
      if (host.length > 253 || !/^[a-z0-9.-]+$/.test(host)) return { ok: false, reason: "url host is not a valid public DNS name." };
    }
  }
  return { ok: true, url: u.toString() };
}

// ---------------------------------------------------------------- secrets

export async function signingSecret(signingKey: string, subId: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(signingKey), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(SECRET_CONTEXT + subId));
  return "whsec_" + base64url(new Uint8Array(mac));
}

export function newSubId(): string {
  return "wh_" + base64url(crypto.getRandomValues(new Uint8Array(16)));
}

// ---------------------------------------------------------------- handlers

interface SubscribeBody {
  url?: unknown;
  events?: unknown;
  companies?: unknown;
}

export function parseSubscription(body: SubscribeBody): { ok: true; url: string; events: string[]; companies: string[] | null } | { ok: false; reason: string } {
  const url = validateWebhookUrl(body.url);
  if (!url.ok) return url;
  let events: string[] = [...EVENT_TYPES];
  if (body.events !== undefined) {
    if (!Array.isArray(body.events) || body.events.length === 0 || body.events.length > EVENT_TYPES.length) {
      return { ok: false, reason: `events must be a non-empty list drawn from ${EVENT_TYPES.join(", ")}.` };
    }
    const bad = body.events.find((e) => !(EVENT_TYPES as readonly unknown[]).includes(e));
    if (bad !== undefined) return { ok: false, reason: `Unknown event type; use ${EVENT_TYPES.join(", ")}.` };
    events = [...new Set(body.events as string[])].sort();
  }
  let companies: string[] | null = null;
  if (body.companies !== undefined && body.companies !== null) {
    if (!Array.isArray(body.companies) || body.companies.length > MAX_COMPANY_SLUGS) {
      return { ok: false, reason: `companies must be a list of at most ${MAX_COMPANY_SLUGS} company slugs.` };
    }
    if (body.companies.some((s) => typeof s !== "string" || !SAFE_SLUG.test(s))) return { ok: false, reason: "companies must contain company slugs as returned by search." };
    companies = [...new Set(body.companies as string[])].sort();
    if (companies.length === 0) companies = null;
  }
  return { ok: true, url: url.url, events, companies };
}

export async function createWebhook(deps: Deps, request: Request, keyHash: string, webhookCount: number): Promise<Response> {
  const body = await readJsonBody(request, 8 * 1024);
  if (!body.ok) return body.response;
  const parsed = parseSubscription((body.value ?? {}) as SubscribeBody);
  if (!parsed.ok) return error(400, "invalid_subscription", parsed.reason);
  if (webhookCount >= MAX_WEBHOOKS_PER_KEY) return error(409, "webhook_limit", `A key can have at most ${MAX_WEBHOOKS_PER_KEY} webhook subscriptions. Delete one first.`);
  if (!deps.signingKey) return error(503, "webhooks_unavailable", "Webhook subscriptions are not enabled yet.");
  const noWrites = reserveWrites(deps, WEBHOOK_MUTATION_WRITES);
  if (noWrites) return tooMany(deps, noWrites);
  const subId = newSubId();
  const secret = await signingSecret(deps.signingKey, subId);
  const createdAt = new Date(deps.now()).toISOString();
  let results;
  try {
    results = await deps.db.batch([
      // The guard makes the cap hold even when two requests race (one transaction per batch).
      deps.db.prepare(`UPDATE api_key SET webhook_count = webhook_count + 1 WHERE key_hash = ?1 AND webhook_count < ${MAX_WEBHOOKS_PER_KEY} AND revoked_at IS NULL`).bind(keyHash),
      deps.db
        .prepare(
          "INSERT INTO webhook_subscription (sub_id, key_hash, target_url, secret_hash, company_slugs, event_types, created_at) " +
            "SELECT ?1, ?2, ?3, ?4, ?5, ?6, ?7 WHERE changes() = 1",
        )
        .bind(subId, keyHash, parsed.url, await sha256Hex(secret), parsed.companies ? JSON.stringify(parsed.companies) : null, JSON.stringify(parsed.events), createdAt),
    ]);
  } catch {
    return error(503, "webhooks_unavailable", "The subscription could not be stored. Try again later.");
  }
  if (Number(results[1]?.meta?.changes) !== 1) {
    noteWebhookCount(keyHash, MAX_WEBHOOKS_PER_KEY);
    return error(409, "webhook_limit", `A key can have at most ${MAX_WEBHOOKS_PER_KEY} webhook subscriptions. Delete one first.`);
  }
  noteWebhookCount(keyHash, 1);
  return json(
    {
      id: subId,
      url: parsed.url,
      events: parsed.events,
      companies: parsed.companies,
      created_at: createdAt,
      signing_secret: secret,
      note: "Store signing_secret now: it is shown only once. Deliveries carry an HMAC-SHA256 signature of the body made with it.",
    },
    201,
  );
}

interface SubRow {
  sub_id: string;
  target_url: string;
  company_slugs: string | null;
  event_types: string;
  created_at: string;
  disabled_at: string | null;
  fail_count: number;
}

export async function listWebhooks(deps: Deps, keyHash: string): Promise<Response> {
  let rows: SubRow[];
  try {
    const r = await deps.db
      .prepare(
        "SELECT sub_id, target_url, company_slugs, event_types, created_at, disabled_at, fail_count FROM webhook_subscription " +
          `WHERE key_hash = ?1 ORDER BY created_at, sub_id LIMIT ${MAX_WEBHOOKS_PER_KEY * 2}`,
      )
      .bind(keyHash)
      .all<SubRow>();
    rows = r.results;
  } catch {
    return error(503, "webhooks_unavailable", "Subscriptions cannot be read right now. Try again later.");
  }
  const parse = (s: string | null) => {
    try {
      return s === null ? null : JSON.parse(s);
    } catch {
      return null;
    }
  };
  return json({
    webhooks: rows.map((r) => ({
      id: r.sub_id,
      url: r.target_url,
      events: parse(r.event_types),
      companies: parse(r.company_slugs),
      created_at: r.created_at,
      disabled: r.disabled_at !== null,
      fail_count: r.fail_count,
    })),
    limit: MAX_WEBHOOKS_PER_KEY,
  });
}

export async function deleteWebhook(deps: Deps, keyHash: string, subId: string): Promise<Response> {
  if (!SUB_ID.test(subId)) return error(404, "not_found", "No such webhook subscription for this key.");
  const noWrites = reserveWrites(deps, WEBHOOK_MUTATION_WRITES);
  if (noWrites) return tooMany(deps, noWrites);
  let results;
  try {
    results = await deps.db.batch([
      deps.db.prepare("DELETE FROM webhook_subscription WHERE sub_id = ?1 AND key_hash = ?2").bind(subId, keyHash),
      deps.db.prepare("UPDATE api_key SET webhook_count = webhook_count - 1 WHERE key_hash = ?1 AND webhook_count > 0 AND changes() = 1").bind(keyHash),
    ]);
  } catch {
    return error(503, "webhooks_unavailable", "The subscription could not be deleted. Try again later.");
  }
  if (Number(results[0]?.meta?.changes) !== 1) return error(404, "not_found", "No such webhook subscription for this key.");
  noteWebhookCount(keyHash, -1);
  return new Response(null, { status: 204, headers: { "Cache-Control": "no-store" } });
}
