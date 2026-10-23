"""Download a source PDF safely: allow-listed hosts only, hard size limit, real PDF only."""

from __future__ import annotations

import time
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings

ATTEMPTS = 4  # a source site sometimes drops a fresh TLS connection; a short wait and a retry fixes it
MIN_BYTES = 2048  # smaller than this is an error page or an empty file, never a paper


class FetchError(Exception):
    pass


def host_allowed(url: str, allowed: list[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in allowed)


def download_source_pdf(url: str, s: Settings, timeout: float = 60.0) -> bytes:
    if not host_allowed(url, s.allowed_hosts):
        raise FetchError(f"host not allowed: {urlsplit(url).hostname}")
    headers = {"User-Agent": s.user_agent, "Accept": "application/pdf,*/*"}
    limit = s.max_pdf_bytes
    chunks: list[bytes] = []
    for attempt in range(1, ATTEMPTS + 1):
        chunks, total = [], 0
        try:
            with httpx.stream("GET", url, headers=headers, timeout=timeout, follow_redirects=True) as r:
                if r.status_code != 200:
                    raise FetchError(f"HTTP {r.status_code}")
                if not host_allowed(str(r.url), s.allowed_hosts):  # a redirect must not leave the allow-list
                    raise FetchError(f"redirected to a host that is not allowed: {r.url.host}")
                declared = int(r.headers.get("content-length") or 0)
                if declared > limit:
                    raise FetchError(f"source file is {declared / 1048576:.1f} MB, limit is {s.max_pdf_mb} MB")
                for chunk in r.iter_bytes(65536):
                    total += len(chunk)
                    if total > limit:
                        raise FetchError(f"source file is larger than {s.max_pdf_mb} MB")
                    chunks.append(chunk)
            break
        except (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError, httpx.TimeoutException) as e:
            if attempt == ATTEMPTS:
                raise FetchError(f"download failed: {type(e).__name__}: {e}") from e
            time.sleep(1.5 * attempt)
        except httpx.HTTPError as e:
            raise FetchError(f"download failed: {type(e).__name__}: {e}") from e
    data = b"".join(chunks)
    if len(data) < MIN_BYTES:
        raise FetchError(f"file is only {len(data)} bytes (not a real paper)")
    if b"%PDF" not in data[:1024]:
        raise FetchError("the URL did not return a PDF")
    return data
