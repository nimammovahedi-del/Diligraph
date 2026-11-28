// wrangler.jsonc as data, and the run_worker_first rule Cloudflare's asset router applies
// (workers-shared: "*" matches any characters, the whole pathname must match, negative
// "!/" rules are checked first and send the request to assets).

import { readFileSync } from "node:fs";
import { join } from "node:path";

import { REPO } from "./helpers.ts";

export function stripJsonc(text: string): string {
  let out = "";
  let inStr = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (inStr) {
      out += c;
      if (c === "\\") out += text[++i];
      else if (c === '"') inStr = false;
    } else if (c === '"') {
      inStr = true;
      out += c;
    } else if (c === "/" && text[i + 1] === "/") {
      while (i < text.length && text[i] !== "\n") i++;
      out += "\n";
    } else if (c === "/" && text[i + 1] === "*") {
      i = text.indexOf("*/", i + 2) + 1;
    } else out += c;
  }
  return out.replace(/,(\s*[}\]])/g, "$1");
}

export const config = JSON.parse(stripJsonc(readFileSync(join(REPO, "worker", "wrangler.jsonc"), "utf8")));

const glob = (rule: string) => new RegExp("^" + rule.split("*").map((s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join(".*") + "$");

/** "worker", "assets", or "fallback" (no rule matched: the Worker runs only if no file matches). */
export function decide(pathname: string, rules: string[]): "worker" | "assets" | "fallback" {
  if (rules.filter((r) => r.startsWith("!/")).some((r) => glob(r.slice(1)).test(pathname))) return "assets";
  if (rules.filter((r) => r.startsWith("/")).some((r) => glob(r).test(pathname))) return "worker";
  return "fallback";
}

