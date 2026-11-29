"""UK FCA yearly fines tables.

Fixtures: the header and 6 rows of the real 2025 table (two individuals renamed "Zztest ..."),
and two of its rows as a 2024 page with the dates edited.
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import uk_fca_fines as fca  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "uk_fca_fines"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class FcaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def fetch(self, overrides=None):
        pages = {fca.YEAR_URL.format(year=2025): (FIX / "fines_2025.html").read_bytes(),
                 fca.YEAR_URL.format(year=2024): (FIX / "fines_2024.html").read_bytes()}
        pages.update(overrides or {})
        self.calls = []

        def fake(url, **kw):
            self.calls.append(url)
            body = pages.get(url)
            if body is None or isinstance(body, int):
                return http.Response(url, body or 404, {}, b"no")
            return http.Response(url, 200, {}, body)

        with mock.patch.object(fca.http, "fetch", side_effect=fake), \
                mock.patch.object(fca, "_years", return_value=[2026, 2025, 2024]):
            return fca.fetch(self.tmp / "run")

    def load(self, paths, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(fca, "_now", return_value=now):
            return fca.load(self.con, paths, **kw)

    def test_helpers(self):
        self.assertEqual(fca.amount("£44,078,500"), (44078500, "fine"))
        self.assertEqual(fca.amount("Court fine: £922"), (922, "court fine"))
        self.assertEqual(fca.amount("£288,962.53"), (288962.53, "fine"))
        self.assertEqual(fca.uk_date("5/08/2025"), "2025-08-05")
        self.assertIsNone(fca.org_reason("Nationwide Building Society"))
        self.assertIsNotNone(fca.org_reason("Zztest Gerrity"))

    def test_load(self):
        paths = self.fetch()
        stats = self.load(paths)
        rows = {r["name_as_written"]: r for r in self.con.execute("SELECT * FROM record")}
        self.assertEqual(sorted(rows), ["Arian Financial LLP", "Barclays Bank UK plc", "Infinox Capital Limited",
                                        "Monzo Bank Limited", "Nationwide Building Society",
                                        "The London Metal Exchange (RIE)"])
        monzo = rows["Monzo Bank Limited"]
        self.assertEqual(monzo["agency"], "UK FCA")
        self.assertEqual(monzo["record_type"], "fine")
        self.assertIsNone(monzo["amount_usd"])
        self.assertEqual(monzo["event_date"], "2025-07-08")
        self.assertEqual(monzo["official_url"],
                         "https://www.fca.org.uk/publication/final-notices/monzo-bank-limited.pdf")
        extra = json.loads(monzo["extra_json"])
        self.assertEqual((extra["amount_gbp"], extra["amount_kind"]), (21091300, "fine"))
        self.assertEqual(monzo["title"], "Monzo Bank Limited: FCA fine of £21,091,300")
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertEqual(stats["persons_skipped"], 2)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record_party WHERE role='respondent'").fetchone()[0], 6)

    def test_missing_year_is_skipped_and_withdrawal_needs_all_pages(self):
        paths = self.fetch()
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["years"]["2026"], "not published")
        self.load(paths)
        stats = self.load(self.fetch({fca.YEAR_URL.format(year=2024): 500}), now="2026-11-29T06:00:00Z")
        self.assertIn("withdrawal_skipped", stats)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0], 6)


if __name__ == "__main__":
    unittest.main()
