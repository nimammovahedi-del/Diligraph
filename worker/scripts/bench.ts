// Rough CPU cost of the two heaviest code paths on synthetic data at the exporter's size
// limits, in Node's V8 (workerd runs the same engine; expect the same order of magnitude,
// not the same numbers). The free plan allows 10 ms of CPU per request.
//
//   node scripts/bench.ts

import { extractEntry } from "../src/lookup.ts";
import { candidates, rank, searchKey, type ShardRow } from "../src/search.ts";

function time(label: string, fn: () => unknown | Promise<unknown>, runs = 5): Promise<void> {
  return (async () => {
    const ms: number[] = [];
    for (let i = 0; i < runs; i++) {
      const t = performance.now();
      await fn();
      ms.push(performance.now() - t);
    }
    ms.sort((a, b) => a - b);
    console.log(`${label}: median ${ms[Math.floor(runs / 2)].toFixed(2)} ms, min ${ms[0].toFixed(2)} ms`);
  })();
}

// A 1 MiB search shard (export.SEARCH_SHARD_BYTES): ~14,000 rows.
const rows: ShardRow[] = [];
for (let i = 0; rows.length * 75 < 1024 * 1024; i++) rows.push([`Acme ${i} Industrial Holdings Inc`, `acme-${i}-industrial-holdings-inc`, i % 9 ? "tail" : "page", i % 40]);
const shardText = JSON.stringify(rows);
console.log(`shard: ${(shardText.length / 1024).toFixed(0)} KiB, ${rows.length} rows`);
await time("parse 1 MiB shard", () => JSON.parse(shardText));
rows.sort((a, b) => (searchKey(a[0]) < searchKey(b[0]) ? -1 : 1));
await time("rank every row of a 1 MiB shard (what is avoided)", () => rank(rows, searchKey("acme 99")));
await time("candidates + rank, 1 MiB shard (ASCII names)", () => rank(candidates(rows, searchKey("acme 99")).rows, searchKey("acme 99")));
const uni = rows.map((r) => [`Société ${r[0]}`, r[1], r[2], r[3]] as ShardRow);
uni.sort((a, b) => (searchKey(a[0]) < searchKey(b[0]) ? -1 : 1));
await time("candidates + rank, 1 MiB shard (non-ASCII names, NFKD)", () => rank(candidates(uni, searchKey("société acme 99")).rows, searchKey("société acme 99")));
await time("candidates + rank, 1 MiB shard, 2-letter query (longest prefix run)", () => rank(candidates(rows, "ac").rows, "ac"));

// Tail bundles: one object per family, records capped at 50; sizes 1, 5 and 20 MiB.
function bundle(bytes: number): { text: string; last: string } {
  const rec = { record_id: "x:1", title: "SETTLEMENT", official_url: "https://echo.epa.gov/enforcement-case-report?id=1", grade: "B", status: "Final Order" };
  const parts: string[] = [];
  let size = 2;
  let last = "";
  for (let i = 0; size < bytes; i++) {
    last = `family-${String(i).padStart(6, "0")}`;
    const s = `"${last}":${JSON.stringify({ display_name: last, records: Array(10).fill(rec), slug: last })}`;
    parts.push(s);
    size += s.length + 1;
  }
  return { text: "{" + parts.join(",") + "}", last };
}
for (const mib of [1, 5, 20]) {
  const { text, last } = bundle(mib * 1024 * 1024);
  const bytes = new TextEncoder().encode(text);
  const stream = () =>
    new ReadableStream<Uint8Array>({
      start(c) {
        for (let i = 0; i < bytes.length; i += 64 * 1024) c.enqueue(bytes.subarray(i, i + 64 * 1024));
        c.close();
      },
    });
  await time(`extract last entry from ${mib} MiB tail bundle (worst case)`, () => extractEntry(stream(), last));
  await time(`JSON.parse whole ${mib} MiB tail bundle (what is avoided)`, () => JSON.parse(text), 3);
}
