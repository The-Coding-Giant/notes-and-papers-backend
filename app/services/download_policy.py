"""Who may download without an account (set by the admin under Settings -> Downloads before login).

Setting `download_access` (all parts optional, defaults below):
  free_enabled           true: a visitor without an account gets `free_count` downloads, then must log in. false: login first.
  free_count             how many papers (0-20).
  login_on_storage_error true: once Backblaze (any bucket) refuses a request, visitors without an account must log in until
                         00:00 UTC, when Backblaze's daily allowance starts again (see services/filesend.py).
"""

from __future__ import annotations

import time

from app.db.models import Setting
from app.db.session import get_session_factory

KEY = "download_access"
DEFAULTS = {"free_enabled": True, "free_count": 2, "login_on_storage_error": True}
CACHE_SECONDS = 30
_cache: tuple[float, dict] | None = None


def clean(value: object) -> dict:
    """The stored value with every part checked; anything missing or odd falls back to the default."""
    v = value if isinstance(value, dict) else {}
    count = v.get("free_count", DEFAULTS["free_count"])
    count = count if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 20 else DEFAULTS["free_count"]
    return {
        "free_enabled": v["free_enabled"] if isinstance(v.get("free_enabled"), bool) else DEFAULTS["free_enabled"],
        "free_count": count,
        "login_on_storage_error": v["login_on_storage_error"] if isinstance(v.get("login_on_storage_error"), bool) else DEFAULTS["login_on_storage_error"],
    }


def forget() -> None:
    global _cache
    _cache = None


async def get() -> dict:
    """The current policy (cached for 30 s). Never raises: on a database problem the last known or the default policy is used."""
    global _cache
    if _cache and time.monotonic() - _cache[0] < CACHE_SECONDS:
        return _cache[1]
    try:
        async with get_session_factory()() as session:
            row = await session.get(Setting, KEY)
        policy = clean(row.value if row else None)
    except Exception:  # noqa: BLE001
        policy = _cache[1] if _cache else dict(DEFAULTS)
    _cache = (time.monotonic(), policy)
    return policy
