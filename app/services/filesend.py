"""Send a stored PDF to a client: a signed storage link normally, the Telegram backup copy when storage cannot supply it.

The link is only handed out after a quick check that the object is really there, so a missing or unreachable file never
becomes a dead link in the visitor's browser. If the check fails and the file has a Telegram backup, the backup is fetched
and sent straight to the client; when storage itself still answers (the object was just lost), it is also put back.

Files stored without their cover pages (`needs_covers`) are read, wrapped in the front and back cover and sent by the API
itself, from storage or from the Telegram copy alike. The finished PDFs are kept in a small in-memory cache, so a paper that
was just served is served again at once.

Order of attempts: the THIRD bucket (`file.in_third_bucket`), then the NEW bucket (`file.in_new_bucket`), then the old bucket
(the logic below), then the Telegram backup. A bucket that does not hold the paper, or refuses, is skipped.

Once a paper has been built and sent, the finished PDF REPLACES the stored one (same key, so storage does not grow) and the
file is marked as carrying its covers: every later visitor is sent a signed storage link and the PDF no longer travels
through the API (Render counts each byte it sends against a small monthly allowance). The untouched original stays in the
Telegram backup channel. The replacement only happens after that Telegram copy has been checked against the file's SHA-256
(or created from the original), so there is never a moment when the original exists nowhere else.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime

import pymupdf
from fastapi import Response
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import update
from starlette.background import BackgroundTask

from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.models import File
from app.db.session import get_session_factory
from app.pdf.branding import _path as add_covers_path
from app.pdf.branding import add_covers
from app.services import backups, covers, notify
from app.services.storage import (
    LocalStorage,
    aget,
    ahead,
    aput,
    asigned_url,
    bucket_head,
    bucket_signed_url,
    get_extra_storage,
    get_storage,
    sha256_hex,
)

log = logging.getLogger(__name__)

# Serving from the Telegram backup is a normal fallback (for example when Backblaze's daily request allowance is used up), not an
# emergency: it is logged, and the owner gets ONE short Telegram message (no e-mail) at most every 30 minutes.
NOTICE_EVERY_SECONDS = 1800
_backup_served = 0
_last_notice = 0.0

# Every request to Backblaze counts against a free daily allowance (see services/seo.py). A file seen to exist is not looked up
# again for a few hours, so a popular paper costs one request per download instead of two.
PRESENT_FOR_SECONDS = 6 * 3600
_present_until: dict[str, float] = {}

CACHE_LIMIT_BYTES = 40 * 1024 * 1024  # a free Render instance has 512 MB: keep the cache small
_cache: OrderedDict[str, bytes] = OrderedDict()
_cache_bytes = 0


def _cache_get(key: str) -> bytes | None:
    data = _cache.get(key)
    if data is not None:
        _cache.move_to_end(key)
    return data


def _cache_put(key: str, data: bytes) -> None:
    global _cache_bytes
    if len(data) > CACHE_LIMIT_BYTES // 4:  # one big file must not push everything else out
        return
    if key in _cache:
        _cache_bytes -= len(_cache.pop(key))
    _cache[key] = data
    _cache_bytes += len(data)
    while _cache_bytes > CACHE_LIMIT_BYTES and _cache:
        _cache_bytes -= len(_cache.popitem(last=False)[1])


def _disposition(filename: str | None, inline: bool) -> str:
    return "inline" if inline or not filename else f'attachment; filename="{filename}"'


def _pdf(data: bytes, filename: str | None, inline: bool, background: BackgroundTask | None = None) -> Response:
    return Response(
        content=data, media_type="application/pdf",
        headers={"Content-Disposition": _disposition(filename, inline), "Cache-Control": "no-store"},
        background=background,
    )


# ---- Noticing a bucket that stopped answering (for example its daily request allowance is used up).
# A signed link is only checked when it is handed out; if the bucket refuses later, the visitor's browser would get the error.
# So every bucket is probed with a real request at least every PROBE_EVERY_SECONDS, and when a probe fails the bucket is skipped
# for TRIP_SECONDS: requests then go straight to the next source (new -> old -> Telegram) without waiting for it.
PROBE_EVERY_SECONDS = 120
TRIP_SECONDS = 300
_probe_at: dict[str, float] = {}
_tripped_until: dict[str, float] = {}


def _skip(bucket: str) -> bool:
    return _tripped_until.get(bucket, 0.0) > time.monotonic()


# When either bucket refuses a request (normally its daily allowance, which Backblaze resets at 00:00 UTC), visitors without an
# account get no free downloads for the rest of that UTC day: signed-in visitors keep working, and the Telegram backup serves
# them. The day is remembered here, so the rule ends by itself when the day changes.
_limit_day: str | None = None


def _utc_day() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def storage_limit_reached() -> bool:
    """True from the first storage refusal until 00:00 UTC (when Backblaze's daily allowance starts again)."""
    return _limit_day == _utc_day()


def _trip(bucket: str) -> None:
    global _limit_day
    _limit_day = _utc_day()
    _tripped_until[bucket] = time.monotonic() + TRIP_SECONDS
    _probe_at[bucket] = 0.0
    log.warning("%s bucket stopped answering: skipping it for %d s", bucket, TRIP_SECONDS)


def _probe_due(bucket: str) -> bool:
    now = time.monotonic()
    if now >= _probe_at.get(bucket, 0.0):
        _probe_at[bucket] = now + PROBE_EVERY_SECONDS
        return True
    return False


# ---- The extra buckets ("third", then "new"): a finished copy of the most downloaded papers, tried before the old bucket.
NEW_PRESENT_SECONDS = 6 * 3600
NEW_ABSENT_SECONDS = 120  # a file that is not there is not looked up again for a while; the next source is used meanwhile
_new_present_until: dict[tuple[str, str], float] = {}
_new_failed_until: dict[tuple[str, str], float] = {}


async def _bucket_link(name: str, file, filename: str | None, inline: bool, ttl: int) -> Response | None:
    """A signed link to the finished copy in the bucket `name`, or None (anything wrong: the caller tries the next source)."""
    if get_extra_storage(name) is None or _skip(name):
        return None
    key, now = file.r2_key, time.monotonic()
    mark = (name, key)
    if _new_failed_until.get(mark, 0.0) > now:
        return None
    try:
        if _probe_due(name) or _new_present_until.get(mark, 0.0) <= now:
            if await bucket_head(name, key) is None:
                _new_failed_until[mark] = now + NEW_ABSENT_SECONDS
                _new_present_until.pop(mark, None)
                log.warning("%s is marked as being in the %s bucket but is not there", key, name)
                return None
            if len(_new_present_until) > 5000:
                _new_present_until.clear()
            _new_present_until[mark] = now + NEW_PRESENT_SECONDS
        url = await bucket_signed_url(name, key, ttl, filename, inline)
    except Exception:  # noqa: BLE001 - bucket down, over its allowance, or keys wrong: the next source takes over
        _trip(name)
        _new_present_until.pop(mark, None)
        log.warning("%s bucket could not serve %s: trying the next source", name, key, exc_info=True)
        return None
    return RedirectResponse(url, status_code=302) if url else None


# ---- Replacing the stored paper by the finished one (see the module docstring).
_promoting: set[object] = set()
_invalidators: list[Callable[[], None]] = []


def on_file_changed(fn: Callable[[], None]) -> None:
    """Register a callback run after a stored file was replaced (the router forgets its short-lived file lookups)."""
    _invalidators.append(fn)


async def _promote(file, original: bytes | None, merged: bytes) -> bool:
    """Make the finished PDF the stored copy, but only when the original is safe in the Telegram backup.
    Returns True when the stored file was replaced."""
    if file.id in _promoting:
        return False
    _promoting.add(file.id)
    try:
        s = get_settings()
        if not backups.telegram_enabled(s):
            return False  # nothing safe to fall back on: never replace the only copy
        sha = getattr(file, "sha256", None)
        backup_id, message_id = file.backup_telegram_file_id, None
        if backup_id:
            try:
                saved = await asyncio.to_thread(backups.fetch_from_telegram, s, backup_id)
            except Exception:  # noqa: BLE001
                log.warning("telegram backup of %s could not be read: keeping the stored copy", file.r2_key, exc_info=True)
                return False
            if not sha or sha256_hex(saved) != sha:
                log.warning("telegram backup of %s does not match the stored file: keeping the stored copy", file.r2_key)
                return False
        else:
            if original is None or not sha or sha256_hex(original) != sha:
                return False  # no verified original at hand: build every time rather than risk it
            try:
                made = await asyncio.to_thread(
                    backups.backup_to_telegram, s, original, f"{file.id}.pdf", f"original {file.r2_key}"
                )
            except Exception:  # noqa: BLE001
                log.warning("could not back up %s to Telegram: keeping the stored copy", file.r2_key, exc_info=True)
                return False
            backup_id, message_id = made.file_id, made.message_id
        await aput(file.r2_key, merged)
        values: dict = {"needs_covers": False, "size_bytes": len(merged)}
        if message_id is not None:
            values.update(backup_telegram_file_id=backup_id, backup_telegram_message_id=message_id)
        async with get_session_factory()() as session:
            await session.execute(update(File).where(File.id == file.id, File.needs_covers.is_(True)).values(**values))
            await session.commit()
        for fn in _invalidators:
            fn()
        log.info("stored the finished copy of %s (original kept in Telegram)", file.r2_key)
        return True
    except Exception:  # noqa: BLE001 - the visitor already has the file; the next one just builds it again
        log.warning("could not store the finished copy of %s", file.r2_key, exc_info=True)
        return False
    finally:
        _promoting.discard(file.id)


def _promote_task(storage, file, original: bytes | None, merged: bytes) -> BackgroundTask | None:
    return None if isinstance(storage, LocalStorage) else BackgroundTask(_promote, file, original, merged)


async def _with_covers(file: File, data: bytes, cache_key: str, chosen: covers.CoverSet) -> bytes:
    try:
        merged = await asyncio.to_thread(add_covers, data, get_settings(), chosen.front, chosen.back)
    except Exception:  # noqa: BLE001
        log.exception("could not add the cover pages to %s", file.r2_key)
        raise ApiError(503, "File temporarily unavailable") from None
    _cache_put(cache_key, merged)
    return merged


async def _note_backup_served() -> None:
    global _backup_served, _last_notice
    _backup_served += 1
    now = time.monotonic()
    if now - _last_notice < NOTICE_EVERY_SECONDS:
        return
    count, _backup_served, _last_notice = _backup_served, 0, now
    await notify.telegram(
        f"ℹ️ {count} paper(s) were sent from the Telegram backup because storage did not answer "
        "(usually Backblaze's daily request allowance). Visitors still get their file."
    )


def _has_covers(data: bytes, s) -> bool:
    """True when this PDF already carries our front cover (its first page has the cover's links)."""
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            have = {link.get("uri") for link in doc[0].get_links() if link.get("uri")}
        with pymupdf.open(add_covers_path(s.cover_front_path)) as cover:
            ours = {link.get("uri") for link in cover[0].get_links() if link.get("uri")}
        return len(ours) >= 3 and len(have & ours) >= 3
    except Exception:  # noqa: BLE001 - cannot tell: assume the covers are there, never add them twice
        return True


async def _telegram_bytes(file: File, storage_reachable: bool) -> bytes | None:
    s = get_settings()
    if not (file.backup_telegram_file_id and backups.telegram_enabled(s)):
        return None
    try:
        data = await asyncio.to_thread(backups.fetch_from_telegram, s, file.backup_telegram_file_id)
    except Exception:  # noqa: BLE001
        log.exception("telegram backup fetch failed for %s", file.r2_key)
        return None
    log.warning("served %s from the Telegram backup (storage could not supply it)", file.r2_key)
    await _note_backup_served()
    if storage_reachable:  # the object is missing, not the service: put it back
        try:
            await aput(file.r2_key, data)
        except Exception:  # noqa: BLE001
            log.warning("could not restore %s to storage", file.r2_key, exc_info=True)
    return data


def _object_missing(error: Exception) -> bool:
    """True when storage answered and said the object does not exist (as opposed to being unreachable)."""
    code = str(getattr(error, "response", {}).get("Error", {}).get("Code", ""))
    return code in ("NoSuchKey", "404", "NotFound")


async def file_response(
    file: File, *, filename: str | None = None, inline: bool = False, ttl: int = 300, allow_backup: bool = True
) -> Response:
    """`allow_backup=False`: never send the file through this server from the Telegram backup. Used for the free in-page preview:
    when the buckets refuse, the preview is simply unavailable instead of every visitor pulling a whole PDF through Render, whose
    monthly bandwidth is small (a signed-in download may still use the backup)."""
    for name, flag in (("third", "in_third_bucket"), ("new", "in_new_bucket")):
        if getattr(file, flag, False):
            link = await _bucket_link(name, file, filename, inline, ttl)
            if link is not None:
                return link
    storage = get_storage()
    if isinstance(storage, LocalStorage) and not file.needs_covers:
        return FileResponse(
            storage.path_for(file.r2_key), media_type="application/pdf", filename=filename,
            content_disposition_type="inline" if inline else "attachment",
        )

    if file.needs_covers:
        # The API builds this PDF (stored paper + covers). Look in the cache first, then read storage directly: a separate
        # "does it exist" request would only add a round trip before the read that tells us the same thing.
        chosen = await covers.current_covers()  # the admin's covers, or the shipped defaults (cached for 30 s)
        cache_key = f"{file.id}:{chosen.version}"
        hit = _cache_get(cache_key)
        if hit is not None:
            return _pdf(hit, filename, inline, _promote_task(storage, file, None, hit))
        reachable = True
        if _skip("old"):
            reachable = False
        else:
            try:
                original = await aget(file.r2_key)
                merged = await _with_covers(file, original, cache_key, chosen)
                return _pdf(merged, filename, inline, _promote_task(storage, file, original, merged))
            except ApiError:
                raise
            except Exception as e:  # noqa: BLE001
                reachable = _object_missing(e)
                if not reachable:
                    _trip("old")
                log.warning("could not read %s from storage", file.r2_key, exc_info=not reachable)
        data = await _telegram_bytes(file, reachable) if allow_backup else None
        if data is not None:
            merged = await _with_covers(file, data, cache_key, chosen)
            return _pdf(merged, filename, inline, _promote_task(storage, file, data, merged))
        raise ApiError(503, "File temporarily unavailable")

    # Older files that carry their covers inside: hand out a short-lived signed link (checked first).
    reachable = True
    present = False
    if _skip("old"):
        reachable = False
    else:
        try:
            if _present_until.get(file.r2_key, 0.0) > time.monotonic() and not _probe_due("old"):
                present = True
            else:
                present = await ahead(file.r2_key) is not None
                if present:
                    if len(_present_until) > 5000:  # bounded memory on a small instance
                        _present_until.clear()
                    _present_until[file.r2_key] = time.monotonic() + PRESENT_FOR_SECONDS
        except Exception:  # noqa: BLE001 - storage unreachable or erroring
            log.warning("storage check failed for %s", file.r2_key, exc_info=True)
            _trip("old")
            present, reachable = False, False
    if present:
        url = await asigned_url(file.r2_key, ttl, filename, inline)
        if url:
            return RedirectResponse(url, status_code=302)
    data = await _telegram_bytes(file, reachable) if allow_backup else None
    if data is not None:
        # The Telegram copy of a paper we have already finished is its original, without covers: add them here.
        if not await asyncio.to_thread(_has_covers, data, get_settings()):
            chosen = await covers.current_covers()
            data = await _with_covers(file, data, f"{file.id}:{chosen.version}", chosen)
        return _pdf(data, filename, inline)
    raise ApiError(503, "File temporarily unavailable")
