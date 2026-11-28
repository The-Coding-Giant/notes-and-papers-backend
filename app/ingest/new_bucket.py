"""Keep the finished PDF (paper + front and back cover) of the most downloaded papers in an extra Backblaze bucket: the NEW
(second) one or, with bucket="third", the THIRD one (marks `files.in_third_bucket` instead of `files.in_new_bucket`).

Papers marked `files.in_new_bucket` are served from the new bucket first (see services/filesend.py); a paper that is not marked
is served from the old bucket as before. Running this again with a bigger `--top` (100, then 500, ...) adds the next papers;
papers already done are skipped unless `--rebuild` is given (use it after the cover pages were changed).

For each paper, in this order of trust:
  1. the Telegram backup, accepted only when its SHA-256 equals the one recorded for the file (so it is the untouched original);
  2. otherwise the old bucket's copy.
If the PDF does not carry our cover pages yet, they are added (current covers). The result must carry the covers, is uploaded to
the new bucket under the SAME key as in the old bucket, its size is read back, and only then is the database row marked.
`--dry-run` (no `--apply`) builds and measures everything and changes nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import File, Paper, PaperStatus
from app.pdf.branding import add_covers
from app.services import backups, covers
from app.services.filesend import _has_covers
from app.services.storage import aget, ahead, aput, bucket_head, bucket_put, get_extra_storage, sha256_hex


async def _source(s, key: str, sha: str, backup_id: str | None) -> tuple[bytes | None, str]:
    """The bytes to build from, and where they came from."""
    if backup_id and backups.telegram_enabled(s):
        try:
            data = await asyncio.to_thread(backups.fetch_from_telegram, s, backup_id)
            if sha256_hex(data) == sha:
                return data, "telegram original"
        except Exception:  # noqa: BLE001 - try the old bucket
            pass
    try:
        return await aget(key), "old bucket"
    except Exception:  # noqa: BLE001
        return None, "unreadable"


async def sync_new_bucket(
    session: AsyncSession, *, top: int = 100, apply: bool = False, rebuild: bool = False, bucket: str = "new",
    log: Callable[[str], None] = print
) -> dict:
    s = get_settings()
    if bucket not in ("new", "third"):
        raise ValueError("bucket must be 'new' or 'third'")
    flag = File.in_third_bucket if bucket == "third" else File.in_new_bucket
    flag_name = "in_third_bucket" if bucket == "third" else "in_new_bucket"
    if get_extra_storage(bucket) is None:
        raise RuntimeError(f"The {bucket} bucket is not configured: set {bucket.upper()}_BACKBLAZE_KEY_ID, "
                           f"{bucket.upper()}_BACKBLAZE_APPLICATION_KEY, {bucket.upper()}_BACKBLAZE_BUCKET and {bucket.upper()}_BACKBLAZE_ENDPOINT.")
    downloads = func.max(Paper.download_count).label("downloads")
    views = func.max(Paper.view_count).label("views")
    rows = (
        await session.execute(
            select(File.id, File.sha256, File.r2_key, File.backup_telegram_file_id, flag, File.needs_covers, downloads, func.min(Paper.slug))
            .join(Paper, Paper.file_id == File.id)
            .where(Paper.status == PaperStatus.published)
            .group_by(File.id)
            .order_by(downloads.desc(), views.desc())
            .limit(top)
        )
    ).all()
    chosen = await covers.current_covers()
    log(f"covers: version {chosen.version}; top {top} papers selected: {len(rows)}; "
        f"{'APPLYING' if apply else 'DRY RUN (nothing is uploaded or changed)'}{'; REBUILD' if rebuild else ''}")
    out = {"selected": len(rows), "already": 0, "uploaded": 0, "failed": 0, "bytes": 0}
    for i, (fid, sha, key, backup_id, done, needs, count, slug) in enumerate(rows, 1):
        tag = f"[{i}/{len(rows)}] {slug} ({count} downloads)"
        if done and not rebuild:
            out["already"] += 1
            continue
        data, origin = await _source(s, key, sha, backup_id)
        if data is None:
            out["failed"] += 1
            log(f"{tag}: FAILED, the file could not be read from Telegram or the old bucket")
            continue
        if not await asyncio.to_thread(_has_covers, data, s):
            try:
                data = await asyncio.to_thread(add_covers, data, s, chosen.front, chosen.back)
            except Exception as e:  # noqa: BLE001
                out["failed"] += 1
                log(f"{tag}: FAILED, covers could not be added: {e}")
                continue
        if not await asyncio.to_thread(_has_covers, data, s):
            out["failed"] += 1
            log(f"{tag}: FAILED, the finished PDF does not carry the covers (not uploaded)")
            continue
        if not apply:
            out["bytes"] += len(data)
            log(f"{tag}: would upload {len(data) / 1024:.0f} KB (from the {origin})")
            continue
        try:
            await bucket_put(bucket, key, data)
            stored = await bucket_head(bucket, key)
        except Exception as e:  # noqa: BLE001
            out["failed"] += 1
            log(f"{tag}: FAILED, upload to the bucket: {e}")
            continue
        if stored != len(data):
            out["failed"] += 1
            log(f"{tag}: FAILED, the bucket reports {stored} bytes, expected {len(data)}")
            continue
        values: dict = {flag_name: True}
        note = ""
        # Also finish the old bucket's copy, so that if the new bucket ever fails the old one hands out a link instead of the
        # API building the PDF. Only when the original is verified in Telegram (it is the source here, checked by its SHA-256).
        if needs and origin == "telegram original":
            try:
                await aput(key, data)
                if await ahead(key) == len(data):
                    values.update(needs_covers=False, size_bytes=len(data))
                    note = " + old bucket finished too"
            except Exception as e:  # noqa: BLE001 - the new bucket copy is in place; the old one stays as it was
                note = f" (old bucket copy not updated: {type(e).__name__})"
        await session.execute(update(File).where(File.id == fid).values(**values))
        await session.commit()
        out["uploaded"] += 1
        out["bytes"] += len(data)
        log(f"{tag}: uploaded {len(data) / 1024:.0f} KB (from the {origin}) and marked{note}")
    total = (await session.execute(select(func.count()).select_from(File).where(flag.is_(True)))).scalar_one()
    out[f"{flag_name}_total"] = total
    return out
