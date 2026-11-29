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
from diligraph.sources import _pagestore, _records, ftc_cases  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "ftc_cases"
PAGES = {"page_0000": FIX / "page_0000.html", "page_0001": FIX / "page_0300.html"}
PERSONS = ("Marla Quist", "Teodoro Vance-Ruiz", "Ramon B. Ostrander", "Ostrander", "Jose Quillfeather", "Quintus Marlow",
           "Hollis Brandvold")


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


def names(title, action="Federal", categories=(), summary=None):
    stats = {"persons_skipped": 0, "government_skipped": 0, "names_skipped": {}}
    parties, _facts = ftc_cases.title_parties({"title": title, "action_type": action, "categories": list(categories),
                                               "summary": summary}, stats)
    return [p["name"] for p in parties], stats


class ParseTest(unittest.TestCase):
    def test_parse_page(self):
        items = ftc_cases.parse_page((FIX / "page_0000.html").read_text())
        self.assertEqual(len(items), 13)                       # the related article is not a case
        beretta = items[0]
        self.assertEqual(beretta["id"], "336750")
        self.assertEqual(beretta["title"], "Beretta/Ruger")
        self.assertEqual(beretta["path"], "/legal-library/browse/cases-proceedings/2610091-berettaruger")
        self.assertEqual(beretta["action_type"], "Administrative")
        self.assertEqual(beretta["last_updated"], "2026-11-25")
        self.assertEqual(beretta["matter_numbers"], ["2610091"])
        self.assertEqual(beretta["docket_numbers"], ["C4842"])
        self.assertEqual(beretta["status"], "Pending")
        self.assertTrue(beretta["summary"].startswith("The Federal Trade Commission took action"))
        northrop = items[1]
        self.assertEqual(northrop["matter_numbers"], ["181 0005", "C-4652"])
        self.assertIsNone(northrop["status"])
        self.assertIn("Adjudicative Proceedings", items[2]["categories"])

    def test_old_pages_hold_no_cases(self):
        self.assertEqual(ftc_cases.parse_page((FIX / "page_0300.html").read_text()), [])

    def test_displaying(self):
        text = (FIX / "page_0300.html").read_text()
        self.assertEqual(_pagestore.displaying(text), (6001, 6020, 6131))


class TitleTest(unittest.TestCase):
    def test_clean_title(self):
        self.assertEqual(ftc_cases.clean_title("Family Dollar Stores LLC, FTC v. (Family Dollar Shelf Pricing)"),
                         ("Family Dollar Stores LLC", "Family Dollar Shelf Pricing", False))
        self.assertEqual(ftc_cases.clean_title("PlayPower, Inc./BCI Acquisitions, Inc., FTC, et al. v.")[0],
                         "PlayPower, Inc./BCI Acquisitions, Inc.")
        self.assertEqual(ftc_cases.clean_title("U.S. v. Acme Corp., et al."), ("Acme Corp.", None, True))
        self.assertEqual(ftc_cases.clean_title("Federal Trade Commission v. Amazon.com, Inc.")[0], "Amazon.com, Inc.")
        self.assertEqual(ftc_cases.clean_title("In the Matter of Widgetry LLC")[0], "Widgetry LLC")

    def test_splits(self):
        self.assertEqual(names("Beretta/Ruger")[0], ["Beretta", "Ruger"])
        self.assertEqual(names("Syngenta and Corteva, FTC v.")[0], ["Syngenta", "Corteva"])
        self.assertEqual(names("CVET Topco/MWI Veterinary Supply")[0], ["CVET Topco", "MWI Veterinary Supply"])
        self.assertEqual(names("Meta Platforms, Inc. and Instagram, LLC")[0], ["Meta Platforms, Inc.", "Instagram, LLC"])
        self.assertEqual(names("Alpha Corp., Beta LLC, and Gamma Inc., FTC v.")[0],
                         ["Alpha Corp.", "Beta LLC", "Gamma Inc."])
        self.assertEqual(names("Hims & Hers Health, Inc., FTC v.")[0], ["Hims & Hers Health, Inc."])
        self.assertEqual(names("FTC v. Bed Bath and Beyond Inc.")[0], ["Bed Bath and Beyond Inc."])
        self.assertEqual(names("Acme LLC d/b/a Best Deals, In the Matter of")[0], ["Acme LLC d/b/a Best Deals"])
        self.assertEqual(names("Acme Inc. and its subsidiaries")[0], ["Acme Inc."])

    def test_plain_name_needs_the_summary(self):
        self.assertEqual(names("Northrop Grumman and Orbital ATK, In the Matter of", "Administrative")[0], ["Orbital ATK"])
        kept, _ = names("Northrop Grumman and Orbital ATK, In the Matter of", "Administrative",
                        summary="An order about Northrop Grumman Corporation's purchase of Orbital ATK.")
        self.assertEqual(kept, ["Northrop Grumman", "Orbital ATK"])

    def test_persons_dropped(self):
        for title in ("Erin Thompson, In the Matter of", "Smith, John", "Ricardo A. Murillo, In the Matter of",
                      "Kevin Smith d/b/a KS Media", "Quentin Larch"):
            kept, stats = names(title, "Administrative")
            self.assertEqual(kept, [], title)
            self.assertEqual(stats["persons_skipped"], 1, title)
        kept, stats = names("Teodoro Vance-Ruiz", "Administrative", categories=["Adjudicative Proceedings"])
        self.assertEqual(kept, [])
        self.assertEqual(stats["names_skipped"], {"adjudicative_without_organisation_word": 1})
        kept, stats = names("Grand Widget Education, Inc. and Brian Mueller, FTC v.")
        self.assertEqual(kept, ["Grand Widget Education, Inc."])
        self.assertEqual(stats["persons_skipped"], 1)


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self, paths=PAGES, **kw):
        with mock.patch.object(ftc_cases, "_now", return_value="2026-11-29T06:00:00Z"):
            return ftc_cases.load(self.con, paths, **kw)

    def test_load(self):
        st = self.load()
        self.assertEqual(st["items_read"], 13)
        self.assertEqual(st["records_loaded"], 9)
        self.assertEqual(st["skipped"], {"no_organisation": 4})
        self.assertEqual(st["persons_skipped"], 4)
        rec = self.con.execute("SELECT * FROM record WHERE record_id = 'ftc_cases:336750'").fetchone()
        self.assertEqual(rec["record_type"], "ftc_case")
        self.assertEqual(rec["agency"], "FTC")
        self.assertEqual(rec["title"], "Beretta/Ruger")
        self.assertEqual(rec["event_date"], "2026-11-25")
        self.assertEqual(rec["status"], "Pending")
        self.assertIsNone(rec["summary"])
        self.assertIsNone(rec["amount_usd"])
        self.assertEqual(rec["official_url"],
                         "https://www.ftc.gov/legal-library/browse/cases-proceedings/2610091-berettaruger")
        extra = json.loads(rec["extra_json"])
        self.assertEqual(extra["date_kind"], "last_updated")
        self.assertEqual(extra["docket_numbers"], ["C4842"])
        parties = {(p["name_as_written"], p["role"]) for p in self.con.execute(
            "SELECT * FROM record_party WHERE record_id IN ('ftc_cases:336750', 'ftc_cases:338036', 'ftc_cases:31311')")}
        self.assertEqual(parties, {("Beretta", "respondent"), ("Ruger", "respondent"), ("PlayPower, Inc.", "defendant"),
                                   ("BCI Acquisitions, Inc.", "defendant"), ("Northrop Grumman", "respondent"),
                                   ("Orbital ATK", "respondent")})
        label = json.loads(self.con.execute("SELECT extra_json FROM record WHERE record_id = 'ftc_cases:338343'")
                           .fetchone()[0])["matter_label"]
        self.assertEqual(label, "Dollar General Shelf Pricing")
        text = everything(self.con)
        for person in PERSONS:
            self.assertNotIn(person, text)

    def test_idempotent_and_never_withdraws(self):
        self.load()
        st = self.load({"page_0000": PAGES["page_0001"]})
        self.assertEqual(st["records_withdrawn"], 0)
        st = self.load()
        self.assertEqual(st["records_unchanged"], 9)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0], 9)

    def test_aftermath_overlap_is_counted_not_skipped(self):
        _records.upsert_source(self.con, {"source_id": "aftermath_ftc_orders", "name": "A", "publisher": "A",
                                          "home_url": "x", "licence": "x", "access": "x", "refresh_cadence": "daily"})
        record = {"record_id": "aftermath_ftc_orders:x", "native_id": "x", "record_type": "order", "agency": "FTC",
                  "title": "Beretta", "name_as_written": "Beretta",
                  "official_url": "https://www.ftc.gov/legal-library/browse/cases-proceedings/2610091-berettaruger"}
        _records.write(self.con, "aftermath_ftc_orders", record, [], None, "a", _records.new_stats())
        st = self.load()
        self.assertEqual(st["same_case_page_as_aftermath"], 1)
        self.assertEqual(st["records_loaded"], 9)

    def test_limit(self):
        self.assertEqual(self.load(limit=3)["items_read"], 3)


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.page = (FIX / "page_0000.html").read_text()
        for name, value in (("REQUEST_DELAY", 0), ("HEAD_PAGES", 2)):
            p = mock.patch.object(ftc_cases, name, value)
            p.start()
            self.addCleanup(p.stop)

    def fake_site(self, total, size, calls, honour_size=True):
        """A list of ``total`` items; page size 100 when asked for and honoured, else ``size``."""
        def fake(url, **kw):
            calls.append(url)
            per = 100 if honour_size and "items_per_page=100" in url else size
            page = int(url.split("page=")[-1]) if "&page=" in url or "?page=" in url else 0
            first = page * per + 1
            if first > total:
                body = '<div class="view-summary"></div>'
            else:
                last = min(total, first + per - 1)
                body = self.page.replace("Displaying 1 - 20 of 6131", f"Displaying {first} - {last} of {total}")
                body = body.replace('node--336750"', f'node--{900000 + page}"')     # one new id per page
            return http.Response(url, 200, {}, body.encode())
        return fake

    def test_store_continues_between_builds(self):
        calls = []
        store = self.tmp / "cache"
        with mock.patch.dict(os.environ, {_pagestore.ENV_CACHE: str(store)}), \
                mock.patch.object(ftc_cases, "MAX_PAGES", 4), \
                mock.patch.object(http, "fetch", side_effect=self.fake_site(130, 20, calls, honour_size=False)):
            first = ftc_cases.fetch(self.tmp / "a")
            state = json.loads((store / "ftc_cases" / "state.json").read_text())
            self.assertEqual(state["next_offset"], 80)                # pages 0-1 head, 2-3 backfill, cap 4 pages
            self.assertEqual(state["page_size"], 20)                  # the parameter was ignored: size from the page
            second = ftc_cases.fetch(self.tmp / "b")
        state = json.loads((store / "ftc_cases" / "state.json").read_text())
        self.assertEqual(state["next_offset"], 120)
        self.assertIn("page=5", calls[-1])
        kept = json.loads(second["store"].read_text())["items"]
        ids = {k["id"] for k in kept}
        self.assertIn("900005", ids)
        self.assertIn("900002", ids)
        self.assertNotIn("334334", {k["id"] for k in kept})          # a person matter is not kept
        con = db.create()
        self.addCleanup(con.close)
        st = ftc_cases.load(con, second)
        self.assertGreater(st["store_items"], 0)

    def test_page_size_from_displaying_line(self):
        calls = []
        store = self.tmp / "cache"
        with mock.patch.dict(os.environ, {_pagestore.ENV_CACHE: str(store)}), \
                mock.patch.object(http, "fetch", side_effect=self.fake_site(250, 20, calls)):
            paths = ftc_cases.fetch(self.tmp / "a")
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual(log["page_size"], 100)
        self.assertTrue(log["page_size_param_used"])
        self.assertEqual(len(calls), 3)                               # pages 0, 1, 2 of 250 items
        state = json.loads((store / "ftc_cases" / "state.json").read_text())
        self.assertEqual(state["next_offset"], "done")
        self.assertTrue(all("items_per_page=100" in u for u in calls))
        self.assertLess(paths["page_0000"].stat().st_size, len(self.page) + 10)

    def test_without_store_reads_until_the_end(self):
        calls = []
        with mock.patch.object(http, "fetch", side_effect=self.fake_site(50, 20, calls, honour_size=False)):
            paths = ftc_cases.fetch(self.tmp / "a")
        self.assertNotIn("store", paths)
        self.assertEqual(json.loads(paths["fetch_log"].read_text())["stop_reason"], "end_of_list")

    def test_page0_failure_raises(self):
        with mock.patch.object(http, "fetch", side_effect=lambda url, **kw: http.Response(url, 503, {}, b"")):
            with self.assertRaises(RuntimeError):
                ftc_cases.fetch(self.tmp / "a")


if __name__ == "__main__":
    unittest.main()
