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
from diligraph.sources import _dolapi, dol_whd  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "dol_whd"
KEY = "whd-secret-987"
ROWS = json.loads((FIX / "enforcement_0000.json").read_text())["data"]


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class WhdTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def paths(self, **kw):
        m = {"mode": "plain", "floor": "2024-11-28", "pages": []}
        m.update(kw)
        path = self.tmp / "manifest.json"
        path.write_text(json.dumps(m))
        return {"manifest": path, "enforcement_0000.json": FIX / "enforcement_0000.json"}

    def load(self, paths=None, **kw):
        with mock.patch.object(dol_whd, "_now", return_value="2026-11-28T06:00:00Z"):
            return dol_whd.load(self.con, paths or self.paths(), **kw)


class LoadTests(WhdTestCase):
    def test_record_fields(self):
        stats = self.load()
        self.assertEqual(stats["rows_read"], 20)
        r = self.con.execute("SELECT * FROM record WHERE native_id = '1442957'").fetchone()
        self.assertEqual(r["record_id"], "dol_whd:1442957")
        self.assertEqual((r["record_type"], r["agency"], r["title"], r["name_as_written"]),
                         ("compliance_action", "WHD", "Weaver Market", "Weaver Markets, Inc."))
        self.assertEqual((r["amount_usd"], r["amount_kind"], r["status"]), (990.0, "penalty", None))
        self.assertEqual(r["event_date"], "2006-06-30")
        self.assertEqual(r["official_url"], "https://www.dol.gov/agencies/whd/data")
        extra = json.loads(r["extra_json"])
        self.assertEqual((extra["official_url_kind"], extra["event_date_basis"]), ("dataset_page", "findings_end_date"))
        self.assertEqual(extra["trade_name"], "Weaver Market")

    def test_back_wages_are_not_amount(self):
        self.load()
        r = self.con.execute("SELECT * FROM record WHERE native_id = '1460300'").fetchone()
        self.assertIsNone(r["amount_usd"])
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra["back_wages_agreed_usd"], 12136.0)
        self.assertEqual(extra["amounts_by_act"], {"flsa_bw_atp_amt": 12136.0, "flsa_ot_bw_atp_amt": 12136.0})
        p = self.con.execute("SELECT * FROM record_party WHERE record_id = 'dol_whd:1460300'").fetchone()
        self.assertEqual((p["name_as_written"], p["addr_street"], p["addr_city"], p["addr_state"], p["addr_postal"],
                          p["naics"]),
                         ("Central Avenue Bakery, Inc.", "679 Central Avenue", "Pawtucket", "RI", "02861", "311811"))

    def test_cases_without_money_skipped(self):
        stats = self.load()
        self.assertEqual(stats["rows_skipped"]["no_back_wages_or_penalty"], 10)
        self.assertIsNone(self.con.execute("SELECT 1 FROM record WHERE native_id = '1428484'").fetchone())

    def test_persons_never_stored(self):
        stats = self.load()
        self.assertGreaterEqual(sum(stats["persons_skipped"].values()), 3)
        text = everything(self.con).upper()
        self.assertNotIn("ZZTEST", text)
        self.assertNotIn("CBC CO", text)       # sole proprietor "John Zztest d/b/a CBC Company"

    def test_window_applied_in_filtered_mode(self):
        stats = self.load(self.paths(mode="filtered", floor="2007-01-01"))
        self.assertGreater(stats["rows_skipped"]["outside_window"], 0)
        dates = [r[0] for r in self.con.execute("SELECT event_date FROM record")]
        self.assertTrue(dates and all(d > "2007-01-01" for d in dates))

    def test_idempotent(self):
        self.load()
        stats = self.load()
        self.assertEqual(stats["records_inserted"] + stats["records_updated"], 0)


class FetchTests(WhdTestCase):
    def test_fetch_filtered_and_tolerates_502(self):
        calls = []

        def fake(url, **kw):
            calls.append(url)
            q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
            self.assertEqual(q["X-API-KEY"], KEY)
            if q["offset"] == "4":
                return http.Response(url, 502, {}, b'{"message": "Internal server error"}')
            f = json.loads(q["filter_object"])
            rows = [r for r in ROWS if r[f["field"]][:10] > f["value"]]
            off, lim = int(q["offset"]), int(q["limit"])
            return http.Response(url, 200, {}, json.dumps({"data": rows[off:off + lim]}).encode())

        with mock.patch.dict("os.environ", {"DOL_API_KEY": KEY}), mock.patch.object(http, "fetch", side_effect=fake), \
                mock.patch.object(dol_whd, "_today", return_value=date(2014, 1, 1)), \
                mock.patch.object(dol_whd, "PAGE_SIZE", 4):
            paths = dol_whd.fetch(self.tmp / "out")
        manifest = json.loads(paths["manifest"].read_text())
        self.assertEqual(manifest["mode"], "filtered")
        self.assertEqual(manifest["floor"], "2012-01-02")
        self.assertEqual([p["status"] for p in manifest["pages"]], [200, 502, 200])
        for f in (self.tmp / "out").iterdir():
            self.assertNotIn(KEY, f.read_text())
        stats = self.load(paths)
        self.assertEqual(stats["pages_failed"], 1)
        self.assertNotIn(KEY, everything(self.con))

    def test_key_in_body_is_scrubbed(self):
        def fake(url, **kw):
            return http.Response(url, 200, {}, json.dumps({"data": [], "echo": KEY}).encode())
        with mock.patch.dict("os.environ", {"DOL_API_KEY": KEY}), mock.patch.object(http, "fetch", side_effect=fake):
            paths = dol_whd.fetch(self.tmp / "out")
        self.assertNotIn(KEY, paths["enforcement_0000.json"].read_text())

    def test_missing_key(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(_dolapi.MissingKeyError):
                dol_whd.fetch(self.tmp)


if __name__ == "__main__":
    unittest.main()
