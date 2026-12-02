"""Tell the Next.js site which cached pages changed, and ping IndexNow.

Tags must match the frontend (src/lib/api/public.ts): paper:{slug}, subject:{course}/{term}/{subject},
term:{course}/{term}, course:{course}, home.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field

import httpx

from app.core.config import get_settings

log = logging.getLogger(__name__)
UNIVERSITY_PATH = "/universities"


@dataclass
class Impact:
    """Accumulates what a run touched so one revalidate call covers everything."""

    tags: set[str] = field(default_factory=lambda: {"home"})
    paths: set[str] = field(default_factory=lambda: {"/", UNIVERSITY_PATH})
    urls: set[str] = field(default_factory=set)  # site-relative paths to submit to IndexNow

    def add_paper(self, slug: str, course: str | None, term: str | None, subject: str | None) -> None:
        self.tags.add(f"paper:{slug}")
        self.urls.add(f"/papers/{slug}")
        if course:
            self.tags.add(f"course:{course}")
            self.urls.add(f"{UNIVERSITY_PATH}/{course}")
            if term:
                self.tags.add(f"term:{course}/{term}")
                self.urls.add(f"{UNIVERSITY_PATH}/{course}/{term}")
                if subject:
                    self.tags.add(f"subject:{course}/{term}/{subject}")
                    self.urls.add(f"{UNIVERSITY_PATH}/{course}/{term}/{subject}")

    @property
    def empty(self) -> bool:
        return not self.urls


async def revalidate(tags: Iterable[str], paths: Iterable[str] = ()) -> bool:
    s = get_settings()
    if not s.revalidate_secret:
        log.info("REVALIDATE_SECRET not set; skipping revalidate")
        return False
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                f"{s.site_url}/api/revalidate",
                headers={"x-revalidate-secret": s.revalidate_secret},
                json={"tags": sorted(tags)[:500], "paths": sorted(paths)[:500]},
            )
        if not r.is_success:
            log.warning("revalidate returned %s", r.status_code)
        return r.is_success
    except httpx.HTTPError as e:
        log.warning("revalidate failed: %s", e)
        return False


async def indexnow(paths: Iterable[str]) -> bool:
    """https://www.indexnow.org/documentation. The frontend serves the key at {site}/indexnow-key.txt."""
    s = get_settings()
    urls = [f"{s.site_url}{p}" for p in sorted(set(paths))][:10_000]
    if not (s.indexnow_key and urls):
        return False
    host = s.site_url.split("://", 1)[-1]
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                "https://api.indexnow.org/indexnow",
                json={"host": host, "key": s.indexnow_key, "keyLocation": f"{s.site_url}/indexnow-key.txt", "urlList": urls},
            )
        return r.status_code in (200, 202)
    except httpx.HTTPError as e:
        log.warning("indexnow failed: %s", e)
        return False


async def publish_impact(impact: Impact) -> dict[str, bool]:
    if impact.empty:
        return {"revalidate": False, "indexnow": False}
    from app.services.search import clear_search_cache

    clear_search_cache()
    ok = await revalidate(impact.tags, impact.paths | impact.urls)
    pinged = await indexnow(impact.urls)
    return {"revalidate": ok, "indexnow": pinged}
