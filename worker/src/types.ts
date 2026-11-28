// Minimal structural types for the platform objects the Worker uses. They are a subset of
// @cloudflare/workers-types, written out so that the same modules type-check and run under
// Node's test runner with in-memory fakes.

export interface AssetFetcher {
  fetch(input: Request | string): Promise<Response>;
}

export interface D1Meta {
  rows_read?: number;
  rows_written?: number;
  changes?: number;
}

export interface D1Result<T = Record<string, unknown>> {
  results: T[];
  success: boolean;
  meta: D1Meta;
}

export interface D1PreparedStatement {
  bind(...values: unknown[]): D1PreparedStatement;
  first<T = Record<string, unknown>>(): Promise<T | null>;
  all<T = Record<string, unknown>>(): Promise<D1Result<T>>;
  run(): Promise<D1Result>;
}

export interface D1Like {
  prepare(sql: string): D1PreparedStatement;
  batch<T = Record<string, unknown>>(statements: D1PreparedStatement[]): Promise<D1Result<T>[]>;
}

export interface CacheLike {
  match(request: Request): Promise<Response | undefined>;
  put(request: Request, response: Response): Promise<void>;
}

export interface RateLimiterLike {
  limit(options: { key: string }): Promise<{ success: boolean }>;
}

export interface WaitUntil {
  waitUntil(promise: Promise<unknown>): void;
}

/** Bindings and variables from wrangler.jsonc. Every variable is a string, as Workers pass them. */
export interface Env {
  ASSETS: AssetFetcher;
  DB: D1Like;
  CF_VERSION_METADATA?: { id: string; tag?: string };
  BUILD_ID?: string; // set by the Pages deploy, which has no version metadata binding
  /** Optional Workers Rate Limiting binding for key creation; not configured by default. */
  KEY_CREATE_LIMITER?: RateLimiterLike;
  /** Secret (wrangler secret put): derives webhook signing secrets; the delivery job holds it too. */
  WEBHOOK_SIGNING_KEY?: string;
  DAILY_CALL_BUDGET?: string;
  KEY_DAILY_CAP?: string;
  ANON_PER_MINUTE?: string;
  KEY_CREATES_PER_IP_PER_HOUR?: string;
  KEY_CREATES_PER_DAY?: string;
  DAILY_WRITE_BUDGET?: string;
  FLUSH_EVERY_CALLS?: string;
  FLUSH_INTERVAL_SECONDS?: string;
  ALLOWED_ORIGINS?: string;
}

export interface Config {
  dailyCallBudget: number;
  keyDailyCap: number;
  anonPerMinute: number;
  keyCreatesPerIpPerHour: number;
  keyCreatesPerDay: number;
  dailyWriteBudget: number;
  flushEveryCalls: number;
  flushIntervalMs: number;
  allowedOrigins: string[];
}

/** Everything a request handler needs; built from Env in index.ts, from fakes in tests. */
export interface Deps {
  assets: AssetFetcher;
  db: D1Like;
  cache?: CacheLike;
  keyLimiter?: RateLimiterLike;
  signingKey?: string;
  versionId: string;
  config: Config;
  now: () => number;
  ctx: WaitUntil;
}
