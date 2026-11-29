import gzip
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import http  # noqa: E402
from diligraph.sources import probe, routes  # noqa: E402


class ProbeRouteTests(unittest.TestCase):
    def test_ids_unique_and_phase6_rows_noted(self):
        ids = [row[0] for row in probe.PROBES]
        self.assertEqual(len(ids), len(set(ids)))
        phase6 = [row for row in probe.PROBES if row[1] == 6]
        self.assertTrue(120 <= len(phase6) <= 200, len(phase6))
        for probe_id, _, url, _, _ in phase6:
            self.assertTrue(probe_id.startswith("r_"), probe_id)
            self.assertTrue(probe.NOTES.get(probe_id), probe_id)
            self.assertTrue(url.startswith(("http://", "https://")), url)

    def test_special_and_sample_rows_exist(self):
        ids = {row[0] for row in probe.PROBES}
        self.assertLessEqual(set(routes.SPECIAL_ROUTES), ids)
        self.assertLessEqual(set(routes.SAMPLE_ROUTES), ids)
        self.assertEqual(len(routes.SAMPLE_ROUTES), 25)
        self.assertLessEqual(set(routes.SPECIAL_ROUTES.values()), set(probe.SPECIAL_FETCH))

    def test_wayback_helpers(self):
        self.assertEqual(routes.wb("https://www.fcc.gov/enforcement/orders"),
                         "https://web.archive.org/web/2026id_/https://www.fcc.gov/enforcement/orders")
        self.assertIn("url=www.fcc.gov/x*&output=json", routes.cdx("www.fcc.gov/x"))

    def test_aia_issuer_urls_reads_short_and_long_lengths(self):
        short = b"http://crt.example.test/ca.crt"
        long_url = b"http://crt.example.test/" + b"a" * 200 + b".crt"
        der = (b"\x30\x82junk" + probe._CA_ISSUERS_OID + b"\x86" + bytes([len(short)]) + short
               + b"\x00\x01" + probe._CA_ISSUERS_OID + b"\x86\x81" + bytes([len(long_url)]) + long_url)
        self.assertEqual(probe.aia_issuer_urls(der), [short.decode(), long_url.decode()])
        self.assertEqual(probe.aia_issuer_urls(b"\x30\x00no extension"), [])

    def test_run_adds_note_and_uses_plain_fetch(self):
        fake = http.Response("https://x.test/", 200, {"Content-Type": "text/html"}, b"<tr><a href=1>")
        with mock.patch.object(probe.http, "fetch", return_value=fake) as fetch:
            rows = probe.run({"r_fcc_edocs_rss_eb"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["phase"], 6)
        self.assertIn("Enforcement Bureau", rows[0]["about"])
        self.assertEqual((rows[0]["table_rows"], rows[0]["links"]), (1, 1))
        fetch.assert_called_once()

    def test_phase_filter(self):
        with mock.patch.object(probe.http, "fetch") as fetch:
            fetch.return_value = http.Response("u", 404, {}, b"")
            rows = probe.run({"r_fcc_edocs_rss_eb", "fcc_enforcement"}, {6})
        self.assertEqual([r["id"] for r in rows], ["r_fcc_edocs_rss_eb"])

    def test_commoncrawl_uses_latest_crawl(self):
        calls = []

        def fake_fetch(url, **kwargs):
            calls.append(url)
            if url.endswith("collinfo.json"):
                return http.Response(url, 200, {}, b'[{"id": "CC-MAIN-2026-44"}, {"id": "CC-MAIN-2026-40"}]')
            return http.Response(url, 200, {}, b"{}")

        with mock.patch.object(probe.http, "fetch", side_effect=fake_fetch):
            probe.run({"r_cc_fcc"})
        self.assertTrue(calls[1].startswith("https://index.commoncrawl.org/CC-MAIN-2026-44-index?url="))

    def test_keepalive_sends_honest_agent_and_gunzips(self):
        class FakeResp:
            status = 200

            def read(self, n):
                return gzip.compress(b"<html>ok</html>")

            def getheaders(self):
                return [("Content-Encoding", "gzip"), ("Content-Type", "text/html")]

            def getheader(self, name):
                return dict(self.getheaders()).get(name)

        sent = {}

        class FakeConn:
            def __init__(self, host, port, timeout):
                sent["host"] = host

            def request(self, method, path, body=None, headers=None):
                sent.update(method=method, path=path, headers=headers)

            def getresponse(self):
                return FakeResp()

            def close(self):
                pass

        with mock.patch.object(probe.httpclient, "HTTPSConnection", FakeConn):
            resp = probe.fetch_keepalive("https://www.example.test/a?b=1", routes.BROWSERISH, None)
        self.assertEqual(resp.body, b"<html>ok</html>")
        self.assertEqual(sent["path"], "/a?b=1")
        self.assertEqual(sent["headers"]["Connection"], "keep-alive")
        self.assertTrue(sent["headers"]["User-Agent"].startswith("Diligentic-pipeline"))


if __name__ == "__main__":
    unittest.main()
