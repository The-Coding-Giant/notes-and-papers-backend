"""Send a stored PDF to a client: a signed storage link normally, the Telegram backup copy when storage cannot supply it.

The link is only handed out after a quick check that the object is really there, so a missing or unreachable file never
becomes a dead link in the visitor's browser. If the check fails and the file has a Telegram backup, the backup is fetched
and sent straight to the client; when storage itself still answers (the object was just lost), it is also put back.

Files stored without their cover pages (`needs_covers`) are read, wrapped in the front and back cover and sent by the API
itself, from storage or from the Telegram copy alike. The finished PDFs are kept in a small in-memory cache, so a paper that
was just served is served again at once.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict

from fastapi import Response
from fastapi.responses import FileResponse, RedirectResponse

from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.models import File
from app.pdf.branding import add_covers
from app.services import backups, covers, notify
from app.services.storage import LocalStorage, aget, ahead, aput, asigned_url, get_storage

log = logging.getLogger(__name__)
_alerted: set[str] = set()  # one alert per file per process, not one per visitor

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


def _pdf(data: bytes, filename: str | None, inline: bool) -> Response:
    return Response(
        content=data, media_type="application/pdf",
        headers={"Content-Disposition": _disposition(filename, inline), "Cache-Control": "no-store"},
    )


async def _with_covers(file: File, data: bytes, cache_key: str, chosen: covers.CoverSet) -> bytes:
    try:
        merged = await asyncio.to_thread(add_covers, data, get_settings(), chosen.front, chosen.back)
    except Exception:  # noqa: BLE001
        log.exception("could not add the cover pages to %s", file.r2_key)
        raise ApiError(503, "File temporarily unavailable") from None
    _cache_put(cache_key, merged)
    return merged


async def _telegram_bytes(file: File, storage_reachable: bool) -> bytes | None:
    s = get_settings()
    if not (file.backup_telegram_file_id and backups.telegram_enabled(s)):
        return None
    try:
        data = await asyncio.to_thread(backups.fetch_from_telegram, s, file.backup_telegram_file_id)
    except Exception:  # noqa: BLE001
        log.exception("telegram backup fetch failed for %s", file.r2_key)
        return None
    log.error("served %s from the Telegram backup (storage could not supply it)", file.r2_key)
    if file.r2_key not in _alerted:
        _alerted.add(file.r2_key)
        await notify.alert("A file was served from the Telegram backup", f"{file.r2_key} was not available in storage.")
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


async def file_response(file: File, *, filename: str | None = None, inline: bool = False, ttl: int = 300) -> Response:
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
            return _pdf(hit, filename, inline)
        reachable = True
        try:
            return _pdf(await _with_covers(file, await aget(file.r2_key), cache_key, chosen), filename, inline)
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001
            reachable = _object_missing(e)
            log.warning("could not read %s from storage", file.r2_key, exc_info=not reachable)
        data = await _telegram_bytes(file, reachable)
        if data is not None:
            return _pdf(await _with_covers(file, data, cache_key, chosen), filename, inline)
        raise ApiError(503, "File temporarily unavailable")

    # Older files that carry their covers inside: hand out a short-lived signed link (checked first).
    reachable = True
    try:
        if _present_until.get(file.r2_key, 0.0) > time.monotonic():
            present = True
        else:
            present = await ahead(file.r2_key) is not None
            if present:
                if len(_present_until) > 5000:  # bounded memory on a small instance
                    _present_until.clear()
                _present_until[file.r2_key] = time.monotonic() + PRESENT_FOR_SECONDS
    except Exception:  # noqa: BLE001 - storage unreachable or erroring
        log.warning("storage check failed for %s", file.r2_key, exc_info=True)
        present, reachable = False, False
    if present:
        url = await asigned_url(file.r2_key, ttl, filename, inline)
        if url:
            return RedirectResponse(url, status_code=302)
    data = await _telegram_bytes(file, reachable)
    if data is not None:
        return _pdf(data, filename, inline)
    raise ApiError(503, "File temporarily unavailable")
