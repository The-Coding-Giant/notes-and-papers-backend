"""Entry points for GitHub Actions and local use.

    python -m app.cli run --due                 # every enabled source whose schedule is due
    python -m app.cli run --source <uuid> [--run-id <uuid>] [--force]
    python -m app.cli seo-sync | digest | weekly-report | link-check | seed | demo-data | check

Exit code is non-zero on failure so GitHub emails the owner (docs/projectflow.md section 5A).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text

from app.core.logging import setup_logging
from app.db import session as db
from app.db.models import Source
from app.pipeline import report
from app.pipeline.runner import RunResult, due_sources, run_source
from app.seed import seed
from app.services import notify, seo, storage

log = logging.getLogger("cli")


def _print_result(name: str, r: RunResult) -> None:
    if r.skipped:
        print(f"[{name}] skipped: {r.skipped}")
        return
    print(
        f"[{name}] {r.status}: discovered={r.discovered} new={r.new} changed={r.changed} unchanged={r.unchanged} "
        f"missing={r.removed} failed={r.failed} published={r.published} pending_review={r.pending_review}"
        + (f" error={r.error}" if r.error else "")
    )


async def cmd_run(args) -> int:
    factory = db.get_session_factory()
    results: list[tuple[str, RunResult]] = []
    if args.source:
        async with factory() as s:
            src = await s.get(Source, args.source)
            if src is None:
                print(f"source {args.source} not found", file=sys.stderr)
                return 2
            name = src.name
        results.append((name, await run_source(factory, args.source, trigger="manual", run_id=args.run_id, force=args.force)))
    else:
        async with factory() as s:
            due = [(str(x.id), x.name) for x in await due_sources(s)]
        if not due:
            print("no sources are due")
        for sid, name in due:
            results.append((name, await run_source(factory, sid, trigger="schedule", force=args.force)))
    for name, r in results:
        _print_result(name, r)
    return 1 if any(r.status == "failed" for _, r in results) else 0


async def cmd_seo_sync(_) -> int:
    factory = db.get_session_factory()
    async with factory() as s:
        n = await seo.refresh_page_issues(s)
        print(f"page issues refreshed for {n} pages")
        sc = await seo.sync_search_console(s)
        print(f"search console: {sc}")
    return 1 if "error" in sc else 0


async def cmd_repair_metadata(args) -> int:
    from app.services.metadata_repair import repair_metadata

    async with db.get_session_factory()() as session:
        if not args.apply:
            await session.execute(text("set transaction read only"))
        repairs = await repair_metadata(session, apply=args.apply)
        report = {"applied": args.apply, "count": len(repairs), "repairs": repairs}
        out = Path("data/reports") / f"metadata-repair-{'applied' if args.apply else 'preview'}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, default=str, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{'Applied' if args.apply else 'Planned'} {len(repairs)} evidenced metadata repairs; report: {out}")
        if args.apply:
            print(f"SEO page audit refreshed: {await seo.refresh_page_issues(session)} pages")
    return 0


async def cmd_digest(_) -> int:
    async with db.get_session_factory()() as s:
        subject, body = await report.build_digest(s)
    print(subject + "\n\n" + body)
    await notify.digest(subject, body)
    return 0


async def cmd_weekly(_) -> int:
    async with db.get_session_factory()() as s:
        subject, body = await report.build_weekly_report(s)
    print(subject + "\n\n" + body)
    await notify.digest(subject, body)
    return await cmd_link_check(_)


async def cmd_link_check(_) -> int:
    async with db.get_session_factory()() as s:
        res = await seo.check_stored_files(s, storage.get_storage())
    print(f"checked {res['checked']} files, {len(res['missing'])} missing, storage {res['storage_ratio']:.0%} of free tier")
    code = 0
    if res["missing"]:
        await notify.alert("Stored PDFs are missing from storage", "\n".join(res["missing"][:20]))
        code = 1
    if res["storage_ratio"] > 0.8:
        await notify.alert("Storage above 80% of the free tier", f"{res['storage_ratio']:.0%} used")
    return code


async def cmd_demo_data(args) -> int:
    from app.devtools import load_demo_data, remove_demo_data

    async with db.get_session_factory()() as s:
        if getattr(args, "remove", False):
            print(f"removed {await remove_demo_data(s)} demo papers")
        else:
            print(f"created {await load_demo_data(s)} demo papers")
    return 0


async def cmd_check(_) -> int:
    """Setup checklist: reads the environment and tells you what works and what to fix. Never prints secrets."""
    import asyncpg
    import httpx

    from app.core.config import get_settings

    cfg = get_settings()
    bad = 0

    def line(ok: bool | None, name: str, detail: str = "") -> None:
        nonlocal bad
        mark = {True: "OK  ", False: "FAIL", None: "info"}[ok]
        bad += ok is False
        print(f"[{mark}] {name}" + (f": {detail}" if detail else ""))

    async def probe(label: str, url: str) -> None:
        if not url:
            return line(None, label, "not set")
        try:
            conn = await asyncpg.connect(url.replace("+asyncpg", ""), timeout=15, statement_cache_size=0)
            try:
                rev = await conn.fetchval("select version_num from alembic_version") if await conn.fetchval(
                    "select to_regclass('public.alembic_version') is not null") else None
                n = await conn.fetchval("select count(*) from papers") if rev else 0
            finally:
                await conn.close()
            line(True, label, f"connected; schema {'at ' + rev if rev else 'NOT created yet (run: alembic upgrade head)'}; {n} papers")
        except asyncpg.InvalidPasswordError:
            line(False, label, "the server rejected the user/password. Reset the database password in Supabase "
                               "(Project Settings > Database) and paste it into the URL")
        except Exception as e:  # noqa: BLE001
            line(False, label, f"{type(e).__name__}: {str(e)[:120]}")

    print("Database")
    await probe("DATABASE_URL (direct, used by migrations and the pipeline)", cfg.database_url)
    await probe("SUPABASE_DB_POOLER_URL (used by the API)", cfg.supabase_db_pooler_url)
    print("\nLogin")
    line(len(cfg.jwt_secret) >= 32, "JWT_SECRET", "set" if len(cfg.jwt_secret) >= 32 else "missing or shorter than 32 characters")
    line(None, "DEV_AUTH (local developer login)", "on" if cfg.dev_auth_enabled else "off")
    print("\nFiles")
    line(None, "STORE_FILES", "true: PDFs are stored" if cfg.store_files else "false: link-only mode, nothing is downloaded or stored")
    if cfg.store_files:
        line(cfg.storage_configured or None, "Backblaze B2", "configured" if cfg.storage_configured else "not set: files go to ./.storage (dev only)")
    line(None, "Telegram backup channel", "set" if cfg.telegram_bot_token and cfg.telegram_backup_channel_id else "not set")
    line(None, "Google Drive backup", "set" if cfg.google_drive_credentials_json and cfg.google_drive_folder_id else "not set (optional)")
    line(bool(cfg.brand_link_url), "BRAND_LINK_URL (written into every PDF)", cfg.brand_link_url or "not set: branding will refuse to run")
    print("\nFrontend link")
    line(bool(cfg.revalidate_secret), "REVALIDATE_SECRET", "set" if cfg.revalidate_secret else "not set: pages will not refresh after publishing")
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(cfg.site_url)
        line(True, f"site reachable at {cfg.site_url}", f"HTTP {r.status_code}")
    except httpx.HTTPError:
        line(None, f"site at {cfg.site_url}", "not running (fine if you have not started it)")
    print("\nAlerts (optional)")
    line(None, "Telegram", "set" if cfg.telegram_bot_token else "not set")
    line(None, "Resend email", "set" if cfg.resend_api_key else "not set")
    line(None, "GitHub dispatch (admin Run now)", "set" if cfg.github_token_dispatch and cfg.github_repo else "not set")
    if cfg.is_production:
        errs, warns = cfg.production_problems()
        print("\nProduction rules")
        for e in errs:
            line(False, e)
        for w in warns:
            line(None, w)
    print("\n" + ("Everything required is working." if not bad else f"{bad} problem(s) to fix, see FAIL lines above."))
    return 1 if bad else 0


async def cmd_scrape(args) -> int:
    """Scrape the source sites into data/scraped/ (a few hundred requests; cached on disk)."""
    import asyncio as aio

    from app.scrape.runner import SITES, scrape_site

    sites = list(SITES) if args.site == "all" else [args.site]
    only = set(args.only.split(",")) if args.only else None
    code = 0
    for site in sites:
        out, summary = await aio.to_thread(
            scrape_site, site, only=only, refresh=args.refresh, verify_pdfs=args.verify_pdfs, rate_per_sec=args.rate
        )
        print(f"[{site}] {summary['resources']} resources, {summary['entities']} entities, {summary['problems']} problems "
              f"(fetched {summary['fetched']}, cached {summary['cached']}, errors {summary['errors']}) -> {out}")
        code = code or int(summary["errors"] > 0)
    return code


async def cmd_import(args) -> int:
    """Load data/scraped/<site>/ into Postgres (idempotent)."""
    from app.ingest.importer import import_site
    from app.scrape.runner import SITES

    for site in list(SITES) if args.site == "all" else [args.site]:
        async with db.get_session_factory()() as s:
            await seed(s)
            print(f"[{site}]", await import_site(s, site))
    return 0


async def cmd_create_admin(args) -> int:
    from sqlalchemy import func, select

    from app.db.models import Profile, UserRole
    from app.routers.auth import hash_password

    async with db.get_session_factory()() as s:
        p = (await s.execute(select(Profile).where(func.lower(Profile.email) == args.email.lower()))).scalar_one_or_none()
        if p is None:
            import uuid

            p = Profile(id=uuid.uuid4(), email=args.email.lower(), display_name=args.email.split("@")[0])
            s.add(p)
        p.password_hash, p.role = hash_password(args.password), UserRole.admin
        await s.commit()
        print(f"admin ready: {p.email}")
    return 0


async def cmd_brand(args) -> int:
    """Download source PDFs, replace the watermark, add cover pages, store, back up, update the database."""
    from app.ingest.branding import BrandOptions, brand_papers

    summary = await brand_papers(
        BrandOptions(site=args.site, exam=args.exam, course=args.course, slug=args.slug, slug_like=getattr(args, "slug_like", None), limit=args.limit, offset=args.offset,
                     force=args.force, dry_run=args.dry_run, workers=args.workers)
    )
    print(
        f"\nbranded {summary['branded']}, dry-run {summary.get('dry_run', 0)}, "
        f"failed {summary['failed']} of {summary['total']}"
        + (f" in {summary['seconds']}s, storage: {summary['storage']}, report: {summary['report']}" if summary["total"] else "")
    )
    return 1 if summary["failed"] else 0


async def cmd_learn_mark(args) -> int:
    """Teach the branding step a watermark picture so its copies inside the page body are removed everywhere."""
    import pymupdf

    from app.pdf import marks

    x0, y0, x1, y1 = (float(v) for v in args.rect.split(","))
    with pymupdf.open(args.pdf) as doc:
        img = marks.crop_gray(doc[args.page - 1], pymupdf.Rect(x0, y0, x1, y1))
    saved = marks.save_template(args.name, img, folder=marks.SHIPPED if args.ship else marks.LEARNED)
    print("saved" if saved else "not saved (a template with that name exists, or the crop is empty)", args.name)
    return 0 if saved else 1


async def cmd_seo_meta(args) -> int:
    """Write SEO titles, descriptions and keywords for papers that have none (or all with --force)."""
    from app.ingest.seo_meta import fill_seo_meta

    async with db.get_session_factory()() as s:
        print("updated", await fill_seo_meta(s, force=args.force), "papers")
    return 0


async def cmd_sync(args) -> int:
    """The daily job: scrape, import, flag missing, SEO metadata, brand a batch, refresh the website."""
    from app.ingest.sync import run_sync

    job_id = None
    if getattr(args, "job_id", None):
        try:
            job_id = uuid.UUID(str(args.job_id).strip())
        except (ValueError, TypeError):
            job_id = None

    # A run is billed by GitHub for as long as it lives, and the free plan has 2,000 minutes a month. Some nights the work was
    # finished within about 20 minutes but the run stayed alive for hours. So the whole sync gets a hard limit; shortly before it
    # the stack of every thread and task is printed (the run log then shows exactly what is stuck), the job is marked failed with
    # a clear message, and the process is ended for real (a stuck background thread would otherwise keep it running).
    import faulthandler
    import os

    limit = int(os.environ.get("SYNC_MAX_SECONDS", 28 * 60))
    dump_after = max(limit - 30, 1)
    began = datetime.now(UTC)
    faulthandler.dump_traceback_later(dump_after, exit=False)

    async def _print_stacks() -> None:
        await asyncio.sleep(dump_after)
        print(f"--- the sync is still running after {dump_after} s: where each task is waiting ---", flush=True)
        for t in asyncio.all_tasks():
            t.print_stack(limit=8)

    watcher = asyncio.create_task(_print_stacks())
    try:
        summary = await asyncio.wait_for(
            run_sync(
                sites=None if args.site == "all" else [args.site],
                brand_limit=args.brand_limit,
                refresh=not args.cached,
                job_id=job_id,
            ),
            timeout=limit,
        )
    except TimeoutError:
        log.error("The sync did not finish within %s minutes and was stopped", limit // 60)
        try:
            async with db.get_session_factory()() as s:
                await s.execute(
                    text(
                        "update jobs set status = 'failed', last_error = :m "
                        "where type = 'daily_sync' and status = 'running' and locked_at >= :t0"
                    ),  # only the job this run started or adopted, never another sync that happens to be running
                    {"m": f"Stopped after {max(limit // 60, 1)} minutes (see the run log for where it was stuck)", "t0": began},
                )
                await s.commit()
        except Exception:  # noqa: BLE001
            log.exception("could not mark the stopped sync job as failed")
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)
    finally:
        watcher.cancel()
        faulthandler.cancel_dump_traceback_later()
    log.info("Daily sync complete: %s", summary)
    # Return 0 so GitHub Actions marks the scheduled/dispatched sync as succeeded.
    # Non-fatal branding skips or 404s are recorded in DB and notified via notify.alert.
    return 0


async def cmd_clean_local(_) -> int:
    """Delete every PDF kept on this machine (dry-run previews, test copies). The files that matter live in Backblaze.
    `.storage/` (the dev fallback) is only cleared when Backblaze is configured, so it can never hold the one copy."""
    import shutil

    from app.core.config import ROOT, get_settings

    freed = 0
    targets = [ROOT / "data" / "branded-preview"]
    if get_settings().storage_configured:
        targets.append(ROOT / ".storage")
    for t in targets:
        if t.exists():
            freed += sum(f.stat().st_size for f in t.rglob("*") if f.is_file())
            shutil.rmtree(t, ignore_errors=True)
            print(f"removed {t}")
    print(f"freed {freed / 1048576:.1f} MB")
    return 0


async def cmd_ocr_papers(args) -> int:
    """Read the text of scanned papers (PDFs that are only pictures) so their pages have real content. Run on this machine."""
    try:
        import rapidocr  # noqa: F401
    except ImportError:
        print("OCR is not installed here. Run:  pip install rapidocr onnxruntime")
        return 1
    from app.ingest.ocr import ocr_scanned_papers

    async with db.get_session_factory()() as s:
        result = await ocr_scanned_papers(
            s, limit=args.limit, max_pages=args.max_pages, exam=args.exam, dry_run=args.dry_run, retry_skipped=args.retry_skipped
        )
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


async def cmd_storage_clean(args) -> int:
    """Remove thumbnails, stray files and old versions from the bucket (see app/ingest/storage_clean.py)."""
    from app.ingest.storage_clean import clean_storage

    async with db.get_session_factory()() as s:
        result = await clean_storage(s, dry_run=args.dry_run, drop_thumbs=args.thumbs, lifecycle=args.lifecycle)
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


async def cmd_promote_covers(args) -> int:
    """Build the finished PDF of the most viewed papers in advance (see app/ingest/promote.py)."""
    from app.ingest.promote import promote_top

    async with db.get_session_factory()() as s:
        result = await promote_top(s, top=args.top, dry_run=not args.apply)
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


async def cmd_new_bucket_sync(args) -> int:
    """Keep the finished PDFs of the most viewed papers in the new bucket (see app/ingest/new_bucket.py)."""
    from app.ingest.new_bucket import sync_new_bucket

    async with db.get_session_factory()() as s:
        result = await sync_new_bucket(
            s,
            top=args.top,
            apply=args.apply,
            rebuild=args.rebuild,
            bucket=args.bucket,
            only_new=args.only_new,
            skip_old=args.skip_old,
            workers=args.workers,
            slugs=[x.strip() for x in open(args.slugs_file, encoding='utf-8').read().split() if x.strip()] if args.slugs_file else None,
        )
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


async def cmd_rollup_events(args) -> int:
    """Summarize old analytics events into the new bucket, then delete their detail (see app/services/rollup.py)."""
    from app.services.rollup import ArchiveUnavailable, run_rollup

    async with db.get_session_factory()() as s:
        try:
            result = await run_rollup(s, apply=args.apply, keep_days=args.keep_days)
        except ArchiveUnavailable as e:
            print(f"cannot reach the summaries in the new bucket: {e}")
            return 1
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


async def cmd_purge_old_data(args) -> int:
    """Delete idle support chats (7+ days) and the audit log (see app/services/retention.py)."""
    from app.services.retention import purge_old_data

    async with db.get_session_factory()() as s:
        result = await purge_old_data(s, apply=args.apply)
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


async def cmd_daily_outreach(args) -> int:
    """The daily Telegram channel posts written by the language model (see app/outreach). Dry run unless --apply."""
    from app.outreach import telegram_posts

    async with db.get_session_factory()() as s:
        sent = await telegram_posts.run(s, apply=args.apply, count=args.posts)
    print(f"posts {'sent' if args.apply else 'written (nothing sent)'}: {sent}")
    return 0


async def cmd_chat_replies(args) -> int:
    """Answer new support-chat messages with the language model (at most 10 a day). Dry run unless --apply."""
    from app.outreach import chat_replies

    async with db.get_session_factory()() as s:
        n = await chat_replies.run(s, apply=args.apply)
    print(f"chats {'answered' if args.apply else 'written (nothing sent)'}: {n}")
    return 0


async def cmd_paper_articles(args) -> int:
    """Write the overview shown on the most visited paper pages (see app/outreach/paper_articles.py). Dry run unless --apply."""
    from app.outreach import paper_articles

    async with db.get_session_factory()() as s:
        result = await paper_articles.run(s, top=args.top, apply=args.apply, refresh=args.refresh)
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


async def cmd_page_intros(args) -> int:
    """Write short introductions for the exam, course, semester and subject pages (see app/outreach/page_intros.py)."""
    from pathlib import Path

    from app.outreach import page_intros

    async with db.get_session_factory()() as s:
        result = await page_intros.run(s, kind=args.kind, top=args.top, out_dir=Path(args.out), apply=args.apply)
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


async def cmd_seed(_) -> int:
    async with db.get_session_factory()() as s:
        print(await seed(s))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the pipeline")
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("--due", action="store_true", help="every enabled source whose schedule is due")
    g.add_argument("--source", metavar="ID", help="one source by id")
    r.add_argument("--run-id", help="adopt this queued crawl_runs row (set by admin 'Run now')")
    r.add_argument("--force", action="store_true", help="reprocess unchanged papers too")
    for name in ("seo-sync", "digest", "weekly-report", "link-check", "seed", "check"):
        sub.add_parser(name)
    sc = sub.add_parser("scrape", help="scrape uoronline / pyqonline listing pages into data/scraped/")
    sc.add_argument("site", choices=["uoronline", "rtuonline", "pyqonline", "rajasthanboard", "all"], nargs="?", default="all")
    sc.add_argument("--only", help="comma separated course/exam slugs, for a quick run")
    sc.add_argument("--refresh", action="store_true", help="ignore the on-disk page cache")
    sc.add_argument("--verify-pdfs", action="store_true", help="HEAD every PDF link (slow, polite)")
    sc.add_argument("--rate", type=float, default=2.0, help="requests per second (default 2)")
    im = sub.add_parser("import", help="load data/scraped/ into Postgres")
    im.add_argument("site", choices=["uoronline", "rtuonline", "pyqonline", "rajasthanboard", "all"], nargs="?", default="all")
    ca = sub.add_parser("create-admin", help="create or promote an admin account")
    ca.add_argument("email")
    ca.add_argument("password")
    br = sub.add_parser("brand", help="brand source PDFs (watermark + cover pages) and store them")
    br.add_argument("--site", choices=["uoronline", "rtuonline", "pyqonline", "rajasthanboard"])
    br.add_argument("--exam", help="only this exam slug, e.g. neet")
    br.add_argument("--course", help="only this course slug, e.g. bca")
    br.add_argument("--slug", help="only this paper slug")
    br.add_argument("--slug-like", help="only papers matching this substring in their slug, e.g. class-12")
    br.add_argument("--limit", type=int)
    br.add_argument("--offset", type=int, default=0, help="skip the first N candidates (preview a different batch)")
    br.add_argument("--force", action="store_true", help="also redo papers that are already branded")
    br.add_argument("--dry-run", action="store_true", help="write previews to data/branded-preview/ and change nothing")
    br.add_argument("--workers", type=int, help="parallel downloads (default BRAND_WORKERS)")
    sm = sub.add_parser("seo-meta", help="write SEO title/description/keywords for papers that have none")
    repair = sub.add_parser("repair-metadata", help="preview evidenced year/kind repairs (no changes unless --apply)")
    repair.add_argument("--apply", action="store_true", help="apply the reviewed repairs and refresh page issues")
    sm.add_argument("--force", action="store_true", help="rebuild all, overwriting edited metadata")
    sy = sub.add_parser("sync", help="the daily job: scrape, import, flag missing, SEO metadata, brand a batch, refresh the website")
    sy.add_argument("site", choices=["uoronline", "rtuonline", "pyqonline", "rajasthanboard", "all"], nargs="?", default="all")
    sy.add_argument("--brand-limit", type=int, default=150, help="how many new PDFs to brand in this run (0 = none)")
    sy.add_argument("--cached", action="store_true", help="reuse cached listing pages instead of fetching them again")
    sy.add_argument("--job-id", help="adopt this queued daily_sync job")
    sc = sub.add_parser("storage-clean", help="remove thumbnails, stray files and old versions from the Backblaze bucket")
    sc.add_argument("--dry-run", action="store_true", help="show what would be removed, change nothing")
    sc.add_argument("--thumbs", action="store_true", help="also remove the thumbnails (unused) and clear them in the database")
    sc.add_argument("--lifecycle", action="store_true", help="set the bucket to keep only the last version of a file")
    oc = sub.add_parser("ocr-papers", help="read the text of scanned papers (no text layer) with OCR; run on this machine, not on Render")
    oc.add_argument("--limit", type=int, help="stop after this many papers")
    oc.add_argument("--max-pages", type=int, default=6, help="read at most this many pages of each paper (default 6)")
    oc.add_argument("--exam", help="only papers of this exam slug, e.g. uni-rajasthanboard")
    oc.add_argument("--dry-run", action="store_true", help="show what would be saved, change nothing")
    oc.add_argument("--retry-skipped", action="store_true", help="try again the papers that gave no readable text before")
    pc = sub.add_parser("promote-covers", help="build the finished PDF (with covers) of the most viewed papers in advance")
    pc.add_argument("--top", type=int, default=100, help="how many of the most viewed papers (default 100)")
    pc.add_argument("--apply", action="store_true", help="really replace the stored files (without it nothing is changed)")
    nb = sub.add_parser("new-bucket-sync", help="keep the finished PDFs of the most viewed papers in the new Backblaze bucket")
    nb.add_argument("--top", type=int, default=100, help="how many of the most viewed papers in total (default 100; later 500)")
    nb.add_argument("--apply", action="store_true", help="really upload and mark them (without it nothing is changed)")
    nb.add_argument("--bucket", choices=("new", "third", "both"), default="new", help="which extra bucket(s) to fill (default: new)")
    nb.add_argument("--only-new", action="store_true", help="select only papers not yet in either bucket 2 or bucket 3")
    nb.add_argument("--skip-old", action="store_true", help="do not try to update the first (old) bucket")
    nb.add_argument("--workers", type=int, default=5, help="parallel downloads/uploads (default 5)")
    nb.add_argument("--slugs-file", help="a text file with one paper slug per line: only these papers are moved")
    nb.add_argument("--rebuild", action="store_true", help="redo papers already in the new bucket (after the covers changed)")
    ru = sub.add_parser("rollup-events", help="store daily analytics summaries in the new bucket and delete old event detail")
    ru.add_argument("--apply", action="store_true", help="really store and delete (without it nothing is changed)")
    ru.add_argument("--keep-days", type=int, default=3, help="days of detailed events to keep in the database (default 3)")
    po = sub.add_parser("purge-old-data", help="delete support chats idle for 7+ days and the audit log")
    po.add_argument("--apply", action="store_true", help="really delete (without it nothing is changed)")
    do = sub.add_parser("daily-outreach", help="write (and with --apply send) the daily Telegram channel posts")
    do.add_argument("--posts", type=int, default=2, help="how many posts (default 2)")
    do.add_argument("--apply", action="store_true", help="really send them (without it only prints them)")
    cr = sub.add_parser("chat-replies", help="answer new support-chat messages with the language model (max 10 a day)")
    cr.add_argument("--apply", action="store_true", help="really post the replies (without it only prints them)")
    pa = sub.add_parser("paper-articles", help="write the overview shown on the most visited paper pages")
    pa.add_argument("--top", type=int, default=300, help="how many of the most visited papers without an overview (default 300)")
    pa.add_argument("--apply", action="store_true", help="really save them (without it nothing is saved)")
    pa.add_argument("--refresh", action="store_true", help="redo overviews that have no 'questions from this paper' list yet")
    pi = sub.add_parser("page-intros", help="write the introduction shown on exam, course, semester and subject pages")
    pi.add_argument("--kind", choices=("exam", "course", "term", "subject"), required=True)
    pi.add_argument("--top", type=int, default=100, help="how many of the busiest pages of this kind (default 100)")
    pi.add_argument("--out", required=True, help="folder of the website's src/content/intros")
    pi.add_argument("--apply", action="store_true", help="really save them (without it nothing is saved)")
    sub.add_parser("clean-local", help="delete PDFs kept on this machine (previews); files live in Backblaze")
    lm = sub.add_parser("learn-mark", help="save a watermark picture so it is removed wherever it appears in a page")
    lm.add_argument("--pdf", required=True)
    lm.add_argument("--page", type=int, default=1, help="page number, starting at 1")
    lm.add_argument("--rect", required=True, help="x0,y0,x1,y1 in PDF points around the watermark")
    lm.add_argument("--name", required=True)
    lm.add_argument("--ship", action="store_true", help="store it in app/pdf/marks (committed) instead of data/marks")
    demo = sub.add_parser("demo-data", help="sample papers for local testing (dev only)")
    demo.add_argument("--remove", action="store_true", help="delete the sample papers again")
    args = p.parse_args(argv)
    setup_logging()
    handler = {
        "repair-metadata": cmd_repair_metadata,
        "run": cmd_run, "seo-sync": cmd_seo_sync, "digest": cmd_digest, "weekly-report": cmd_weekly,
        "link-check": cmd_link_check, "seed": cmd_seed, "check": cmd_check, "scrape": cmd_scrape, "import": cmd_import, "learn-mark": cmd_learn_mark, "sync": cmd_sync, "clean-local": cmd_clean_local, "storage-clean": cmd_storage_clean, "promote-covers": cmd_promote_covers, "rollup-events": cmd_rollup_events, "purge-old-data": cmd_purge_old_data, "daily-outreach": cmd_daily_outreach, "chat-replies": cmd_chat_replies, "paper-articles": cmd_paper_articles, "page-intros": cmd_page_intros, "new-bucket-sync": cmd_new_bucket_sync, "ocr-papers": cmd_ocr_papers, "seo-meta": cmd_seo_meta, "brand": cmd_brand, "create-admin": cmd_create_admin, "demo-data": cmd_demo_data,
    }[args.cmd]

    async def _main() -> int:
        try:
            return await handler(args)
        finally:
            await db.get_engine().dispose()

    return asyncio.run(_main())


if __name__ == "__main__":
    sys.exit(main())
