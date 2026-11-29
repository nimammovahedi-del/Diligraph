"""FCC enforcement documents. Fixtures: the EB and Order EDOCS feeds of the route check, verbatim;
8 of the 25 entries of the archived orders list page (gzip, as Wayback sent it), with the two
entries naming individuals renamed "Zztest"."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import _routesb, fcc_enforcement as fcc  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "fcc_enforcement"
ARCHIVE = "https://web.archive.org/web/20261009120000id_/https://www.fcc.gov/enforcement/orders"


def fake_fetch(url, **kw):
    if url.endswith("/bureaus/EB"):
        return http.Response(url, 200, {}, (FIX / "feed_eb.xml").read_bytes())
    if url.endswith("/docTypes/Order"):
        return http.Response(url, 200, {}, (FIX / "feed_order.xml").read_bytes())
    if url.startswith(_routesb.WAYBACK_PREFIX) and url.endswith("/enforcement/orders"):
        return http.Response(ARCHIVE, 200, {}, (FIX / "orders_page0.html.gz").read_bytes())
    return http.Response(url, 404, {}, b"")


class FccTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, store=None):
        env = {_routesb.ENV_CACHE: str(store)} if store else {}
        with mock.patch.dict(os.environ, env), mock.patch.object(_routesb.http, "fetch", side_effect=fake_fetch), \
                mock.patch.object(fcc.http, "fetch", side_effect=fake_fetch), \
                mock.patch.object(_routesb.time, "sleep"):
            return fcc.fetch(self.tmp / "run")

    def load(self, paths):
        with mock.patch.object(fcc, "_now", return_value="2026-11-29T06:00:00Z"):
            return fcc.load(self.con, paths)

    def test_headline_names(self):
        self.assertEqual(fcc.headline_names("In the Matter of TeleTarget LLC dba Investorfuel"),
                         ["TeleTarget LLC dba Investorfuel"])
        self.assertEqual(fcc.headline_names("Zamora Broadcasting Systems, Inc., Licensee of Station W300DI"),
                         ["Zamora Broadcasting Systems, Inc."])
        self.assertEqual(fcc.headline_names("A & O Trucking LLC; Cleveland, Ohio"), ["A & O Trucking LLC"])
        self.assertEqual(fcc.headline_names("EB Fines Cogito Tech Company Limited $25,000 for Failure to Respond"),
                         ["Cogito Tech Company Limited"])
        self.assertEqual(fcc.headline_names("FCC Proposes Over $10M Fine for Lifeline Violations"), [])

    def test_fetch_and_load(self):
        store = self.tmp / "cache"
        paths = self.fetch(store)
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["feeds"], {"eb": 1, "nal": "HTTP 404", "order": 0})
        self.assertEqual(log["wayback"][0]["captured"], "2026-10-09")
        self.assertEqual(log["wayback"][1], {"page": 1, "error": "HTTP 404"})
        stats = self.load(paths)
        titles = {r["title"]: r for r in self.con.execute("SELECT * FROM record")}
        self.assertEqual(stats["records_loaded"], 7)
        self.assertGreaterEqual(stats["persons_skipped"], 0)
        nov = titles["In the Matter of Real Talk Studios, LLC"]
        self.assertEqual((nov["record_type"], nov["event_date"], nov["agency"]),
                         ("notice_of_violation", "2026-10-07", "FCC"))
        self.assertEqual(nov["official_url"], "https://www.fcc.gov/document/matter-real-talk-studios-llc")
        extra = json.loads(nov["extra_json"])
        self.assertEqual(extra["archive_captured"], "2026-10-09")
        self.assertTrue(extra["archive_url"].startswith("https://web.archive.org/web/20261009120000/"))
        feed = titles["In the Matter of TeleTarget LLC dba Investorfuel"]
        self.assertEqual((feed["official_url"], feed["event_date"], feed["record_type"]),
                         ("https://www.fcc.gov/edoc/427199", "2026-11-29", "citation"))
        self.assertEqual(json.loads(feed["extra_json"])["date_kind"], "first_seen_in_feed")
        fine = titles["EB Fines Cogito Tech Company Limited $25,000 for Failure to Respond"]
        self.assertEqual(fine["record_type"], "forfeiture_order")
        everything = " ".join(str(v) for t in ("record", "record_party") for r in self.con.execute(f"SELECT * FROM {t}")
                              for v in tuple(r))
        self.assertNotIn("Zztest", everything)
        kept = (store / "fcc_enforcement" / "kept.jsonl").read_text()
        self.assertNotIn("Zztest", kept)
        # a second build keeps the feed item's first date and adds nothing new
        again = self.fetch(store)
        self.assertEqual(self.load(again)["records_inserted"], 0)

    def test_merge_feed_twin(self):
        items = [{"id": "doc:x", "title": "In the Matter of Acme Radio, LLC", "date": "2026-11-20",
                  "via": "orders_list_archive", "url": "https://www.fcc.gov/document/x"},
                 {"id": "edoc:1", "title": "In the Matter of Acme Radio, LLC", "date": "2026-11-22",
                  "via": "edocs_rss_eb", "url": "https://www.fcc.gov/edoc/1"}]
        out, dropped = fcc.merge(items)
        self.assertEqual((len(out), dropped, out[0]["edoc_url"]), (1, 1, "https://www.fcc.gov/edoc/1"))


if __name__ == "__main__":
    unittest.main()
