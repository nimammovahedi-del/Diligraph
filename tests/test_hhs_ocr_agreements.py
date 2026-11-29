"""HHS OCR HIPAA resolution agreements (list page, read live or from the archive copy).

The fixture is a cut of the Internet Archive capture of 2026-10-23 (19 of its 167 items); the
practitioner named in one headline was replaced by "Zztest" names so the privacy test can look for them.
"""
import gzip
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, http  # noqa: E402
from diligraph.sources import hhs_ocr_agreements as hhs  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "hhs_ocr_agreements" / "agreements.html"
ARCHIVED = "https://web.archive.org/web/20261023152818id_/" + hhs.LIST_URL


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class HhsAgreementsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)
        ka = mock.patch.object(hhs._routes_a, "fetch_keepalive", return_value=http.Response("", 0, {}, b""))
        ka.start()
        self.addCleanup(ka.stop)

    def fetch(self, live_status=403, body=None):
        body = body if body is not None else gzip.compress(FIX.read_bytes())    # the archive keeps the gzip
        calls = []

        def fake(url, **kw):
            calls.append(url)
            if url == hhs.LIST_URL:
                return http.Response(url, live_status, {}, FIX.read_bytes() if live_status == 200 else b"denied")
            if url == hhs.ARCHIVE_URL:
                return http.Response(ARCHIVED, 200, {}, body)
            return http.Response(url, 404, {}, b"")

        with mock.patch.object(hhs.http, "fetch", side_effect=fake):
            paths = hhs.fetch(self.tmp / "run")
        return paths, calls

    def load(self, paths, now="2026-11-29T06:00:00Z"):
        with mock.patch.object(hhs, "_now", return_value=now):
            return hhs.load(self.con, paths)

    def test_names_from_headlines(self):
        cases = {
            "HHS’ Oﬃce for Civil Rights Settles HIPAA Right of Access Investigation with Azul Vision, Inc.":
                "Azul Vision, Inc.",
            "Spencer Gifts LLC Resolution Agreement": "Spencer Gifts LLC",
            "HHS Office for Civil Rights Imposes a $1.19 Million Penalty Against Gulf Coast Pain Consultants for "
            "HIPAA Security Rule Violations": "Gulf Coast Pain Consultants",
            "Multiple alleged HIPAA violations result in $2.75 million settlement with the University of "
            "Mississippi Medical Center (UMMC)": "University of Mississippi Medical Center",
            "Aetna Pays $1,000,000 to Settle Three HIPAA Breaches": "Aetna",
            "HHS Office for Civil Rights Settles with Health Care Clearinghouse, Inmediata Health Group, Over HIPAA "
            "Impermissible Disclosure": "Inmediata Health Group",
        }
        for title, name in cases.items():
            n = hhs.headline_name(title)
            self.assertEqual(n, name, title)
            self.assertIsNone(hhs.name_reason(n), title)
        self.assertEqual(hhs.name_reason(hhs.headline_name(
            "HHS Office for Civil Rights Settles HIPAA Ransomware Cybersecurity Investigation with Public Hospital")),
            "generic_description")
        self.assertEqual(hhs.name_reason(hhs.headline_name(
            "HHS OCR Imposes a CMP on NJ Nursing Facility for Failing to Provide Timely Access")), "generic_description")
        self.assertEqual(hhs.name_reason(hhs.headline_name(
            "Settles HIPAA Privacy Rule Investigation with Dr. Zztest Q. Person d/b/a Zztest Smiles, P.C.")), "person")
        self.assertEqual(hhs.name_reason(hhs.headline_name(
            "HHS Office for Civil Rights Settles HIPAA Ransomware Cybersecurity Investigation for $90,000")),
            "no_name_in_headline")
        self.assertEqual(hhs.name_reason("Warby Parker"), "no_organisation_word")    # two words, reads as a person
        self.assertEqual(hhs.parse_date("February7, 2019"), "2019-02-07")

    def test_archive_fallback_and_load(self):
        paths, calls = self.fetch()
        self.assertEqual(calls, [hhs.LIST_URL, hhs.ARCHIVE_URL])
        log = json.loads(paths["fetch_log"].read_text())
        self.assertEqual((log["from"], log["capture"]), ("archive", "20261023152818"))
        stats = self.load(paths)
        self.assertEqual(stats["items_on_page"], 19)
        self.assertEqual(stats["records_loaded"], 13)
        self.assertEqual(stats["persons_skipped"], 1)
        self.assertEqual(stats["government_skipped"], 1)
        self.assertEqual(stats["withdrawal_skipped"], "read from an archive copy")
        recs = {r["title"]: r for r in self.con.execute("SELECT * FROM record")}
        r = recs["Spencer Gifts LLC Resolution Agreement"]
        self.assertEqual((r["agency"], r["record_type"], r["event_date"]), ("HHS-OCR", "resolution_agreement", "2026-05-20"))
        self.assertEqual(r["official_url"], "https://www.hhs.gov/sites/default/files/ocr-ra-cap-spencer.pdf")
        self.assertIsNone(r["amount_usd"])
        extra = json.loads(r["extra_json"])
        self.assertEqual((extra["capture_date"], extra["link_kind"]), ("2026-10-23", "pdf"))
        self.assertEqual(extra["archive_url"], ARCHIVED)
        cmp_ = [t for t, x in recs.items() if x["record_type"] == "civil_money_penalty"]
        self.assertTrue(any("Warby" not in t and "Oregon Health" in t for t in cmp_))
        self.assertFalse(any("web.archive.org" in (x["official_url"] or "") for x in recs.values()))
        gaps = self.con.execute("SELECT known_gaps FROM source WHERE source_id = ?", (hhs.SOURCE_ID,)).fetchone()[0]
        self.assertIn("Internet Archive capture of 2026-10-23", gaps)
        roles = {row[0] for row in self.con.execute("SELECT DISTINCT role FROM record_party")}
        self.assertEqual(roles, {"respondent"})
        self.assertNotIn("ZZTEST", everything(self.con).upper())
        self.assertNotIn("About HHS", everything(self.con))

    def test_live_page_preferred_and_withdraws(self):
        paths, calls = self.fetch(live_status=200)
        self.assertEqual(calls, [hhs.LIST_URL])
        self.load(paths)
        n = self.con.execute("SELECT COUNT(*) FROM record WHERE withdrawn_at IS NULL").fetchone()[0]
        again = self.load(paths, now="2026-12-06T06:00:00Z")
        self.assertEqual(again["records_loaded"], n)
        self.assertNotIn("withdrawal_skipped", again)

    def test_nothing_answers(self):
        with self.assertRaises(hhs.FetchError):
            self.fetch(body=b"<html>Wayback Machine has not archived that URL.</html>")


if __name__ == "__main__":
    unittest.main()
