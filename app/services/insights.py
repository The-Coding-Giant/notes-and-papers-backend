"""Rank site activity using server-recorded downloads and completed search requests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Event, Exam, Paper, SearchLog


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


async def ranked_downloads(session: AsyncSession, days: int, limit: int = 15) -> list[dict]:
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
        .where(Event.created_at >= datetime.now(UTC) - timedelta(days=days))
        .group_by(Paper.id, Exam.slug)
        .having(downloads > 0)
        .order_by(downloads.desc(), Paper.title, Paper.slug)
        .limit(limit)
    )).mappings()
    return [
        {
            "slug": row["slug"], "title": row["title"], "downloads": row["downloads"],
            "views": row["views"], "attempts": row["attempts"],
            "path": f"/exams/{row['exam_slug']}/{row['slug']}"
            if row["course_id"] is None and row["exam_slug"] else f"/papers/{row['slug']}",
        }
        for row in rows
    ]
