"""Analytics events (public ingest) and admin operations: analytics dashboard data, scrape + import jobs."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import CurrentUser, get_optional_user, require_admin
from app.core.errors import ApiError
from app.core.ratelimit import rate_limit
from app.db.models import Event, Job, RunStatus
from app.db.session import get_session, get_session_factory
from app.services import rollup
from app.services.insights import ranked_searches
from app.services.revalidate import revalidate

log = logging.getLogger(__name__)
public = APIRouter()
admin = APIRouter(dependencies=[Depends(require_admin)])

EventType = Literal[
    "page_view", "search", "result_click", "resource_view", "login", "signup",
    "download", "download_attempt", "download_click", "download_success", "login_required",
]


class EventIn(BaseModel):
    type: EventType
    path: str | None = Field(default=None, max_length=300)
    paper_slug: str | None = Field(default=None, max_length=300)
    query: str | None = Field(default=None, max_length=200)
    session_id: str | None = Field(default=None, max_length=64)
    meta: dict | None = None


async def record(session: AsyncSession, type_: str, *, path: str | None = None, paper_id=None, user_id=None,
                 query: str | None = None, session_id: str | None = None, meta: dict | None = None) -> None:
    session.add(Event(type=type_, path=path, paper_id=paper_id, user_id=user_id, query=query, session_id=session_id, meta=meta))


# Analytics events are buffered in memory and written in one batch every few seconds. Writing each one inside its own request
# held a database connection per page view; a burst of visitors or crawlers used up the small pool (5 + 5 connections) and
# every other API call then waited and failed ("QueuePool limit ... reached"). Losing a few events on a restart is acceptable.
_EVENT_QUEUE: asyncio.Queue[tuple[EventIn, object]] = asyncio.Queue(maxsize=5000)
_flusher: asyncio.Task | None = None
FLUSH_EVERY_SECONDS = 5
FLUSH_BATCH = 500


async def _flush_events() -> None:
    items: list[tuple[EventIn, object]] = []
    while len(items) < FLUSH_BATCH and not _EVENT_QUEUE.empty():
        items.append(_EVENT_QUEUE.get_nowait())
    if not items:
        return
    slugs = list({body.paper_slug for body, _ in items if body.paper_slug})
    async with get_session_factory()() as session:
        ids: dict[str, object] = {}
        if slugs:
            rows = await session.execute(text("select slug, id from papers where slug = any(:slugs)"), {"slugs": slugs})
            ids = {r.slug: r.id for r in rows}
        for body, user_id in items:
            await record(session, body.type, path=body.path, paper_id=ids.get(body.paper_slug) if body.paper_slug else None,
                         user_id=user_id, query=body.query, session_id=body.session_id, meta=body.meta)
        await session.commit()


async def _flush_loop() -> None:
    while True:
        await asyncio.sleep(FLUSH_EVERY_SECONDS)
        try:
            while not _EVENT_QUEUE.empty():
                await _flush_events()
        except Exception:  # never let analytics take the API down
            log.exception("could not save analytics events")


class EventBatchIn(BaseModel):
    events: list[EventIn] = Field(max_length=50)


@public.post("/events/batch", status_code=204, dependencies=[Depends(rate_limit("events_batch", 60, 60))])
async def ingest_event_batch(body: EventBatchIn, user: CurrentUser | None = Depends(get_optional_user)):
    """Several analytics events in one request (the browser sends them together every few seconds)."""
    global _flusher
    if _flusher is None or _flusher.done():
        _flusher = asyncio.create_task(_flush_loop())
    for event in body.events:
        # Older browser tabs may still send download events alongside regular page views.
        if rollup.is_download_activity(event.type, event.path):
            continue
        try:
            _EVENT_QUEUE.put_nowait((event, user.id if user else None))
        except asyncio.QueueFull:
            break


@public.post("/events", status_code=204, dependencies=[Depends(rate_limit("events", 120, 60))])
async def ingest_event(body: EventIn, user: CurrentUser | None = Depends(get_optional_user)):
    if rollup.is_download_activity(body.type, body.path):
        return
    global _flusher
    if _flusher is None or _flusher.done():
        _flusher = asyncio.create_task(_flush_loop())
    try:
        _EVENT_QUEUE.put_nowait((body, user.id if user else None))
    except asyncio.QueueFull:
        pass  # shedding load: dropping an analytics event is better than slowing the site


# ---------------------------------------------------------------------------------------- analytics

@admin.get("/analytics")
async def analytics(days: int = Query(default=30, ge=1, le=180), session: AsyncSession = Depends(get_session)):
    """Live numbers from the events table for the recent days; days older than that come from the daily summaries stored in
    the new Backblaze bucket (see app/services/rollup.py)."""
    since = datetime.now(UTC) - timedelta(days=days)
    reaches_archive, first_day = rollup.covers_archive(days)
    if reaches_archive:  # the detail of older days is gone: query only what is still in the table
        since = max(since, rollup.start_of(rollup.raw_cutoff()))

    async def rows(sql: str, **params):
        return [dict(r._mapping) for r in (await session.execute(text(sql), {"since": since, **params})).all()]

    totals = {r["type"]: r["n"] for r in await rows("select type, count(*) as n from events where created_at >= :since group by 1")}
    daily = await rows(
        """select to_char(date_trunc('day', created_at), 'YYYY-MM-DD') as day, type, count(*) as n from events
           where created_at >= :since group by 1, 2 order by 1"""
    )
    # SearchLog records completed first-page searches, excluding autocomplete and pagination.
    totals["search"] = (await session.execute(
        text("select count(*) from search_logs where created_at >= :since"), {"since": since},
    )).scalar_one()
    daily = [row for row in daily if row["type"] != "search"]
    daily += await rows(
        """select to_char(date_trunc('day', created_at), 'YYYY-MM-DD') as day, 'search' as type, count(*) as n
           from search_logs where created_at >= :since group by 1 order by 1"""
    )
    hourly: list[dict] = []
    if days <= 2:  # a one-day review is hourly (India time), so a burst of visitors shows up
        hour = "to_char(date_trunc('hour', created_at at time zone 'Asia/Kolkata'), 'YYYY-MM-DD HH24:00')"
        hourly = await rows(
            f"select {hour} as hour, type, count(*) as n from events where created_at >= :since and type <> 'search' group by 1, 2 order by 1"
        )
        hourly += await rows(
            f"select {hour} as hour, 'search' as type, count(*) as n from search_logs where created_at >= :since group by 1 order by 1"
        )
    top_pages = await rows(
        """select path, count(*) as n from events where type = 'page_view' and created_at >= :since and path is not null
           group by 1 order by n desc limit 15"""
    )
    # Where visits start: the browser records the source (referrer site or utm_source) on a visit's first page view.
    top_sources = await rows(
        """select meta->>'src' as src, count(*) as n from events
           where type = 'page_view' and created_at >= :since and meta->>'src' is not null
           group by 1 order by n desc limit 15"""
    )
    top_searches = [{**row, "n": row["count"]} for row in await ranked_searches(session, days)]
    sessions = (await session.execute(text("select count(distinct session_id) from events where created_at >= :since"), {"since": since})).scalar_one()
    archive_info = None
    if reaches_archive:
        arc = await rollup.read_archive(first_day, rollup.raw_cutoff())
        archive_info = arc.info()
        for kind, n in arc.totals.items():
            totals[kind] = totals.get(kind, 0) + n
        sessions += arc.sessions
        daily += [{"day": r["day"], "type": r["type"], "n": r["n"]} for r in arc.daily]
        top_pages = [{"path": p, "n": n} for p, n in (Counter({r["path"]: r["n"] for r in top_pages}) + arc.pages).most_common(15)]
        top_sources = [{"src": k, "n": n} for k, n in (Counter({r["src"]: r["n"] for r in top_sources}) + arc.sources).most_common(15)]
    totals = {kind: n for kind, n in totals.items() if not rollup.is_download_activity(kind)}
    daily = [r for r in daily if not rollup.is_download_activity(r["type"])]
    hourly = [r for r in hourly if not rollup.is_download_activity(r["type"])]
    top_pages = [r for r in top_pages if not rollup.is_download_activity("page_view", r["path"])]
    return {"days": days, "totals": totals, "sessions": sessions, "daily": daily, "hourly": hourly, "top_pages": top_pages, "top_sources": top_sources,
            "top_searches": top_searches, "top_papers": [], "funnel": [], "archive": archive_info}


# ---------------------------------------------------------------------------------------- scrape + import jobs

JOB_TYPE = "scrape_import"
BRAND_JOB = "brand_papers"


async def _reap_stale_jobs(session: AsyncSession) -> None:
    """Automatically fail jobs stuck in queued for >20m or running for >3h."""
    now = datetime.now(UTC)
    cutoff_queued = now - timedelta(minutes=20)
    cutoff_running = now - timedelta(hours=3)
    stale = (
        await session.execute(
            select(Job).where(
                Job.type.in_([JOB_TYPE, BRAND_JOB, "daily_sync"]),
                (
                    (Job.status == RunStatus.queued) & (Job.created_at < cutoff_queued)
                ) | (
                    (Job.status == RunStatus.running) & (Job.created_at < cutoff_running)
                ),
            )
        )
    ).scalars().all()
    if stale:
        for j in stale:
            j.status = RunStatus.failed
            j.last_error = "Job timed out or superseded"
        await session.commit()


class ImportIn(BaseModel):
    site: Literal["uoronline", "rtuonline", "pyqonline", "rajasthanboard", "all"] = "all"
    refresh: bool = False


async def _run_job(job_id: uuid.UUID, site: str, refresh: bool) -> None:
    from app.ingest.importer import import_site
    from app.scrape.runner import SITES, scrape_site

    factory = get_session_factory()
    sites = list(SITES) if site == "all" else [site]
    result: dict[str, dict] = {}
    try:
        async with factory() as s:
            job = await s.get(Job, job_id)
            job.status, job.locked_at, job.attempts = RunStatus.running, datetime.now(UTC), 1
            await s.commit()
        for name in sites:
            _, summary = await asyncio.to_thread(scrape_site, name, refresh=refresh)
            async with factory() as s:
                imported = await import_site(s, name)
            result[name] = {"scraped": summary, "imported": imported}
        status, err = RunStatus.succeeded, None
        await revalidate(["catalog", "home"], ["/", "/exams", "/universities"])
    except Exception as e:  # noqa: BLE001 - the job row is the error channel
        log.exception("scrape_import job failed")
        status, err = RunStatus.failed, str(e)[:500]
    async with factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.last_error = status, err
        job.payload = {**job.payload, "result": result}
        await s.commit()


@admin.post("/imports", status_code=202)
async def start_import(body: ImportIn, background: BackgroundTasks, session: AsyncSession = Depends(get_session),
                       user: CurrentUser = Depends(require_admin)):
    await _reap_stale_jobs(session)
    running = (await session.execute(
        select(func.count()).select_from(Job).where(Job.type.in_([JOB_TYPE, BRAND_JOB, "daily_sync"]), Job.status.in_([RunStatus.queued, RunStatus.running]))
    )).scalar_one()
    if running:
        raise ApiError(409, "An import is already running")
    job = Job(type=JOB_TYPE, payload={"site": body.site, "refresh": body.refresh}, created_by=user.id)
    session.add(job)
    await session.commit()
    background.add_task(_run_job, job.id, body.site, body.refresh)
    return {"id": str(job.id), "status": "queued"}


@admin.get("/imports")
async def list_imports(session: AsyncSession = Depends(get_session)):
    jobs = (await session.execute(select(Job).where(Job.type == JOB_TYPE).order_by(Job.created_at.desc()).limit(20))).scalars().all()
    counts = {
        r[0]: r[1]
        for r in (await session.execute(text(
            "select coalesce(s.adapter,'other'), count(*) from papers p left join sources s on s.id = p.source_id group by 1"
        ))).all()
    }
    return {
        "papers_by_source": counts,
        "jobs": [
            {"id": str(j.id), "status": j.status.value, "payload": j.payload, "error": j.last_error,
             "created_at": j.created_at.isoformat(), "started_at": j.locked_at.isoformat() if j.locked_at else None}
            for j in jobs
        ],
    }


# ---------------------------------------------------------------------------------------- PDF branding jobs

BRAND_JOB = "brand_papers"


class BrandIn(BaseModel):
    site: Literal["uoronline", "rtuonline", "pyqonline", "rajasthanboard"] | None = None
    limit: int | None = Field(default=200, ge=1, le=20000)
    force: bool = False


async def _run_brand_job(job_id: uuid.UUID, body: dict) -> None:
    from app.ingest.branding import BrandOptions, brand_papers

    factory = get_session_factory()
    async with factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.locked_at, job.attempts = RunStatus.running, datetime.now(UTC), 1
        await s.commit()
    try:
        # Cap limit to 100 and enforce 2 workers on server background jobs to avoid Render 512MB RAM OOM
        limit = min(body.get("limit") or 50, 100)
        summary = await brand_papers(BrandOptions(site=body.get("site"), limit=limit, workers=2, force=body.get("force", False)), progress=lambda _m: None)
        status, err = (RunStatus.succeeded if not summary["failed"] else RunStatus.partial), None
        await revalidate(["catalog", "home"], ["/", "/exams", "/universities"])
    except Exception as e:  # noqa: BLE001
        log.exception("brand_papers job failed")
        summary, status, err = {}, RunStatus.failed, str(e)[:500]
    async with factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.last_error = status, err
        job.payload = {**job.payload, "result": {k: v for k, v in summary.items() if k not in ("failures", "no_watermark_found", "with_warnings")} | {"failures": summary.get("failures", [])[:20]}}
        await s.commit()


@admin.get("/branding")
async def branding_status(session: AsyncSession = Depends(get_session)):
    counts = (await session.execute(text(
        """select count(*) filter (where status = 'published') as total,
                  count(*) filter (where branded_at is not null) as branded,
                  count(*) filter (where branded_at is null and brand_info ? 'error') as failed
           from papers"""
    ))).one()
    jobs = (await session.execute(select(Job).where(Job.type == BRAND_JOB).order_by(Job.created_at.desc()).limit(10))).scalars().all()
    return {
        "total": counts.total, "branded": counts.branded, "failed": counts.failed,
        "pending": max(0, counts.total - counts.branded - counts.failed),
        "jobs": [
            {"id": str(j.id), "status": j.status.value, "payload": j.payload, "error": j.last_error, "created_at": j.created_at.isoformat()}
            for j in jobs
        ],
    }


@admin.post("/branding", status_code=202)
async def start_branding(body: BrandIn, background: BackgroundTasks, session: AsyncSession = Depends(get_session),
                         user: CurrentUser = Depends(require_admin)):
    await _reap_stale_jobs(session)
    running = (await session.execute(
        select(func.count()).select_from(Job).where(Job.type.in_([JOB_TYPE, BRAND_JOB, "daily_sync"]), Job.status.in_([RunStatus.queued, RunStatus.running]))
    )).scalar_one()
    if running:
        raise ApiError(409, "An import or branding job is already running")
    job = Job(type=BRAND_JOB, payload=body.model_dump(), created_by=user.id)
    session.add(job)
    await session.commit()
    background.add_task(_run_brand_job, job.id, body.model_dump())
    return {"id": str(job.id), "status": "queued"}


# ---------------------------------------------------------------------------------------- system status (admin)

def _check(group: str, label: str, status: str, detail: str = "", fix: str = "") -> dict:
    return {"group": group, "label": label, "status": status, "detail": detail, "fix": fix}


@admin.get("/system")
async def system_status(session: AsyncSession = Depends(get_session)):
    """What is configured and what is missing. Booleans and short messages only: no secret value is ever returned."""
    from pathlib import Path

    from app.core.config import ROOT, get_settings
    from app.services import backups
    from app.services.storage import get_storage

    s = get_settings()
    out: list[dict] = []
    prod = s.is_production

    # database
    try:
        rev = (await session.execute(text("select version_num from alembic_version"))).scalar()
        papers = (await session.execute(text("select count(*) from papers"))).scalar_one()
        admins = (await session.execute(text("select count(*) from profiles where role = 'admin'"))).scalar_one()
        out.append(_check("Database", "Connection", "ok", f"connected, schema {rev}, {papers} papers"))
        out.append(_check("Database", "Admin accounts", "ok" if admins else "fail", f"{admins} admin(s)",
                          "" if admins else "python -m app.cli create-admin EMAIL PASSWORD"))
        out.append(_check("Database", "Pooled connection", "ok" if s.uses_pooler else "info",
                          "using a pooler" if s.uses_pooler else "direct connection (fine for one API instance)"))
    except Exception as e:  # noqa: BLE001
        out.append(_check("Database", "Connection", "fail", f"{type(e).__name__}: {str(e)[:120]}", "Check DATABASE_URL and run: alembic upgrade head"))

    # security
    errors, warnings = s.production_problems()
    jwt_ok = len(s.jwt_secret) >= 32
    out.append(_check("Security", "JWT secret", "ok" if jwt_ok else "fail", "set, 32+ characters" if jwt_ok else "missing or too short",
                      "" if jwt_ok else "Set JWT_SECRET (python -c \"import secrets; print(secrets.token_urlsafe(48))\")"))
    out.append(_check("Security", "Environment", "ok" if prod else "warn", s.environment, "" if prod else "Set ENVIRONMENT=production on the live server"))
    out.append(_check("Security", "Developer login", "fail" if s.dev_auth else "ok", "ON" if s.dev_auth else "off", "Set DEV_AUTH=false" if s.dev_auth else ""))
    out.append(_check("Security", "Rate limits", "ok" if s.rate_limits_enabled else "fail", "on" if s.rate_limits_enabled else "OFF",
                      "" if s.rate_limits_enabled else "Set RATE_LIMITS_ENABLED=true"))
    out.append(_check("Security", "Trust proxy headers", "ok" if s.trust_proxy else "warn", "on" if s.trust_proxy else "off",
                      "" if s.trust_proxy else "Set TRUST_PROXY=true behind Render / Cloudflare"))
    out.append(_check("Security", "Interactive API docs", "ok" if prod else "info", "hidden in production" if prod else "visible (development)"))

    # website link
    https = s.site_url.startswith("https://")
    out.append(_check("Website", "Site URL", "ok" if https else "warn", s.site_url, "" if https else "Set NEXT_PUBLIC_SITE_URL to the live https:// address"))
    out.append(_check("Website", "Revalidate secret", "ok" if s.revalidate_secret else "warn", "set" if s.revalidate_secret else "not set",
                      "" if s.revalidate_secret else "Set REVALIDATE_SECRET (same value as the website's secret)"))
    out.append(_check("Website", "IndexNow key", "ok" if s.indexnow_key else "info", "set" if s.indexnow_key else "not set (optional)"))
    out.append(_check("Website", "Internal API token", "ok" if s.internal_api_token else "info", "set" if s.internal_api_token else "not set (internal endpoints stay closed)"))

    # storage and backups
    kind = get_storage().kind
    out.append(_check("Files", "Storage", "ok" if kind == "b2" else ("fail" if prod else "warn"), "Backblaze B2" if kind == "b2" else "local disk (.storage)",
                      "" if kind == "b2" else "Set BACKBLAZE_KEY_ID and BACKBLAZE_APPLICATION_KEY (and BACKBLAZE_BUCKET, BACKBLAZE_ENDPOINT if the key is not limited to one bucket)"))
    out.append(_check("Files", "Stored files enabled", "ok" if s.store_files else "warn", "STORE_FILES=true" if s.store_files else "STORE_FILES=false (link-only)"))
    out.append(_check("Files", "Download link lifetime", "info", f"{s.download_url_ttl_seconds} seconds"))
    tg = backups.telegram_enabled(s)
    out.append(_check("Files", "Telegram backup", "ok" if tg else "warn", "configured" if tg else "not configured",
                      "" if tg else "Set TELEGRAM_BOT_TOKEN and TELEGRAM_BACKUP_CHANNEL_ID"))

    # branding
    def cover(p: str) -> dict:
        path = Path(p) if Path(p).is_absolute() else ROOT / p
        return {"exists": path.exists(), "kb": round(path.stat().st_size / 1024) if path.exists() else 0}

    front, back = cover(s.cover_front_path), cover(s.cover_back_path)
    covers_ok = front["exists"] and back["exists"]
    out.append(_check("PDF branding", "Cover pages", "ok" if covers_ok else "fail",
                      f"front {front['kb']} KB, back {back['kb']} KB" if covers_ok else "cover file missing",
                      "" if covers_ok else "Check COVER_FRONT_PATH / COVER_BACK_PATH (the files must be inside the deployed image)"))
    link_ok = s.brand_link_url.startswith("https://")
    out.append(_check("PDF branding", "Footer link", "ok" if link_ok else ("fail" if not s.brand_link_url else "warn"), s.brand_link_url or "not set",
                      "" if link_ok else "Set BRAND_LINK_URL to the live https:// domain before the full run"))
    out.append(_check("PDF branding", "Footer text", "info", s.brand_footer_text))
    out.append(_check("PDF branding", "Size limit", "info", f"{s.max_pdf_mb} MB per file"))

    # integrations
    gh = bool(s.github_token_dispatch and s.github_repo)
    out.append(_check("Integrations", "Email alerts (Resend)", "ok" if s.resend_api_key else "info", "configured" if s.resend_api_key else "not set (optional)"))
    out.append(_check("Integrations", "GitHub dispatch (Run now)", "ok" if gh else "info", "configured" if gh else "not set (optional)"))
    sc_ready = bool(s.google_sc_credentials_json and s.google_sc_site_url)
    out.append(_check("Integrations", "Search Console", "ok" if sc_ready else "warn",
                      "credentials and property configured" if sc_ready else "not connected: Google indexing/performance cannot be checked",
                      "" if sc_ready else "Set GOOGLE_SC_CREDENTIALS_JSON and GOOGLE_SC_SITE_URL on this backend and in GitHub Actions secrets; grant the service account property access"))

    # daily sync + search metadata
    last = (await session.execute(select(Job).where(Job.type == "daily_sync", Job.status.in_([RunStatus.succeeded, RunStatus.partial, RunStatus.failed])).order_by(Job.created_at.desc()).limit(1))).scalar_one_or_none()
    if last is None:
        out.append(_check("Daily sync", "Last run", "warn", "never ran", "Schedule .github/workflows/daily-sync.yml, or press Run daily sync on Admin -> Data imports"))
    else:
        age_h = (datetime.now(UTC) - last.created_at).total_seconds() / 3600
        res = (last.payload or {}).get("result") or {}
        ok = last.status == RunStatus.succeeded and age_h < 36
        out.append(_check("Daily sync", "Last run", "ok" if ok else ("fail" if last.status == RunStatus.failed or age_h > 72 else "warn"),
                          f"{last.status.value}, {age_h:.0f} h ago, {res.get('new_papers', 0)} new papers" + (f", problems: {last.last_error}" if last.last_error else ""),
                          "" if ok else "Check the workflow run log, then press Run daily sync"))
    seo = (await session.execute(text(
        "select count(*) filter (where meta_title is null or meta_description is null) as missing, count(*) as total from papers where status='published'"
    ))).one()
    out.append(_check("Search engines", "Titles and descriptions", "ok" if not seo.missing else "warn",
                      f"{seo.total - seo.missing} of {seo.total} papers have stored metadata",
                      "" if not seo.missing else "python -m app.cli seo-meta"))

    counts = (await session.execute(text(
        "select count(*) filter (where status='published') as total, count(*) filter (where branded_at is not null) as branded from papers"
    ))).one()
    return {
        "environment": s.environment, "production": prod, "production_errors": errors, "production_warnings": warnings,
        "checks": out,
        "summary": {"fail": sum(c["status"] == "fail" for c in out), "warn": sum(c["status"] == "warn" for c in out), "ok": sum(c["status"] == "ok" for c in out)},
        "papers": {"published": counts.total, "branded": counts.branded},
    }


@admin.post("/system/test/{what}")
async def system_test(what: Literal["storage", "telegram", "drive", "revalidate"]):
    """Run one real round trip so a typo in a key shows up now and not on the first paper."""
    import httpx

    from app.core.config import get_settings
    from app.services import backups
    from app.services.storage import get_storage

    s = get_settings()
    try:
        if what == "storage":
            storage = get_storage()
            key = f"healthcheck/{uuid.uuid4()}.txt"
            data = b"notes-and-papers storage check"
            await asyncio.to_thread(storage.put, key, data, "text/plain")
            back = await asyncio.to_thread(storage.get, key)
            size = await asyncio.to_thread(storage.head, key)
            await asyncio.to_thread(storage.delete, key)
            if back != data or size != len(data):
                raise RuntimeError("what was read back is not what was written")
            return {"ok": True, "detail": f"{storage.kind}: wrote, read and deleted a test file"}
        if what == "telegram":
            if not backups.telegram_enabled(s):
                raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_BACKUP_CHANNEL_ID are not set")
            r = await asyncio.to_thread(
                lambda: httpx.post(f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
                                   json={"chat_id": s.telegram_backup_channel_id, "text": "Notes & Papers: backup channel test"}, timeout=30)
            )
            body = r.json()
            if not body.get("ok"):
                raise RuntimeError(f"Telegram says: {body.get('description', r.status_code)}")
            return {"ok": True, "detail": "test message sent to the backup channel"}
        if what == "drive":
            if not backups.drive_enabled(s):
                raise RuntimeError("GOOGLE_DRIVE_CREDENTIALS_JSON / GOOGLE_DRIVE_FOLDER_ID are not set")

            def probe() -> str:
                r = backups._drive_session(s).get(
                    f"https://www.googleapis.com/drive/v3/files/{s.google_drive_folder_id}",
                    params={"fields": "id,name,mimeType", "supportsAllDrives": "true"}, timeout=30)
                if r.status_code >= 400:
                    raise RuntimeError(f"Google Drive: {r.status_code} {r.text[:150]}")
                return r.json().get("name", "")

            name = await asyncio.to_thread(probe)
            return {"ok": True, "detail": f"can open the Drive folder '{name}'"}
        if not await revalidate(["catalog"], ["/"]):
            raise RuntimeError("the website did not accept the refresh request (check REVALIDATE_SECRET and NEXT_PUBLIC_SITE_URL)")
        return {"ok": True, "detail": "the website accepted the refresh request"}
    except Exception as e:  # noqa: BLE001 - shown to the admin as a toast
        raise ApiError(502, str(e)[:300]) from e


# ---------------------------------------------------------------------------------------- daily sync (admin)

class SyncIn(BaseModel):
    site: Literal["uoronline", "rtuonline", "rajasthanboard", "pyqonline", "all"] = "all"
    brand_limit: int = Field(default=50, ge=0, le=20000)


async def _run_sync_job(job_id: uuid.UUID, body: dict) -> None:
    from app.ingest.sync import run_sync

    try:
        # Cap brand_limit on Render to prevent OOM
        brand_limit = min(body.get("brand_limit", 50), 100)
        await run_sync(sites=None if body["site"] == "all" else [body["site"]], brand_limit=brand_limit,
                       progress=lambda _m: None, job_id=job_id)
    except Exception as e:  # noqa: BLE001
        log.exception("daily_sync job failed")
        async with get_session_factory()() as s:
            job = await s.get(Job, job_id)
            job.status, job.last_error = RunStatus.failed, str(e)[:500]
            await s.commit()


@admin.get("/sync")
async def sync_status(session: AsyncSession = Depends(get_session)):
    await _reap_stale_jobs(session)
    jobs = (await session.execute(select(Job).where(Job.type == "daily_sync").order_by(Job.created_at.desc()).limit(15))).scalars().all()
    return {
        "jobs": [
            {"id": str(j.id), "status": j.status.value, "created_at": j.created_at.isoformat(), "error": j.last_error,
             "result": (j.payload or {}).get("result"), "sites": (j.payload or {}).get("sites")}
            for j in jobs
        ]
    }


@admin.post("/sync", status_code=202)
async def start_sync(body: SyncIn, background: BackgroundTasks, session: AsyncSession = Depends(get_session),
                     user: CurrentUser = Depends(require_admin)):
    await _reap_stale_jobs(session)
    running = (await session.execute(
        select(func.count()).select_from(Job).where(Job.type.in_([JOB_TYPE, BRAND_JOB, "daily_sync"]), Job.status.in_([RunStatus.queued, RunStatus.running]))
    )).scalar_one()
    if running:
        raise ApiError(409, "An import, branding or sync job is already running")
    job = Job(type="daily_sync", payload={"sites": [body.site], "brand_limit": body.brand_limit}, created_by=user.id)
    session.add(job)
    await session.commit()
    background.add_task(_run_sync_job, job.id, body.model_dump())
    return {"id": str(job.id), "status": "queued"}


@admin.post("/sync/dispatch", status_code=202)
async def dispatch_github_sync(
    body: SyncIn = SyncIn(),
    session: AsyncSession = Depends(get_session),
    user: CurrentUser = Depends(require_admin),
):
    """Dispatch the instant daily-sync cron workflow directly on GitHub Actions."""
    from app.services import github

    await _reap_stale_jobs(session)
    job = Job(
        type="daily_sync",
        payload={"sites": [body.site], "brand_limit": body.brand_limit, "dispatched_github": True},
        created_by=user.id,
        status=RunStatus.queued,
    )
    session.add(job)
    await session.commit()

    try:
        await github.dispatch_sync(site=body.site, brand_limit=body.brand_limit, job_id=str(job.id))
    except github.DispatchError as e:
        job.status = RunStatus.failed
        job.last_error = f"GitHub dispatch failed: {e}"[:500]
        await session.commit()
        raise ApiError(502, f"Could not dispatch GitHub Actions workflow: {e}") from e
    except Exception as e:
        job.status = RunStatus.failed
        job.last_error = f"Workflow dispatch error: {e}"[:500]
        await session.commit()
        raise ApiError(500, f"Failed to dispatch workflow: {e}") from e

    return {"status": "dispatched", "workflow": "daily-sync.yml", "job_id": str(job.id)}



@admin.get("/traffic")
async def api_traffic():
    """What this API sent out today (UTC): by endpoint and by caller. Memory only; starts again after a restart."""
    from app.core import traffic

    return traffic.snapshot()
