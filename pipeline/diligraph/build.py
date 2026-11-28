"""Run the collectors end to end and write a report of what the real data produced.

    PYTHONPATH=pipeline python -m diligraph.build --db build/diligraph.sqlite --report build/build-report.json

This is the data half of the scheduled job. Rendering pages comes later.
"""
from __future__ import annotations

import argparse
import json
import resource
import sys
import time
import traceback
from pathlib import Path

from . import db, http
from .sources import echo, edgar, gleif

COLLECTORS = {"echo": echo, "gleif": gleif, "edgar": edgar}


def _rows(con, sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args)]


def summarise(con) -> dict:
    """Counts plus a first, unpublished look at how many enforcement parties share
    an exact normalised name with a registry entity. This is a size estimate for
    the matching step, not a match."""
    out: dict = {"tables": {}}
    for table in ("source", "entity", "entity_identifier", "entity_name", "ownership_link",
                  "record", "record_party", "capture"):
        out["tables"][table] = con.execute(f"select count(*) from {table}").fetchone()[0]
    out["entity_kinds"] = _rows(con, "select entity_kind, status, count(*) n from entity group by 1,2 order by n desc")
    out["link_kinds"] = _rows(con, "select link_kind, count(*) n, sum(end_date is null) open_ended from ownership_link group by 1")
    out["record_status"] = _rows(con, "select status, count(*) n from record group by 1 order by n desc limit 15")
    out["record_years"] = _rows(con, "select substr(event_date,1,3)||'0s' decade, count(*) n, "
                                     "round(sum(coalesce(amount_usd,0))) penalties from record group by 1 order by 1")
    out["party_roles"] = _rows(con, "select role, count(*) n, count(distinct name_norm) names from record_party group by 1")
    out["name_overlap"] = _rows(con, """
        with party as (select distinct name_norm from record_party where role in ('defendant','respondent') and name_norm <> ''),
             reg as (select name_norm, count(distinct entity_id) n from entity_name group by 1)
        select (select count(*) from party) party_names,
               (select count(*) from party p join reg r using (name_norm)) names_in_registry,
               (select count(*) from party p join reg r using (name_norm) where r.n = 1) names_unique_in_registry
    """)
    # Identifier overlap: SEC filers that state an LEI which GLEIF also has. A join key for
    # the matching step, not a match.
    out["sec_lei_in_gleif"] = _rows(con, """
        with sec as (select distinct value from entity_identifier where scheme = 'lei' and source_id = 'sec_edgar'),
             gl as (select distinct value from entity_identifier where scheme = 'lei' and source_id = 'gleif_lei')
        select (select count(*) from sec) sec_lei_values,
               (select count(*) from sec join gl using (value)) also_in_gleif
    """)
    out["echo_sec_name_overlap"] = _rows(con, """
        with party as (select distinct p.name_norm from record_party p join record r using (record_id)
                       where r.source_id = 'epa_echo_cases' and p.role in ('defendant','respondent') and p.name_norm <> ''),
             sec as (select name_norm, count(distinct entity_id) n from entity_name where source_id = 'sec_edgar' group by 1)
        select (select count(*) from party) party_names,
               (select count(*) from party p join sec s using (name_norm)) names_in_sec,
               (select count(*) from party p join sec s using (name_norm) where s.n = 1) names_unique_in_sec
    """)
    out["top_defendants"] = _rows(con, """
        select p.name_norm, count(distinct p.record_id) cases, round(sum(coalesce(r.amount_usd,0))) penalties
        from record_party p join record r using (record_id)
        where p.role = 'defendant' and p.name_norm <> '' group by 1 order by cases desc limit 40""")
    out["sample_records"] = _rows(con, "select record_id, title, status, event_date, resolved_date, amount_usd, "
                                       "name_as_written, official_url from record where amount_usd is not null "
                                       "order by event_date desc limit 5")
    return out


def check_urls(con) -> list[dict]:
    """Open a few official links so a broken URL pattern is caught before it ships."""
    checks = []
    for row in con.execute("select record_id, official_url from record order by event_date desc limit 3"):
        resp = http.fetch(row["official_url"], retries=1, max_bytes=60_000)
        body = resp.body.decode("utf-8", "replace")
        native = row["record_id"].split(":", 1)[1]
        checks.append({"record_id": row["record_id"], "url": row["official_url"], "status": resp.status,
                       "final_url": resp.url, "bytes": len(resp.body),
                       "title": body.split("<title>")[1].split("</title>")[0].strip()[:120] if "<title>" in body else None,
                       "mentions_id": native in body})
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="build/diligraph.sqlite")
    parser.add_argument("--report", default="build/build-report.json")
    parser.add_argument("--tmp", default="build/tmp")
    parser.add_argument("--only", nargs="*", default=list(COLLECTORS))
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = db.create(db_path) if not db_path.exists() else db.connect(db_path)
    report: dict = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "collectors": {}}
    failed = False
    for name in args.only:
        module = COLLECTORS[name]
        entry: dict = {}
        try:
            start = time.monotonic()
            paths = module.fetch(Path(args.tmp) / name)
            entry["fetch_seconds"] = round(time.monotonic() - start, 1)
            entry["files"] = {k: Path(v).stat().st_size for k, v in paths.items()}
            start = time.monotonic()
            entry["stats"] = module.load(con, paths)
            con.commit()
            entry["load_seconds"] = round(time.monotonic() - start, 1)
        except Exception as err:  # noqa: BLE001 - report every collector, then fail the job
            failed = True
            entry["error"] = str(err)
            entry["trace"] = traceback.format_exc()[-3000:]
        entry["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
        report["collectors"][name] = entry
        print(name, json.dumps({k: v for k, v in entry.items() if k != "stats"})[:600], file=sys.stderr)
    try:
        report["summary"] = summarise(con)
        report["url_checks"] = check_urls(con)
    except Exception as err:  # noqa: BLE001
        failed = True
        report["summary_error"] = traceback.format_exc()[-3000:]
    con.close()
    report["db_bytes"] = db_path.stat().st_size
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(json.dumps(report, indent=1, default=str))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
