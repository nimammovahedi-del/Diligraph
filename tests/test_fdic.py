import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, families, resolve  # noqa: E402
from diligraph.sources import fdic  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "fdic"


def cert_id(cert):
    return db.stable_id("de", "fdic_cert", str(cert))


class FdicTests(unittest.TestCase):
    def setUp(self):
        self.con = db.create()
        self.addCleanup(self.con.close)

    def load(self):
        return fdic.load(self.con, {"page_0000": FIX / "page_0000.json"})

    def test_banks_holding_companies_and_links(self):
        stats = self.load()
        self.assertEqual((stats["banks"], stats["holding_companies"]), (25, 19))
        self.assertEqual(stats["links"], {"ended": 3, "open": 20})
        jpm = self.con.execute("SELECT * FROM entity WHERE entity_id = ?", (cert_id(628),)).fetchone()
        self.assertEqual((jpm["legal_name"], jpm["hq_city"], jpm["hq_state"], jpm["hq_postal"], jpm["status"]),
                         ("JPMorgan Chase Bank, National Association", "Columbus", "OH", "43240", "active"))
        ids = {tuple(r) for r in self.con.execute(
            "SELECT scheme, value FROM entity_identifier WHERE entity_id = ?", (cert_id(628),))}
        self.assertEqual(ids, {("fdic_cert", "628"), ("rssd", "852218"), ("lei", "7H6GLXDRUGQFU57RNE97")})
        names = {(r[0], r[1]) for r in self.con.execute(
            "SELECT name_kind, name_norm FROM entity_name WHERE entity_id = ?", (cert_id(628),))}
        self.assertIn(("former", "CHASE MANHATTAN BANK"), names)
        self.assertIn(("as_written", "JPMORGAN CHASE BANK"), names)
        self.assertFalse(any(k == "trading" for k, _ in names))            # trade names are not stored
        hc = db.stable_id("de", "rssd", "1039502")
        link = self.con.execute("SELECT parent_id, link_kind, end_date, confidence, source_id FROM ownership_link "
                                "WHERE child_id = ?", (cert_id(628),)).fetchone()
        self.assertEqual(tuple(link), (hc, "direct_parent", None, 0.9, "fdic_institutions"))
        h = self.con.execute("SELECT legal_name, name_norm, hq_city, hq_state, status FROM entity WHERE entity_id = ?",
                             (hc,)).fetchone()
        self.assertEqual(tuple(h), ("JPMORGAN CHASE&CO", "JPMORGAN CHASE", "NEW YORK", "NY", "active"))

    def test_holding_company_name_keys(self):
        self.assertEqual(fdic.hc_key("GOLDMAN SACHS GROUP INC THE"), "GOLDMAN SACHS GROUP")
        self.assertEqual(fdic.hc_key("U S BCORP"), "US BANCORP")
        self.assertEqual(fdic.hc_key("PNC FINL SERVICES GROUP INC"), "PNC FINANCIAL SERVICES GROUP")
        self.assertEqual(fdic.hc_key("WELLS FARGO&COMPANY"), "WELLS FARGO")

    def test_closed_bank_is_inactive_and_leaves_the_family(self):
        self.load()
        wachovia = cert_id(33869)
        self.assertEqual(self.con.execute("SELECT status FROM entity WHERE entity_id = ?", (wachovia,)).fetchone()[0],
                         "inactive")
        self.assertEqual({r[0] for r in self.con.execute(
            "SELECT valid_to FROM entity_identifier WHERE entity_id = ?", (wachovia,))}, {"2010-03-20"})
        self.assertEqual(self.con.execute("SELECT end_date FROM ownership_link WHERE child_id = ?",
                                          (wachovia,)).fetchone()[0], "2010-03-20")
        own = families.prepare(self.con)
        wf_hc = db.stable_id("de", "rssd", "1120754")
        self.assertEqual(own.top(cert_id(3511)), wf_hc)
        self.assertEqual(own.top(wachovia), wachovia)
        self.assertEqual(own.top_at(wachovia, "2009-01-01"), wf_hc)
        # Washington Mutual: no holding company, no link
        self.assertIsNone(self.con.execute("SELECT 1 FROM ownership_link WHERE child_id = ?",
                                           (cert_id(32633),)).fetchone())

    def test_non_us_holding_company_has_no_state(self):
        self.load()
        td = self.con.execute("SELECT hq_state, hq_city FROM entity WHERE legal_name = 'TORONTO-DOMINION BANK THE'"
                              ).fetchone()
        self.assertEqual(tuple(td), (None, "TORONTO"))

    def test_rerun_is_identical(self):
        self.load()
        snap = [tuple(r) for r in self.con.execute("SELECT * FROM entity ORDER BY entity_id")]
        links = [tuple(r)[1:] for r in self.con.execute("SELECT * FROM ownership_link ORDER BY child_id")]
        again = self.load()
        self.assertEqual(set(again["changes"].values()), {0})
        self.assertEqual(snap, [tuple(r) for r in self.con.execute("SELECT * FROM entity ORDER BY entity_id")])
        self.assertEqual(links, [tuple(r)[1:] for r in self.con.execute("SELECT * FROM ownership_link ORDER BY child_id")])

    def test_csv_export_loads(self):
        stats = fdic.load(self.con, {"csv": FIX / "institutions.csv"})
        self.assertEqual(stats["banks"], 25)
        bentonville = self.con.execute("SELECT status, hq_state FROM entity WHERE entity_id = ?",
                                       (cert_id(100),)).fetchone()
        self.assertEqual(tuple(bentonville), ("inactive", "AR"))

    def test_unmerged_closed_bank_gets_its_status_back(self):
        self.load()
        wachovia = cert_id(33869)
        self.con.execute("UPDATE entity SET status = 'merged', merged_into = ? WHERE entity_id = ?",
                         (cert_id(3511), wachovia))
        resolve.run(self.con)                    # no rule asks for this merge: it is undone
        self.assertEqual(tuple(self.con.execute("SELECT status, merged_into FROM entity WHERE entity_id = ?",
                                                (wachovia,)).fetchone()), ("inactive", None))

    def test_fetch_pages_until_the_total(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        urls = []

        def fake(url, **kw):
            urls.append(url)
            offset = int(url.split("offset=")[1].split("&")[0])
            n = min(fdic.PAGE_SIZE, 25000 - offset)
            body = json.dumps({"meta": {"total": 25000}, "data": [{"data": {"CERT": i}} for i in range(n)]})
            return fdic.http.Response(url, 200, {}, body.encode())
        with mock.patch.object(fdic.http, "fetch", side_effect=fake):
            paths = fdic.fetch(tmp)
        self.assertEqual(sorted(paths), ["page_0000", "page_0001", "page_0002"])
        self.assertIn("offset=20000", urls[2])
        self.assertIn("fields=CERT,NAME,", urls[0])

        with mock.patch.object(fdic.http, "fetch", return_value=fdic.http.Response("u", 500, {}, b"")):
            with self.assertRaises(RuntimeError):
                fdic.fetch(tmp)
        small = json.dumps({"meta": {"total": 30}, "data": [{"data": {"CERT": 1}}] * 30}).encode()
        with mock.patch.object(fdic.http, "fetch", return_value=fdic.http.Response("u", 200, {}, small)):
            with self.assertRaises(RuntimeError):
                fdic.fetch(tmp)


if __name__ == "__main__":
    unittest.main()
