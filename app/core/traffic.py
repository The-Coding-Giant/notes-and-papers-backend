"""A small meter of what the API sends out (Render counts outgoing bytes against its monthly allowance).

Kept in memory only, per UTC day, and shown to the admin (System status -> API traffic today): which endpoints send the most
bytes and which callers ask most. The website's own server and the proxy appear as a few addresses; a bot calling the API
directly shows up as its own address. Nothing is stored in the database and nothing leaves the server.
"""

from __future__ import annotations

from datetime import UTC, datetime

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_CALLERS = 400

_day = ""
_routes: dict[str, list[int]] = {}   # "GET /papers/{slug}" -> [requests, bytes]
_callers: dict[str, list] = {}       # ip -> [requests, bytes, user agent]
_total = [0, 0]


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _roll() -> None:
    global _day
    if _day != _today():
        _day = _today()
        _routes.clear()
        _callers.clear()
        _total[:] = [0, 0]


def _record(route: str, ip: str, ua: str, size: int) -> None:
    _roll()
    _total[0] += 1
    _total[1] += size
    r = _routes.setdefault(route, [0, 0])
    r[0] += 1
    r[1] += size
    c = _callers.get(ip)
    if c is None:
        if len(_callers) >= MAX_CALLERS:  # keep memory bounded: forget the smallest caller
            _callers.pop(min(_callers, key=lambda k: _callers[k][1]), None)
        c = _callers[ip] = [0, 0, ua]
    c[0] += 1
    c[1] += size


def snapshot(top: int = 15) -> dict:
    _roll()
    routes = sorted(_routes.items(), key=lambda kv: kv[1][1], reverse=True)[:top]
    callers = sorted(_callers.items(), key=lambda kv: kv[1][1], reverse=True)[:top]
    return {
        "day_utc": _day, "requests": _total[0], "bytes": _total[1],
        "routes": [{"route": k, "requests": v[0], "bytes": v[1]} for k, v in routes],
        "callers": [{"caller": k, "requests": v[0], "bytes": v[1], "agent": v[2]} for k, v in callers],
    }


class TrafficMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        sent = 0

        async def counting(message: Message) -> None:
            nonlocal sent
            if message["type"] == "http.response.body":
                sent += len(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, receive, counting)
        finally:
            route = getattr(scope.get("route"), "path", None) or scope["path"].rsplit("/", 1)[0] + "/*"
            headers = dict(scope["headers"])
            ip = (headers.get(b"cf-connecting-ip") or headers.get(b"x-forwarded-for", b"").split(b",")[0] or b"?").decode("latin-1").strip()
            ua = headers.get(b"user-agent", b"").decode("latin-1")[:70]
            _record(f"{scope['method']} {route}", ip, ua, sent)
