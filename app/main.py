from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.core.traffic import TrafficMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core import errors
from app.core.cache import PublicCacheMiddleware
from app.core.config import get_settings
from app.core.logging import RequestContextMiddleware, setup_logging
from app.db import session as db
from app.routers import admin, auth, dev, internal, me, ops, public

API_PREFIX = "/api/v1"
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    setup_logging()
    s = get_settings()
    if s.is_production:
        errors, warnings = s.production_problems()
        for w in warnings:
            log.warning("production config: %s", w)
        if errors:
            raise RuntimeError("Refusing to start in production: " + "; ".join(errors))
    yield
    await db.get_engine().dispose()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title="Notes & Papers API",
        version="0.1.0",
        description="Rajasthan University previous-year papers: public API, user API, admin API.",
        lifespan=lifespan,
        # The interactive docs are for development; in production they would only help someone probing the API.
        docs_url=None if s.is_production else "/docs",
        redoc_url=None if s.is_production else "/redoc",
        openapi_url=None if s.is_production else "/openapi.json",
    )
    errors.install(app)

    origins = {s.site_url}
    if not s.is_production:
        origins |= {"http://localhost:3010", "http://127.0.0.1:3010", "http://localhost:3000", "http://127.0.0.1:3000"}
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(origins),
        allow_credentials=False,  # auth is a Bearer header, not cookies
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Retry-After"],
        max_age=600,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(PublicCacheMiddleware, api_prefix=API_PREFIX)  # a cache hit skips everything else
    app.add_middleware(TrafficMiddleware)  # outermost: counts every byte that leaves the API

    # Health checks for uptime monitors. HEAD is answered too, because UptimeRobot's free plan sends HEAD by default.
    @app.api_route("/healthz", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/health", methods=["GET", "HEAD"], include_in_schema=False)
    async def healthz():
        # Liveness only, no database call: cheap enough to be hit every minute (also keeps a sleeping Render instance awake).
        return {"status": "ok"}

    @app.api_route("/health/ready", methods=["GET", "HEAD"], include_in_schema=False)
    async def health_ready():
        # Readiness: the database answers. A monitor on this URL also keeps a free Supabase project from pausing.
        try:
            async with db.get_session_factory()() as session:
                await asyncio.wait_for(session.execute(text("select 1")), timeout=8)
        except Exception:  # noqa: BLE001 - any failure means "not ready"
            return JSONResponse({"status": "database unavailable"}, status_code=503)
        return {"status": "ok", "database": "ok"}

    app.include_router(auth.router, prefix=API_PREFIX, tags=["auth"])
    app.include_router(public.router, prefix=API_PREFIX, tags=["public"])
    app.include_router(ops.public, prefix=API_PREFIX, tags=["events"])
    app.include_router(ops.admin, prefix=f"{API_PREFIX}/admin", tags=["admin"])
    app.include_router(me.router, prefix=API_PREFIX, tags=["me"])
    app.include_router(admin.router, prefix=f"{API_PREFIX}/admin", tags=["admin"])
    app.include_router(internal.router, prefix=f"{API_PREFIX}/internal", tags=["internal"])
    if s.dev_auth_enabled:
        app.include_router(dev.router, prefix=API_PREFIX, tags=["dev"])
    return app


app = create_app()
