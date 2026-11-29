"""California AG privacy enforcement actions. Fixture: four real sections of the page
(second-round sample: Chrome Holding, Lyft, Sling TV/Dish, Anthem Blue Cross), one invented
person section ("John Zztest") and the amicus section, which is not read."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import ca_ag_privacy as ca  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "ca_ag_privacy" / "privacy_enforcement_actions.html"


class CaPrivacyTest(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def test_parse(self):
        items = ca.parse_page(FIX.read_text(encoding="utf-8"))
        self.assertEqual([i["heading"] for i in items],
                         ["Chrome Holding (f/k/a 23andMe)", "Lyft", "Sling TV L.L.C. and Dish Media Sales L.L.C.",
                          "John Zztest", "Anthem Blue Cross"])
        self.assertEqual(items[0]["date"], "2026-10-19")
        self.assertIsNone(items[1]["date"])
        self.assertTrue(all(l["url"].startswith("https://") for i in items for l in i["links"]))
        self.assertEqual(ca.names(items[2]["heading"]), ["Sling TV L.L.C.", "Dish Media Sales L.L.C."])
        self.assertEqual(ca.names("Meta Platforms (Cambridge Analytica)"), ["Meta Platforms"])

    def test_load(self):
        with mock.patch.object(ca, "_now", return_value="2026-11-29T06:00:00Z"):
            stats = ca.load(self.con, {"list": FIX})
        self.assertEqual(stats["records_loaded"], 4)
        self.assertEqual(stats["persons_skipped"], 1)
        names = {r[0] for r in self.con.execute("SELECT name_as_written FROM record_party")}
        self.assertEqual(names, {"Chrome Holding f/k/a 23andMe", "Lyft", "Sling TV L.L.C.", "Dish Media Sales L.L.C.",
                                 "Anthem Blue Cross"})
        self.assertFalse(any("Zztest" in (r[0] or "") for r in self.con.execute("SELECT title FROM record")))
        rec = self.con.execute("SELECT * FROM record WHERE title='Lyft'").fetchone()
        self.assertEqual((rec["record_type"], rec["agency"]), ("privacy_enforcement_action", "CA AG"))
        self.assertTrue(rec["official_url"].startswith("https://oag.ca.gov/news/press-releases/"))
        self.assertEqual(json.loads(rec["extra_json"])["payment_stated"], "$1,800,000")


if __name__ == "__main__":
    unittest.main()
