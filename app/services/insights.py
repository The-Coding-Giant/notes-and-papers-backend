"""Rank completed search requests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import SearchLog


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
