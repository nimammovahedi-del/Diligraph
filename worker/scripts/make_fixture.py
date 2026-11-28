"""Build the small static site the Worker tests read, with the real exporter.

    python3 worker/scripts/make_fixture.py

Writes worker/test/fixtures/site (a real ``export.run`` output) and
worker/test/fixtures/search_keys.json (``export.search_key`` and ``export.tail_shard`` for a
list of awkward names), so the TypeScript tests check the Worker against what the Python
pipeline actually produces. Run it again whenever export.py changes, and commit the output.
No network, no secrets: the data is the unit-test fixture plus a few made-up companies.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "pipeline"))

from entity_fixture import case, gleif, link, new_db, sec  # noqa: E402
from test_export import HOSTILE, add_match, lei  # noqa: E402

from diligraph import export, families, match  # noqa: E402

OUT = ROOT / "worker" / "test" / "fixtures"
BUILT_AT = "2026-12-01T06:00:00Z"

# Names whose search keys exercise NFKD, case folding and stripping.
AWKWARD = [
    "Société Générale Énergie SA",
    "ＦＵＬＬＷＩＤＴＨ Holdings",
    "ﬁne ﬂow Industries",
    "İstanbul Trading Co",
    "Straße Logistik GmbH",
    "Ærø Marine ApS",
    "Øresund Bridge Co",
    "Ⅻ Twelve Roman Inc",
    "Kelvin Kelvin Corp",
    "Ångström Optics",
    "Ğüneş Solar",
    "³ Cubed Partners",
    "Ⓐ Circle Corp",
    "東京 Tokyo Branch Ltd",
    "Café & Co. (U.S.A.), L.L.C.",
    "AT&T-Style   Corp",
]


def build():
    con = new_db()
    big = sec(con, 1, "Big Parent Inc", hq_city="Houston", hq_state="TX",
              formers=[("Old Big Oil Corp", "1990-01-01", "2005-01-01")])
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES "
                "('ticker', 'BIGP', ?, 'sec_edgar')", (big,))
    kid = gleif(con, lei(1), "Big Kid Chemicals LLC", hq_city="Baton Rouge", hq_state="LA")
    link(con, kid, big, start="2016-01-01")
    hostile = gleif(con, lei(2), HOSTILE, hq_state="NY")
    mid = gleif(con, lei(3), "Middling Widgets Corp", hq_state="OH")
    conly = gleif(con, lei(4), "Possibly Maybe Corp", hq_state="CA")

    n = 1
    def rec(names, eid, grade, date, amount=None, evidence="one candidate family, distinctive name (X Y)"):
        nonlocal n
        r = case(con, n, names, event_date=date, amount=amount)
        add_match(con, r, 0, eid, grade, evidence)
        n += 1

    rec(["BIG PARENT INC"], big, "A", "2020-01-01", 1000.0, "one candidate family, corroborated: legal name")
    rec(["BIG PARENT INC"], big, "B", "2019-05-01", 50.5)
    rec(["BIG KID CHEMICALS LLC"], kid, "B", "2010-03-03", 7.0,
        f"{match.PREDATES_TAG} 2016-01-01] one candidate family, distinctive name (BIG KID)")
    rec(["BIG PARENT"], big, "C", "2018-01-01", None, "one candidate family, name not distinctive")
    rec(["<b>HOSTILE</b> \"PARTY\""], hostile, "B", "2017-01-01", 3.0)
    rec(["MIDDLING WIDGETS CORP"], mid, "B", "2015-01-01")
    rec(["POSSIBLY MAYBE"], conly, "C", "2014-01-01")
    # More tail families, including several whose names share the "bi" prefix, and the
    # awkward names so their keys land in real shards.
    for i, name in enumerate(["Bigger Fish Co", "Bigfoot Hauling LLC", "Bibigo Foods Inc"] + AWKWARD):
        e = gleif(con, lei(100 + i), name, hq_state="WA")
        rec([name.upper()], e, "B" if i % 3 else "A", f"201{i % 10}-02-0{1 + i % 9}", float(i))
    families.run(con)
    return con


def main():
    con = build()
    site = OUT / "site"
    # A tiny shard size makes the exporter split shards ("bi" -> "big", "bib", ...) so the
    # Worker's longest-listed-prefix rule is tested against a real split.
    export.SEARCH_SHARD_BYTES = 150
    stats = export.run(con, site, page_families=2, built_at=BUILT_AT)
    keys = {name: {"key": export.search_key(name)} for name in AWKWARD + [HOSTILE, "", "   ", "東京"]}
    slugs = sorted(json.loads((site / "api/v1/companies.json").read_text()), key=lambda c: c["slug"])
    tails = {}
    for p in sorted((site / "api/v1/tail").iterdir()):
        for slug in json.loads(p.read_text()):
            tails[slug] = export.tail_shard(slug)
    (OUT / "search_keys.json").write_text(json.dumps(
        {"keys": keys, "page_slugs": [c["slug"] for c in slugs], "tail_shards": tails,
         "safe_slug_pattern": export.SAFE_SLUG.pattern, "grade_text": export.GRADE_TEXT,
         "stats": {k: stats[k] for k in ("page_families", "tail_families", "search_shards", "files_written")}},
        ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: stats[k] for k in ("page_families", "tail_families", "search_shards", "files_written")}))


if __name__ == "__main__":
    main()
