"""Stage 11 and the periodic reports: daily digest, weekly report (docs/projectflow.md section 14)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    CrawlRun,
    Event,
    Paper,
    PaperStatus,
    Report,
    RunStatus,
    SearchLog,
    SeoPage,
    Source,
)


def _now() -> datetime:
    return datetime.now(UTC)


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


async def _top_queries(session: AsyncSession, since: datetime, limit: int, zero_only: bool = False) -> list[tuple[str, int]]:
    q = func.lower(SearchLog.query)
    stmt = select(q, func.count()).where(SearchLog.created_at >= since, SearchLog.query.is_not(None))
    if zero_only:
        stmt = stmt.where(SearchLog.results_count == 0)
    rows = (await session.execute(stmt.group_by(q).order_by(func.count().desc()).limit(limit))).all()
    return [(r[0], r[1]) for r in rows]


async def build_digest(session: AsyncSession, hours: int = 24) -> tuple[str, str]:
    since = _now() - timedelta(hours=hours)
    runs = (
        await session.execute(
            select(CrawlRun, Source.name).join(Source, CrawlRun.source_id == Source.id)
            .where(CrawlRun.created_at >= since).order_by(CrawlRun.created_at)
        )
    ).all()
    queue = (await session.execute(select(func.count()).where(Paper.status == PaperStatus.pending_review))).scalar_one()
    published = (await session.execute(select(func.count()).where(Paper.status == PaperStatus.published))).scalar_one()
    open_reports = (await session.execute(select(func.count()).where(Report.status == "open"))).scalar_one()
    top = await _top_queries(session, since, 5)
    gaps = await _top_queries(session, since, 5, zero_only=True)
    new = sum(r.new_count for r, _ in runs)
    changed = sum(r.changed_count for r, _ in runs)
    failed_runs = [(r, n) for r, n in runs if r.status == RunStatus.failed]
    nonfatal_fail = sum(r.failed_count for r, _ in runs)

    lines = [f"Daily digest (last {hours}h)", ""]
    lines.append(f"Papers: {new} new, {changed} changed, {nonfatal_fail} failed to process. Published total: {published}.")
    lines.append(f"Review queue: {queue}. Open reports: {open_reports}.")
    if runs:
        lines.append("")
        lines.append("Runs:")
        for r, name in runs:
            lines.append(
                f"  - {name}: {r.status.value} ({r.pages_crawled} found, {r.new_count} new, {r.changed_count} changed, "
                f"{r.removed_count} missing, {_fmt_bytes(int(r.bytes_stored or 0))} stored)"
                + (f" - {r.error}" if r.error else "")
            )
    else:
        lines.append("No crawl runs in this period.")
    if top:
        lines += ["", "Top searches: " + ", ".join(f"{q} ({n})" for q, n in top)]
    if gaps:
        lines += ["No-result searches: " + ", ".join(f"{q} ({n})" for q, n in gaps)]
    subject = f"Daily digest: {new} new, {changed} changed" + (f", {len(failed_runs)} FAILED" if failed_runs else "")
    return subject, "\n".join(lines)


async def build_weekly_report(session: AsyncSession) -> tuple[str, str]:
    since = _now() - timedelta(days=7)
    seo = (
        await session.execute(
            select(func.coalesce(func.sum(SeoPage.clicks), 0), func.coalesce(func.sum(SeoPage.impressions), 0),
                   func.count().filter(SeoPage.indexed.is_(True)), func.count())
        )
    ).one()
    sent = (Event.type == "download_success", Event.created_at >= since)
    downloads = (await session.execute(select(func.count()).where(*sent))).scalar_one()
    searches = (await session.execute(select(func.count()).where(SearchLog.created_at >= since))).scalar_one()
    top_papers = (
        await session.execute(
            select(Paper.title, func.count(Event.id)).join(Event, Event.paper_id == Paper.id)
            .where(*sent).group_by(Paper.id).order_by(func.count(Event.id).desc()).limit(5)
        )
    ).all()
    losing = (
        await session.execute(
            select(SeoPage.url, SeoPage.impressions, SeoPage.position)
            .where(SeoPage.impressions > 50, SeoPage.position > 10).order_by(SeoPage.impressions.desc()).limit(5)
        )
    ).all()
    gaps = await _top_queries(session, since, 10, zero_only=True)

    lines = ["Weekly report", ""]
    lines.append(f"Search Console (28d): {int(seo[0])} clicks, {int(seo[1])} impressions; {seo[2]}/{seo[3]} tracked pages indexed.")
    lines.append(f"This week: {searches} searches, {downloads} downloads.")
    if top_papers:
        lines += ["", "Top downloads:"] + [f"  - {t} ({n})" for t, n in top_papers]
    if losing:
        lines += ["", "High impressions but position > 10 (improve these):"] + [
            f"  - {u} ({i} impr., pos {float(p):.1f})" for u, i, p in losing
        ]
    if gaps:
        lines += ["", "Content gaps (searches with zero results):"] + [f"  - {q} ({n})" for q, n in gaps]
    return "Weekly report", "\n".join(lines)
