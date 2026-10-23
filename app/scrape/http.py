"""Polite HTTP fetcher with an on-disk cache.

* Rate limited (default 2 requests/second overall), retries 429/5xx with backoff.
* Every fetched page is cached under data/raw/, so a re-run (or a parser fix) does not hit the sites again.
  Use refresh=True to bypass the cache.
* robots.txt is honoured unless `respect_robots=False`. Both sources are owned by the project owner, who has
  confirmed this; the choice is recorded in the sources table (permission_note) and in every run's manifest.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from urllib import robotparser
from urllib.parse import urlsplit

import requests

from app.core.config import ROOT

log = logging.getLogger(__name__)
DATA_DIR = ROOT / "data"
RETRY = {429, 500, 502, 503, 504}


class FetchError(Exception):
    pass


class Fetcher:
    def __init__(
        self,
        user_agent: str,
        *,
        rate_per_sec: float = 2.0,
        respect_robots: bool = True,
        cache_dir: Path | None = None,
        refresh: bool = False,
        timeout: float = 30.0,
    ):
        self.ua = user_agent
        self.interval = 1.0 / rate_per_sec if rate_per_sec > 0 else 0.0
        self.respect_robots = respect_robots
        self.cache_dir = cache_dir or (DATA_DIR / "raw")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.refresh = refresh
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
        self._next = 0.0
        self._lock = threading.Lock()
        self._robots: dict[str, robotparser.RobotFileParser] = {}
        self.stats = {"fetched": 0, "cached": 0, "errors": 0}

    # ---- cache ---------------------------------------------------------------------------------
    def _path(self, url: str) -> Path:
        host = urlsplit(url).netloc.replace(":", "_")
        d = self.cache_dir / host
        d.mkdir(parents=True, exist_ok=True)
        return d / (hashlib.sha1(url.encode()).hexdigest()[:20] + ".json")

    def _wait(self) -> None:
        if self.interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self.interval
        if start > now:
            time.sleep(start - now)

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlsplit(url)
        key = f"{p.scheme}://{p.netloc}"
        if key not in self._robots:
            rp = robotparser.RobotFileParser()
            try:
                r = self.session.get(f"{key}/robots.txt", timeout=self.timeout)
                if r.status_code in (401, 403):
                    rp.disallow_all = True
                elif r.status_code >= 400:
                    rp.allow_all = True
                else:
                    rp.parse(r.text.splitlines())
            except requests.RequestException:
                rp.disallow_all = True  # cannot read robots.txt: refuse to guess
            self._robots[key] = rp
        return self._robots[key].can_fetch(self.ua, url)

    # ---- public --------------------------------------------------------------------------------
    def get(self, url: str) -> str | None:
        """Page text, or None for a 404. Raises FetchError for anything else that fails."""
        cache = self._path(url)
        if cache.exists() and not self.refresh:
            data = json.loads(cache.read_text(encoding="utf-8"))
            self.stats["cached"] += 1
            return data["body"]
        if not self.allowed(url):
            raise FetchError(f"blocked by robots.txt: {url}")
        last: Exception | None = None
        for attempt in range(4):
            self._wait()
            try:
                r = self.session.get(url, timeout=self.timeout)
            except requests.RequestException as e:
                last = e
            else:
                if r.status_code == 404:
                    cache.write_text(json.dumps({"url": url, "status": 404, "body": None}), encoding="utf-8")
                    return None
                if r.status_code in RETRY and attempt < 3:
                    last = FetchError(f"HTTP {r.status_code}")
                elif r.status_code != 200:
                    self.stats["errors"] += 1
                    raise FetchError(f"HTTP {r.status_code} for {url}")
                else:
                    r.encoding = r.encoding or "utf-8"
                    body = r.content.decode("utf-8", errors="replace")
                    cache.write_text(
                        json.dumps({"url": r.url, "status": 200, "fetched_at": time.time(), "body": body}), encoding="utf-8"
                    )
                    self.stats["fetched"] += 1
                    return body
            time.sleep(min(2**attempt, 10))
        self.stats["errors"] += 1
        raise FetchError(f"{type(last).__name__ if last else 'error'}: {last} ({url})")

    def head_ok(self, url: str) -> tuple[bool, int | None, int | None]:
        """(exists, status, size) for a PDF URL, used by the optional --verify-pdfs pass."""
        self._wait()
        try:
            r = self.session.head(url, timeout=self.timeout, allow_redirects=True)
            size = int(r.headers["Content-Length"]) if r.headers.get("Content-Length", "").isdigit() else None
            ok = r.status_code == 200 and "pdf" in r.headers.get("Content-Type", "").lower()
            return ok, r.status_code, size
        except requests.RequestException:
            return False, None, None
