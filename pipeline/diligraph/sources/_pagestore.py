"""Newest-first list paging with a store kept between builds (used by ftc_cases, eeoc_press).

Both sources are server-rendered lists, newest first, with a line "Displaying a - b of N".
One build cannot read the whole list politely, so ``crawl``:

1. reads page 0 and takes the page size from its "Displaying a - b of N" line (b - a + 1),
   never from the URL parameter it asked for, and the item count N;
2. reads the next ``head_pages - 1`` pages (the head pass: new and changed items);
3. continues the backfill from the item offset where the last build stopped
   (``state["next_offset"]``, an item offset, so a change of page size keeps its place),
   until the end of the list ("done") or the time budget.

Items are kept in ``$DILIGRAPH_CACHE/<source_id>/kept.jsonl`` (only the items a source says
are worth keeping, already parsed) and the cursor in ``state.json``. A newest-first list only
grows at the front, so items already passed move to later pages and are read twice (harmless:
the store is keyed by item id); an item removed from the list can make the backfill skip one
item. Without ``DILIGRAPH_CACHE`` the head pass simply continues page by page until the
budget. Requests are spaced ``delay`` seconds apart on top of ``http`` pacing.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .. import http

ENV_CACHE = "DILIGRAPH_CACHE"
_DISPLAYING = re.compile(r"Displaying\s+([\d,]+)\s*-\s*([\d,]+)\s+of\s+([\d,]+)")


def displaying(body: str) -> tuple[int, int, int] | None:
    """(first, last, total) from the "Displaying a - b of N" line, or None."""
    m = _DISPLAYING.search(body)
    if not m:
        return None
    a, b, n = (int(x.replace(",", "")) for x in m.groups())
    return (a, b, n) if 1 <= a <= b else None


def store_dir(source_id: str) -> Path | None:
    root = os.environ.get(ENV_CACHE, "").strip()
    return Path(root) / source_id if root else None


def read_state(store: Path | None) -> dict:
    try:
        state = json.loads((store / "state.json").read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def read_kept(store: Path | None) -> dict:
    kept: dict[str, dict] = {}
    try:
        with open(store / "kept.jsonl", encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                    kept[item["id"]] = item
                except (ValueError, KeyError, TypeError):
                    continue
    except (OSError, TypeError):
        pass
    return kept


class _Pacer:
    def __init__(self, delay: float):
        self.delay = delay
        self.last = None

    def wait(self) -> None:
        if self.last is not None:
            left = self.delay - (time.monotonic() - self.last)
            if left > 0:
                time.sleep(left)
        self.last = time.monotonic()


def crawl(*, source_id: str, out_dir: Path, page_url, parse, keep, head_pages: int, budget: float,
          delay: float, max_pages: int, label: str, trim=None) -> dict[str, Path]:
    """Fetch pages as described above. ``page_url(page, sized)`` builds a URL (``sized`` False
    asks without the page-size parameter); ``parse(text)`` returns the items of a page (dicts
    with an "id"); ``keep(item)`` says whether the store keeps it; ``trim(text)`` optionally
    cuts a page to the part worth writing to disk. Returns ``page_NNNN`` paths, ``store`` (the
    kept items, when there is a store) and ``fetch_log``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    store = store_dir(source_id)
    state = read_state(store)
    kept = read_kept(store)
    kept_before = len(kept)
    pacer = _Pacer(delay)
    paths: dict[str, Path] = {}
    log = {"pages": [], "stop_reason": "done", "store": bool(store), "head_pages": head_pages,
           "budget_seconds": budget}

    def get(page: int, sized: bool):
        pacer.wait()
        url = page_url(page, sized)
        resp = http.fetch(url, timeout=90)
        if resp.status != 200:
            return url, None, f"HTTP {resp.status or 'no answer'}"
        try:
            return url, resp.body.decode("utf-8"), None
        except UnicodeDecodeError:
            return url, resp.body.decode("utf-8", "replace"), None

    def save(seq: int, page: int, url: str, text: str, items: list, shown) -> None:
        path = out / f"page_{seq:04d}.html"
        path.write_text(trim(text) if trim else text, encoding="utf-8")
        paths[f"page_{seq:04d}"] = path
        log["pages"].append({"page": page, "url": url, "items": len(items),
                             "displaying": list(shown) if shown else None})
        if store:
            for item in items:
                if keep(item):
                    kept[item["id"]] = item

    # page 0, with the page-size parameter, then without it if that gives nothing usable
    sized = True
    url, text, problem = get(0, True)
    items = parse(text) if text else []
    if problem or not items:
        log["sized_page0"] = problem or "no items"
        sized = False
        url, text, problem = get(0, False)
        items = parse(text) if text else []
        if problem or not items:
            raise RuntimeError(f"{label} page 0: {problem or 'no items found'}")
    shown = displaying(text)
    size = (shown[1] - shown[0] + 1) if shown else len(items)
    total = shown[2] if shown else None
    log.update({"page_size": size, "page_size_from": "displaying_line" if shown else "items_on_page",
                "page_size_param_used": sized, "total": total})
    save(0, 0, url, text, items, shown)
    seq = 1
    last_page = (total - 1) // size if total else None

    def run(first: int, stop_at: int | None, deep: bool) -> str:
        nonlocal seq
        page = first
        while stop_at is None or page < stop_at:
            if last_page is not None and page > last_page:
                return "end_of_list"
            if seq >= max_pages:
                return "page_cap"
            if time.monotonic() - started > budget:
                return "time_budget"
            url, text, problem = get(page, sized)
            if problem:
                log["problem"] = f"page {page}: {problem}"
                return "error"
            items = parse(text)
            if not items:
                return "empty_page"
            save(seq, page, url, text, items, displaying(text))
            seq += 1
            page += 1
            if deep:
                state["next_offset"] = page * size
        return "head_done"

    head_stop = run(1, head_pages if store else None, False)
    log["head_stop"] = head_stop
    if not store:
        log["stop_reason"] = head_stop
    elif head_stop == "head_done":
        nxt = state.get("next_offset")
        if nxt == "done":
            log["backfill"] = "done earlier"
        else:
            first = max(int(nxt or 0) // size, head_pages)
            stop = run(first, None, True)
            log["backfill"] = {"from_page": first, "stop": stop}
            if stop in ("end_of_list", "empty_page"):
                state["next_offset"] = "done"
                state["done_at"] = time.strftime("%Y-%m-%d", time.gmtime())
            log["stop_reason"] = stop
    else:
        log["stop_reason"] = head_stop
    if store:
        store.mkdir(parents=True, exist_ok=True)
        tmp = store / "kept.jsonl.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            for item in kept.values():
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        tmp.replace(store / "kept.jsonl")
        state.update({"page_size": size, "total": total})
        (store / "state.json").write_text(json.dumps(state))
        kept_path = out / "store.json"
        kept_path.write_text(json.dumps({"items": list(kept.values())}, ensure_ascii=False), encoding="utf-8")
        paths["store"] = kept_path
        log["kept"] = {"before": kept_before, "after": len(kept)}
        log["next_offset"] = state.get("next_offset")
    log["seconds"] = round(time.monotonic() - started, 1)
    log_path = out / "fetch_log.json"
    log_path.write_text(json.dumps(log, indent=1))
    paths["fetch_log"] = log_path
    return paths


def read_log(paths: dict) -> tuple[dict | None, list[str]]:
    """(summary for stats, page URLs by sequence) from the fetch log, if any."""
    p = paths.get("fetch_log")
    if not p or not Path(p).exists():
        return None, []
    log = json.loads(Path(p).read_text())
    summary = {k: log.get(k) for k in ("stop_reason", "seconds", "page_size", "page_size_param_used", "total",
                                       "head_stop", "backfill", "kept", "next_offset", "problem")}
    summary["pages_fetched"] = len(log.get("pages") or [])
    return summary, [pg.get("url") for pg in log.get("pages") or []]
