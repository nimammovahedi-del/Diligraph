import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import _dolapi, dol_osha  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "dol_osha"
KEY = "test-key-123/abc"
VIOLATIONS = json.loads((FIX / "violation_0000.json").read_text())["data"]
INSPECTIONS = json.loads((FIX / "inspection_0000.json").read_text())["data"]


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class FakeDol:
    """Answers like the DOL API: honours limit/offset, and filter_object unless told not to."""

    def __init__(self, *, apply_filter=True, fail=(), refuse_filter=False):
        self.apply_filter, self.fail, self.refuse_filter = apply_filter, set(fail), refuse_filter
        self.calls = []

    def __call__(self, url, **kw):
        self.calls.append(url)
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        assert q.get("X-API-KEY") == KEY
        endpoint = u.path.split("/")[-2]
        if (endpoint, q.get("offset")) in self.fail:
            return http.Response(url, 502, {}, b'{"message": "Internal server error"}')
        rows = VIOLATIONS if endpoint == "violation" else INSPECTIONS
        if "filter_object" in q:
            if self.refuse_filter:
                return http.Response(url, 400, {}, b'{"message": "bad filter"}')
            if self.apply_filter:
                f = json.loads(q["filter_object"])
                if f["operator"] == "gt":
                    rows = [r for r in rows if (r.get(f["field"]) or "")[:10] > f["value"]]
                elif f["operator"] == "in":
                    rows = [r for r in rows if r[f["field"]] in f["value"]]
        off, lim = int(q.get("offset", 0)), int(q.get("limit", 10))
        return http.Response(url, 200, {}, json.dumps({"data": rows[off:off + lim]}).encode())


class OshaTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def manifest(self, **kw):
        m = {"mode": "filtered", "violation_mode": "filtered", "inspection_mode": "filtered",
             "floor": "2025-11-28", "pages": []}
        m.update(kw)
        path = self.tmp / "manifest.json"
        path.write_text(json.dumps(m))
        return path

    def fixture_paths(self, **kw):
        return {"manifest": self.manifest(**kw), "violation_0000.json": FIX / "violation_0000.json",
                "inspection_0000.json": FIX / "inspection_0000.json"}

    def load(self, paths=None, **kw):
        with mock.patch.object(dol_osha, "_now", return_value="2026-11-28T06:00:00Z"):
            return dol_osha.load(self.con, paths or self.fixture_paths(), **kw)

    def fetch(self, fake, **env):
        with mock.patch.dict("os.environ", {"DOL_API_KEY": KEY}), \
                mock.patch.object(http, "fetch", side_effect=fake), \
                mock.patch.object(dol_osha, "_today", return_value=date(2026, 11, 28)), \
                mock.patch.object(dol_osha, "PAGE_SIZE", 5):
            return dol_osha.fetch(self.tmp / "out")


class LoadTests(OshaTestCase):
    def test_record_fields(self):
        stats = self.load()
        self.assertEqual(stats["rows_loaded"], 5)
        r = self.con.execute("SELECT * FROM record WHERE native_id = '304854094'").fetchone()
        self.assertEqual(r["record_id"], "dol_osha:304854094")
        self.assertEqual((r["record_type"], r["agency"], r["title"]), ("inspection", "OSHA", "K O PRODUCTS CO"))
        self.assertEqual((r["event_date"], r["resolved_date"], r["status"]), ("2004-06-14", "2004-06-21", None))
        self.assertEqual(r["official_url"],
                         "https://www.osha.gov/ords/imis/establishment.inspection_detail?id=304854094")
        # 3 items in the window; the deleted item (99,999) and the 2020 item (55,555) are left out
        self.assertEqual((r["amount_usd"], r["amount_kind"]), (2000.0, "penalty"))
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["citation_items"], 3)
        self.assertEqual(extra["initial_penalty_total"], 3750.0)
        self.assertEqual(extra["official_url_kind"], "inspection_detail_page")
        self.assertEqual(stats["violation_rows_deleted_flag"], 2)
        self.assertEqual(stats["violation_rows_outside_window"], 1)
        p = self.con.execute("SELECT * FROM record_party WHERE record_id = 'dol_osha:304854094'").fetchone()
        self.assertEqual((p["role"], p["name_as_written"], p["addr_street"], p["addr_city"], p["addr_state"],
                          p["addr_postal"], p["sic"], p["naics"]),
                         ("respondent", "K O PRODUCTS CO", "2225 M 139", "BENTON HARBOR", "MI", "49022", "3465", "336370"))

    def test_naics_zero_dropped(self):
        self.load()
        p = self.con.execute("SELECT naics FROM record_party WHERE record_id = 'dol_osha:15545338'").fetchone()
        self.assertIsNone(p["naics"])

    def test_persons_and_unpenalised_not_stored(self):
        stats = self.load()
        self.assertEqual(stats["persons_skipped"], {"first_name": 1})
        self.assertEqual(stats["rows_skipped"], {"no_penalty_in_fetched_violations": 1})
        self.assertNotIn("ZZTEST", everything(self.con).upper())

    def test_idempotent(self):
        self.load()
        stats = self.load()
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_unchanged"]), (0, 0, 5))

    def test_plain_mode_ignores_window(self):
        stats = self.load(self.fixture_paths(mode="plain", violation_mode="plain"))
        r = self.con.execute("SELECT amount_usd FROM record WHERE native_id = '304854094'").fetchone()
        self.assertEqual(r["amount_usd"], 57555.0)    # the 2020 item counts when no window was applied
        self.assertEqual(stats["mode"], "plain")

    def test_limit(self):
        stats = self.load(limit=2)
        self.assertEqual(stats["inspection_rows_read"], 2)


class FetchTests(OshaTestCase):
    def check_no_key(self, out: Path):
        for f in out.iterdir():
            self.assertNotIn(KEY, f.read_text())
            self.assertNotIn("test-key-123", f.read_text())

    def test_filtered_run(self):
        fake = FakeDol()
        paths = self.fetch(fake)
        manifest = json.loads(paths["manifest"].read_text())
        self.assertEqual(manifest["mode"], "filtered")
        self.assertEqual(manifest["floor"], "2025-11-28")
        self.assertTrue(any("filter_object" in c and "in" in c for c in fake.calls if "/inspection/" in c))
        self.check_no_key(self.tmp / "out")
        stats = self.load(paths)
        self.assertEqual(stats["rows_loaded"], 5)
        self.assertNotIn("test-key-123", everything(self.con))

    def test_failed_page_is_skipped(self):
        fake = FakeDol(fail={("violation", "5")})
        paths = self.fetch(fake)
        manifest = json.loads(paths["manifest"].read_text())
        self.assertEqual([p["status"] for p in manifest["pages"] if p.get("failed")], [502])
        self.assertIn("violation_0001.json", paths)        # paging went on after the failed page
        stats = self.load(paths)
        self.assertEqual(stats["pages_failed"], 1)

    def test_filter_ignored_falls_back_to_plain(self):
        paths = self.fetch(FakeDol(apply_filter=False))
        manifest = json.loads(paths["manifest"].read_text())
        self.assertEqual((manifest["violation_mode"], manifest["mode"]), ("plain", "plain"))
        self.assertTrue(any("not applied" in n for n in manifest["notes"]))
        self.load(paths)

    def test_filter_refused_falls_back_to_plain(self):
        fake = FakeDol(refuse_filter=True)
        paths = self.fetch(fake)
        manifest = json.loads(paths["manifest"].read_text())
        self.assertEqual(manifest["mode"], "plain")
        self.assertTrue(all("filter_object" not in c for c in fake.calls[1:]))

    def test_all_pages_fail(self):
        fake = FakeDol(fail={("violation", str(o)) for o in range(0, 100, 5)})
        with self.assertRaises(_dolapi.SourceError) as ctx:
            self.fetch(fake)
        self.assertNotIn(KEY, str(ctx.exception))

    def test_missing_key(self):
        with mock.patch.dict("os.environ", {"DOL_API_KEY": ""}):
            with self.assertRaises(_dolapi.MissingKeyError) as ctx:
                dol_osha.fetch(self.tmp)
        self.assertIn("DOL_API_KEY", str(ctx.exception))

    def test_exception_never_carries_key(self):
        def boom(url, **kw):
            raise ValueError("bad url " + url)
        with self.assertRaises(_dolapi.SourceError) as ctx:
            self.fetch(boom)
        self.assertNotIn("test-key-123", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)


class PersonTests(unittest.TestCase):
    def test_person_reason(self):
        for name in ("JOHN SMITH", "Israel Garza", "SMITH, JOHN A.", "John Smith d/b/a Smith Roofing",
                     "Estate of Mary Jones", "Smith, individually"):
            self.assertIsNotNone(_dolapi.person_reason(name), name)
        for name in ("K O PRODUCTS CO", "WAUBEKA MILL INC", "Dragon Dynasty Oriental Mart", "Quiznos",
                     "Smith & Wesson", "Healthcare Services Group, Inc."):
            self.assertIsNone(_dolapi.person_reason(name), name)


if __name__ == "__main__":
    unittest.main()
