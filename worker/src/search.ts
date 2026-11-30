// Company name search over the static search shards written by pipeline/diligraph/export.py.
//
// export.py: key = NFKD, lower case, only [a-z0-9] kept (search_key); every name goes to the
// shard named by the first 2 key characters; a shard over SEARCH_SHARD_BYTES is split on one
// more character, names whose key is exactly the parent prefix staying in the parent (and a
// parent with no such names is not written). Rows are [name, slug, tier, record_count,
// records_confirmed], sorted by key. records_confirmed (the number the site shows: no summary rows, a
// matter filed under several case numbers once) is absent from shards written before it existed. search/manifest.json lists the shards, max_prefix and min_query.

import type { AssetFetcher } from "./types.ts";

export interface Manifest {
  shards: string[];
  max_prefix: number;
  min_query: number;
}

export type ShardRow = [name: string, slug: string, tier: string, record_count: number, records_confirmed?: number];

/** The records number of a shard row: records_confirmed, else record_count (older shards). */
export function rowRecords(row: ShardRow): number {
  return Number(row.length > 4 ? row[4] : row[3]) || 0;
}

export interface SearchHit {
  name: string;
  slug: string;
  tier: "page" | "tail";
  record_count: number;
  records_confirmed: number;
  url: string;
  api_url: string;
  match: "exact" | "prefix" | "substring";
}

export const MAX_RESULTS = 20;
export const MAX_QUERY_CHARS = 200;
/** At most this many shard files are read for one query (CPU and subrequest bound). */
export const MAX_SHARDS_PER_QUERY = 5;

const ASCII = /^[\x00-\x7f]*$/;
const NOT_KEY = /[^a-z0-9]+/g;

/** Same as export.search_key: NFKD, lower case, keep only a-z and 0-9. */
export function searchKey(name: string | null | undefined): string {
  const text = name ?? "";
  // NFKD leaves ASCII unchanged; skipping it keeps ranking cheap on large shards.
  const norm = ASCII.test(text) ? text : text.normalize("NFKD");
  return norm.toLowerCase().replace(NOT_KEY, "");
}

/**
 * The shards to read for a key: the longest listed shard that prefixes the key (what the
 * site's own search box loads), plus, when the key is itself a prefix of longer listed
 * shards (the exporter split that range), those shards in order, up to the cap.
 */
export function shardsFor(key: string, manifest: Manifest): { shards: string[]; partial: boolean } {
  const listed = new Set(manifest.shards);
  const out: string[] = [];
  for (let n = Math.min(key.length, manifest.max_prefix); n > 0; n--) {
    if (listed.has(key.slice(0, n))) {
      out.push(key.slice(0, n));
      break;
    }
  }
  const longest = out[0];
  let partial = false;
  if (longest === undefined || longest.length >= key.length) {
    const children = manifest.shards.filter((s) => s.length > key.length && s.startsWith(key)).sort();
    for (const s of children) {
      if (out.length >= MAX_SHARDS_PER_QUERY) {
        partial = true;
        break;
      }
      out.push(s);
    }
  }
  return { shards: out, partial };
}

/** Rank rows: exact key, then key prefix, then key substring; best per slug; records_confirmed desc. */
export function rank(rows: Iterable<ShardRow>, key: string, limit = MAX_RESULTS): Array<{ row: ShardRow; match: SearchHit["match"] }> {
  const best = new Map<string, { row: ShardRow; r: number }>();
  for (const row of rows) {
    if (!Array.isArray(row) || typeof row[0] !== "string" || typeof row[1] !== "string") continue;
    const k = searchKey(row[0]);
    let r: number;
    if (k === key) r = 0;
    else if (k.startsWith(key)) r = 1;
    else if (k.includes(key)) r = 2;
    else continue;
    const prev = best.get(row[1]);
    if (!prev || r < prev.r || (r === prev.r && row[0] < prev.row[0])) best.set(row[1], { row, r });
  }
  const sorted = [...best.values()].sort(
    (a, b) =>
      a.r - b.r ||
      rowRecords(b.row) - rowRecords(a.row) ||
      (a.row[0] < b.row[0] ? -1 : a.row[0] > b.row[0] ? 1 : 0) ||
      (a.row[1] < b.row[1] ? -1 : 1),
  );
  const names = ["exact", "prefix", "substring"] as const;
  return sorted.slice(0, limit).map((x) => ({ row: x.row, match: names[x.r] }));
}

/** Rows scanned at most for exact/prefix matches in one shard, and largest shard scanned whole for substrings. */
export const PREFIX_SCAN_MAX = 2000;
export const SUBSTRING_SCAN_MAX = 3000;

const keyOf = (row: ShardRow) => (Array.isArray(row) && typeof row[0] === "string" ? searchKey(row[0]) : "");

/**
 * The rows of one shard worth ranking, without computing every row's key: shard rows are
 * sorted by key (export.build_search sorts (key, name, ...) tuples), so exact and prefix
 * matches are one contiguous run found by binary search. Substring matches need a full
 * scan, done only for shards of at most SUBSTRING_SCAN_MAX rows (CPU limit).
 */
export function candidates(rows: ShardRow[], key: string): { rows: ShardRow[]; partial: boolean } {
  let lo = 0;
  let hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (keyOf(rows[mid]) < key) lo = mid + 1;
    else hi = mid;
  }
  let end = lo;
  while (end < rows.length && end - lo < PREFIX_SCAN_MAX && keyOf(rows[end]).startsWith(key)) end++;
  let partial = end - lo >= PREFIX_SCAN_MAX && end < rows.length && keyOf(rows[end]).startsWith(key);
  const out = rows.slice(lo, end);
  if (rows.length <= SUBSTRING_SCAN_MAX) {
    for (let i = 0; i < rows.length; i++) if (i < lo || i >= end) out.push(rows[i]);
  } else partial = true;
  return { rows: out, partial };
}

export function companyUrls(origin: string, slug: string, tier: string): { url: string; api_url: string } {
  const s = encodeURIComponent(slug);
  if (tier === "page") return { url: `${origin}/c/${s}/`, api_url: `${origin}/api/v1/company/${s}.json` };
  return { url: `${origin}/t/?s=${s}`, api_url: `${origin}/api/v1/lookup?slug=${s}` };
}

// ---------------------------------------------------------------- asset reads, per isolate

// The assets binding ignores the host; only the path selects the file.
const ASSET_ORIGIN = "https://assets.local";
const MEMO_TTL_MS = 5 * 60 * 1000;
/** Parsed JSON takes several times its text size in memory; isolates have 128 MB. */
const MEMO_MAX_TEXT_BYTES = 8 * 1024 * 1024;
const MEMO_MAX_ITEM_BYTES = 2 * 1024 * 1024;
const memo = new Map<string, { at: number; size: number; value: unknown }>();
let memoBytes = 0;

export function assetUrl(path: string): string {
  return `${ASSET_ORIGIN}${path}`;
}

/** Fetch and parse a JSON asset, memoised per isolate and per deployed version. */
export async function assetJson<T>(assets: AssetFetcher, path: string, versionId: string, now: number): Promise<T | null> {
  const k = `${versionId}:${path}`;
  const hit = memo.get(k);
  if (hit) {
    memo.delete(k);
    if (now - hit.at < MEMO_TTL_MS) {
      memo.set(k, hit);
      return hit.value as T;
    }
    memoBytes -= hit.size;
  }
  const res = await assets.fetch(assetUrl(path));
  if (res.status !== 200) {
    await res.body?.cancel();
    return null;
  }
  const text = await res.text();
  let value: T;
  try {
    value = JSON.parse(text) as T;
  } catch {
    return null;
  }
  if (text.length <= MEMO_MAX_ITEM_BYTES) {
    memo.set(k, { at: now, size: text.length, value });
    memoBytes += text.length;
    while (memoBytes > MEMO_MAX_TEXT_BYTES && memo.size > 0) {
      const oldest = memo.keys().next().value as string;
      memoBytes -= memo.get(oldest)!.size;
      memo.delete(oldest);
    }
  }
  return value;
}

export function clearAssetMemo(): void {
  memo.clear();
  memoBytes = 0;
}

export interface SearchResult {
  query: string;
  key: string;
  results: SearchHit[];
  shards_read: string[];
  partial: boolean;
}

export async function search(assets: AssetFetcher, query: string, origin: string, versionId: string, now: number): Promise<
  { ok: true; value: SearchResult } | { ok: false; status: number; code: string; message: string }
> {
  if (query.length > MAX_QUERY_CHARS) return { ok: false, status: 400, code: "query_too_long", message: `q must be at most ${MAX_QUERY_CHARS} characters.` };
  const key = searchKey(query);
  const manifest = await assetJson<Manifest>(assets, "/search/manifest.json", versionId, now);
  if (!manifest || !Array.isArray(manifest.shards)) return { ok: false, status: 503, code: "index_unavailable", message: "The search index is not available." };
  const min = Number(manifest.min_query) || 2;
  if (key.length < min) {
    return { ok: false, status: 400, code: "query_too_short", message: `q needs at least ${min} letters or digits.` };
  }
  const chosen = shardsFor(key, manifest);
  let partial = chosen.partial;
  const shards = chosen.shards;
  const rows: ShardRow[] = [];
  for (const s of shards) {
    const part = await assetJson<ShardRow[]>(assets, `/search/${s}.json`, versionId, now);
    if (!Array.isArray(part)) continue;
    const c = candidates(part, key);
    partial ||= c.partial;
    for (const r of c.rows) rows.push(r);
  }
  const results = rank(rows, key).map(({ row, match }) => {
    const tier = row[2] === "page" ? "page" : "tail";
    return { name: row[0], slug: row[1], tier, record_count: Number(row[3]) || 0, records_confirmed: rowRecords(row), ...companyUrls(origin, row[1], tier), match } as SearchHit;
  });
  return { ok: true, value: { query, key, results, shards_read: shards, partial } };
}
