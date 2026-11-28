// In-memory fakes of the Worker's bindings: static assets read from the fixture site the
// real exporter wrote, D1 backed by real SQLite (node:sqlite) with db/runtime-d1.sql loaded,
// and the Cache API as a Map.

import { readFileSync, statSync } from "node:fs";
import { dirname, join, normalize } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath } from "node:url";

import { resetBudgetState } from "../src/budget.ts";
import { clearAssetMemo } from "../src/search.ts";
import type { CacheLike, Config, D1Like, D1PreparedStatement, D1Result, Deps } from "../src/types.ts";

const HERE = dirname(fileURLToPath(import.meta.url));
export const FIXTURE_SITE = join(HERE, "fixtures", "site");
export const REPO = join(HERE, "..", "..");
export const fixtureKeys = JSON.parse(readFileSync(join(HERE, "fixtures", "search_keys.json"), "utf8")) as {
  keys: Record<string, { key: string }>;
  page_slugs: string[];
  tail_shards: Record<string, string>;
  safe_slug_pattern: string;
  grade_text: Record<string, string>;
};

export class FakeAssets {
  calls: string[] = [];
  root: string;
  chunk: number;
  constructor(root = FIXTURE_SITE, chunk = 0) {
    this.root = root;
    this.chunk = chunk;
  }
  async fetch(input: Request | string): Promise<Response> {
    const url = new URL(typeof input === "string" ? input : input.url);
    this.calls.push(url.pathname);
    const rel = normalize(decodeURIComponent(url.pathname)).replace(/^\/+/, "");
    if (rel.includes("..")) return new Response("not found", { status: 404 });
    let file = join(this.root, rel);
    try {
      if (statSync(file).isDirectory()) file = join(file, "index.html");
      const data = readFileSync(file);
      const body = this.chunk > 0 ? chunked(data, this.chunk) : data;
      return new Response(body, { status: 200, headers: { "Content-Length": String(data.length), "Content-Type": "application/json" } });
    } catch {
      return new Response("not found", { status: 404 });
    }
  }
}

/** A stream that yields `data` in pieces of `size` bytes, to test chunk boundaries. */
export function chunked(data: Uint8Array, size: number): ReadableStream<Uint8Array> {
  let i = 0;
  return new ReadableStream({
    pull(c) {
      if (i >= data.length) return c.close();
      c.enqueue(data.slice(i, i + size));
      i += size;
    },
  });
}

class Stmt implements D1PreparedStatement {
  values: unknown[] = [];
  d: FakeD1;
  sql: string;
  constructor(d: FakeD1, sql: string) {
    this.d = d;
    this.sql = sql;
  }
  bind(...values: unknown[]): D1PreparedStatement {
    const s = new Stmt(this.d, this.sql);
    s.values = values;
    return s;
  }
  exec(): D1Result {
    this.d.log.push(this.sql);
    if (this.d.failing) throw new Error("D1 is down");
    const stmt = this.d.db.prepare(this.sql);
    const vals = this.values.map((v) => (v === undefined ? null : v)) as Array<string | number | null>;
    const returns = /^\s*select\b/i.test(this.sql) || /\breturning\b/i.test(this.sql);
    let results: Record<string, unknown>[] = [];
    let changes = 0;
    if (returns) {
      results = stmt.all(...vals) as Record<string, unknown>[];
      if (!/^\s*select\b/i.test(this.sql)) changes = Number((this.d.db.prepare("SELECT changes() AS c").get() as { c: number }).c);
    } else {
      changes = Number(stmt.run(...vals).changes);
    }
    return { results, success: true, meta: { changes, rows_written: changes } };
  }
  async first<T>(): Promise<T | null> {
    return (this.exec().results[0] as T) ?? null;
  }
  async all<T>(): Promise<D1Result<T>> {
    return this.exec() as D1Result<T>;
  }
  async run(): Promise<D1Result> {
    return this.exec();
  }
}

export class FakeD1 implements D1Like {
  db = new DatabaseSync(":memory:");
  log: string[] = [];
  failing = false;
  constructor() {
    this.db.exec(readFileSync(join(REPO, "db", "runtime-d1.sql"), "utf8"));
  }
  prepare(sql: string): D1PreparedStatement {
    return new Stmt(this, sql);
  }
  async batch<T>(statements: D1PreparedStatement[]): Promise<D1Result<T>[]> {
    this.db.exec("BEGIN");
    try {
      const out = statements.map((s) => (s as Stmt).exec());
      this.db.exec("COMMIT");
      return out as D1Result<T>[];
    } catch (e) {
      this.db.exec("ROLLBACK");
      throw e;
    }
  }
  row<T>(sql: string, ...params: Array<string | number | null>): T {
    return this.db.prepare(sql).get(...params) as T;
  }
  rows<T>(sql: string, ...params: Array<string | number | null>): T[] {
    return this.db.prepare(sql).all(...params) as T[];
  }
}

export class FakeCache implements CacheLike {
  store = new Map<string, Response>();
  async match(request: Request): Promise<Response | undefined> {
    const r = this.store.get(request.url);
    return r ? r.clone() : undefined;
  }
  async put(request: Request, response: Response): Promise<void> {
    const body = await response.arrayBuffer();
    this.store.set(request.url, new Response(body, response));
  }
}

export class FakeCtx {
  pending: Promise<unknown>[] = [];
  waitUntil(p: Promise<unknown>): void {
    this.pending.push(p);
  }
  async drain(): Promise<void> {
    while (this.pending.length) await Promise.all(this.pending.splice(0));
  }
}

export const TEST_CONFIG: Config = {
  dailyCallBudget: 50000,
  keyDailyCap: 500,
  anonPerMinute: 1000,
  keyCreatesPerIpPerHour: 3,
  keyCreatesPerDay: 500,
  dailyWriteBudget: 50000,
  flushEveryCalls: 100,
  flushIntervalMs: 60000,
  allowedOrigins: [],
};

export interface TestDeps extends Deps {
  assets: FakeAssets;
  db: FakeD1;
  cache: FakeCache;
  ctx: FakeCtx;
  clock: { t: number };
}

export function makeDeps(over: Partial<Config> = {}, opts: { signingKey?: string; cache?: boolean; chunk?: number } = {}): TestDeps {
  resetBudgetState();
  clearAssetMemo();
  const clock = { t: Date.UTC(2026, 11, 1, 12, 0, 0) };
  return {
    assets: new FakeAssets(FIXTURE_SITE, opts.chunk ?? 0),
    db: new FakeD1(),
    cache: new FakeCache(),
    ctx: new FakeCtx(),
    clock,
    keyLimiter: undefined,
    signingKey: opts.signingKey ?? "test-signing-key-not-a-real-secret",
    versionId: "test",
    config: { ...TEST_CONFIG, ...over },
    now: () => clock.t,
  } as TestDeps;
}

export const ORIGIN = "https://diligentic.example";

export function req(path: string, init: RequestInit & { ip?: string } = {}): Request {
  const headers = new Headers(init.headers);
  headers.set("CF-Connecting-IP", init.ip ?? "203.0.113.9");
  return new Request(ORIGIN + path, { ...init, headers });
}

export function postJson(path: string, body: unknown, headers: Record<string, string> = {}, ip?: string): Request {
  return req(path, { method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json", ...headers }, ip });
}
