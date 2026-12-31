"""Keep the finished PDF (paper + front and back cover) of the most viewed papers in an extra Backblaze bucket: the NEW
(second) one, with bucket="third" the THIRD one, or with bucket="both" BOTH extra buckets.

Papers marked `files.in_third_bucket` are served from Bucket 3 first, then Bucket 2 (`files.in_new_bucket`), then Bucket 1
and Telegram (see services/filesend.py). Running with `--only-new` skips everything already in Bucket 2 or Bucket 3 so `--top 100`
moves the next 100 unmigrated most-viewed papers without overlapping existing ones.

For each paper, in this order of trust:
  1. the Telegram backup, accepted only when its SHA-256 equals the one recorded for the file (so it is the untouched original);
  2. otherwise the old bucket's copy (unless `--skip-old` is set).
If the PDF does not carry our cover pages yet, they are added (current covers). The result must carry the covers, is uploaded to
the target bucket(s) under the SAME key, its size is read back, and only then is the database row marked.
`--dry-run` (no `--apply`) builds and measures everything and changes nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import File, Paper, PaperStatus
from app.db.session import get_session_factory
from app.pdf.branding import add_covers
from app.services import backups, covers
from app.services.filesend import _has_covers
from app.services.storage import aget, ahead, aput, bucket_head, bucket_put, get_extra_storage, sha256_hex


async def _source(s, key: str, sha: str, backup_id: str | None, *, skip_old: bool = False) -> tuple[bytes | None, str]:
    """The bytes to build from, and where they came from."""
    if backup_id and backups.telegram_enabled(s):
        try:
            data = await asyncio.to_thread(backups.fetch_from_telegram, s, backup_id)
            if sha256_hex(data) == sha:
                return data, "telegram original"
        except Exception:  # noqa: BLE001 - try the old bucket
            pass
    if skip_old:
        return None, "telegram unavailable (old bucket skipped)"
    try:
        return await aget(key), "old bucket"
    except Exception:  # noqa: BLE001
        return None, "unreadable"


async def _upload_one_bucket(bucket_name: str, key: str, data: bytes) -> tuple[str, bool, str | None]:
    try:
        await bucket_put(bucket_name, key, data)
        stored = await bucket_head(bucket_name, key)
    except Exception as e:  # noqa: BLE001
        return bucket_name, False, f"upload to {bucket_name} bucket: {e}"
    if stored != len(data):
        return bucket_name, False, f"{bucket_name} bucket reports {stored} bytes, expected {len(data)}"
    return bucket_name, True, None


async def least_filled_bucket(session: AsyncSession) -> str:
    """The extra bucket ("new" = bucket 2, "third" = bucket 3) holding the fewest papers, among those that are set up.
    New PDFs go there, so the load spreads instead of piling onto one bucket. Bucket 1 is left out: it already holds everything."""
    st = get_settings()
    counts: dict[str, int] = {}
    for name, flag, ok in (("new", File.in_new_bucket, st.new_storage_configured), ("third", File.in_third_bucket, st.third_storage_configured)):
        if ok:
            counts[name] = (await session.execute(select(func.count()).select_from(File).where(flag.is_(True)))).scalar_one()
    return min(counts, key=counts.get) if counts else ""


async def sync_new_bucket(
    session: AsyncSession, *, top: int = 100, apply: bool = False, rebuild: bool = False, bucket: str = "new",
    only_new: bool = False, skip_old: bool = False, workers: int = 5, slugs: list[str] | None = None,
    log: Callable[[str], None] = print
) -> dict:
    s = get_settings()
    if bucket not in ("new", "third", "both"):
        raise ValueError("bucket must be 'new', 'third', or 'both'")
    target_buckets = ("new", "third") if bucket == "both" else (bucket,)
    for b in target_buckets:
        if get_extra_storage(b) is None:
            raise RuntimeError(
                f"The {b} bucket is not configured: set {b.upper()}_BACKBLAZE_KEY_ID, "
                f"{b.upper()}_BACKBLAZE_APPLICATION_KEY, {b.upper()}_BACKBLAZE_BUCKET and {b.upper()}_BACKBLAZE_ENDPOINT."
            )

    views = func.max(Paper.view_count).label("views")
    stmt = (
        select(
            File.id,
            File.sha256,
            File.r2_key,
            File.backup_telegram_file_id,
            File.in_new_bucket,
            File.in_third_bucket,
            File.needs_covers,
            views,
            func.min(Paper.slug),
        )
        .join(Paper, Paper.file_id == File.id)
        .where(Paper.status == PaperStatus.published)
    )
    if only_new:
        stmt = stmt.where(File.in_new_bucket.is_(False), File.in_third_bucket.is_(False))
    if slugs:  # only these papers (for example the ones requested most in the last hours), whatever their rank
        stmt = stmt.where(Paper.slug.in_(slugs))
    rows = (
        await session.execute(
            stmt.group_by(File.id)
            .order_by(views.desc(), File.id)
            .limit(top)
        )
    ).all()
    chosen = await covers.current_covers()
    log(
        f"covers: version {chosen.version}; bucket={bucket}; "
        f"{'only unmigrated ' if only_new else ''}top {top} papers selected: {len(rows)}; "
        f"{'APPLYING' if apply else 'DRY RUN (nothing is uploaded or changed)'}{'; REBUILD' if rebuild else ''}"
    )

    out = {"selected": len(rows), "already": 0, "uploaded": 0, "failed": 0, "bytes": 0}
    sem = asyncio.Semaphore(max(1, workers))
    db_lock = asyncio.Lock()

    async def process_one(idx: int, row) -> None:
        fid, sha, key, backup_id, in_new, in_third, needs, count, slug = row
        tag = f"[{idx}/{len(rows)}] {slug} ({count} views)"
        already_done = (in_new and in_third) if bucket == "both" else (in_third if bucket == "third" else in_new)
        if already_done and not rebuild:
            out["already"] += 1
            return

        needed_buckets = (
            target_buckets
            if rebuild
            else tuple(b for b in target_buckets if not (in_new if b == "new" else in_third))
        )
        async with sem:
            data, origin = await _source(s, key, sha, backup_id, skip_old=skip_old)
            if data is None:
                out["failed"] += 1
                log(f"{tag}: FAILED, {origin}")
                return
            if not await asyncio.to_thread(_has_covers, data, s):
                try:
                    data = await asyncio.to_thread(add_covers, data, s, chosen.front, chosen.back)
                except Exception as e:  # noqa: BLE001
                    out["failed"] += 1
                    log(f"{tag}: FAILED, covers could not be added: {e}")
                    return
            if not await asyncio.to_thread(_has_covers, data, s):
                out["failed"] += 1
                log(f"{tag}: FAILED, the finished PDF does not carry the covers (not uploaded)")
                return
            if not apply:
                out["bytes"] += len(data)
                log(f"{tag}: would upload {len(data) / 1024:.0f} KB -> {','.join(needed_buckets)} (from {origin})")
                return

            results = await asyncio.gather(*(_upload_one_bucket(b, key, data) for b in needed_buckets))
            values: dict = {}
            failed_msgs: list[str] = []
            for b_name, ok, err in results:
                if ok:
                    values["in_third_bucket" if b_name == "third" else "in_new_bucket"] = True
                elif err:
                    failed_msgs.append(err)

            note = ""
            if not failed_msgs and not skip_old and needs and origin == "telegram original":
                try:
                    await aput(key, data)
                    if await ahead(key) == len(data):
                        values.update(needs_covers=False, size_bytes=len(data))
                        note = " + old bucket finished too"
                except Exception as e:  # noqa: BLE001
                    note = f" (old bucket copy not updated: {type(e).__name__})"

        if values:
            async with db_lock:
                async with get_session_factory()() as db:
                    await db.execute(update(File).where(File.id == fid).values(**values))
                    await db.commit()

        if failed_msgs:
            out["failed"] += 1
            log(f"{tag}: FAILED, {'; '.join(failed_msgs)}")
            return

        out["uploaded"] += 1
        out["bytes"] += len(data)
        log(f"{tag}: uploaded {len(data) / 1024:.0f} KB -> {','.join(needed_buckets)} (from {origin}){note}")

    await asyncio.gather(*(process_one(i, r) for i, r in enumerate(rows, 1)))

    out["in_new_bucket_total"] = (
        await session.execute(select(func.count()).select_from(File).where(File.in_new_bucket.is_(True)))
    ).scalar_one()
    out["in_third_bucket_total"] = (
        await session.execute(select(func.count()).select_from(File).where(File.in_third_bucket.is_(True)))
    ).scalar_one()
    out["either_bucket_total"] = (
        await session.execute(
            select(func.count()).select_from(File).where((File.in_new_bucket.is_(True)) | (File.in_third_bucket.is_(True)))
        )
    ).scalar_one()
    return out
