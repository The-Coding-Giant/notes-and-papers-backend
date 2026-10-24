"""The front and back cover pages added to every paper.

By default the two PDFs shipped in `public/` are used. An admin can upload their own (Admin -> Covers): the file is kept in
storage under `covers/`, the settings table says which one is active, and because covers are added when a paper is served,
the change shows up on every stored paper straight away (after the short cache below).
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import pymupdf

from app.db.models import Setting
from app.db.session import get_session_factory
from app.services.storage import adelete, aget, aput

log = logging.getLogger(__name__)
Which = Literal["front", "back"]
SETTING_KEY = "covers"
STORE_KEY: dict[str, str] = {"front": "covers/front.pdf", "back": "covers/back.pdf"}
MAX_BYTES = 6 * 1024 * 1024
CACHE_SECONDS = 30


@dataclass(frozen=True)
class CoverSet:
    front: bytes | None = None  # None: use the shipped default
    back: bytes | None = None
    version: str = "default"  # changes whenever an admin changes a cover (part of the PDF cache key)


_cache: tuple[float, CoverSet] | None = None
_bytes: dict[str, tuple[str, bytes]] = {}  # which -> (sha256, pdf bytes) already read from storage


def forget() -> None:
    """Drop the short cache (called after an admin changes a cover)."""
    global _cache
    _cache = None


async def spec() -> dict:
    async with get_session_factory()() as session:
        row = await session.get(Setting, SETTING_KEY)
    return row.value if row and isinstance(row.value, dict) else {}


async def current_covers() -> CoverSet:
    """The covers to use right now. Never raises: if anything goes wrong the shipped defaults are used."""
    global _cache
    if _cache and time.monotonic() - _cache[0] < CACHE_SECONDS:
        return _cache[1]
    found: dict[str, bytes] = {}
    shas: dict[str, str] = {}
    try:
        for which, meta in (await spec()).items():
            if which not in STORE_KEY or not isinstance(meta, dict):
                continue
            shas[which] = str(meta.get("sha256", ""))[:10]
            have = _bytes.get(which)
            if have and have[0] == meta.get("sha256"):
                found[which] = have[1]
            else:
                data = await aget(meta.get("key") or STORE_KEY[which])
                _bytes[which] = (meta.get("sha256", ""), data)
                found[which] = data
    except Exception:  # noqa: BLE001
        log.warning("could not load the custom covers; using the defaults", exc_info=True)
        return _cache[1] if _cache else CoverSet()
    cs = CoverSet(front=found.get("front"), back=found.get("back"), version=f"{shas.get('front', 'd')}-{shas.get('back', 'd')}")
    _cache = (time.monotonic(), cs)
    return cs


def validate(pdf: bytes) -> dict:
    """Check an uploaded cover. Raises ValueError with a message an admin can act on."""
    if len(pdf) > MAX_BYTES:
        raise ValueError(f"The file is {len(pdf) / 1048576:.1f} MB; the limit is {MAX_BYTES // 1048576} MB.")
    if b"%PDF" not in pdf[:1024]:
        raise ValueError("That is not a PDF file.")
    try:
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ValueError("The PDF is password protected.")
            if doc.page_count < 1:
                raise ValueError("The PDF has no pages.")
            rect = doc[0].rect
            if not 0.4 <= rect.width / rect.height <= 2.5:
                raise ValueError("The first page has an unusual shape; use a normal page-shaped cover.")
            pages = doc.page_count
        from app.pdf.branding import cover_image_from_bytes

        cover_image_from_bytes(pdf)  # it must also render
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"The PDF could not be read: {e}") from e
    return {"pages": pages, "width": round(rect.width), "height": round(rect.height)}


async def save(which: Which, pdf: bytes, filename: str, actor: str | None) -> dict:
    info = validate(pdf)
    sha = hashlib.sha256(pdf).hexdigest()
    await aput(STORE_KEY[which], pdf, "application/pdf")
    meta = {
        "key": STORE_KEY[which], "sha256": sha, "size": len(pdf), "filename": filename[:120],
        "uploaded_at": datetime.now(UTC).isoformat(timespec="seconds"), "uploaded_by": actor, **info,
    }
    async with get_session_factory()() as session:
        row = await session.get(Setting, SETTING_KEY)
        value = dict(row.value) if row and isinstance(row.value, dict) else {}
        value[which] = meta
        if row is None:
            session.add(Setting(key=SETTING_KEY, value=value))
        else:
            row.value = value
        await session.commit()
    forget()
    return meta


async def reset(which: Which) -> bool:
    """Go back to the shipped default for one cover. Returns whether a custom cover was set."""
    async with get_session_factory()() as session:
        row = await session.get(Setting, SETTING_KEY)
        value = dict(row.value) if row and isinstance(row.value, dict) else {}
        had = which in value
        value.pop(which, None)
        if row is not None:
            row.value = value
            await session.commit()
    if had:
        try:
            await adelete(STORE_KEY[which])
        except Exception:  # noqa: BLE001 - the setting no longer points at it, so a leftover object is harmless
            log.warning("could not delete covers/%s.pdf", which, exc_info=True)
    _bytes.pop(which, None)
    forget()
    return had
