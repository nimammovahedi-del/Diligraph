import json, os, re, sys, time, csv, io, urllib.request, urllib.error
UA = {"User-Agent": "Mozilla/5.0 (research probe; appeal-decisions feasibility)"}
out = {}
def get(url, n=None, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            b = r.read() if n is None else r.read(n)
            return r.status, dict(r.headers), b
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()[:2000]
    except Exception as e:
        return -1, {}, repr(e).encode()
os.makedirs("results", exist_ok=True)
# ---- California CKAN
for base in ["https://data.chhs.ca.gov", "https://data.ca.gov"]:
    s, h, b = get(base + "/api/3/action/package_search?q=independent+medical+review&rows=20")
    rec = {"status": s}
    try:
        d = json.loads(b)
        rec["packages"] = [{"name": p["name"], "modified": p.get("metadata_modified"),
            "resources": [(r.get("format"), r.get("url"), r.get("last_modified")) for r in p["resources"]]} for p in d["result"]["results"]]
    except Exception as e:
        rec["body"] = b[:500].decode("utf8", "replace")
    out["ckan:" + base] = rec
json.dump(out, open("results/ckan.json", "w"), indent=1)
# download the IMR CSV
csvurl = None
for k, v in out.items():
    for p in v.get("packages", []):
        if "imr" in p["name"] or "independent-medical" in p["name"]:
            for fmt, url, _ in p["resources"]:
                if fmt and fmt.upper() == "CSV" and url:
                    csvurl = csvurl or url
out["csvurl"] = csvurl
if csvurl:
    s, h, b = get(csvurl, timeout=300)
    out["csv_status"] = s; out["csv_bytes"] = len(b)
    open("results/imr.csv", "wb").write(b)
    txt = b.decode("utf-8-sig", "replace")
    rows = list(csv.DictReader(io.StringIO(txt)))
    out["csv_rows"] = len(rows)
    out["csv_cols"] = list(rows[0].keys()) if rows else []
    out["csv_sample"] = rows[:3]
    # column value counts for short columns
    vc = {}
    for c in out["csv_cols"]:
        vals = {}
        for r in rows:
            v = (r.get(c) or "")
            if len(v) < 60: vals[v] = vals.get(v, 0) + 1
        if 0 < len(vals) < 80: vc[c] = sorted(vals.items(), key=lambda x: -x[1])[:40]
    out["csv_valuecounts"] = vc
    lens = {}
    for c in out["csv_cols"]:
        L = [len(r.get(c) or "") for r in rows]
        lens[c] = {"max": max(L), "avg": sum(L)/len(L)}
    out["csv_lens"] = lens
# ---- New York DFS
ny = {}
for u in ["https://www.dfs.ny.gov/robots.txt", "https://www.dfs.ny.gov/sitemap.xml", "https://dfs.ny.gov/sitemap.xml",
          "https://www.dfs.ny.gov/public-appeals/case-number-202211-156063",
          "https://www.dfs.ny.gov/public-appeals/case-number-202112-144469",
          "https://www.dfs.ny.gov/public-appeals", "https://www.dfs.ny.gov/public-appeal"]:
    s, h, b = get(u)
    t = b.decode("utf8", "replace")
    ny[u] = {"status": s, "len": len(b), "ctype": h.get("Content-Type")}
    fn = re.sub(r"[^a-z0-9]+", "_", u.lower())[-60:]
    open("results/ny_" + fn + ".txt", "w").write(t[:400000])
    time.sleep(2)
out["ny"] = ny
json.dump(out, open("results/summary.json", "w"), indent=1, default=str)
print(json.dumps({k: v for k, v in out.items() if not k.startswith("ckan") and k != "csv_sample"}, indent=1, default=str)[:30000])
