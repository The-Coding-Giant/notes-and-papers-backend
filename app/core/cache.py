"""A small in-memory cache for the public, read-only pages of the API.

The website (and Google's crawler through it) asks for the same catalogue pages again and again, and each one costs
several database round trips on a free 512 MB instance. Answers for anonymous GET requests are kept for a short time,
so a burst of visitors costs one database query, not hundreds. Nothing user-specific, downloads, search or anything
under /admin, /me or /auth is ever cached.
"""

from __future__ import annotations

import time
from collections import OrderedDict

from starlette.types import ASGIApp, Message, Receive, Scope, Send

TTL = 120  # seconds an answer is reused. New papers show up within this time (the nightly sync also refreshes the site).
MAX_ENTRIES = 300
MAX_BODY = 400_000  # bytes: bigger answers (long lists) are not kept, they would eat the memory
CACHEABLE = (
    "/universities", "/courses/", "/terms/", "/subjects/", "/papers", "/catalog", "/exams", "/stats",
    "/features", "/seo/sitemap/", "/notes", "/redirects/",
)


def _cacheable(path: str, api_prefix: str) -> bool:
    if not path.startswith(api_prefix):
        return False
    rest = path[len(api_prefix):]
    if rest.endswith("/download") or rest.startswith(("/admin", "/me", "/auth", "/internal")):
        return False
    return rest.startswith(CACHEABLE)


class PublicCacheMiddleware:
    def __init__(self, app: ASGIApp, api_prefix: str = "/api/v1") -> None:
        self.app, self.prefix = app, api_prefix
        self.store: OrderedDict[bytes, tuple[float, int, list[tuple[bytes, bytes]], bytes]] = OrderedDict()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "GET" or not _cacheable(scope["path"], self.prefix):
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        if b"authorization" in headers or b"range" in headers:
            await self.app(scope, receive, send)
            return
        key = scope["path"].encode() + b"?" + scope.get("query_string", b"") + b"|" + headers.get(b"accept-encoding", b"") + b"|" + headers.get(b"origin", b"")
        hit = self.store.get(key)
        now = time.monotonic()
        if hit and now - hit[0] < TTL:
            self.store.move_to_end(key)
            _, status, hdrs, body = hit
            await send({"type": "http.response.start", "status": status, "headers": [*hdrs, (b"x-cache", b"HIT")]})
            await send({"type": "http.response.body", "body": body})
            return

        start: Message | None = None
        chunks: list[bytes] = []
        size = 0

        async def capture(message: Message) -> None:
            nonlocal start, size
            if message["type"] == "http.response.start":
                if message["status"] == 200 and not any(k.lower() == b"cache-control" for k, _ in message["headers"]):
                    # Lets Cloudflare (with a cache rule on this host) or any other cache keep the answer for the same time.
                    message = {**message, "headers": [*message["headers"], (b"cache-control", f"public, max-age={TTL}".encode())]}
                start = message
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                size += len(chunks[-1])
                if not message.get("more_body", False) and start and start["status"] == 200 and size <= MAX_BODY:
                    kept = [(k, v) for k, v in start["headers"] if k.lower() not in (b"x-request-id", b"content-length")]
                    body = b"".join(chunks)
                    kept.append((b"content-length", str(len(body)).encode()))
                    self.store[key] = (time.monotonic(), 200, kept, body)
                    while len(self.store) > MAX_ENTRIES:
                        self.store.popitem(last=False)
            await send(message)

        await self.app(scope, receive, capture)
