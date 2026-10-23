"""Stage 4: polite PDF download. Streams, verifies the %PDF magic, caps size, retries with backoff."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import requests

MAX_PDF_BYTES = 50 * 1024 * 1024
RETRY_STATUS = {429, 500, 502, 503, 504}


class DownloadError(Exception):
    pass


class RateLimiter:
    """At most `per_second` requests/second across threads."""

    def __init__(self, per_second: float):
        self.interval = 1.0 / per_second if per_second > 0 else 0.0
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self, extra_interval: float = 0.0) -> None:
        interval = max(self.interval, extra_interval)
        if interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + interval
        if start > now:
            time.sleep(start - now)


def download_pdf(
    url: str,
    *,
    user_agent: str,
    limiter: RateLimiter | None = None,
    allowed: Callable[[str], bool] | None = None,
    retries: int = 3,
    timeout: float = 30.0,
    max_bytes: int = MAX_PDF_BYTES,
    session: requests.Session | None = None,
) -> bytes:
    if allowed is not None and not allowed(url):
        raise DownloadError("blocked by robots.txt")
    sess = session or requests.Session()
    last: Exception | None = None
    for attempt in range(retries + 1):
        if limiter:
            limiter.wait()
        try:
            with sess.get(url, headers={"User-Agent": user_agent}, stream=True, timeout=(10, timeout)) as r:
                if r.status_code in RETRY_STATUS and attempt < retries:
                    last = DownloadError(f"HTTP {r.status_code}")
                    retry_after = r.headers.get("Retry-After", "")
                    time.sleep(min(int(retry_after), 60) if retry_after.isdigit() else min(2**attempt, 20))
                    continue
                if r.status_code != 200:
                    raise DownloadError(f"HTTP {r.status_code}")
                declared = r.headers.get("Content-Length", "")
                if declared.isdigit() and int(declared) > max_bytes:
                    raise DownloadError(f"file too large ({declared} bytes)")
                buf = bytearray()
                for chunk in r.iter_content(65536):
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise DownloadError("file too large")
                if not buf.startswith(b"%PDF"):
                    raise DownloadError("not a PDF (missing %PDF header)")
                return bytes(buf)
        except requests.RequestException as e:
            last = e
            if attempt < retries:
                time.sleep(min(2**attempt, 20))
    raise DownloadError(str(last) if last else "download failed")
