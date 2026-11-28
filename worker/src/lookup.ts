// Company lookup by slug, whichever tier the exporter put it in.
//
// export.py writes page-tier families to /api/v1/company/<slug>.json and every other family
// into /api/v1/tail/<hh>.json, hh = first 2 hex chars of sha256(slug), as one JSON object
// keyed by slug. Output is compact with sorted keys, so a tail entry starts with
// "<slug>":{"display_name": and the Worker can cut that one object out of the stream
// without parsing the whole bundle (bundles can be many megabytes; the free plan gives
// 10 ms of CPU per request).

import { assetUrl } from "./search.ts";
import type { AssetFetcher } from "./types.ts";

/** export.SAFE_SLUG */
export const SAFE_SLUG = /^[a-z0-9][a-z0-9_-]{0,119}$/;

export async function tailShard(slug: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(slug));
  return new Uint8Array(digest)[0].toString(16).padStart(2, "0");
}

export interface Found {
  tier: "page" | "tail";
  /** The company object as JSON text, exactly as the exporter wrote it. */
  text?: string;
  /** For page-tier files, the asset response itself (streamed through without parsing). */
  response?: Response;
  bytes: number | null;
}

export async function findCompany(assets: AssetFetcher, slug: string): Promise<Found | null> {
  if (!SAFE_SLUG.test(slug)) return null;
  const page = await assets.fetch(assetUrl(`/api/v1/company/${slug}.json`));
  if (page.status === 200) {
    const len = page.headers.get("Content-Length");
    return { tier: "page", response: page, bytes: len === null ? null : Number(len) };
  }
  await page.body?.cancel();
  const bundle = await assets.fetch(assetUrl(`/api/v1/tail/${await tailShard(slug)}.json`));
  if (bundle.status !== 200 || !bundle.body) {
    await bundle.body?.cancel();
    return null;
  }
  const text = await extractEntry(bundle.body, slug);
  return text === null ? null : { tier: "tail", text, bytes: text.length };
}

/**
 * Read a bundle stream until the object for `slug` is complete, then stop reading.
 * Returns the object's JSON text, or null if the slug is not in the bundle.
 */
export async function extractEntry(stream: ReadableStream<Uint8Array>, slug: string): Promise<string | null> {
  const needle = `"${slug}":{"display_name":`;
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  let start = -1; // index in buf of the object's opening brace, once found
  let scanFrom = 0;
  let depth = 0;
  let inString = false;
  let escaped = false;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      buf += done ? decoder.decode() : decoder.decode(value, { stream: true });
      if (start < 0) {
        let from = 0;
        for (;;) {
          const at = buf.indexOf(needle, from);
          if (at < 0) break;
          const prev = at > 0 ? buf[at - 1] : "";
          if (prev === "{" || prev === ",") {
            buf = buf.slice(at + slug.length + 3); // from the object's `{`, past `"slug":`
            start = 0;
            scanFrom = 0;
            break;
          }
          from = at + 1; // not a top-level key: keep looking
        }
        if (start < 0) {
          if (done) return null;
          // keep enough to match a needle split across chunks
          if (buf.length > needle.length) buf = buf.slice(buf.length - needle.length);
          continue;
        }
      }
      for (let i = scanFrom; i < buf.length; i++) {
        const c = buf.charCodeAt(i);
        if (inString) {
          if (escaped) escaped = false;
          else if (c === 92 /* \ */) escaped = true;
          else if (c === 34 /* " */) inString = false;
        } else if (c === 34) inString = true;
        else if (c === 123 /* { */) depth++;
        else if (c === 125 /* } */) {
          depth--;
          if (depth === 0) {
            const text = buf.slice(0, i + 1);
            try {
              const obj = JSON.parse(text) as { slug?: unknown };
              return obj && obj.slug === slug ? text : null;
            } catch {
              return null;
            }
          }
        }
      }
      scanFrom = buf.length;
      if (done) return null;
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}
