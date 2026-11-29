"""Request shapes of ``sources._routes_a`` against a local HTTP server (no outside network)."""
import gzip
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import config, http  # noqa: E402
from diligraph.sources import _routes_a  # noqa: E402

SEEN = []


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        SEEN.append((self.path, dict(self.headers)))
        if self.path == "/old":
            self.send_response(301)
            self.send_header("Location", "/list")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = gzip.compress(b"<html>list</html>")
        self.send_response(200)
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RoutesATest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_keepalive_follows_redirect_and_gunzips(self):
        SEEN.clear()
        resp = _routes_a.fetch_keepalive(self.base + "/old", headers=_routes_a.BROWSERISH)
        self.assertEqual((resp.status, resp.body), (200, b"<html>list</html>"))
        self.assertEqual([p for p, _ in SEEN], ["/old", "/list"])
        headers = SEEN[-1][1]
        self.assertEqual(headers["Connection"], "keep-alive")
        self.assertEqual(headers["User-Agent"], config.user_agent())
        self.assertEqual(headers["Accept-Language"], "en-US,en;q=0.9")

    def test_get_falls_through_shapes(self):
        refused = http.Response("u", 400, {}, b"bad")
        ok = http.Response("u", 200, {}, b"ok")
        with mock.patch.object(http, "fetch", side_effect=[refused, ok]) as f, \
                mock.patch.object(_routes_a, "fetch_keepalive") as ka:
            resp, shape = _routes_a.get("https://x.example/", shapes=("browserish", "keepalive", "plain"))
            self.assertEqual(ka.call_count, 1)
        self.assertEqual((resp.body, shape), (b"ok", "plain"))
        self.assertEqual(f.call_args_list[0].kwargs["headers"], _routes_a.BROWSERISH)

    def test_get_reports_the_http_refusal(self):
        with mock.patch.object(http, "fetch", return_value=http.Response("u", 403, {}, b"")), \
                mock.patch.object(_routes_a, "fetch_keepalive", return_value=http.Response("u", 0, {}, b"refused")):
            resp, shape = _routes_a.get("https://x.example/", shapes=("browserish", "keepalive"))
        self.assertEqual((resp.status, shape), (403, "browserish"))


if __name__ == "__main__":
    unittest.main()
