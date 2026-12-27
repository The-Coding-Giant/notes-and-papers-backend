"""Download every source PDF, brand it, store it, back it up and point the paper at the stored copy.

    python -m app.cli brand                      # every published paper that has not been branded yet
    python -m app.cli brand --site uoronline --limit 20
    python -m app.cli brand --slug <paper-slug> --force
    python -m app.cli brand --dry-run --limit 3  # write previews to data/branded-preview/, change nothing

Per paper: download (allow-listed hosts, 20 MB cap) -> replace watermark -> add front/back cover -> check -> store in R2
(or ./.storage when R2 is not configured) -> Telegram / Drive backups -> update the database. A paper that fails stays
exactly as it was (link to the source) and the reason is recorded in `papers.brand_info`.
"""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Integer, and_, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import ROOT, Settings, get_settings
from app.db.models import Exam, File, Paper, PaperStatus, RightsStatus, Source
from app.db.session import get_session_factory
from app.ingest.failures import (
    IMMEDIATE_TRIES,
    MAX_ATTEMPTS,
    PAUSES,
    TEMPORARY_REGEX,
    is_dead_source,
    is_temporary,
    retry_cutoff_iso,
)
from app.pdf.branding import BrandError, brand_pdf
from app.pdf.fetch import FetchError, download_source_pdf
from app.pipeline import extract as extract_mod
from app.services import backups
from app.services.storage import get_storage, paper_key, sha256_hex, thumb_key

log = logging.getLogger(__name__)
RASTER_FALLBACK_SOURCES = {"uoronline", "rajasthanboard"}  # their mark is recognised by size alone; every other source needs the text to read as a web address


@dataclass
class BrandOptions:
    site: str | None = None
    exam: str | None = None
    course: str | None = None
    slug: str | None = None
    slug_like: str | None = None
    limit: int | None = None
    offset: int = 0  # skip this many candidates first (to preview a different batch)
    force: bool = False
    dry_run: bool = False
    workers: int | None = None
    max_seconds: float | None = None  # stop starting new papers after this long (the rest waits for the next run)


@dataclass
class Row:
    id: object
    slug: str
    title: str
    url: str
    adapter: str


@dataclass
class Outcome:
    slug: str
    status: str  # branded | failed | dry_run
    error: str | None = None
    info: dict = field(default_factory=dict)


def _thumbnail(source: bytes, width: int = 400) -> bytes | None:
    """WebP of the first original page (PyMuPDF, so no poppler needed)."""
    import io

    import pymupdf
    from PIL import Image

    try:
        with pymupdf.open(stream=source, filetype="pdf") as doc:
            page = doc[0]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(width / page.rect.width, width / page.rect.width), alpha=False)
            out = io.BytesIO()
            Image.frombytes("RGB", (pix.width, pix.height), pix.samples).save(out, "WEBP", quality=70)
            del pix
            return out.getvalue()
    except Exception as e:  # noqa: BLE001 - a missing thumbnail must never block a paper
        log.info("thumbnail skipped: %s", e)
        return None


def _work(row: Row, s: Settings, dry_run: bool, preview_dir: Path) -> tuple[dict, bytes | None, bytes | None, str]:
    """Blocking part (network, PDF work, storage, backups). Returns (info, branded pdf, thumbnail, text)."""
    source = download_source_pdf(row.url, s)
    time.sleep(0.3)  # be polite to the source site (we run a few of these in parallel)
    try:
        res = brand_pdf(source, s, title=row.title, trust_known_geometry=row.adapter in RASTER_FALLBACK_SOURCES)
    except Exception as e:
        if isinstance(e, (BrandError, FetchError)):
            raise
        raise BrandError(f"PDF branding failed ({type(e).__name__}: {e})") from e
    sha = sha256_hex(res.data)
    info: dict = {
        "source_sha256": sha256_hex(source), "source_bytes": len(source), "bytes": len(res.data), "sha256": sha,
        "pages_before": res.pages_before, "pages_after": res.pages_after,
        "watermarks_replaced": res.watermarks_replaced, "pages_text": res.pages_text, "pages_raster": res.pages_raster,
        "pages_without_watermark": res.pages_without_watermark, "footer_pages": res.footer_pages,
        "footers_added": res.footers_added, "inline_removed": res.inline_removed, "pages_extended": res.pages_extended, "warnings": list(res.warnings),
        "covers_inside": res.covers_inside,
    }
    if dry_run:
        preview_dir.mkdir(parents=True, exist_ok=True)
        (preview_dir / f"{row.slug[:120]}.pdf").write_bytes(res.data)
        return info, res.data, None, ""
    storage = get_storage()
    storage.put(paper_key(sha), res.data, "application/pdf")
    thumb = _thumbnail(source) if s.make_thumbnails else None  # first page of the ORIGINAL paper, not our cover
    if thumb:
        storage.put(thumb_key(sha), thumb, "image/webp")
    text = extract_mod.extract(source, allow_ocr=False).text
    del source
    return info, res.data, thumb, text


def _backup(row: Row, s: Settings, data: bytes, info: dict) -> dict:
    """Best-effort backups. Returns what succeeded; failures go into info['backup_errors']."""
    out: dict = {}
    name = f"{row.slug[:150]}.pdf"
    errors = []
    if backups.telegram_enabled(s):
        try:
            tg = backups.backup_to_telegram(s, data, name, f"{row.title}\n{row.slug}")
            out["telegram_message_id"], out["telegram_file_id"] = tg.message_id, tg.file_id
        except Exception as e:  # noqa: BLE001
            errors.append(f"telegram: {e}")
    if backups.drive_enabled(s):
        try:
            out["drive_file_id"] = backups.backup_to_drive(s, data, name)
        except Exception as e:  # noqa: BLE001
            errors.append(f"drive: {e}")
    if errors:
        info["backup_errors"] = errors
    return out


async def _save(factory: async_sessionmaker[AsyncSession], row: Row, info: dict, thumb: bool, text: str, bk: dict) -> None:
    async with factory() as session:
        paper = await session.get(Paper, row.id)
        sha = info["sha256"]
        f = (await session.execute(select(File).where(File.sha256 == sha))).scalar_one_or_none()
        if f is None:
            f = File(
                sha256=sha, r2_key=paper_key(sha), size_bytes=info["bytes"], pages=info["pages_after"],
                thumbnail_key=thumb_key(sha) if thumb else None, text_extracted=bool(text),
                needs_covers=not info.get("covers_inside", True),
            )
            session.add(f)
            await session.flush()
        if thumb and not f.thumbnail_key:
            f.thumbnail_key = thumb_key(sha)
        if bk.get("telegram_file_id"):
            f.backup_telegram_file_id, f.backup_telegram_message_id = bk["telegram_file_id"], bk["telegram_message_id"]
        if bk.get("drive_file_id"):
            f.backup_drive_file_id = bk["drive_file_id"]
        old_file_id = paper.file_id if paper.file_id != f.id else None
        paper.file_id = f.id
        paper.rights_status = RightsStatus.owned  # we hold our own copy now, so downloads are served from storage
        paper.branded_at = datetime.now(UTC)
        paper.source_hash = info["source_sha256"]
        paper.brand_info = info
        if text:
            paper.content_text = text
        await session.commit()
    if old_file_id:
        await _drop_replaced_file(factory, old_file_id)


async def _drop_replaced_file(factory: async_sessionmaker[AsyncSession], file_id) -> None:
    """A re-branded paper points at a new file; delete the old one (storage object, thumbnail, Telegram copy, row)
    unless another paper still uses it. Best effort: a failure leaves an orphan, never a broken paper."""
    s = get_settings()
    try:
        async with factory() as session:
            old = await session.get(File, file_id)
            if old is None:
                return
            users = (await session.execute(select(func.count()).select_from(Paper).where(Paper.file_id == file_id))).scalar_one()
            if users:
                return
            storage = get_storage()
            for key in (old.r2_key, old.thumbnail_key):
                if key:
                    await asyncio.to_thread(storage.delete, key)
            if old.backup_telegram_message_id and backups.telegram_enabled(s):
                await asyncio.to_thread(backups.delete_telegram_message, s, old.backup_telegram_message_id)
            await session.delete(old)
            await session.commit()
    except Exception:  # noqa: BLE001
        log.warning("could not remove the replaced file %s", file_id, exc_info=True)


async def _mark_failed(factory: async_sessionmaker[AsyncSession], row: Row, error: str) -> None:
    async with factory() as session:
        paper = await session.get(Paper, row.id)
        if paper is None:
            return
        before = paper.brand_info or {}
        attempts = int(before.get("attempts", 0)) + 1 if "error" in before else 1
        paper.brand_info = {
            "error": error,
            "failed_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "attempts": attempts,  # how many runs have failed on this paper; temporary failures are retried (see failures.py)
        }
        if is_dead_source(error):
            paper.missing_from_source = True  # the source file is gone or invalid/corrupt: flagged for review, never deleted
        await session.commit()



async def select_rows(session: AsyncSession, o: BrandOptions) -> list[Row]:
    stmt = (
        select(Paper.id, Paper.slug, Paper.title, Paper.original_pdf_url, Source.adapter)
        .join(Source, Source.id == Paper.source_id)
        .where(Paper.status == PaperStatus.published, Paper.original_pdf_url.is_not(None))
        # Papers people already open or try to download come first, so the most wanted ones are stored soonest.
        .order_by(Paper.view_count.desc(), Paper.published_at.nulls_last(), Paper.id)
    )
    if not o.force:
        stmt = stmt.where(Paper.branded_at.is_(None))
        # Never tried, or failed for a temporary reason a while ago and not too many times yet. (A paper whose source
        # file is dead is excluded below: it is flagged missing_from_source.)
        retryable = and_(
            Paper.brand_info.has_key("error"),
            Paper.brand_info["error"].astext.op("~*")(TEMPORARY_REGEX),  # only errors that were a bad moment, not a bad paper
            func.coalesce(Paper.brand_info["attempts"].astext.cast(Integer), 0) < MAX_ATTEMPTS,
            func.coalesce(Paper.brand_info["failed_at"].astext, "") < retry_cutoff_iso(),
        )
        stmt = stmt.where(or_(Paper.brand_info.is_(None), not_(Paper.brand_info.has_key("error")), retryable))
    if not o.slug:  # a source file that returned 404 is not retried every night (it is flagged for review instead)
        stmt = stmt.where(Paper.missing_from_source.is_(False))
    if o.site:
        stmt = stmt.where(Source.adapter == o.site)
    if o.slug:
        stmt = stmt.where(Paper.slug == o.slug)
    if o.slug_like:
        patterns = [p.strip() for p in o.slug_like.split(",") if p.strip()]
        if len(patterns) == 1:
            stmt = stmt.where(Paper.slug.ilike(f"%{patterns[0]}%"))
        elif patterns:
            stmt = stmt.where(or_(*[Paper.slug.ilike(f"%{p}%") for p in patterns]))
    if o.exam:
        stmt = stmt.where(Paper.exam_id == select(Exam.id).where(Exam.slug == o.exam).scalar_subquery())
    if o.course:
        from app.db.models import Course

        stmt = stmt.where(Paper.course_id == select(Course.id).where(Course.slug == o.course).scalar_subquery())
    if o.offset:
        stmt = stmt.offset(o.offset)
    if o.limit:
        stmt = stmt.limit(o.limit)
    return [Row(*r) for r in (await session.execute(stmt)).all()]


async def brand_papers(
    opts: BrandOptions, progress: Callable[[str], None] = print, factory: async_sessionmaker[AsyncSession] | None = None
) -> dict:
    s = get_settings()
    factory = factory or get_session_factory()
    async with factory() as session:
        rows = await select_rows(session, opts)
    progress(f"{len(rows)} paper(s) to process" + (" (dry run: nothing is stored or changed)" if opts.dry_run else ""))
    if not rows:
        return {"total": 0, "branded": 0, "failed": 0, "outcomes": []}

    workers = opts.workers or min(s.brand_workers, 4)
    outcomes: list[Outcome] = []
    done = 0
    started = time.monotonic()
    preview_dir = ROOT / "data" / "branded-preview"

    async def attempt(row: Row) -> Outcome:
        """One full try: download, brand, store, back up, save."""
        info, data, thumb, text = await asyncio.to_thread(_work, row, s, opts.dry_run, preview_dir)
        try:
            if opts.dry_run:
                return Outcome(row.slug, "dry_run", info=info)
            bk = await asyncio.to_thread(_backup, row, s, data, info)  # type: ignore[arg-type]
            info["backups"] = sorted(k for k in bk if k.endswith("id"))
            await _save(factory, row, info, bool(thumb), text, bk)
            return Outcome(row.slug, "branded", info=info)
        finally:
            del data, thumb, text

    async def one(row: Row) -> None:
        nonlocal done
        out: Outcome | None = None
        error = ""
        for n in range(IMMEDIATE_TRIES):
            try:
                out = await attempt(row)
                break
            except (FetchError, BrandError) as e:
                error = str(e)
            except Exception as e:  # noqa: BLE001 - one bad paper must never stop the run
                log.exception("branding %s failed", row.slug)
                error = f"{type(e).__name__}: {e}"
            # A bad moment (database deadlock, timeout, the source site busy) usually passes: try the same paper again.
            if opts.dry_run or n == IMMEDIATE_TRIES - 1 or not is_temporary(error):
                break
            progress(f"retrying {row.slug[:60]} after a temporary error: {error[:80]}")
            await asyncio.sleep(PAUSES[min(n, len(PAUSES) - 1)])
        if out is None:
            out = Outcome(row.slug, "failed", error=error)
            if not opts.dry_run:
                await _mark_failed(factory, row, error)
        outcomes.append(out)
        done += 1
        if done % 10 == 0:
            gc.collect()
        warn = f" [{'; '.join(out.info.get('warnings', []))}]" if out.info.get("warnings") else ""
        mb = out.info.get("bytes", 0) / 1048576
        progress(f"{done}/{len(rows)} {out.status:8} {row.slug[:70]}" + (f"  {mb:.2f} MB{warn}" if out.info else f"  {out.error}"))

    queue: asyncio.Queue[Row | None] = asyncio.Queue()
    for r in rows:
        queue.put_nowait(r)
    for _ in range(workers):
        queue.put_nowait(None)

    async def worker() -> None:
        while True:
            row = await queue.get()
            if row is None:
                queue.task_done()
                break
            if opts.max_seconds and time.monotonic() - started > opts.max_seconds:
                queue.task_done()
                continue  # out of time: leave the paper for the next run
            await one(row)
            queue.task_done()

    await asyncio.gather(*(worker() for _ in range(workers)))
    gc.collect()
    counts = Counter(o.status for o in outcomes)
    summary = {
        "total": len(rows), "branded": counts.get("branded", 0), "dry_run": counts.get("dry_run", 0),
        "failed": counts.get("failed", 0), "seconds": round(time.monotonic() - started, 1),
        "storage": get_storage().kind,
        "branded_slugs": [o.slug for o in outcomes if o.status == "branded"],
        "failures": [{"slug": o.slug, "error": o.error} for o in outcomes if o.status == "failed"],
        "no_watermark_found": [o.slug for o in outcomes if o.info.get("watermarks_replaced") == 0],
        "with_warnings": [{"slug": o.slug, "warnings": o.info["warnings"]} for o in outcomes if o.info.get("warnings")],
    }
    report_dir = ROOT / "data" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / f"brand-{datetime.now(UTC):%Y%m%d-%H%M%S}.json"
    report.write_text(json.dumps(summary, indent=1), encoding="utf-8")
    summary["report"] = str(report)
    return summary
