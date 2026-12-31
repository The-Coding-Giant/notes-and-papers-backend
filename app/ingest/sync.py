"""The daily job: look at the three source sites, load what is new, brand and store the new PDFs, refresh the website.

    python -m app.cli sync                  # what the daily cron runs
    python -m app.cli sync --brand-limit 0  # crawl and import only

Steps (each one is safe to repeat; a failed step is reported and the next site still runs):
 1. Scrape the listing pages of every site again (a few dozen requests per site, never the PDFs).
 2. Guard: if a site suddenly lists far fewer papers than we already have (layout change, outage), its import is skipped and an
    alert is sent, so a broken page can never wipe the catalogue.
 3. Import: new papers are added, changed ones updated. Papers that disappeared from the site are only FLAGGED
    (missing_from_source), never deleted.
 4. SEO metadata is written for new papers.
 5. Brand and store up to --brand-limit not-yet-branded PDFs (watermark removal, covers, footer, R2, backups).
 6. The website is told what changed (page cache refresh) and search engines are pinged for the new pages (IndexNow).
A history row (jobs.type = 'daily_sync') is written either way, so Admin -> System status shows when it last ran.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.db.models import Job, RunStatus
from app.db.session import get_session_factory
from app.ingest.branding import BrandOptions, brand_papers
from app.ingest.failures import MAX_ATTEMPTS, is_dead_source, is_temporary
from app.ingest.importer import import_site
from app.ingest.new_bucket import least_filled_bucket, sync_new_bucket
from app.scrape.output import read_site
from app.scrape.runner import scrape_site
from app.services import notify
from app.services.revalidate import indexnow, revalidate

log = logging.getLogger(__name__)
JOB_TYPE = "daily_sync"
MIN_KEEP_RATIO = 0.8  # a site that lists less than 80% of what we have is treated as broken, not as "everything was removed"


async def _known_count(session: AsyncSession, site: str) -> int:
    return (
        await session.execute(
            text("select count(*) from papers p join sources s on s.id = p.source_id where s.adapter = :a and p.missing_from_source = false"),
            {"a": site},
        )
    ).scalar_one()


async def _flag_missing(session: AsyncSession, site: str) -> int:
    """Flag papers that are no longer listed on the site; clear the flag on ones that came back."""
    _, resources = read_site(site)
    urls = [r["page_url"] or r["pdf_url"] for r in resources]
    res = await session.execute(
        text(
            """with seen as (select unnest(cast(:urls as text[])) as u)
               update papers p set missing_from_source = (p.source_url not in (select u from seen))
               from sources s
               where s.id = p.source_id and s.adapter = :a
                 and p.missing_from_source is distinct from (p.source_url not in (select u from seen))"""
        ),
        {"urls": urls, "a": site},
    )
    await session.commit()
    return res.rowcount or 0

BRAND_BUDGET_SECONDS = 18 * 60

# Default sites in daily sync: pyqonline is blocked from 'all' and cron until explicitly started from admin
DEFAULT_SYNC_SITES = ['rajasthanboard', 'uoronline', 'rtuonline']  # a nightly run must finish; unfinished papers are picked up the next night


async def run_sync(
    *,
    sites: list[str] | None = None,
    brand_limit: int = 150,
    refresh: bool = True,
    progress=print,
    factory: async_sessionmaker[AsyncSession] | None = None,
    job_id: uuid.UUID | None = None,
) -> dict:
    s = get_settings()
    factory = factory or get_session_factory()
    if not sites or sites == ['all'] or 'all' in sites:
        sites = list(DEFAULT_SYNC_SITES)
    started = datetime.now(UTC)
    t0 = time.monotonic()
    summary: dict = {"started_at": started.isoformat(timespec="seconds"), "sites": {}, "problems": []}

    async with factory() as session:
        if job_id is not None:
            job = await session.get(Job, job_id)
            if job:
                job.status = RunStatus.running
                job.locked_at, job.attempts = started, (job.attempts or 0) + 1
                await session.commit()
        if job_id is None:
            # Check for any pending queued daily_sync job created recently (e.g. from GitHub dispatch or admin UI)
            cutoff = started - timedelta(hours=2)
            pending = (
                await session.execute(
                    select(Job)
                    .where(
                        Job.type == JOB_TYPE,
                        Job.status == RunStatus.queued,
                        Job.created_at >= cutoff,
                    )
                    .order_by(Job.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if pending:
                job_id = pending.id
                pending.status = RunStatus.running
                pending.locked_at, pending.attempts = started, (pending.attempts or 0) + 1
                await session.commit()
            else:
                job = Job(type=JOB_TYPE, payload={"sites": sites, "brand_limit": brand_limit}, status=RunStatus.running)
                job.locked_at, job.attempts = started, 1
                session.add(job)
                await session.commit()
                job_id = job.id

    for site in sites:
        info: dict = {}
        summary["sites"][site] = info
        try:
            progress(f"[{site}] scraping listing pages")
            _, scraped = await asyncio.to_thread(scrape_site, site, refresh=refresh)
            info["scraped"] = scraped["resources"]
            async with factory() as session:
                known = await _known_count(session, site)
            if known and scraped["resources"] < known * MIN_KEEP_RATIO:
                msg = f"{site}: only {scraped['resources']} papers listed, we have {known}. Import skipped (site layout changed or site down?)"
                info["skipped"] = msg
                summary["problems"].append(msg)
                progress(f"[{site}] {msg}")
                continue
            async with factory() as session:
                info["imported"] = await import_site(session, site)
            async with factory() as session:
                info["flagged_missing_changes"] = await _flag_missing(session, site)
            progress(f"[{site}] imported: {info['imported']}")
        except Exception as e:  # noqa: BLE001 - one site failing must not stop the others
            log.exception("sync of %s failed", site)
            info["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            summary["problems"].append(f"{site}: {info['error']}")

    if brand_limit > 0:
        try:
            progress(f"branding up to {brand_limit} new PDFs")
            b = await brand_papers(BrandOptions(limit=brand_limit, max_seconds=BRAND_BUDGET_SECONDS), progress=progress, factory=factory)
            summary["branding"] = {k: b[k] for k in ("total", "branded", "failed", "seconds") if k in b}
            # New papers are kept in whichever extra bucket (2 or 3) holds the fewest papers (served first).
            # Done here so every paper branded today lands there.
            new_slugs = b.get("branded_slugs") or []
            if new_slugs and (s.third_storage_configured or s.new_storage_configured):
                try:
                    async with factory() as session:
                        target = await least_filled_bucket(session)
                        r3 = await sync_new_bucket(
                            session, top=len(new_slugs), apply=True, bucket=target, slugs=new_slugs, log=progress,
                        )
                    summary["branding"]["extra_bucket"] = {"bucket": target, **{k: r3.get(k) for k in ("selected", "uploaded", "already", "failed")}}
                    if r3.get("failed"):
                        summary["problems"].append(f"{target} bucket: {r3['failed']} of {len(new_slugs)} new files not copied (retry: new-bucket-sync --bucket {target} --only-new)")
                except Exception as e:  # noqa: BLE001
                    log.exception("extra bucket copy failed")
                    summary["problems"].append(f"extra bucket: {type(e).__name__}: {str(e)[:200]}")
            failures = b.get("failures", [])
            # Three kinds of failure (see failures.py):
            #   dead source: the file is gone or corrupt. Flagged for review, never retried, not a problem to alert on.
            #   temporary: a bad moment (deadlock, timeout, source busy). Retried tonight and on later nights, so only
            #     counted here, not alerted on (it alerts only once a paper has used up all its attempts, see below).
            #   other: a genuine fault. Reported as a problem.
            dead = [f for f in failures if is_dead_source(f.get("error", ""))]
            alive = [f for f in failures if not is_dead_source(f.get("error", ""))]
            temporary = [f for f in alive if is_temporary(f.get("error", ""))]
            real = [f for f in alive if not is_temporary(f.get("error", ""))]
            summary["branding"]["dead_source_links"] = len(dead)
            summary["branding"]["will_retry"] = len(temporary)
            summary["branding"]["failures"] = (real + temporary)[:10]
            if real:
                summary["problems"].append(
                    f"branding: {len(real)} of {b['total']} failed ({real[0].get('error', '')[:120]})"
                )
            async with factory() as session:
                gave_up = (
                    await session.execute(
                        text(
                            "select count(*) from papers where status = 'published' and file_id is null and not missing_from_source "
                            "and brand_info ? 'error' and coalesce((brand_info->>'attempts')::int, 0) >= :n"
                        ),
                        {"n": MAX_ATTEMPTS},
                    )
                ).scalar_one()
            summary["branding"]["given_up_after_retries"] = gave_up
            if gave_up:
                summary["problems"].append(f"branding: {gave_up} paper(s) still fail after {MAX_ATTEMPTS} tries and need a look")
        except Exception as e:  # noqa: BLE001
            log.exception("branding step failed")
            summary["problems"].append(f"branding: {type(e).__name__}: {str(e)[:200]}")

    # Tell the website and the search engines.
    async with factory() as session:
        new_rows = (
            await session.execute(
                text("select slug, course_id is null and exam_id is not null as is_exam, (select slug from exams e where e.id = papers.exam_id) as exam_slug "
                     "from papers where created_at >= :t and status = 'published' limit 10000"),
                {"t": started},
            )
        ).all()
    summary["new_papers"] = len(new_rows)
    paths = [f"/exams/{r.exam_slug}/{r.slug}" if r.is_exam and r.exam_slug else f"/papers/{r.slug}" for r in new_rows]
    summary["website_refreshed"] = await revalidate(["catalog", "home"], ["/", "/exams", "/universities"])
    if paths and s.indexnow_key:
        summary["indexnow"] = await indexnow(paths)

    summary["seconds"] = round(time.monotonic() - t0, 1)
    status = RunStatus.succeeded if not summary["problems"] else RunStatus.partial
    async with factory() as session:
        if job_id:
            job = await session.get(Job, job_id)
            if job:
                job.status = status
                job.payload = {**(job.payload or {}), "result": summary}
                job.last_error = "; ".join(summary["problems"])[:500] or None
        # Cancel any other stale queued daily_sync jobs so they don't block the UI
        stale_queued = (
            await session.execute(
                select(Job).where(
                    Job.type == JOB_TYPE,
                    Job.status == RunStatus.queued,
                    Job.id != job_id,
                )
            )
        ).scalars().all()
        for sq in stale_queued:
            sq.status = RunStatus.failed
            sq.last_error = "Superseded by completed sync run"
        await session.commit()
    if summary["problems"]:
        await notify.alert("Daily sync finished with problems", "\n".join(summary["problems"]))
    progress(f"done in {summary['seconds']}s, {summary['new_papers']} new papers, {len(summary['problems'])} problem(s)")
    return summary
