"""Request shapes that the 2026-11-29 route check showed some agency hosts answer.

Some hosts refuse the build runners' default request (urllib, ``Accept: text/html``,
``Connection: close``) with HTTP 400/403 or a refused connection, yet answer the same URL
when it carries ordinary browser-like ``Accept``/``Accept-Language`` headers, or when it is
sent as one HTTP/1.1 keep-alive request with gzip (``routes.py`` rows ``r_shape_hdr_*`` and
``r_shape_ka_*``). The User-Agent is always our own (``config.user_agent``); nothing here
imitates a browser's identity, solves a challenge, or turns off certificate checks.

``get(url, shapes=...)`` tries the shapes in the order given, once each, and returns the
first 200 answer with the name of the shape that gave it (or the last refusal).
"""
from __future__ import annotations

import http.client as httpclient
import zlib
from urllib.parse import urljoin, urlsplit

from .. import config, http

# Ordinary Accept headers (the same as routes.BROWSERISH). The User-Agent stays our own.
BROWSERISH = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
              "Accept-Language": "en-US,en;q=0.9"}
SHAPES = ("browserish", "keepalive", "plain")
MAX_REDIRECTS = 3


def fetch_keepalive(url: str, *, headers: dict | None = None, timeout: float = 60,
                    max_bytes: int | None = None) -> http.Response:
    """One HTTP/1.1 GET with ``Connection: keep-alive`` and gzip, like ``probe.fetch_keepalive``,
    but following up to ``MAX_REDIRECTS`` same-scheme redirects. Paced like ``http.fetch``.
    Errors come back as a Response with status 0 (never raised)."""
    req_headers = {"User-Agent": config.user_agent(), "Accept-Encoding": "gzip, deflate",
                   "Connection": "keep-alive", **(headers or {})}
    for _ in range(MAX_REDIRECTS + 1):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return http.Response(url, 0, {}, b"unsupported scheme")
        conn_cls = httpclient.HTTPSConnection if parts.scheme == "https" else httpclient.HTTPConnection
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        http._pace(parts.netloc)
        conn = conn_cls(parts.hostname, parts.port, timeout=timeout)
        try:
            conn.request("GET", path, headers=req_headers)
            resp = conn.getresponse()
            hdrs = dict(resp.getheaders())
            if resp.status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
                url = urljoin(url, resp.getheader("Location"))
                resp.read(64_000)
                continue
            raw = resp.read() if max_bytes is None else resp.read(max_bytes)
            enc = (resp.getheader("Content-Encoding") or "").lower()
            if enc in ("gzip", "deflate"):
                try:
                    d = zlib.decompressobj(16 + zlib.MAX_WBITS if enc == "gzip" else zlib.MAX_WBITS)
                    raw = d.decompress(raw, max_bytes) if max_bytes else d.decompress(raw)
                except zlib.error:
                    pass
            return http.Response(url, resp.status, hdrs, raw)
        except (OSError, httpclient.HTTPException) as err:
            return http.Response(url, 0, {}, str(err).encode()[:2000])
        finally:
            conn.close()
    return http.Response(url, 0, {}, b"too many redirects")


def get(url: str, *, shapes=SHAPES, accept: str | None = "text/html", timeout: float = 60,
        max_bytes: int | None = None, retries: int = 1) -> tuple[http.Response, str]:
    """Try ``url`` with each request shape in ``shapes`` ("browserish", "keepalive", "plain"),
    one attempt each (``retries`` more on 429/5xx for the two urllib shapes; "plain" sends only ``Accept: accept``, or no Accept when it is None);
    return (the first 200 Response, its shape) or (the last refusal that carried an HTTP status, else
    the last answer, with its shape)."""
    best, used = None, shapes[0]
    for shape in shapes:
        if shape == "keepalive":
            resp = fetch_keepalive(url, headers=BROWSERISH, timeout=timeout, max_bytes=max_bytes)
        elif shape == "browserish":
            resp = http.fetch(url, headers=BROWSERISH, timeout=timeout, retries=retries, max_bytes=max_bytes)
        else:
            resp = http.fetch(url, headers={"Accept": accept} if accept else {}, timeout=timeout, retries=retries, max_bytes=max_bytes)
        if resp.status == 200:
            return resp, shape
        if resp.status or best is None:
            best, used = resp, shape       # an HTTP status says more than a refused connection
    assert best is not None
    return best, used
