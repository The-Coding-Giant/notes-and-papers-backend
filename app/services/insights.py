"""Rank site activity using server-recorded downloads and completed search requests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Event, Exam, Paper, SearchLog
from app.services import rollup


async def ranked_searches(
    session: AsyncSession, days: int, limit: int = 15, *, only_no_results: bool = False,
) -> list[dict]:
    query = func.lower(func.btrim(func.regexp_replace(SearchLog.query, r"\s+", " ", "g")))
    count = func.count()
    stmt = select(
        query.label("query"), count.label("count"),
        func.avg(SearchLog.results_count).label("avg_results"),
        func.count().filter(SearchLog.results_count == 0).label("no_results"),
        func.max(SearchLog.created_at).label("last_seen"),
    ).where(SearchLog.created_at >= datetime.now(UTC) - timedelta(days=days), query != "")
    if only_no_results:
        stmt = stmt.where(SearchLog.results_count == 0)
    rows = (await session.execute(stmt.group_by(query).order_by(count.desc(), query).limit(limit))).mappings()
    return [
        {**dict(row), "avg_results": round(float(row["avg_results"] or 0), 1)}
        for row in rows
    ]


def _paper_path(slug: str, course_id, exam_slug) -> str:
    return f"/exams/{exam_slug}/{slug}" if course_id is None and exam_slug else f"/papers/{slug}"


async def ranked_downloads(session: AsyncSession, days: int, limit: int = 15) -> list[dict]:
    """The most downloaded papers of the last `days` days: live events for the recent days, daily summaries for older ones."""
    reaches_archive, first_day = rollup.covers_archive(days)
    since = datetime.now(UTC) - timedelta(days=days)
    if reaches_archive:
        since = max(since, rollup.start_of(rollup.raw_cutoff()))
    downloads = func.count().filter(Event.type == "download_success")
    rows = (await session.execute(
        select(
            Paper.slug, Paper.title, Paper.course_id, Exam.slug.label("exam_slug"),
            downloads.label("downloads"),
            func.count().filter(Event.type == "resource_view").label("views"),
            func.count().filter(Event.type == "download_attempt").label("attempts"),
        )
        .join(Event, Event.paper_id == Paper.id)
        .outerjoin(Exam, Exam.id == Paper.exam_id)
        .where(Event.created_at >= since)
        .group_by(Paper.id, Exam.slug)
        .having(downloads > 0)
        .order_by(downloads.desc(), Paper.title, Paper.slug)
        .limit(300 if reaches_archive else limit)
    )).mappings()
    merged = {
        r["slug"]: {"slug": r["slug"], "title": r["title"], "downloads": r["downloads"], "views": r["views"],
                    "attempts": r["attempts"], "path": _paper_path(r["slug"], r["course_id"], r["exam_slug"])}
        for r in rows
    }
    if reaches_archive:
        archive = await rollup.read_archive(first_day, rollup.raw_cutoff())
        unknown = [slug for slug in archive.papers if slug not in merged]
        meta = {}
        if unknown:  # papers that only appear in the summaries: look up their title and address
            meta = {
                r["slug"]: r for r in (await session.execute(
                    select(Paper.slug, Paper.title, Paper.course_id, Exam.slug.label("exam_slug"))
                    .outerjoin(Exam, Exam.id == Paper.exam_id).where(Paper.slug.in_(unknown))
                )).mappings()
            }
        for slug, (d, v, a) in archive.papers.items():
            row = merged.get(slug)
            if row is None and slug in meta:
                m = meta[slug]
                row = merged[slug] = {"slug": slug, "title": m["title"], "downloads": 0, "views": 0, "attempts": 0,
                                      "path": _paper_path(slug, m["course_id"], m["exam_slug"])}
            if row is not None:
                row["downloads"] += d
                row["views"] += v
                row["attempts"] += a
    ranked = sorted(merged.values(), key=lambda r: (-r["downloads"], r["title"], r["slug"]))
    return ranked[:limit]
