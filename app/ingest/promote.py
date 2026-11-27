"""Pre-build the finished PDF (stored paper + front and back cover) of the most downloaded papers.

Without this, the first visitor of each paper waits while the API builds it, and until then every download is sent by the API
itself. The most downloaded papers are done in advance, so their visitors get a storage link from the start.

For each paper: read the stored file, check it against its recorded SHA-256, build the finished PDF with the current covers,
then hand both to `filesend._promote`, which only replaces the stored file after the original has been verified in (or copied
to) the Telegram backup channel. `--dry-run` builds and measures everything but changes nothing.
"""

from __future__ import annotations

import asyncio
import types
from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import File, Paper, PaperStatus
from app.pdf.branding import add_covers
from app.services import covers, filesend
from app.services.storage import aget, ahead, sha256_hex


async def promote_top(
    session: AsyncSession, *, top: int = 100, dry_run: bool = True, log: Callable[[str], None] = print
) -> dict:
    downloads = func.max(Paper.download_count).label("downloads")
    rows = (
        await session.execute(
            select(File.id, File.sha256, File.r2_key, File.backup_telegram_file_id, File.size_bytes, downloads, func.min(Paper.slug))
            .join(Paper, Paper.file_id == File.id)
            .where(File.needs_covers.is_(True), Paper.status == PaperStatus.published)
            .group_by(File.id)
            .order_by(downloads.desc())
            .limit(top)
        )
    ).all()
    chosen = await covers.current_covers()
    s = get_settings()
    log(f"covers in use: version {chosen.version} ({'admin-uploaded' if chosen.front or chosen.back else 'shipped defaults'}); "
        f"{len(rows)} paper files selected, {'DRY RUN (nothing is changed)' if dry_run else 'APPLYING'}")
    out = {"selected": len(rows), "replaced": 0, "skipped": 0, "failed": 0, "bytes_before": 0, "bytes_after": 0}
    for i, (fid, sha, key, backup_id, _size, count, slug) in enumerate(rows, 1):
        tag = f"[{i}/{len(rows)}] {slug} ({count} downloads)"
        try:
            original = await aget(key)
        except Exception as e:  # noqa: BLE001
            out["failed"] += 1
            log(f"{tag}: cannot read {key}: {e}")
            continue
        if sha256_hex(original) != sha:
            out["skipped"] += 1
            log(f"{tag}: SKIPPED, the stored file does not match its recorded fingerprint")
            continue
        merged = await asyncio.to_thread(add_covers, original, s, chosen.front, chosen.back)
        if dry_run:
            out["bytes_before"] += len(original)
            out["bytes_after"] += len(merged)
            log(f"{tag}: {len(original) / 1024:.0f} KB -> {len(merged) / 1024:.0f} KB, telegram backup: {'yes' if backup_id else 'to be created'}")
            continue
        file = types.SimpleNamespace(id=fid, r2_key=key, backup_telegram_file_id=backup_id, sha256=sha, needs_covers=True)
        if await filesend._promote(file, original, merged):
            stored = await ahead(key)
            if stored != len(merged):
                out["failed"] += 1
                log(f"{tag}: WARNING, stored size {stored} differs from the finished file {len(merged)}")
                continue
            out["replaced"] += 1
            out["bytes_before"] += len(original)
            out["bytes_after"] += len(merged)
            log(f"{tag}: replaced, {len(original) / 1024:.0f} KB -> {len(merged) / 1024:.0f} KB, original kept in Telegram")
        else:
            out["skipped"] += 1
            log(f"{tag}: SKIPPED, the original could not be verified in Telegram (stored file left as it was)")
    return out
