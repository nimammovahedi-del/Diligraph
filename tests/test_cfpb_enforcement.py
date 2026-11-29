"""CFPB enforcement actions list.

Fixtures are cut from the real list pages 1 and 2 (article blocks, filter selects,
notification and pagination copied verbatim; counts edited; individuals' names replaced by
"Zztest ..."). The filtered-list pages (statuses-*, categories-*) are built the same way: no
filtered page was among the samples, so their shape is assumed to be the unfiltered page's.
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
from diligraph.sources import cfpb_enforcement as cfpb  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "cfpb_enforcement"
FILTERED = ("statuses-expired-terminated-dismissed", "statuses-pending-litigation",
            "statuses-post-order-post-judgment", "categories-administrative-proceeding", "categories-civil-action")


def url_map(overrides=None):
    m = {cfpb.LIST_URL: (FIX / "list_p001.html").read_bytes(),
         cfpb.LIST_URL + "?page=2": (FIX / "list_p002.html").read_bytes()}
    for name in FILTERED:
        param, value = name.split("-", 1)
        m[f"{cfpb.LIST_URL}?{param}={value}"] = (FIX / f"{name}.html").read_bytes()
    m.update(overrides or {})
    return m


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class CfpbTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)
        ka = mock.patch.object(cfpb._routes_a, "fetch_keepalive",
                               return_value=http.Response("", 0, {}, b"Connection refused"))
        self.keepalive = ka.start()
        self.addCleanup(ka.stop)
        shapes = mock.patch.object(cfpb, "SHAPES", ["plain", "browserish", "keepalive"])
        shapes.start()
        self.addCleanup(shapes.stop)

    def fetch(self, overrides=None, sub="run"):
        pages = url_map(overrides)
        self.calls = []

        def fake(url, **kw):
            self.calls.append(url)
            if url not in pages:
                return http.Response(url, 404, {}, b"not found")
            body = pages[url]
            return http.Response(url, body[0] if isinstance(body, tuple) else 200, {},
                                 body[1] if isinstance(body, tuple) else body)

        with mock.patch.object(cfpb.http, "fetch", side_effect=fake):
            return cfpb.fetch(self.tmp / sub)

    def load(self, paths=None, now="2026-11-28T06:00:00Z", **kw):
        paths = paths or self.fetch()
        with mock.patch.object(cfpb, "_now", return_value=now):
            return cfpb.load(self.con, paths, **kw)

    def rec(self, title_start):
        return self.con.execute("SELECT * FROM record WHERE title LIKE ?", (title_start + "%",)).fetchone()

    def parties(self, record_id):
        return [r[0] for r in self.con.execute(
            "SELECT name_as_written FROM record_party WHERE record_id = ? ORDER BY party_seq", (record_id,))]


class FetchTests(CfpbTestCase):
    def test_pages_and_filters_requested(self):
        paths = self.fetch()
        self.assertEqual(self.calls[:2], [cfpb.LIST_URL, cfpb.LIST_URL + "?page=2"])
        self.assertEqual(len(self.calls), 7)
        self.assertIn(cfpb.LIST_URL + "?statuses=pending-litigation", self.calls)
        manifest = json.loads(paths["manifest"].read_text())
        self.assertTrue(manifest["list"]["complete"])
        self.assertEqual(manifest["list"]["total"], 8)
        labels = {f["value"]: f["label"] for f in manifest["filters"]}
        self.assertEqual(labels["post-order-post-judgment"], "Post Order/Post Judgment")

    def test_page_cap(self):
        with mock.patch.object(cfpb, "MAX_PAGES", 1):
            paths = self.fetch()
        manifest = json.loads(paths["manifest"].read_text())
        self.assertEqual(len(manifest["list"]["pages"]), 1)
        self.assertFalse(manifest["list"]["complete"])

    def test_first_page_error_raises_filter_error_is_recorded(self):
        with self.assertRaises(RuntimeError):
            self.fetch({cfpb.LIST_URL: (503, b"busy")})
        paths = self.fetch({cfpb.LIST_URL + "?categories=civil-action": (500, b"x")}, sub="b")
        manifest = json.loads(paths["manifest"].read_text())
        bad = [f for f in manifest["filters"] if f["value"] == "civil-action"][0]
        self.assertIn("HTTP 500", bad["error"])


class ParsingTests(CfpbTestCase):
    def test_counts(self):
        stats = self.load()
        self.assertEqual((stats["actions_read"], stats["actions_loaded"], stats["records_inserted"]), (8, 8, 8))
        self.assertEqual(stats["parties_stored"], 12)
        self.assertEqual(stats["persons_skipped"], {"no_organisation_word": 4, "not_a_name": 1})
        self.assertEqual(stats["filters_ignored"], {})
        self.assertEqual(stats["status_counts"], {"Post Order/Post Judgment": 6, "Pending Litigation": 2})

    def test_record_fields(self):
        self.load()
        r = self.rec("Equifax")
        self.assertEqual(r["record_id"], f"cfpb_enforcement:{r['native_id']}")
        self.assertRegex(r["native_id"], r"^[0-9a-f]{20}$")
        self.assertEqual((r["record_type"], r["agency"]), ("enforcement_action", "CFPB"))
        self.assertEqual(r["title"], "Equifax, Inc. and Equifax Information Services LLC")
        self.assertEqual(r["event_date"], "2025-01-17")
        self.assertEqual(r["status"], "Post Order/Post Judgment")
        self.assertIsNone(r["amount_usd"])
        self.assertEqual(r["official_url"], "https://www.consumerfinance.gov/enforcement/actions/"
                                            "equifax-inc-and-equifax-information-services-llc/")
        self.assertTrue(r["summary"].startswith("On January 17, 2025, the Bureau issued an order against Equifax"))
        self.assertEqual(json.loads(r["extra_json"])["category"], "Administrative Proceeding")
        self.assertEqual(self.parties(r["record_id"]), ["Equifax, Inc.", "Equifax Information Services LLC"])

    def test_splitting(self):
        self.load()
        self.assertEqual(self.parties(self.rec("Capital One")["record_id"]),
                         ["Capital One, National Association", "Capital One Financial Corporation"])
        r = self.rec("StratFS")
        self.assertEqual(self.parties(r["record_id"]), ["StratFS, LLC f/k/a Strategic Financial Solutions, LLC"])
        self.assertTrue(json.loads(r["extra_json"])["et_al"])
        names, _ = cfpb.split_respondents("Climb Credit, Inc.; Climb Investco, LLC; and 1/0 Capital LLC")
        self.assertEqual(names, ["Climb Credit, Inc.", "Climb Investco, LLC", "1/0 Capital LLC"])
        names, _ = cfpb.split_respondents("Walmart Inc., and Branch Messenger, Inc.")
        self.assertEqual(names, ["Walmart Inc.", "Branch Messenger, Inc."])
        names, _ = cfpb.split_respondents("Ejudicate, Inc., d/b/a Brief")
        self.assertEqual(names, ["Ejudicate, Inc., d/b/a Brief"])
        self.assertIsNone(cfpb.person_reason("Navy Federal Credit Union"))

    def test_filter_that_is_ignored_leaves_status_null(self):
        full = (FIX / "list_p001.html").read_bytes()          # same total as the full list
        stats = self.load(self.fetch({cfpb.LIST_URL + "?statuses=pending-litigation": full}))
        self.assertIn("statuses=pending-litigation", stats["filters_ignored"])
        self.assertIsNone(self.rec("StratFS")["status"])
        self.assertEqual(self.rec("Equifax")["status"], "Post Order/Post Judgment")


class PrivacyTests(CfpbTestCase):
    def test_individuals_are_never_parties_titles_or_summaries(self):
        self.load()
        parties = " ".join(r[0] for r in self.con.execute("SELECT name_as_written FROM record_party"))
        for name in ("Zztest Kane", "Zztest Allred", "45 real estate"):
            self.assertNotIn(name, parties)
        texts = " ".join(f"{r[0]} {r[1]} {r[2]}" for r in
                         self.con.execute("SELECT title, summary, extra_json FROM record"))
        for name in ("Zztest Kane", "Zztest Allred", "Zztest Sasson", "Zztest Blust", "45 real estate"):
            self.assertNotIn(name, texts)
        r = self.rec("Reliant Holdings")
        self.assertEqual(r["title"], "Reliant Holdings, Inc. d/b/a Horizon Card Services; and other respondents")
        self.assertIsNone(r["summary"])
        self.assertEqual(json.loads(r["extra_json"])["respondents_not_listed"], 1)
        self.assertIsNone(self.rec("StratFS")["summary"])     # "et al.": the description names individuals

    def test_native_id_does_not_hold_the_slug(self):
        self.load()
        ids = " ".join(r[0] for r in self.con.execute("SELECT record_id FROM record"))
        self.assertNotIn("zztest", ids)

    def test_action_against_individuals_only_is_not_stored(self):
        body = (FIX / "list_p002.html").read_text(encoding="utf-8").replace(
            ">Reliant Holdings, Inc. d/b/a Horizon Card Services; and Zztest Kane<", ">Zztest Kane<")
        stats = self.load(self.fetch({cfpb.LIST_URL + "?page=2": body.encode()}))
        self.assertEqual(stats["actions_skipped"], {"no_organisation": 1})
        self.assertNotIn("Zztest Kane", everything(self.con).replace("zztest-kane", ""))


class ReloadTests(CfpbTestCase):
    def test_idempotent_and_withdrawal_rules(self):
        paths = self.fetch()
        self.load(paths)
        stats = self.load(paths, now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_unchanged"], stats["records_updated"]), (8, 0))
        with mock.patch.object(cfpb, "MAX_PAGES", 1):
            capped = self.fetch(sub="capped")
        stats = self.load(capped, now="2026-12-29T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 0)
        self.assertIn("last page", stats["withdrawal_skipped"])
        stats = self.load(paths, limit=2, now="2026-12-30T06:00:00Z")
        self.assertEqual((stats["actions_read"], stats["records_withdrawn"]), (2, 0))

    def test_action_gone_from_the_list_is_withdrawn(self):
        self.load()
        body = (FIX / "list_p002.html").read_text(encoding="utf-8")
        start = body.index('<article class="o-post-preview"', body.index("transunion-trans-union") - 1500)
        end = body.index("</article>", start) + len("</article>")
        self.assertIn("transunion-trans-union", body[start:end])
        stats = self.load(self.fetch({cfpb.LIST_URL + "?page=2": (body[:start] + body[end:]).encode()}, sub="less"),
                          now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertEqual(self.rec("Trans Union")["withdrawn_at"], "2026-12-28T06:00:00Z")


if __name__ == "__main__":
    unittest.main()
