"""Recent exam news headlines for the website's "Updates" page (timetables, results, admit cards, notices).

Headlines come from Google News' public RSS search feed: only the headline, the publisher's name, the date and the link to the
publisher are used (nothing is copied from the articles). The feeds are fetched on the server, at most once an hour per topic, and
kept in memory; if a fetch fails the previous list is kept, so a visitor's request never waits for or breaks on the outside service.
"""

from __future__ import annotations

import asyncio
import logging
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

TTL_SECONDS = 3600
MAX_AGE_DAYS = 21
MAX_ITEMS = 12

# topic -> (label, search words). The search words are fixed here: a visitor cannot choose their own.
TOPICS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "rbse": ("RBSE (Rajasthan Board)", '(RBSE OR "Rajasthan Board") (exam OR result OR timetable OR "admit card" OR syllabus) when:14d', ("rbse", "rajasthan board", "bser")),
    "uniraj": ("UNIRAJ (Rajasthan University)", 'UNIRAJ (exam OR result OR timetable OR "admit card") when:30d', ("uniraj", "university of rajasthan", "rajasthan university")),
    "rtu": ("RTU Kota", 'RTU Kota (exam OR result OR timetable OR "admit card") when:30d', ("rtu", "rajasthan technical university")),
    "exams": ("Competitive exams", '(SSC OR UPSC OR NEET OR JEE OR CUET) (notification OR result OR "admit card" OR "exam date") when:7d', ()),
}

_cache: dict[str, tuple[float, list[dict]]] = {}
_locks: dict[str, asyncio.Lock] = {}


def _feed_url(query: str) -> str:
    return f"https://news.google.com/rss/search?q={quote(query)}&hl=en-IN&gl=IN&ceid=IN:en"


def parse(xml_text: str, now: datetime | None = None, must: tuple[str, ...] = ()) -> list[dict]:
    now = now or datetime.now(UTC)
    items: list[dict] = []
    seen: set[str] = set()
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        src_el = it.find("source")
        source = (src_el.text or "").strip() if src_el is not None and src_el.text else ""
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3].strip()
        try:
            when = parsedate_to_datetime(it.findtext("pubDate") or "")
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
        except (TypeError, ValueError):
            continue
        key = " ".join(title.lower().split())[:90]
        if source.lower() == "youtube":
            continue
        if must and not any(w in title.lower() for w in must):
            continue
        if not title or not link.startswith("https://") or key in seen or now - when > timedelta(days=MAX_AGE_DAYS):
            continue
        seen.add(key)
        items.append({"title": title[:200], "source": source[:80], "url": link, "published": when.isoformat()})
    items.sort(key=lambda x: x["published"], reverse=True)
    return items[:MAX_ITEMS]


async def get_updates(topic: str) -> list[dict]:
    """Headlines for a topic (empty list when there is nothing yet). Never raises."""
    if topic not in TOPICS:
        return []
    cached = _cache.get(topic)
    if cached and time.monotonic() - cached[0] < TTL_SECONDS:
        return cached[1]
    lock = _locks.setdefault(topic, asyncio.Lock())
    async with lock:
        cached = _cache.get(topic)
        if cached and time.monotonic() - cached[0] < TTL_SECONDS:
            return cached[1]
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=True) as c:
                r = await c.get(_feed_url(TOPICS[topic][1]), headers={"User-Agent": "Mozilla/5.0 (compatible; NotesAndPapers/1.0)"})
            r.raise_for_status()
            items = parse(r.text, must=TOPICS[topic][2])
            _cache[topic] = (time.monotonic(), items)
            return items
        except (httpx.HTTPError, ValueError) as e:
            log.warning("updates feed %s failed: %s", topic, type(e).__name__)
            # keep the old list for a while longer, and try again in a few minutes
            old = cached[1] if cached else []
            _cache[topic] = (time.monotonic() - TTL_SECONDS + 300, old)
            return old
