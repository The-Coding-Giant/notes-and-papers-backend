"""Per-IP sliding-window rate limiting, in memory.

Good enough for a single Render instance (docs/projectflow.md section 5A). Move to Redis/Upstash before
running more than one instance. Usage: `dependencies=[Depends(rate_limit("search", 60, 60))]`.
"""

from __future__ import annotations

import hashlib
import time
from collections import defaultdict, deque

from fastapi import Request

from app.core.config import get_settings
from app.core.errors import ApiError

_hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)


def client_ip(request: Request) -> str:
    if get_settings().trust_proxy:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def ip_hash(request: Request) -> str:
    """Stored in downloads.ip_hash; salted so it cannot be reversed with a rainbow table of IPv4 space."""
    salt = get_settings().internal_api_token or "pyq"
    return hashlib.sha256(f"{salt}:{client_ip(request)}".encode()).hexdigest()[:32]


def reset() -> None:
    _hits.clear()


def rate_limit(bucket: str, limit: int, window_seconds: int):
    async def dep(request: Request) -> None:
        if not get_settings().rate_limits_enabled:
            return
        now = time.monotonic()
        q = _hits[(bucket, client_ip(request))]
        while q and now - q[0] > window_seconds:
            q.popleft()
        if len(q) >= limit:
            retry = max(1, int(window_seconds - (now - q[0])))
            raise ApiError(429, "Too many requests. Please slow down.", headers={"Retry-After": str(retry)})
        q.append(now)

    return dep
