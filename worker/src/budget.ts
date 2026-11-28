// Daily circuit breaker and usage counting without a D1 write per request.
//
// Each isolate counts in memory and adds its counts to D1 in one batch every
// FLUSH_EVERY_CALLS calls or FLUSH_INTERVAL_SECONDS, whichever comes first (run after the
// response with waitUntil). The flush returns the day's totals across all isolates, so
// each isolate's view of the global count is "total at its last flush + its own unflushed
// calls". Accuracy: the true total can be ahead of what an isolate sees by up to
// (other isolates' unflushed calls), i.e. at most about FLUSH_EVERY_CALLS per live
// isolate, plus whatever happened since the last flush. See worker/README.md.

import { utcDay } from "./http.ts";
import type { Config, D1Like, D1PreparedStatement, Deps } from "./types.ts";

interface KeyUsage {
  cap: number;
  dbUsed: number; // used_today as of the last read or flush, for this UTC day
  pending: number; // counted here, not yet added to D1
  revoked: boolean;
  webhookCount: number;
  fetchedAt: number;
}

interface State {
  day: string;
  calls: { known: number; pending: number };
  writes: { known: number; pending: number };
  keysCreated: { known: number; pending: number };
  keys: Map<string, KeyUsage>;
  lastFlushAt: number;
  lastFailAt: number;
  flushing: boolean;
  synced: boolean; // read the day's totals once since this isolate started the day
  anon: Map<string, { minute: number; count: number }>;
  keyCreates: Map<string, { hour: number; count: number }>;
}

function fresh(day: string, now: number): State {
  return {
    day,
    calls: { known: 0, pending: 0 },
    writes: { known: 0, pending: 0 },
    keysCreated: { known: 0, pending: 0 },
    keys: new Map(),
    lastFlushAt: now,
    lastFailAt: -Infinity,
    flushing: false,
    synced: false,
    anon: new Map(),
    keyCreates: new Map(),
  };
}

let state: State = fresh("", 0);

/** For tests: forget everything this isolate counted. */
export function resetBudgetState(): void {
  state = fresh("", 0);
}

export function budgetSnapshot(): { day: string; calls: number; writes: number; keysCreated: number; pendingCalls: number } {
  return {
    day: state.day,
    calls: state.calls.known + state.calls.pending,
    writes: state.writes.known + state.writes.pending,
    keysCreated: state.keysCreated.known + state.keysCreated.pending,
    pendingCalls: state.calls.pending,
  };
}

function roll(now: number): State {
  const day = utcDay(now);
  if (state.day !== day) state = fresh(day, now);
  return state;
}

export function intVar(value: string | undefined, fallback: number, min = 0): number {
  const n = Number(value);
  return Number.isFinite(n) && n >= min ? Math.floor(n) : fallback;
}

export type Refusal = { code: string; message: string };

/**
 * Count one Worker invocation (every one is billed by Cloudflare, refused or not) and decide
 * whether it may proceed under the global daily budget.
 */
export function countCall(deps: Deps): Refusal | null {
  const s = roll(deps.now());
  s.calls.pending++;
  if (s.calls.known + s.calls.pending > deps.config.dailyCallBudget) {
    return {
      code: "daily_budget_exhausted",
      message: "The API has reached its daily request budget. It resets at 00:00 UTC. Static pages and data files are not affected.",
    };
  }
  return null;
}

/** Soft per-IP limit for anonymous calls, per isolate (no storage). */
export function anonAllowed(deps: Deps, ip: string): boolean {
  const s = roll(deps.now());
  const minute = Math.floor(deps.now() / 60000);
  const e = s.anon.get(ip);
  if (!e || e.minute !== minute) {
    if (s.anon.size > 10000) s.anon.clear();
    s.anon.set(ip, { minute, count: 1 });
    return true;
  }
  e.count++;
  return e.count <= deps.config.anonPerMinute;
}

// ---------------------------------------------------------------- keys

export interface KeyRow {
  key_hash: string;
  daily_cap: number;
  used_today: number;
  used_day: string | null;
  webhook_count: number;
  revoked_at: string | null;
}

const KEY_TTL_MS = 5 * 60 * 1000;

/** One primary-key read, at most every KEY_TTL_MS per key per isolate. */
export async function loadKey(deps: Deps, hash: string): Promise<KeyUsage | null> {
  const s = roll(deps.now());
  const known = s.keys.get(hash);
  if (known && deps.now() - known.fetchedAt < KEY_TTL_MS) return known;
  const row = await deps.db
    .prepare("SELECT key_hash, daily_cap, used_today, used_day, webhook_count, revoked_at FROM api_key WHERE key_hash = ?1")
    .bind(hash)
    .first<KeyRow>();
  if (!row) {
    s.keys.delete(hash);
    return null;
  }
  const usage: KeyUsage = {
    cap: Number(row.daily_cap) > 0 ? Number(row.daily_cap) : deps.config.keyDailyCap,
    dbUsed: row.used_day === s.day ? Number(row.used_today) || 0 : 0,
    pending: known?.pending ?? 0,
    revoked: row.revoked_at !== null && row.revoked_at !== undefined,
    webhookCount: Number(row.webhook_count) || 0,
    fetchedAt: deps.now(),
  };
  s.keys.set(hash, usage);
  if (s.keys.size > 5000) {
    for (const [k, v] of s.keys) if (v.pending === 0) s.keys.delete(k);
  }
  return usage;
}

export function countKeyCall(usage: KeyUsage): Refusal | null {
  if (usage.dbUsed + usage.pending >= usage.cap) {
    return { code: "key_daily_cap", message: `This API key has used its ${usage.cap} calls for today. It resets at 00:00 UTC.` };
  }
  usage.pending++;
  return null;
}

export function noteWebhookCount(hash: string, delta: number): void {
  const k = state.keys.get(hash);
  if (k) k.webhookCount = Math.max(0, k.webhookCount + delta);
}

// ---------------------------------------------------------------- writes and key creation

/** Refuse a mutation that would push the day's estimated D1 writes past the budget. */
export function reserveWrites(deps: Deps, rows: number): Refusal | null {
  const s = roll(deps.now());
  if (s.writes.known + s.writes.pending + rows > deps.config.dailyWriteBudget) {
    return { code: "daily_write_budget_exhausted", message: "The API has reached its daily budget for changes. It resets at 00:00 UTC." };
  }
  s.writes.pending += rows;
  return null;
}

export function reserveKeyCreation(deps: Deps, ip: string): Refusal | null {
  const s = roll(deps.now());
  if (s.keysCreated.known + s.keysCreated.pending >= deps.config.keyCreatesPerDay) {
    return { code: "key_creation_budget_exhausted", message: "No more API keys can be created today. Try again after 00:00 UTC." };
  }
  const hour = Math.floor(deps.now() / 3600000);
  const e = s.keyCreates.get(ip);
  if (e && e.hour === hour && e.count >= deps.config.keyCreatesPerIpPerHour) {
    return { code: "key_creation_throttled", message: "Too many API keys were created from this address. Try again in an hour." };
  }
  if (!e || e.hour !== hour) {
    if (s.keyCreates.size > 10000) s.keyCreates.clear();
    s.keyCreates.set(ip, { hour, count: 1 });
  } else e.count++;
  s.keysCreated.pending++;
  return null;
}

// ---------------------------------------------------------------- flush

export function shouldFlush(deps: Deps): boolean {
  const s = roll(deps.now());
  if (s.flushing) return false;
  if (deps.now() - s.lastFailAt < 10_000) return false; // D1 trouble: back off for 10 s
  if (!s.synced) return true;
  const pending = s.calls.pending + s.writes.pending + s.keysCreated.pending;
  if (pending === 0) return false;
  return s.calls.pending >= deps.config.flushEveryCalls || deps.now() - s.lastFlushAt >= deps.config.flushIntervalMs;
}

/** Schedule a flush after the response if one is due. Never throws. */
export function maybeFlush(deps: Deps): void {
  if (shouldFlush(deps)) deps.ctx.waitUntil(flush(deps.db, deps.now));
}

const UPSERT_DAY =
  "INSERT INTO usage_counter (day, calls, writes, keys_created) VALUES (?1, ?2, ?3, ?4) " +
  "ON CONFLICT (day) DO UPDATE SET calls = calls + excluded.calls, writes = writes + excluded.writes, " +
  "keys_created = keys_created + excluded.keys_created RETURNING calls, writes, keys_created";
const READ_DAY = "SELECT calls, writes, keys_created FROM usage_counter WHERE day = ?1";
const ADD_KEY_USE =
  "UPDATE api_key SET used_today = CASE WHEN used_day = ?1 THEN used_today + ?2 ELSE ?2 END, used_day = ?1 " +
  "WHERE key_hash = ?3 RETURNING used_today";

interface DayRow {
  calls: number;
  writes: number;
  keys_created: number;
}

/**
 * Add this isolate's pending counts to D1 in one batch (a single transaction) and learn the
 * day's totals. The first flush of an isolate-day only reads the day's row.
 */
export async function flush(db: D1Like, now: () => number): Promise<void> {
  const s = roll(now());
  if (s.flushing) return;
  s.flushing = true;
  const day = s.day;
  const calls = s.calls.pending;
  const writes = s.writes.pending;
  const created = s.keysCreated.pending;
  const keyPending: Array<[string, number]> = [];
  for (const [hash, k] of s.keys) if (k.pending > 0) keyPending.push([hash, k.pending]);
  try {
    if (!s.synced) {
      // First flush of this isolate-day: learn the totals with one 1-row read, write nothing.
      const row = await db.prepare(READ_DAY).bind(day).first<DayRow>();
      if (state !== s) return;
      s.calls.known = Number(row?.calls) || 0;
      s.writes.known = Number(row?.writes) || 0;
      s.keysCreated.known = Number(row?.keys_created) || 0;
      s.synced = true;
      return;
    }
    const stmts: D1PreparedStatement[] = [db.prepare(UPSERT_DAY).bind(day, calls, writes, created)];
    for (const [hash, n] of keyPending) stmts.push(db.prepare(ADD_KEY_USE).bind(day, n, hash));
    const results = await db.batch(stmts);
    if (state !== s) return; // the day rolled over while flushing: these counts are yesterday's
    const totals = results[0]?.results?.[0] as unknown as DayRow | undefined;
    s.calls.pending -= calls;
    s.writes.pending -= writes;
    s.keysCreated.pending -= created;
    keyPending.forEach(([hash, n], i) => {
      const k = s.keys.get(hash);
      if (!k) return;
      k.pending -= n;
      const used = (results[i + 1]?.results?.[0] as { used_today?: number } | undefined)?.used_today;
      if (used !== undefined) k.dbUsed = Number(used) || 0;
    });
    let flushRows = 0;
    for (const r of results) flushRows += Number(r?.meta?.rows_written) || 0;
    if (totals) {
      s.calls.known = Number(totals.calls) || 0;
      // The flush's own writes count against the write budget too (added at the next flush).
      s.writes.known = Number(totals.writes) || 0;
      s.keysCreated.known = Number(totals.keys_created) || 0;
    }
    s.writes.pending += flushRows;
    s.synced = true;
  } catch (e) {
    // Keep the counts and try again at the next trigger; never fail the request for this.
    s.lastFailAt = now();
    console.error("usage flush failed", e instanceof Error ? e.message : String(e));
  } finally {
    s.flushing = false;
    s.lastFlushAt = now();
  }
}

export function configFrom(env: Record<string, string | undefined>): Config {
  return {
    dailyCallBudget: intVar(env.DAILY_CALL_BUDGET, 50000, 1),
    keyDailyCap: intVar(env.KEY_DAILY_CAP, 500, 1),
    anonPerMinute: intVar(env.ANON_PER_MINUTE, 60, 1),
    keyCreatesPerIpPerHour: intVar(env.KEY_CREATES_PER_IP_PER_HOUR, 3, 1),
    keyCreatesPerDay: intVar(env.KEY_CREATES_PER_DAY, 500, 1),
    dailyWriteBudget: intVar(env.DAILY_WRITE_BUDGET, 50000, 1),
    flushEveryCalls: intVar(env.FLUSH_EVERY_CALLS, 100, 1),
    flushIntervalMs: intVar(env.FLUSH_INTERVAL_SECONDS, 60, 1) * 1000,
    allowedOrigins: (env.ALLOWED_ORIGINS ?? "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean),
  };
}
