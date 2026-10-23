"""Stage 10: make changes visible. Revalidates the cached Next.js pages and pings IndexNow.
Sitemaps are generated live from the database, so there is nothing to rebuild."""

from __future__ import annotations

from app.services.revalidate import Impact, publish_impact


async def publish(impact: Impact) -> dict[str, bool]:
    return await publish_impact(impact)
