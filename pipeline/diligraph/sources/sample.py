"""Pull small real samples of each bulk source so collectors are written against
actual columns and values. Writes header + first rows + row counts per file.

    PYTHONPATH=pipeline python -m diligraph.sources.sample --out build/samples
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import traceback
import zipfile
from pathlib import Path

from .. import http

csv.field_size_limit(1 << 30)
WATCH = ("BOEING", "WELLS FARGO", "TYSON FOODS", "EXXON", "3M CO")


def _sample_csv(handle, out_path: Path, *, rows: int = 60, watch_cols: tuple[str, ...] = ()) -> dict:
    """Copy header + first `rows` rows, plus up to 40 rows naming a watched company."""
    reader = csv.reader(io.TextIOWrapper(handle, encoding="utf-8", errors="replace", newline=""))
    header = next(reader, [])
    watch_idx = [header.index(c) for c in watch_cols if c in header]
    kept, watched, total = [], [], 0
    for row in reader:
        total += 1
        if total <= rows:
            kept.append(row)
        elif watch_idx and len(watched) < 40:
            cells = " ".join(row[i] for i in watch_idx if i < len(row)).upper()
            if any(w in cells for w in WATCH):
                watched.append(row)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(header)
        writer.writerows(kept)
        writer.writerows(watched)
    return {"file": out_path.name, "columns": len(header), "rows_total": total,
            "rows_sampled": len(kept) + len(watched), "header": header}


def _sample_zip(zip_path: Path, out_dir: Path, watch: dict[str, tuple[str, ...]] | None = None,
                rows: int = 60) -> list[dict]:
    results = []
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            entry = {"member": info.filename, "bytes": info.file_size}
            if info.filename.lower().endswith(".csv"):
                cols = ()
                for key, value in (watch or {}).items():
                    if key.lower() in info.filename.lower():
                        cols = value
                with archive.open(info) as handle:
                    entry.update(_sample_csv(handle, out_dir / Path(info.filename).name, rows=rows, watch_cols=cols))
            results.append(entry)
    return results


def gleif(out: Path, tmp: Path) -> dict:
    index = json.loads(http.fetch("https://goldencopy.gleif.org/api/v2/golden-copies/publishes/lei2/latest").body)
    rr_index = json.loads(http.fetch("https://goldencopy.gleif.org/api/v2/golden-copies/publishes/rr/latest").body)
    (out / "gleif").mkdir(parents=True, exist_ok=True)
    (out / "gleif" / "lei2_latest.json").write_text(json.dumps(index, indent=1))
    (out / "gleif" / "rr_latest.json").write_text(json.dumps(rr_index, indent=1))
    report = {}
    for kind, idx, watch in (("rr", rr_index, {}),
                             ("lei2", index, {".csv": ("Entity.LegalName",)})):
        url = idx["data"]["full_file"]["csv"]["url"]
        meta = http.download(url, tmp / f"gleif_{kind}.zip")
        report[kind] = {"url": url, "bytes": meta["bytes"],
                        "files": _sample_zip(tmp / f"gleif_{kind}.zip", out / "gleif" / kind, watch)}
    return report


def echo(out: Path, tmp: Path) -> dict:
    report = {}
    for name, watch in (("case_downloads", {"DEFENDANTS": ("DEFENDANT_NAME",), "FACILITIES": ("FACILITY_NAME",)}),
                        ("frs_downloads", {"FRS_FACILITIES": ("FAC_NAME",), "ORGANIZATION": ("ORG_NAME",)})):
        url = f"https://echo.epa.gov/files/echodownloads/{name}.zip"
        meta = http.download(url, tmp / f"{name}.zip")
        report[name] = {"url": url, "bytes": meta["bytes"], "last_modified": meta["headers"].get("Last-Modified"),
                        "files": _sample_zip(tmp / f"{name}.zip", out / "echo" / name, watch, rows=40)}
    return report


def small_json(out: Path, tmp: Path) -> dict:
    post = {"Content-Type": "application/json"}
    calls = {
        "usaspending_recipient_search.json": ("https://api.usaspending.gov/api/v2/recipient/", post,
                                              json.dumps({"keyword": "boeing", "limit": 10}).encode()),
        "usaspending_recipient_search_p.json": ("https://api.usaspending.gov/api/v2/recipient/", post,
                                                json.dumps({"keyword": "tyson foods", "limit": 10, "award_type": "all"}).encode()),
        "usaspending_bulk_download_list.json": ("https://api.usaspending.gov/api/v2/bulk_download/list_monthly_files/", post,
                                                json.dumps({"agency": "all", "fiscal_year": 2026, "type": "contracts"}).encode()),
        "hf_fastdol_dataset.json": ("https://huggingface.co/api/datasets/FastDOLz/cross-agency-federal-violations", {}, None),
        "hf_fastdol_tree.json": ("https://huggingface.co/api/datasets/FastDOLz/cross-agency-federal-violations/tree/main?recursive=true", {}, None),
        "hf_fastdol_readme.md": ("https://huggingface.co/datasets/FastDOLz/cross-agency-federal-violations/raw/main/README.md", {}, None),
        "zenodo_fastdol_search.json": ("https://zenodo.org/api/records?q=fastdol&size=5", {}, None),
        "lda_registrants.json": ("https://lda.gov/api/v1/registrants/?page_size=3", {}, None),
        "lda_filings.json": ("https://lda.gov/api/v1/filings/?filing_year=2026&page_size=2", {}, None),
        "doj_press.json": ("https://www.justice.gov/api/v1/press_releases.json?pagesize=3", {}, None),
        "doj_corporate_crime.html": ("https://www.justice.gov/corporate-crime/corporate-crime-case-database", {}, None),
        "cpr_browse.html": ("https://corporate-prosecution-registry.com/browse/", {}, None),
        "hhs_leie_head.csv": ("https://oig.hhs.gov/exclusions/downloadables/UPDATED.csv", {"Range": "bytes=0-20000"}, None),
        "echo_downloads_page.html": ("https://echo.epa.gov/tools/data-downloads", {}, None),
    }
    report = {}
    (out / "small").mkdir(parents=True, exist_ok=True)
    for name, (url, headers, body) in calls.items():
        resp = http.fetch(url, headers=headers, data=body, retries=1, max_bytes=400_000)
        (out / "small" / name).write_bytes(resp.body)
        report[name] = {"url": url, "status": resp.status, "bytes": len(resp.body)}
    # Follow the first USAspending recipient to its detail record (parent links live there).
    try:
        first = json.loads((out / "small" / "usaspending_recipient_search.json").read_text())["results"]
        for i, row in enumerate(first[:3]):
            resp = http.fetch(f"https://api.usaspending.gov/api/v2/recipient/{row['id']}/", retries=1)
            (out / "small" / f"usaspending_recipient_detail_{i}.json").write_bytes(resp.body)
            report[f"usaspending_recipient_detail_{i}.json"] = {"status": resp.status, "id": row["id"]}
    except Exception as err:  # noqa: BLE001 - a sample run records failures and keeps going
        report["usaspending_recipient_detail"] = {"error": str(err)}
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="build/samples")
    parser.add_argument("--tmp", default="build/tmp")
    parser.add_argument("--only", nargs="*", default=["small", "echo", "gleif"])
    args = parser.parse_args(argv)
    out, tmp = Path(args.out), Path(args.tmp)
    out.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, fn in (("small", small_json), ("echo", echo), ("gleif", gleif)):
        if name not in args.only:
            continue
        try:
            report[name] = fn(out, tmp)
        except Exception as err:  # noqa: BLE001
            report[name] = {"error": str(err), "trace": traceback.format_exc()[-1500:]}
        print(name, "done" if "error" not in report[name] else f"FAILED: {report[name]['error']}", file=sys.stderr)
    (out / "report.json").write_text(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
