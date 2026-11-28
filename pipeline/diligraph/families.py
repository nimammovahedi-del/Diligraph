"""Families: today's top parent and every canonical entity under it.

    stats = families.run(con)       # after resolve and match
    families.rank_families(con, n)  # marks n families tier 'page' (called by export.run, not by run)

Top parent
----------
Over canonical entities (``resolve.canon_table``; both ends of every ownership link are
resolved to their survivor and self-links dropped). From an entity, one step goes to:
an open-ended (``end_date IS NULL``) ``ultimate_parent`` link if there is one, else an
open-ended ``direct_parent`` link, else an open-ended ``branch_of`` link (a branch is
part of its head office's legal entity; GLEIF branches rarely report a consolidation
parent). Among several open links of the same kind the one with the latest start_date
wins, then the smallest parent id. ``successor_of`` is not ownership and is ignored. Links with ``confidence`` below
``FOLLOW_MIN_CONFIDENCE`` (0.5: GLEIF records whose registration lapsed more than a year
ago, see ``sources.gleif``) are never followed, for the current top or ``top_at``; they
stay visible in ``chain`` output as ``ignored_links`` and are counted in
``stats["stale_links_ignored"]`` (``stats["detached_by_stale"]``: entities that had only
stale parents and are now their own top).
Steps are repeated until an entity with no next step is reached: that is the top.
* cycle: the top is the smallest entity id on the cycle (the same for every entity that
  reaches the cycle, so the family is well defined); counted in ``stats["cycles"]``.
* more than ``MAX_DEPTH`` (12) steps without reaching a top: the entity is its own top
  (standalone) and counted in ``stats["depth_exceeded"]``.
``depth`` in family_member is the number of steps from the entity to the top.
``Ownership.chain(e)`` lists the hops of that walk (kind, child, parent, start, end,
confidence, source); ``Ownership.owned_since(e)`` is the latest start_date on it (the date
from which the whole chain to the top is recorded; None when no hop has a start).
``stats["ultimate_direct_disagree"]``: entities whose open ultimate parent and open direct
parent lead to different tops (the ultimate link wins; counted for review).

Owner at the time of a record (``Ownership.top_at``)
---------------------------------------------------
The same walk, but at each step the links whose dates cover the event date
(``start_date`` NULL or <= date, ``end_date`` NULL or >= date) are preferred (same kind
order); when no link of the entity covers the date, the entity's current (open-ended)
step is used. No date, a cycle or too many steps -> the current top. GLEIF start dates are
the start of the reported relationship period, so for most older records this gives the
current top.

Rows written
------------
Every canonical entity belongs to exactly one family, but family/family_member rows are
written only for families with 2+ members or at least one A/B/C record_match. family_id =
'df_' + the top entity id's suffix. display_name = the top's legal name. slug = the
top's legal name in lower-case ASCII words joined by '-'; on collision the families
sharing a base slug are ordered (active top first, more members first, family_id) and the
first keeps the base, the next get '-2', '-3' ... (skipping slugs already taken). Slugs
are deterministic for the same data but can move when the data changes. An empty base
slug becomes 'family-' + the id suffix. record_count and penalty_total_usd count each
record once per family, from grade A and B matches only. tier is left 'tail'.

Re-runs
-------
family_member is replaced. family rows are upserted; families no longer produced are
deleted unless reply, dossier or change_event rows point at them (then kept with their
old values and counted in ``stats["stale_kept_referenced"]``).
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict

from . import resolve

MAX_DEPTH = 12
KIND_ORDER = {"ultimate_parent": 0, "direct_parent": 1, "branch_of": 2}
FOLLOW_MIN_CONFIDENCE = 0.5


def _pick_link(links: list[tuple]) -> tuple | None:
    """links: (parent, kind, start, end, ...). Preferred kind, latest start, smallest parent."""
    if not links:
        return None
    return min(links, key=lambda l: (KIND_ORDER[l[1]], _neg(l[2]), l[0]))


def _pick(links: list[tuple]) -> str | None:
    best = _pick_link(links)
    return best[0] if best else None


def _neg(date: str | None) -> tuple:
    # sort key putting the latest date first, NULL last
    if not date:
        return (1, "")
    return (0, "".join(chr(0x10FFFF - ord(c)) for c in date))


class Ownership:
    """Ownership graph over canonical entities. Build after ``resolve.canon_table(con)``."""

    def __init__(self, con):
        # links / ignored: child -> [(parent, kind, start, end, confidence, source_id)]
        self.links: dict[str, list[tuple]] = defaultdict(list)
        self.ignored: dict[str, list[tuple]] = defaultdict(list)
        rows = con.execute("""
            SELECT coalesce(cc.canon_id, l.child_id), coalesce(cp.canon_id, l.parent_id),
                   l.link_kind, l.start_date, l.end_date, l.confidence, l.source_id
            FROM ownership_link l
            LEFT JOIN temp.canon cc ON cc.entity_id = l.child_id
            LEFT JOIN temp.canon cp ON cp.entity_id = l.parent_id
            WHERE l.link_kind IN ('ultimate_parent', 'direct_parent', 'branch_of')""")
        self.stats = Counter()
        nodes = set()
        for child, parent, kind, start, end, conf, src in rows:
            if child == parent:
                self.stats["self_links_after_canon"] += 1
                continue
            link = (parent, kind, start, end, conf, src)
            if conf is not None and conf < FOLLOW_MIN_CONFIDENCE:
                self.ignored[child].append(link)
                if end is None:
                    self.stats["stale_links_ignored"] += 1
                continue
            self.links[child].append(link)
            nodes.add(child)
            nodes.add(parent)
        self.next = {}
        self.next_link: dict[str, tuple] = {}
        for child, links in self.links.items():
            best = _pick_link([l for l in links if l[3] is None])
            if best is not None:
                self.next[child] = best[0]
                self.next_link[child] = best
        self.stats["detached_by_stale"] = sum(
            1 for c, ls in self.ignored.items() if c not in self.next and any(l[3] is None for l in ls))
        self.tops: dict[str, tuple[str, int]] = {}
        for node in sorted(nodes):
            self.tops[node] = self._walk(node)
        for child, links in self.links.items():
            ult = _pick([l for l in links if l[3] is None and l[1] == "ultimate_parent"])
            direct = _pick([l for l in links if l[3] is None and l[1] == "direct_parent"])
            if ult and direct and self.top(ult) != self.top(direct):
                self.stats["ultimate_direct_disagree"] += 1

    def _walk(self, start: str) -> tuple[str, int]:
        path = [start]
        index = {start: 0}
        cur = start
        while True:
            nxt = self.next.get(cur)
            if nxt is None:
                return cur, len(path) - 1
            if nxt in index:          # cycle: smallest id on it is the top
                cycle = path[index[nxt]:]
                top = min(cycle)
                if start == top:
                    self.stats["cycles"] += 1
                return top, path.index(top)
            if len(path) > MAX_DEPTH:
                self.stats["depth_exceeded"] += 1
                return start, 0
            path.append(nxt)
            index[nxt] = len(path) - 1
            cur = nxt

    def top(self, entity_id: str) -> str:
        return self.tops.get(entity_id, (entity_id, 0))[0]

    def chain(self, entity_id: str) -> list[dict]:
        """Hops of the current walk from entity_id to its top (empty when it is its own top)."""
        top = self.top(entity_id)
        hops, cur, seen = [], entity_id, {entity_id}
        while cur != top and cur in self.next_link and len(hops) <= MAX_DEPTH:
            parent, kind, start, end, conf, src = self.next_link[cur]
            hops.append({"kind": kind, "child": cur, "parent": parent, "valid_from": start,
                         "valid_to": end, "confidence": conf, "source": src})
            if parent in seen:
                break
            seen.add(parent)
            cur = parent
        return hops

    def owned_since(self, entity_id: str) -> str | None:
        starts = [h["valid_from"] for h in self.chain(entity_id) if h["valid_from"]]
        return max(starts) if starts else None

    def top_at(self, entity_id: str, date: str | None) -> str:
        current = self.top(entity_id)
        if not date:
            return current
        cur, seen = entity_id, {entity_id}
        for _ in range(MAX_DEPTH):
            links = self.links.get(cur, ())
            covering = [l for l in links if (l[2] is None or l[2] <= date) and (l[3] is None or l[3] >= date)]
            nxt = _pick(covering) if covering else self.next.get(cur)
            if nxt is None:
                return cur
            if nxt in seen:
                return current
            seen.add(nxt)
            cur = nxt
        return current


def write_tops(con, own: Ownership) -> int:
    """temp.ent_top(entity_id, top_id, depth) for every entity in the ownership graph.
    Entities not in it are their own top at depth 0."""
    con.execute("DROP TABLE IF EXISTS temp.ent_top")
    con.execute("CREATE TEMP TABLE ent_top (entity_id TEXT PRIMARY KEY, top_id TEXT NOT NULL, depth INTEGER NOT NULL)")
    con.executemany("INSERT INTO temp.ent_top VALUES (?,?,?)", ((e, t, d) for e, (t, d) in own.tops.items()))
    con.execute("CREATE INDEX temp.ent_top_top ON ent_top(top_id)")
    return len(own.tops)


def prepare(con) -> Ownership:
    """canon table + ownership graph + temp.ent_top, shared by match and families."""
    resolve.canon_table(con)
    own = Ownership(con)
    write_tops(con, own)
    return own


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:80].rstrip("-")


def _assign_slugs(fams: list[dict]) -> int:
    """fams: dicts with family_id, base, active, members. Sets 'slug'. Returns collisions."""
    by_base: dict[str, list[dict]] = defaultdict(list)
    for f in fams:
        if not f["base"]:
            f["base"] = "family-" + f["family_id"][3:]
        by_base[f["base"]].append(f)
    used = set(by_base)        # every base slug is reserved for its own first family
    collisions = 0
    for base in sorted(by_base):
        group = sorted(by_base[base], key=lambda f: (not f["active"], -f["members"], f["family_id"]))
        group[0]["slug"] = base
        n = 2
        for f in group[1:]:
            collisions += 1
            while f"{base}-{n}" in used:
                n += 1
            f["slug"] = f"{base}-{n}"
            used.add(f["slug"])
            n += 1
    return collisions


def run(con, own: Ownership | None = None) -> dict:
    stats: dict = {}
    if own is None:
        own = prepare(con)
    stats.update(own.stats)
    stats["graph_entities"] = len(own.tops)
    with con:
        # member counts per top (graph only; everything else is a singleton)
        members = Counter(t for t, _ in own.tops.values())
        # tops of families that have an A/B/C match
        con.execute("DROP TABLE IF EXISTS temp.fam_match")
        con.execute("""
            CREATE TEMP TABLE fam_match AS
            SELECT coalesce(t.top_id, x.eid) AS top_id, x.record_id, x.grade
            FROM (SELECT coalesce(c.canon_id, m.entity_id) AS eid, m.record_id, m.grade
                  FROM record_match m LEFT JOIN temp.canon c ON c.entity_id = m.entity_id
                  WHERE m.grade IN ('A', 'B', 'C')) x
            LEFT JOIN temp.ent_top t ON t.entity_id = x.eid""")
        with_match = {r[0] for r in con.execute("SELECT DISTINCT top_id FROM temp.fam_match")}
        counts = {r[0]: (r[1], r[2] or 0.0) for r in con.execute("""
            SELECT f.top_id, count(*), sum(r.amount_usd)
            FROM (SELECT DISTINCT top_id, record_id FROM temp.fam_match WHERE grade IN ('A', 'B')) f
            JOIN record r ON r.record_id = f.record_id GROUP BY f.top_id""")}
        keep = sorted({t for t, n in members.items() if n >= 2} | with_match)

        con.execute("DROP TABLE IF EXISTS temp.fam_top")
        con.execute("CREATE TEMP TABLE fam_top (top_id TEXT PRIMARY KEY)")
        con.executemany("INSERT INTO temp.fam_top VALUES (?)", ((t,) for t in keep))
        info = {r[0]: (r[1], r[2]) for r in con.execute(
            "SELECT e.entity_id, e.legal_name, e.status FROM entity e JOIN temp.fam_top f ON f.top_id = e.entity_id")}
        fams = []
        for top in keep:
            name, status = info.get(top, (top, "unknown"))
            fams.append({"family_id": "df_" + top.split("_", 1)[-1], "top": top, "name": name,
                         "base": slugify(name), "active": status == "active", "members": max(members.get(top, 1), 1)})
        stats["slug_collisions"] = _assign_slugs(fams)

        con.execute("DROP TABLE IF EXISTS temp.new_family")
        con.execute("""CREATE TEMP TABLE new_family (family_id TEXT PRIMARY KEY, top_entity_id TEXT, display_name TEXT,
                       slug TEXT, record_count INTEGER, penalty_total_usd REAL)""")
        con.executemany("INSERT INTO temp.new_family VALUES (?,?,?,?,?,?)", (
            (f["family_id"], f["top"], f["name"], f["slug"], *counts.get(f["top"], (0, 0.0))) for f in fams))

        # ---- write
        con.execute("DELETE FROM family_member")
        con.execute("DROP TABLE IF EXISTS temp.old_slug")
        con.execute("CREATE TEMP TABLE old_slug AS SELECT family_id, slug FROM family")
        con.execute("UPDATE family SET slug = '~' || family_id")   # free every slug for the upsert
        referenced = "(SELECT family_id FROM reply UNION SELECT family_id FROM dossier UNION " \
                     "SELECT family_id FROM change_event)"
        stats["families_deleted"] = con.execute(
            f"DELETE FROM family WHERE family_id NOT IN (SELECT family_id FROM temp.new_family) "
            f"AND family_id NOT IN {referenced}").rowcount
        con.execute("""
            INSERT INTO family (family_id, top_entity_id, display_name, slug, tier, record_count, penalty_total_usd)
            SELECT family_id, top_entity_id, display_name, slug, 'tail', record_count, penalty_total_usd
            FROM temp.new_family WHERE true
            ON CONFLICT(family_id) DO UPDATE SET top_entity_id = excluded.top_entity_id,
              display_name = excluded.display_name, slug = excluded.slug,
              record_count = excluded.record_count, penalty_total_usd = excluded.penalty_total_usd""")
        stale = [r[0] for r in con.execute(
            "SELECT family_id FROM family WHERE family_id NOT IN (SELECT family_id FROM temp.new_family)")]
        stats["stale_kept_referenced"] = len(stale)
        for fid in stale:
            old = con.execute("SELECT slug FROM temp.old_slug WHERE family_id = ?", (fid,)).fetchone()
            slug = old[0] if old and not con.execute("SELECT 1 FROM family WHERE slug = ?", (old[0],)).fetchone() \
                else "stale-" + fid
            con.execute("UPDATE family SET slug = ? WHERE family_id = ?", (slug, fid))

        member_rows = []
        for f in fams:
            member_rows.append((f["family_id"], f["top"], 0))
        for entity, (top, depth) in own.tops.items():
            if top != entity and top in info:
                member_rows.append(("df_" + top.split("_", 1)[-1], entity, depth))
        con.executemany("INSERT INTO family_member (family_id, entity_id, depth) VALUES (?,?,?)", member_rows)
        for t in ("fam_match", "fam_top", "new_family", "old_slug"):
            con.execute(f"DROP TABLE IF EXISTS temp.{t}")

    stats["families_written"] = len(fams)
    stats["members_written"] = len(member_rows)
    stats["families_multi_member"] = sum(1 for f in fams if f["members"] >= 2)
    stats["families_single_with_match"] = sum(1 for f in fams if f["members"] < 2)
    stats["families_with_ab_records"] = sum(1 for f in fams if counts.get(f["top"], (0,))[0] > 0)
    sizes = Counter()
    for f in fams:
        n = f["members"]
        sizes["1" if n == 1 else "2-9" if n < 10 else "10-99" if n < 100 else "100+"] += 1
    stats["families_by_size"] = dict(sizes)
    stats["largest_families"] = [{"family_id": f["family_id"], "name": f["name"], "members": f["members"]}
                                 for f in sorted(fams, key=lambda f: (-f["members"], f["family_id"]))[:10]]
    return stats


def rank_families(con, n: int, order_by: str = "record_count DESC, penalty_total_usd DESC, family_id",
                  where: str | None = None) -> int:
    """Set tier 'page' on the first ``n`` families by ``order_by`` (an SQL ORDER BY over the
    family table), among those passing ``where`` (an SQL condition, all families when None),
    'tail' on the rest. Returns the number of 'page' families. ``export.run`` calls it with
    ``where='record_count > 0'`` so a family without A/B records never gets a page."""
    cond = f"WHERE {where}" if where else ""
    with con:
        con.execute("UPDATE family SET tier = 'tail' WHERE tier <> 'tail'")
        cur = con.execute(f"UPDATE family SET tier = 'page' WHERE family_id IN "
                          f"(SELECT family_id FROM family {cond} ORDER BY {order_by} LIMIT ?)", (int(n),))
    return cur.rowcount
