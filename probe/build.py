import csv, io, json, os, re, subprocess, sys, collections, math, random
os.makedirs("out", exist_ok=True)
URL = "https://data.chhs.ca.gov/dataset/b79b3447-4c10-4ae6-84e2-1076f83bb24e/resource/3340c5d7-4054-4d03-90e0-5f44290ed095/download/independent-medical-review-imr-determinations-trends.csv"
subprocess.run(["curl", "-sSL", "-A", "Mozilla/5.0", "-o", "imr.csv", URL], check=True)
subprocess.run(["curl", "-sSL", "-A", "Mozilla/5.0", "-o", "out/imrdatadictionary.pdf",
  "https://data.chhs.ca.gov/dataset/b79b3447-4c10-4ae6-84e2-1076f83bb24e/resource/2c5c2144-138f-4feb-b2af-a1176995e1b1/download/imrdatadictionary.pdf"])
raw = open("imr.csv", "rb").read()
txt = raw.decode("utf-8-sig", "replace")
rows = list(csv.DictReader(io.StringIO(txt)))
cols = list(rows[0].keys())
rep = {"bytes": len(raw), "rows": len(rows), "cols": cols}
vc = {}
for c in cols:
    cnt = collections.Counter(r[c] for r in rows)
    L = [len(r[c] or "") for r in rows]
    vc[c] = {"distinct": len(cnt), "maxlen": max(L), "avglen": round(sum(L)/len(L)), "top": cnt.most_common(30) if max(L) < 120 else None}
rep["cols_profile"] = vc
random.seed(1)
rep["samples"] = random.sample(rows, 12)
json.dump(rep, open("out/profile.json", "w"), indent=1)
# ---- prototype: BM25 similar-case search over the longest free-text column
textcol = max(cols, key=lambda c: vc[c]["avglen"])
tok = lambda s: re.findall(r"[a-z][a-z0-9\-]{2,}", s.lower())
STOP = set("the and for that with was this are not has have patient enrollee health plan reviewer physician medical treatment request requested review independent from which were been his her their they she who also any all may other these there than such into upon based".split())
docs = [[w for w in tok(r[textcol]) if w not in STOP] for r in rows]
df = collections.Counter(w for d in docs for w in set(d))
N = len(docs); avgdl = sum(map(len, docs)) / N
idf = {w: math.log(1 + (N - n + 0.5) / (n + 0.5)) for w, n in df.items()}
tfs = [collections.Counter(d) for d in docs]
def search(q, k=5):
    qs = [w for w in tok(q) if w not in STOP]
    sc = []
    for i, tf in enumerate(tfs):
        s = 0.0
        for w in qs:
            f = tf.get(w)
            if f: s += idf[w] * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * len(docs[i]) / avgdl))
        if s: sc.append((s, i))
    sc.sort(reverse=True)
    return sc[:k], len(sc)
queries = [
  "Denied Wegovy semaglutide for obesity, not medically necessary, BMI 35",
  "proton beam therapy prostate cancer denied as experimental investigational",
  "residential treatment eating disorder anorexia denied not medically necessary lower level of care",
  "continuous glucose monitor type 2 diabetes denied",
  "applied behavior analysis ABA autism hours reduced",
  "breast reduction surgery cosmetic denied back pain",
]
res = {"textcol": textcol, "vocab": len(df), "queries": []}
for q in queries:
    top, hits = search(q, 6)
    res["queries"].append({"q": q, "matches": hits, "top": [{"score": round(s, 2), **{c: rows[i][c][:700] for c in cols}} for s, i in top]})
json.dump(res, open("out/search_demo.json", "w"), indent=1)
# shard size estimate: compact JSON per decision
compact = [{c: r[c] for c in cols} for r in rows]
s = json.dumps(compact, separators=(",", ":"))
import gzip
res2 = {"json_bytes": len(s), "gzip_bytes": len(gzip.compress(s.encode()))}
json.dump(res2, open("out/size.json", "w"))
print(json.dumps({"rows": len(rows), "cols": cols, "textcol": textcol, **res2}, indent=1))
