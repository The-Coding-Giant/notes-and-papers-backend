"""Send a stored PDF to a client: a signed storage link normally, the Telegram backup copy when storage cannot supply it.

The link is only handed out after a quick check that the object is really there, so a missing or unreachable file never
becomes a dead link in the visitor's browser. If the check fails and the file has a Telegram backup, the backup is fetched
and sent straight to the client; when storage itself still answers (the object was just lost), it is also put back.

Files stored without their cover pages (`needs_covers`) are read, wrapped in the front and back cover and sent by the API
itself, from storage or from the Telegram copy alike.
"""

from __future__ import annotations

import asyncio
import logging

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


def _disposition(filename: str | None, inline: bool) -> str:
    return "inline" if inline or not filename else f'attachment; filename="{filename}"'


async def _respond(file: File, data: bytes, filename: str | None, inline: bool) -> Response:
    if file.needs_covers:
        try:
            chosen = await covers.current_covers()  # the admin's covers, or the shipped defaults
            data = await asyncio.to_thread(add_covers, data, get_settings(), chosen.front, chosen.back)
        except Exception:  # noqa: BLE001
            log.exception("could not add the cover pages to %s", file.r2_key)
            raise ApiError(503, "File temporarily unavailable") from None
    return Response(
        content=data, media_type="application/pdf",
        headers={"Content-Disposition": _disposition(filename, inline), "Cache-Control": "no-store"},
    )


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


async def file_response(file: File, *, filename: str | None = None, inline: bool = False, ttl: int = 300) -> Response:
    storage = get_storage()
    if isinstance(storage, LocalStorage) and not file.needs_covers:
        return FileResponse(
            storage.path_for(file.r2_key), media_type="application/pdf", filename=filename,
            content_disposition_type="inline" if inline else "attachment",
        )
    reachable = True
    try:
        present = await ahead(file.r2_key) is not None
    except Exception:  # noqa: BLE001 - storage unreachable or erroring
        log.warning("storage check failed for %s", file.r2_key, exc_info=True)
        present, reachable = False, False
    if present:
        if not file.needs_covers:
            url = await asigned_url(file.r2_key, ttl, filename, inline)
            if url:
                return RedirectResponse(url, status_code=302)
        else:  # the covers are added here, so the bytes pass through the API
            try:
                return await _respond(file, await aget(file.r2_key), filename, inline)
            except ApiError:
                raise
            except Exception:  # noqa: BLE001
                log.warning("could not read %s from storage", file.r2_key, exc_info=True)
                reachable = False
    data = await _telegram_bytes(file, reachable)
    if data is not None:
        return await _respond(file, data, filename, inline)
    raise ApiError(503, "File temporarily unavailable")
