"""Orchestrates one run of one source (docs/projectflow.md section 8).

Stages: lock -> discover -> diff -> download -> dedupe -> store -> extract -> normalize -> persist -> publish -> report.
Guarantees: idempotent (re-running creates no duplicates), never deletes content, and a failed run never
overwrites good data (discovery failure aborts before any write; each paper commits in its own transaction).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.text import slugify
from app.db.models import (
    Course,
    CrawlRun,
    File,
    Job,
    Paper,
    PaperStatus,
    RightsStatus,
    RunStatus,
    Setting,
    Source,
    Subject,
    Term,
    TermKind,
    University,
)
from app.pipeline import extract as extract_mod
from app.pipeline.adapters.base import AdapterNotConfigured, RawPaper, SourceInfo
from app.pipeline.adapters.registry import get_adapter
from app.pipeline.diff import Diff, Existing, classify
from app.pipeline.download import RateLimiter, download_pdf
from app.pipeline.normalize import (
    Catalog,
    CourseInfo,
    Normalized,
    RawInput,
    build_meta,
    build_slug,
    build_title,
    normalize,
    term_slug,
)
from app.pipeline.publish import publish
from app.services import notify
from app.services.revalidate import Impact
from app.services.storage import Storage, get_storage, paper_key, sha256_hex, thumb_key

log = logging.getLogger(__name__)

STALE_AFTER = timedelta(hours=2)
LOG_CAP = 500
DEFAULT_THRESHOLD = 0.8
DEFAULT_DROP_RATIO = 0.5


@dataclass(frozen=True)
class SrcSnap:
    """Plain copy of the source row. ORM objects expire on rollback (one failed paper must not poison the run),
    and reading an expired attribute inside async code raises MissingGreenlet."""

    id: object
    name: str
    adapter: str
    base_url: str
    rights: RightsStatus
    rate: float
    config: dict
    last_run_at: datetime | None


@dataclass
class RunResult:
    run_id: str | None
    status: str
    skipped: str | None = None
    discovered: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    published: int = 0
    pending_review: int = 0
    bytes_stored: int = 0
    anomaly: bool = False
    error: str | None = None
    publish_result: dict = field(default_factory=dict)


def _now() -> datetime:
    return datetime.now(UTC)


class RunLog:
    def __init__(self) -> None:
        self.entries: list[dict] = []

    def add(self, level: str, msg: str, **extra) -> None:
        if len(self.entries) < LOG_CAP:
            self.entries.append({"t": _now().isoformat(timespec="seconds"), "level": level, "msg": msg[:500], **extra})
        getattr(log, "warning" if level in ("warn", "error") else "info")("%s", msg)


async def get_setting(session: AsyncSession, key: str, default):
    row = await session.get(Setting, key)
    return default if row is None or row.value is None else row.value


async def load_catalog(session: AsyncSession, university_slug: str) -> tuple[Catalog, dict[str, object]]:
    rows = (
        await session.execute(
            select(Course).join(University, Course.university_id == University.id).where(University.slug == university_slug)
        )
    ).scalars().all()
    infos = [CourseInfo(c.slug, c.name, tuple(c.aliases or ()), c.scheme.value if c.scheme else None) for c in rows]
    return Catalog(infos), {c.slug: c.id for c in rows}


def source_info(src: Source) -> SourceInfo:
    return SourceInfo(
        id=str(src.id), name=src.name, adapter=src.adapter, base_url=src.base_url, respect_robots=src.respect_robots,
        rate_per_sec=float(src.rate_per_sec or 2), rights_status=src.rights_status.value, config=dict(src.config or {}),
        user_agent=get_settings().user_agent,
    )


def snapshot(src: Source) -> SrcSnap:
    # STORE_FILES=false (link-only mode): whatever the source's own rights say, nothing is downloaded or stored,
    # papers are recorded as link_only and their download button goes to the original URL.
    rights = src.rights_status if get_settings().store_files else RightsStatus.link_only
    return SrcSnap(src.id, src.name, src.adapter, src.base_url, rights, float(src.rate_per_sec or 2),
                   dict(src.config or {}), src.last_run_at)


# --------------------------------------------------------------------------------------------- stage 1

async def _acquire_run(session: AsyncSession, src: Source, trigger: str, run_id: str | None) -> CrawlRun | None:
    """Create (or adopt the queued row of) the run and mark it running; None if another run holds the lock."""
    cutoff = _now() - STALE_AFTER
    stale = (
        await session.execute(
            select(CrawlRun).where(CrawlRun.source_id == src.id, CrawlRun.status == RunStatus.running)
        )
    ).scalars().all()
    for s in stale:
        if s.started_at and s.started_at < cutoff:
            s.status, s.finished_at, s.error = RunStatus.failed, _now(), "marked stale: no progress for over 2 hours"
        else:
            return None
    await session.flush()

    run = await session.get(CrawlRun, run_id) if run_id else None
    if run is not None and run.source_id != src.id:
        raise ValueError("run_id belongs to a different source")
    if run is None:
        run = CrawlRun(source_id=src.id, trigger=trigger)
        session.add(run)
    run.status, run.started_at, run.finished_at, run.error = RunStatus.running, _now(), None, None
    try:
        await session.commit()
    except Exception:  # unique index crawl_runs_one_running: a concurrent run won the race
        await session.rollback()
        return None
    return run


# --------------------------------------------------------------------------------------------- helpers

async def _resolve_hierarchy(
    session: AsyncSession, n: Normalized, courses: dict[str, object]
) -> tuple[object | None, Term | None, Subject | None]:
    """Returns (course id, term, subject); creates the term/subject when missing."""
    if not n.course:
        return None, None, None
    course_id = courses.get(n.course.slug)
    if course_id is None:
        return None, None, None
    term = subject = None
    slug = term_slug(n.term_kind, n.term_number)
    if slug:
        term = (await session.execute(select(Term).where(Term.course_id == course_id, Term.slug == slug))).scalar_one_or_none()
        if term is None:
            term = Term(course_id=course_id, kind=TermKind(n.term_kind), number=n.term_number, slug=slug)
            session.add(term)
            await session.flush()
    if term and n.subject_slug and n.subject_name:
        subject = (
            await session.execute(select(Subject).where(Subject.term_id == term.id, Subject.slug == n.subject_slug))
        ).scalar_one_or_none()
        if subject is None:  # a known alias wins over creating a near-duplicate subject
            subject = (
                await session.execute(
                    select(Subject).where(Subject.term_id == term.id, Subject.aliases.any(n.subject_name.lower()))
                )
            ).scalars().first()
        if subject is None:
            subject = Subject(term_id=term.id, name=n.subject_name, slug=n.subject_slug, paper_code=n.paper_code)
            session.add(subject)
            await session.flush()
        elif not subject.paper_code and n.paper_code:
            subject.paper_code = n.paper_code
    return course_id, term, subject


async def _unique_slug(session: AsyncSession, base: str, n: Normalized) -> str:
    base = slugify(base)[:180] or "paper"
    candidates = [base]
    if n.paper_code:
        candidates.append(f"{base}-{slugify(n.paper_code)}")
    candidates += [f"{base}-{i}" for i in range(2, 50)]
    for c in candidates:
        if (await session.execute(select(Paper.id).where(Paper.slug == c))).first() is None:
            return c
    return f"{base}-{sha256_hex(base.encode())[:8]}"


async def _store_file(
    session: AsyncSession, data: bytes, storage: Storage, stats: RunResult, log_: RunLog
) -> tuple[File, str]:
    """Stages 5-7: dedupe by SHA-256, store in R2, thumbnail, extract text. Returns (file row, extracted text)."""
    sha = sha256_hex(data)
    existing = (await session.execute(select(File).where(File.sha256 == sha))).scalar_one_or_none()
    if existing is not None and existing.text_extracted:
        # Same bytes already stored and read: reuse the text instead of re-running pdfplumber/OCR.
        prev = (
            await session.execute(
                select(Paper.content_text).where(Paper.file_id == existing.id, Paper.content_text.is_not(None)).limit(1)
            )
        ).scalar_one_or_none()
        if prev:
            return existing, prev
    ex = await asyncio.to_thread(extract_mod.extract, data)
    if existing is None:
        key = paper_key(sha)
        await asyncio.to_thread(storage.put, key, data, "application/pdf")
        thumb = await asyncio.to_thread(extract_mod.thumbnail, data)
        thumb_k = None
        if thumb:
            thumb_k = thumb_key(sha)
            await asyncio.to_thread(storage.put, thumb_k, thumb, "image/webp")
        existing = File(
            sha256=sha, r2_key=key, size_bytes=len(data), pages=ex.pages or None, thumbnail_key=thumb_k,
            text_extracted=bool(ex.text),
        )
        session.add(existing)
        await session.flush()
        stats.bytes_stored += len(data)
        if ex.used_ocr:
            log_.add("info", f"OCR used for {sha[:8]}")
    else:
        existing.text_extracted = bool(ex.text)
        existing.pages = existing.pages or ex.pages or None
    return existing, ex.text


@dataclass
class _Ctx:
    session: AsyncSession
    src: SrcSnap
    info: SourceInfo
    adapter: object
    catalog: Catalog
    courses: dict[str, object]
    storage: Storage
    limiter: RateLimiter
    threshold: float
    stats: RunResult
    log: RunLog
    impact: Impact


async def _process_one(ctx: _Ctx, raw: RawPaper, existing_id, *, wants_file: bool) -> None:
    session = ctx.session
    file: File | None = None
    pdf_text = ""
    if wants_file and raw.pdf_url:
        data = await asyncio.to_thread(
            download_pdf, raw.pdf_url, user_agent=ctx.info.user_agent, limiter=ctx.limiter,
            allowed=lambda u: ctx.adapter.pdf_allowed(ctx.info, u),
        )
        file, pdf_text = await _store_file(session, data, ctx.storage, ctx.stats, ctx.log)

    paper = await session.get(Paper, existing_id) if existing_id else None
    if paper is not None:
        # Re-processing keeps admin decisions: classification, slug and status are not recomputed.
        paper.title = paper.title or raw.title
        paper.original_pdf_url = raw.pdf_url
        paper.source_hash = raw.content_hash
        paper.missing_from_source = False
        if file is not None:
            paper.file_id = file.id
            if pdf_text:
                paper.content_text = pdf_text
        elif pdf_text:
            paper.content_text = pdf_text
        if paper.subject_id is None:  # never classified yet: try again with the new text
            await _classify_paper(ctx, paper, raw, pdf_text)
        if paper.status == PaperStatus.published:
            await _impact(ctx, paper)
        return

    paper = Paper(
        source_id=ctx.src.id, source_url=raw.source_url, title=raw.title, slug="pending",
        rights_status=ctx.src.rights, kind="question_paper",
    )
    paper.original_pdf_url, paper.source_hash = raw.pdf_url, raw.content_hash
    paper.file_id = file.id if file else None
    paper.content_text = pdf_text or None
    await _classify_paper(ctx, paper, raw, pdf_text, creating=True)
    session.add(paper)
    await session.flush()
    if paper.status == PaperStatus.published:
        await _impact(ctx, paper)


async def _classify_paper(ctx: _Ctx, paper: Paper, raw: RawPaper, pdf_text: str, *, creating: bool = False) -> None:
    hints = raw.listing_context
    n = normalize(
        RawInput(
            slug=hints.get("slug", ""), title=raw.title, h1=(raw.page_meta.get("h1") or [""])[0] or "",
            category=hints.get("category", ""), pdf_text=pdf_text,
        ),
        ctx.catalog,
    )
    if n.year is None and hints.get("year"):
        n.year = hints["year"]
    course, term, subject = await _resolve_hierarchy(ctx.session, n, ctx.courses)
    paper.course_id = course
    paper.term_id = term.id if term else None
    paper.subject_id = subject.id if subject else None
    paper.year, paper.session, paper.paper_code, paper.kind = n.year, n.session, n.paper_code, n.kind
    paper.confidence = n.confidence
    paper.meta_title, paper.meta_description = build_meta(n)
    if creating or paper.slug == "pending":
        base = build_slug(n) or f"{slugify(hints.get('slug') or raw.title)}"
        paper.slug = await _unique_slug(ctx.session, base, n)
        paper.title = build_title(n, raw.title)
    publishable = subject is not None and n.confidence >= ctx.threshold
    if creating:
        paper.status = PaperStatus.published if publishable else PaperStatus.pending_review
        if publishable:
            paper.published_at = _now()
        ctx.stats.published += int(publishable)
        ctx.stats.pending_review += int(not publishable)


async def _impact(ctx: _Ctx, paper: Paper) -> None:
    course = await ctx.session.get(Course, paper.course_id) if paper.course_id else None
    term = await ctx.session.get(Term, paper.term_id) if paper.term_id else None
    subject = await ctx.session.get(Subject, paper.subject_id) if paper.subject_id else None
    ctx.impact.add_paper(paper.slug, course.slug if course else None, term.slug if term else None, subject.slug if subject else None)


# --------------------------------------------------------------------------------------------- main

async def run_source(
    factory: async_sessionmaker[AsyncSession],
    source_id: str,
    *,
    trigger: str = "schedule",
    run_id: str | None = None,
    force: bool = False,
    storage: Storage | None = None,
    notify_alerts: bool = True,
) -> RunResult:
    storage = storage or get_storage()
    rl = RunLog()
    async with factory() as session:
        src = await session.get(Source, source_id)
        if src is None:
            raise ValueError(f"source {source_id} not found")
        if not src.enabled:
            return RunResult(run_id, "cancelled", skipped="source is disabled")

        run = await _acquire_run(session, src, trigger, run_id)
        if run is None:
            return RunResult(run_id, "cancelled", skipped="another run is already in progress")
        snap, run_pk = snapshot(src), run.id
        result = RunResult(str(run_pk), "running")
        info = source_info(src)
        threshold = float(await get_setting(session, "auto_publish_confidence", DEFAULT_THRESHOLD))
        drop_ratio = float(await get_setting(session, "anomaly_drop_ratio", DEFAULT_DROP_RATIO))
        impact = Impact()
        try:
            await _run(session, snap, run_pk, info, result, rl, impact, storage, threshold, drop_ratio, force)
        except Exception as e:  # noqa: BLE001 - the run row must always be closed
            await session.rollback()
            result.status, result.error = "failed", f"{type(e).__name__}: {e}"[:500]
            rl.add("error", f"run failed: {result.error}")
            log.exception("run failed")
        await _finish(session, run_pk, snap.id, result, rl, impact)

    if notify_alerts:
        if result.status == "failed":
            await notify.alert(f"Crawl failed: {snap.name}", result.error or "")
        elif result.anomaly:
            await notify.alert(
                f"Source anomaly: {snap.name}",
                f"Discovered {result.discovered} papers, far fewer than the previous run. The site layout may have changed.",
            )
    return result


async def _run(session, src: SrcSnap, run_pk, info, result, rl, impact, storage, threshold, drop_ratio, force) -> None:
    adapter = get_adapter(src.adapter)
    cfg = src.config
    catalog, courses = await load_catalog(session, cfg.get("university", "rajasthan-university"))

    # 2. discover. Any failure here aborts before a single row is written.
    rl.add("info", f"discovering from {src.base_url}")
    try:
        discovered: list[RawPaper] = await asyncio.to_thread(lambda: list(adapter.discover(info, src.last_run_at)))
    except AdapterNotConfigured as e:
        result.status, result.error = "failed", str(e)
        rl.add("error", str(e))
        return
    except Exception as e:  # noqa: BLE001
        result.status, result.error = "failed", f"discovery failed: {type(e).__name__}: {e}"[:500]
        rl.add("error", result.error)
        return

    # 3. diff
    rows = (
        await session.execute(
            select(Paper.id, Paper.source_url, Paper.source_hash, Paper.file_id).where(Paper.source_id == src.id)
        )
    ).all()
    existing = {r.source_url: Existing(r.id, r.source_hash, r.file_id is not None) for r in rows}
    wants_file = src.rights != RightsStatus.link_only
    diff: Diff = classify(existing, discovered, wants_file=wants_file, force=force)
    result.discovered = diff.discovered
    result.unchanged = len(diff.unchanged)
    rl.add("info", f"discovered {diff.discovered}: {len(diff.new)} new, {len(diff.changed)} changed, "
                   f"{len(diff.retry)} retry, {len(diff.unchanged)} unchanged")

    previous = (
        await session.execute(
            select(CrawlRun.pages_crawled)
            .where(CrawlRun.source_id == src.id, CrawlRun.status.in_([RunStatus.succeeded, RunStatus.partial]), CrawlRun.id != run_pk)
            .order_by(CrawlRun.finished_at.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if previous and diff.discovered < previous * (1 - drop_ratio):
        result.anomaly = True
        rl.add("warn", f"anomaly: discovered {diff.discovered} vs {previous} in the previous run; not flagging missing papers")
    if diff.discovered == 0 and existing:
        result.anomaly = True

    ctx = _Ctx(session, src, info, adapter, catalog, courses, storage, RateLimiter(src.rate),
               threshold, result, rl, impact)
    limit = int(cfg.get("max_papers_per_run", 0)) or None

    work = [(r, existing[r.source_url].paper_id if r.source_url in existing else None, "new") for r in diff.new]
    work += [(r, existing[r.source_url].paper_id, "changed") for r in diff.changed]
    work += [(r, existing[r.source_url].paper_id, "retry") for r in diff.retry]
    if limit:
        work = work[:limit]

    # 4-9. one transaction per paper, so one bad PDF never loses the rest of the run
    for i, (raw, pid, kind) in enumerate(work, 1):
        try:
            async with session.begin_nested():
                await _process_one(ctx, raw, pid, wants_file=wants_file)
            await session.commit()
            if kind == "new":
                result.new += 1
            elif kind == "changed":
                result.changed += 1
        except Exception as e:  # noqa: BLE001 - includes DownloadError
            await session.rollback()
            result.failed += 1
            rl.add("warn", f"{raw.source_url}: {type(e).__name__}: {e}"[:300])
        if i % 25 == 0:
            await session.execute(
                update(CrawlRun).where(CrawlRun.id == run_pk).values(
                    new_count=result.new, changed_count=result.changed, failed_count=result.failed
                )
            )
            await session.commit()

    # missing-from-source flags (never deletes)
    if not result.anomaly and not limit:
        if diff.missing_urls:
            res = await session.execute(
                update(Paper).where(Paper.source_id == src.id, Paper.source_url.in_(diff.missing_urls),
                                    Paper.missing_from_source.is_(False)).values(missing_from_source=True)
            )
            result.removed = res.rowcount or 0
        if diff.seen_urls:
            await session.execute(
                update(Paper).where(Paper.source_id == src.id, Paper.source_url.in_(diff.seen_urls),
                                    Paper.missing_from_source.is_(True)).values(missing_from_source=False)
            )
        await session.commit()

    if result.failed and result.failed >= max(1, len(work)):
        result.status = "failed"
        result.error = f"all {result.failed} papers failed to process"
    elif result.failed or result.anomaly:
        result.status = "partial"
    else:
        result.status = "succeeded"

    # 10. publish
    if not impact.empty:
        result.publish_result = await publish(impact)


async def _finish(session: AsyncSession, run_id, source_id, result: RunResult, rl: RunLog, impact: Impact) -> None:
    status = RunStatus(result.status if result.status in RunStatus.__members__ else "failed")
    await session.execute(
        update(CrawlRun).where(CrawlRun.id == run_id).values(
            status=status, finished_at=_now(), pages_crawled=result.discovered, new_count=result.new,
            changed_count=result.changed, removed_count=result.removed, failed_count=result.failed,
            bytes_stored=result.bytes_stored, error=result.error, log=rl.entries,
        )
    )
    if status != RunStatus.failed:
        await session.execute(update(Source).where(Source.id == source_id).values(last_run_at=_now()))
    await session.execute(
        update(Job).where(Job.type == "crawl_source", Job.payload["run_id"].astext == str(run_id))
        .values(status=status, locked_at=None)
    )
    await session.commit()


# --------------------------------------------------------------------------------------------- scheduling

async def due_sources(session: AsyncSession, now: datetime | None = None) -> list[Source]:
    """Enabled sources whose cron fire time since the last run has passed (used by `cli run --due`)."""
    from croniter import croniter

    now = now or _now()
    out = []
    for s in (await session.execute(select(Source).where(Source.enabled.is_(True)).order_by(Source.name))).scalars():
        if s.adapter == "uploads":
            continue
        if s.last_run_at is None:
            out.append(s)
            continue
        nxt = croniter(s.schedule_cron or "0 2 * * *", s.last_run_at).get_next(datetime)
        if nxt <= now:
            out.append(s)
    return out
