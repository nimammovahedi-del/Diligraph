"""Small polite HTTP client on the standard library: retries, backoff, per-host pacing."""
from __future__ import annotations

import hashlib
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlparse

from . import config

# Minimum seconds between requests to one host. SEC asks for no more than 10 a second;
# we stay far below every published limit.
HOST_DELAY = {"www.sec.gov": 0.25, "data.sec.gov": 0.25, "efts.sec.gov": 0.25,
              # shared public archives and demo-key APIs: slower than the default
              "web.archive.org": 3.0, "archive.org": 3.0, "index.commoncrawl.org": 2.0,
              "api.regulations.gov": 2.0, "api.govinfo.gov": 2.0, "api.github.com": 7.0}
DEFAULT_DELAY = 0.5
_last_call: dict[str, float] = {}


@dataclass
class Response:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


def _pace(host: str) -> None:
    wait = HOST_DELAY.get(host, DEFAULT_DELAY) - (time.monotonic() - _last_call.get(host, 0.0))
    if wait > 0:
        time.sleep(wait)
    _last_call[host] = time.monotonic()


def fetch(url: str, *, headers: dict[str, str] | None = None, timeout: float = 60,
          retries: int = 3, max_bytes: int | None = None, data: bytes | None = None) -> Response:
    """GET (or POST when data is given) a URL. Returns a Response even for 4xx/5xx
    after retries are spent, so callers can record what the source said."""
    host = urlparse(url).netloc
    sec = host.endswith("sec.gov")
    req_headers = {"User-Agent": config.user_agent(require_contact=sec), "Accept-Encoding": "identity"}
    req_headers.update(headers or {})
    last: Response | None = None
    for attempt in range(retries + 1):
        _pace(host)
        req = urllib.request.Request(url, headers=req_headers, data=data)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(max_bytes) if max_bytes else resp.read()
                return Response(resp.geturl(), resp.status, dict(resp.headers.items()), body)
        except urllib.error.HTTPError as err:
            last = Response(url, err.code, dict(err.headers.items()) if err.headers else {}, err.read(2000))
            if err.code not in (429, 500, 502, 503, 504):
                return last
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            last = Response(url, 0, {}, str(err).encode()[:2000])
        if attempt < retries:
            time.sleep(2 ** attempt * 2)
    assert last is not None
    return last


def download(url: str, dest, *, headers: dict[str, str] | None = None, timeout: float = 120,
             retries: int = 3, chunk: int = 1 << 20) -> dict:
    """Stream a large file to disk. Returns status, bytes, sha256 and response headers.
    Raises RuntimeError when the source does not answer 200 after retries."""
    from pathlib import Path

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    host = urlparse(url).netloc
    req_headers = {"User-Agent": config.user_agent(require_contact=host.endswith("sec.gov"))}
    req_headers.update(headers or {})
    error = "no attempt made"
    for attempt in range(retries + 1):
        _pace(host)
        digest = hashlib.sha256()
        size = 0
        try:
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as out:
                while True:
                    block = resp.read(chunk)
                    if not block:
                        break
                    out.write(block)
                    digest.update(block)
                    size += len(block)
                return {"url": resp.geturl(), "status": resp.status, "bytes": size,
                        "sha256": digest.hexdigest(), "headers": dict(resp.headers.items())}
        except urllib.error.HTTPError as err:
            error = f"HTTP {err.code}"
            if err.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as err:
            error = str(err)
        if attempt < retries:
            time.sleep(2 ** attempt * 2)
    raise RuntimeError(f"download failed for {url}: {error}")
