"""Who may download without an account (set by the admin under Settings -> Downloads before login).

Setting `download_access` (all parts optional, defaults below):
  free_enabled           true: a visitor without an account gets `free_count` downloads, then must log in. false: login first.
  free_count             how many papers (0-20).
  per_hour               the most papers one signed-in account may download in one hour (1-500, default 20).
  login_on_storage_error true: once Backblaze (any bucket) refuses a request, visitors without an account must log in until
                         00:00 UTC, when Backblaze's daily allowance starts again (see services/filesend.py).
"""

from __future__ import annotations

import time
import uuid
from collections import defaultdict, deque

from app.db.models import Setting
from app.db.session import get_session_factory

KEY = "download_access"
DEFAULTS = {"free_enabled": True, "free_count": 2, "login_on_storage_error": True, "per_hour": 20}
CACHE_SECONDS = 30
_cache: tuple[float, dict] | None = None


def clean(value: object) -> dict:
    """The stored value with every part checked; anything missing or odd falls back to the default."""
    v = value if isinstance(value, dict) else {}
    count = v.get("free_count", DEFAULTS["free_count"])
    count = count if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 20 else DEFAULTS["free_count"]
    per_hour = v.get("per_hour", DEFAULTS["per_hour"])
    per_hour = per_hour if isinstance(per_hour, int) and not isinstance(per_hour, bool) and 1 <= per_hour <= 500 else DEFAULTS["per_hour"]
    return {
        "per_hour": per_hour,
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


# ---- Downloads per hour for each signed-in account (memory only: it starts again when the server restarts).
HOUR = 3600
_hits: dict[uuid.UUID, deque[float]] = defaultdict(deque)


def hourly_wait(user_id: uuid.UUID, limit: int) -> int:
    """0 when this download is allowed (and counted); otherwise the seconds until the account may download again."""
    now = time.monotonic()
    q = _hits[user_id]
    while q and now - q[0] >= HOUR:
        q.popleft()
    if len(q) >= limit:
        return max(1, int(HOUR - (now - q[0])))
    q.append(now)
    if len(_hits) > 5000:  # bounded memory: forget accounts with nothing recent
        for k in [k for k, d in _hits.items() if not d or now - d[-1] >= HOUR]:
            _hits.pop(k, None)
    return 0
