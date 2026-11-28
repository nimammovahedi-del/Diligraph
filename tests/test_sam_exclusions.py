import csv
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import _dolapi, sam_exclusions  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "sam_exclusions"
EXTRACT = FIX / "exclusions_extract.zip"
API_PAGE = FIX / "api_page_0000.json"
KEY = "sam-secret-555"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class SamTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=None, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(sam_exclusions, "_now", return_value=now):
            return sam_exclusions.load(self.con, paths or {"extract": EXTRACT}, **kw)

    def rows(self):
        with zipfile.ZipFile(EXTRACT) as zf:
            text = zf.read(zf.namelist()[0]).decode("utf-8")
        return list(csv.reader(io.StringIO(text)))

    def write_zip(self, rows, name="x.zip"):
        buf = io.StringIO()
        csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\n").writerows(rows)
        path = self.tmp / name
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("SAM_Exclusions_Public_Extract_V2_26333.CSV", buf.getvalue())
        return path


class LoadTests(SamTestCase):
    def test_record_fields(self):
        stats = self.load()
        self.assertEqual(stats["rows_loaded"], 9)
        (r,) = self.con.execute("SELECT * FROM record WHERE title = 'USA REMEDIATION SERVICES, INC'").fetchall()
        self.assertRegex(r["native_id"], r"^[0-9a-f]{20}$")
        self.assertEqual(r["record_id"], f"sam_exclusions:{r['native_id']}")
        self.assertEqual((r["record_type"], r["agency"], r["status"]), ("exclusion", "GSA", "Active"))
        self.assertEqual((r["event_date"], r["resolved_date"], r["amount_usd"]), ("2006-12-13", None, None))
        self.assertEqual(r["official_url"], "https://sam.gov/search/?index=ex")
        extra = json.loads(r["extra_json"])
        self.assertEqual((extra["excluding_agency"], extra["exclusion_type"], extra["termination_date"],
                          extra["official_url_kind"]),
                         ("EPA", "Ineligible (Proceedings Completed)", "2105-12-12", "search_landing_page"))
        p = self.con.execute("SELECT * FROM record_party WHERE record_id = ?", (r["record_id"],)).fetchone()
        self.assertEqual((p["role"], p["addr_street"], p["addr_city"], p["addr_state"], p["addr_postal"]),
                         ("respondent", "6583 Merchant Pl., Suite 303", "Warrenton", "VA", "20187"))
        self.assertEqual(json.loads(p["identifiers_json"]), {"cage": "0XLE0", "uei": "G6XJYD71J617"})

    def test_past_termination_and_foreign_address(self):
        self.load()
        (r,) = self.con.execute("SELECT * FROM record WHERE title = 'ACME OVERSEAS TRADING CO., LTD.'").fetchall()
        self.assertEqual(r["resolved_date"], "2021-03-01")
        self.assertIsNone(r["addr_state"])
        self.assertIsNone(r["addr_postal"])
        self.assertEqual(json.loads(r["extra_json"])["state_or_province"], "DU")

    def test_individuals_never_stored(self):
        stats = self.load()
        self.assertEqual(stats["classification_counts"], {"Individual": 1, "Firm": 11, "Vessel": 1})
        self.assertEqual(stats["non_firm_rows_skipped"], 2)
        self.assertEqual(stats["persons_skipped"], {"person_shaped_name": 1, "person_name_columns_filled": 1})
        text = everything(self.con).upper()
        self.assertNotIn("ZZTEST", text)
        self.assertNotIn("PERSONONE", text)

    def test_idempotent_and_withdrawal(self):
        self.load()
        stats = self.load()
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_unchanged"]), (0, 0, 9))
        rows = self.rows()
        keep = [rows[0]] + [r for r in rows[1:] if r[1] != "STANSHIPS INC"]
        stats = self.load({"extract": self.write_zip(keep)}, now="2026-11-29T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        (w,) = self.con.execute("SELECT withdrawn_at FROM record WHERE title = 'STANSHIPS INC'").fetchall()
        self.assertEqual(w[0], "2026-11-29T06:00:00Z")

    def test_limit_turns_off_withdrawal(self):
        self.load()
        stats = self.load(limit=3)
        self.assertEqual(stats["records_withdrawn"], 0)
        self.assertEqual(stats["withdrawal"], "not run: partial input")

    def test_missing_required_column(self):
        rows = [[c if c != "Classification" else "Kind" for c in self.rows()[0]]]
        with self.assertRaises(ValueError):
            self.load({"extract": self.write_zip(rows)})

    def test_api_pages_give_same_ids(self):
        self.load()
        stats = self.load({"api_page_0000.json": API_PAGE})
        self.assertEqual(stats["records_inserted"], 0)
        self.assertEqual(stats["rows_loaded"], 4)
        self.assertEqual(stats["records_withdrawn"], 0)


class FetchTests(SamTestCase):
    def env(self):
        return mock.patch.dict("os.environ", {"SAM_API_KEY": KEY})

    def test_extract_used(self):
        seen = {}

        def fake_download(url, dest, **kw):
            seen.update(url=url, retries=kw.get("retries"))
            shutil.copy(EXTRACT, dest)
            return {"url": url, "status": 200, "bytes": EXTRACT.stat().st_size, "sha256": "x", "headers": {}}

        with self.env(), mock.patch.object(http, "download", side_effect=fake_download), \
                mock.patch.object(http, "fetch") as f:
            paths = sam_exclusions.fetch(self.tmp / "out")
        self.assertIn("api_key=" + KEY, seen["url"])
        self.assertEqual(seen["retries"], 1)
        f.assert_not_called()
        manifest = paths["manifest"].read_text()
        self.assertNotIn(KEY, manifest)
        self.assertEqual(json.loads(manifest)["mode"], "extract")
        self.load(paths)
        self.assertNotIn(KEY, everything(self.con))

    def test_fallback_stays_within_budget_and_hides_key(self):
        def bad_download(url, dest, **kw):
            raise RuntimeError(f"download failed for {url}: HTTP 429")
        body = API_PAGE.read_bytes()
        full = json.loads(body)
        full["excludedEntity"] = full["excludedEntity"] * 7       # a full page of 25+ rows
        full_body = json.dumps(full).encode()
        with self.env(), mock.patch.object(http, "download", side_effect=bad_download), \
                mock.patch.object(http, "fetch", return_value=http.Response("u", 200, {}, full_body)) as f:
            paths = sam_exclusions.fetch(self.tmp / "out")
        self.assertEqual(f.call_count, 3)                             # 2 extract attempts + 3 pages = 5
        for call in f.call_args_list:
            self.assertEqual(call.kwargs["retries"], 0)
            self.assertIn("classification=Firm", call.args[0])
        manifest = json.loads(paths["manifest"].read_text())
        self.assertEqual((manifest["mode"], manifest["requests"]), ("api_pages", sam_exclusions.MAX_REQUESTS))
        for p in (self.tmp / "out").iterdir():
            self.assertNotIn(KEY, p.read_text())

    def test_total_failure_message_has_no_key(self):
        def bad_download(url, dest, **kw):
            raise RuntimeError(f"download failed for {url}: HTTP 403")
        with self.env(), mock.patch.object(http, "download", side_effect=bad_download), \
                mock.patch.object(http, "fetch", return_value=http.Response("u", 403, {}, b"{}")):
            with self.assertRaises(_dolapi.SourceError) as ctx:
                sam_exclusions.fetch(self.tmp / "out")
        self.assertNotIn(KEY, str(ctx.exception))
        self.assertIn("REDACTED", str(ctx.exception))
        self.assertIsNone(ctx.exception.__context__)

    def test_missing_key(self):
        with mock.patch.dict("os.environ", {"SAM_API_KEY": "  "}):
            with self.assertRaises(_dolapi.MissingKeyError) as ctx:
                sam_exclusions.fetch(self.tmp)
        self.assertIn("SAM_API_KEY", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
