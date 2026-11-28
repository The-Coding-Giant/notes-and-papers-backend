"""Daily summaries of the analytics events, kept in the new Backblaze bucket instead of millions of database rows.

Every page view and click is an `events` row (about 260 bytes, tens of thousands a day). The database has a small free quota, so:

* the last KEEP_RAW_DAYS days stay in `events` (live charts, the hourly view, the newest numbers);
* every complete day older than that is boiled down to one small JSON summary (totals, visits, top pages, top sources, top
  papers) written to `stats/daily/<day>.json` in the new bucket, and added to `stats/index.json`;
* only after the summary is stored and checked is the raw detail deleted.

The admin analytics page reads the index (one request, remembered for CACHE_SECONDS) for the days that no longer have detail.
Days are UTC days, the same as the live charts. Nothing here runs unless the new bucket is configured.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.storage import get_new_storage

log = logging.getLogger(__name__)

KEEP_RAW_DAYS = 3  # days of detail kept in the database (plus today)
INDEX_KEY = "stats/index.json"
DAY_KEY = "stats/daily/{day}.json"
CACHE_SECONDS = 600
INDEX_DAYS = 400  # the index keeps this many days of summaries
PRUNE_CHUNK = 20_000

# How much of each list a summary keeps: a day file keeps more than the index (which the admin page loads).
DAY_TOP = {"pages": 30, "sources": 15, "papers": 50}
INDEX_TOP = {"pages": 15, "sources": 10, "papers": 25}


class ArchiveUnavailable(Exception):
    """The summaries cannot be read or written right now (bucket not configured, over its cap, ...)."""


def today_utc() -> date:
    return datetime.now(UTC).date()


def raw_cutoff(today: date | None = None) -> date:
    """Days before this one only exist as summaries."""
    return (today or today_utc()) - timedelta(days=KEEP_RAW_DAYS)


def start_of(day: date) -> datetime:
    return datetime.combine(day, dtime.min, tzinfo=UTC)


def _bucket():
    storage = get_new_storage()
    if storage is None:
        raise ArchiveUnavailable("the new bucket is not configured")
    return storage


def _is_missing(error: Exception) -> bool:
    code = str(getattr(error, "response", {}).get("Error", {}).get("Code", ""))
    return code in ("NoSuchKey", "404", "NotFound")


async def _put_json(key: str, payload: dict) -> int:
    storage = _bucket()
    data = json.dumps(payload, separators=(",", ":")).encode()
    await asyncio.to_thread(storage.put, key, data, "application/json")
    stored = await asyncio.to_thread(storage.head, key)
    if stored != len(data):
        raise ArchiveUnavailable(f"{key} was stored with the wrong size ({stored} instead of {len(data)})")
    return len(data)


async def _get_json(key: str) -> dict | None:
    storage = _bucket()
    try:
        return json.loads(await asyncio.to_thread(storage.get, key))
    except Exception as e:  # noqa: BLE001
        if _is_missing(e):
            return None
        raise


# ------------------------------------------------------------------------------------------ writing: one day
async def summarize_day(session: AsyncSession, day: date) -> dict:
    """Everything the admin pages show about one complete UTC day, small enough to keep forever."""
    p = {"a": start_of(day), "b": start_of(day + timedelta(days=1))}
    where = "created_at >= :a and created_at < :b"

    async def rows(sql: str):
        return (await session.execute(text(sql), p)).all()

    totals = {r[0]: r[1] for r in await rows(f"select type, count(*) from events where {where} group by 1")}
    sessions = (await session.execute(text(f"select count(distinct session_id) from events where {where}"), p)).scalar_one()
    searches = (await session.execute(text(f"select count(*) from search_logs where {where}"), p)).scalar_one()
    pages = await rows(
        f"select path, count(*) n from events where {where} and type = 'page_view' and path is not null "
        f"group by 1 order by n desc limit {DAY_TOP['pages']}"
    )
    sources = await rows(
        f"select meta->>'src', count(*) n from events where {where} and type = 'page_view' and meta->>'src' is not null "
        f"group by 1 order by n desc limit {DAY_TOP['sources']}"
    )
    papers = await rows(
        f"""select p.slug, count(*) filter (where e.type = 'download_success') d,
                   count(*) filter (where e.type = 'resource_view'), count(*) filter (where e.type = 'download_attempt')
            from events e join papers p on p.id = e.paper_id
            where e.created_at >= :a and e.created_at < :b group by p.slug
            having count(*) filter (where e.type = 'download_success') > 0 order by d desc limit {DAY_TOP['papers']}"""
    )
    return {
        "day": day.isoformat(),
        "t": {k: int(v) for k, v in totals.items() if k != "search"},  # searches are counted from search_logs
        "searches": int(searches),
        "sessions": int(sessions),
        "pages": [[r[0], int(r[1])] for r in pages],
        "sources": [[r[0], int(r[1])] for r in sources],
        "papers": [[r[0], int(r[1]), int(r[2]), int(r[3])] for r in papers],
    }


def _for_index(summary: dict) -> dict:
    return {**summary, **{k: summary[k][: INDEX_TOP[k]] for k in INDEX_TOP}}


# ------------------------------------------------------------------------------------------ the index
_index: tuple[float, dict] | None = None


async def load_index(*, force: bool = False) -> dict:
    """{"updated": iso time, "days": {"2026-11-20": summary, ...}}. Remembered for CACHE_SECONDS."""
    global _index
    if not force and _index and time.monotonic() - _index[0] < CACHE_SECONDS:
        return _index[1]
    try:
        data = await _get_json(INDEX_KEY)
    except ArchiveUnavailable:
        raise
    except Exception as e:  # noqa: BLE001 - over its daily cap, network, ...
        raise ArchiveUnavailable(f"could not read the summaries: {e}") from e
    data = data or {"updated": None, "days": {}}
    _index = (time.monotonic(), data)
    return data


def forget_index() -> None:
    global _index
    _index = None


async def run_rollup(
    session: AsyncSession, *, apply: bool = False, keep_days: int = KEEP_RAW_DAYS, log_fn: Callable[[str], None] = print
) -> dict:
    """Summarize every complete day that has none yet, store the summaries, then delete detail older than `keep_days`."""
    today = today_utc()
    index = await load_index(force=True)
    days_in_db = [r[0] for r in (await session.execute(text(
        "select distinct (created_at at time zone 'UTC')::date d from events order by 1"))).all()]
    todo = [d for d in days_in_db if d < today and d.isoformat() not in index["days"]]
    out = {"summarized": 0, "bytes_stored": 0, "events_deleted": 0, "events_to_delete": 0, "skipped_prune": None}
    log_fn(f"{len(days_in_db)} days of detail in the database; {len(todo)} day(s) still need a summary; mode: {'APPLY' if apply else 'DRY RUN'}")

    for d in todo:
        summary = await summarize_day(session, d)
        size = len(json.dumps(summary, separators=(",", ":")))
        log_fn(f"  {d}: {sum(summary['t'].values()):,} events -> {size / 1024:.1f} KB summary, {summary['sessions']:,} visits")
        if apply:
            out["bytes_stored"] += await _put_json(DAY_KEY.format(day=d.isoformat()), summary)
            index["days"][d.isoformat()] = _for_index(summary)
            out["summarized"] += 1

    if apply and out["summarized"]:
        for old in sorted(index["days"])[:-INDEX_DAYS]:
            index["days"].pop(old)
        index["updated"] = datetime.now(UTC).isoformat(timespec="seconds")
        out["bytes_stored"] += await _put_json(INDEX_KEY, index)
        forget_index()

    # Delete the detail only for days whose summary is stored (checked just above), and only the days that are old enough.
    cutoff = today - timedelta(days=keep_days)
    unsummarized = [d for d in days_in_db if d < cutoff and d.isoformat() not in index["days"]]
    cut = start_of(cutoff)
    out["events_to_delete"] = (await session.execute(text("select count(*) from events where created_at < :c"), {"c": cut})).scalar_one()
    if unsummarized:
        out["skipped_prune"] = f"{len(unsummarized)} old day(s) have no stored summary yet"
        log_fn(f"detail NOT deleted: {out['skipped_prune']}")
    elif apply:
        while True:
            n = (await session.execute(
                text("delete from events where id in (select id from events where created_at < :c limit :n)"),
                {"c": cut, "n": PRUNE_CHUNK},
            )).rowcount
            await session.commit()
            if not n:
                break
            out["events_deleted"] += n
            log_fn(f"  deleted {out['events_deleted']:,} detailed events so far")
            await asyncio.sleep(0.3)  # gentle on the free database's disk
    else:
        log_fn(f"{out['events_to_delete']:,} detailed events older than {cutoff} would be deleted")
    return out


# ------------------------------------------------------------------------------------------ reading
@dataclass
class Archive:
    """The summarized days in a range, merged into the shapes the admin pages use."""

    totals: Counter = field(default_factory=Counter)
    sessions: int = 0
    daily: list[dict] = field(default_factory=list)  # {"day", "type", "n"}
    pages: Counter = field(default_factory=Counter)
    sources: Counter = field(default_factory=Counter)
    papers: dict[str, list[int]] = field(default_factory=dict)  # slug -> [downloads, views, attempts]
    days: int = 0
    missing: list[str] = field(default_factory=list)
    updated: str | None = None
    error: str | None = None

    def info(self) -> dict:
        return {"days": self.days, "missing": self.missing, "updated": self.updated, "error": self.error, "source": "backblaze"}


async def read_archive(first: date, until: date) -> Archive:
    """Summaries for the days first <= day < until. Never raises: a problem is reported in `error`."""
    arc = Archive()
    try:
        index = await load_index()
    except ArchiveUnavailable as e:
        arc.error = str(e)
        return arc
    arc.updated = index.get("updated")
    day = first
    while day < until:
        s = index["days"].get(day.isoformat())
        if s is None:
            arc.missing.append(day.isoformat())
        else:
            arc.days += 1
            for t, n in s["t"].items():
                arc.totals[t] += n
                arc.daily.append({"day": s["day"], "type": t, "n": n})
            arc.totals["search"] += s["searches"]
            arc.daily.append({"day": s["day"], "type": "search", "n": s["searches"]})
            arc.sessions += s["sessions"]
            arc.pages.update(dict(s["pages"]))
            arc.sources.update(dict(s["sources"]))
            for slug, d, v, a in s["papers"]:
                cur = arc.papers.setdefault(slug, [0, 0, 0])
                cur[0] += d
                cur[1] += v
                cur[2] += a
        day += timedelta(days=1)
    return arc


def covers_archive(days: int) -> tuple[bool, date]:
    """(does a range of `days` days reach into the summarized period?, the first day of the range)"""
    first = today_utc() - timedelta(days=days - 1)
    return first < raw_cutoff(), first
