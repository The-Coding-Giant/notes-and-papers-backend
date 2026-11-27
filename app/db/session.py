from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

_engine: AsyncEngine | None = None
_factory: async_sessionmaker[AsyncSession] | None = None


def make_engine(url: str | None = None, *, pooler: bool | None = None) -> AsyncEngine:
    s = get_settings()
    url = url or s.effective_database_url
    use_pooler = s.uses_pooler if pooler is None else pooler
    kwargs: dict = {"pool_pre_ping": True}
    if use_pooler:
        # Supabase's transaction pooler (pgbouncer) cannot reuse server-side prepared statements.
        kwargs["connect_args"] = {"statement_cache_size": 0, "prepared_statement_cache_size": 0}
        # The database (Supabase, Seoul) is far from the API (Render, Oregon): every query waits ~150 ms for the round trip, so a
        # connection is busy for a long time and 10 of them (the old 5 + 5) ran out under a few dozen concurrent requests.
        # This is the transaction pooler (port 6543): idle client connections cost the database nothing, so allow more.
        kwargs["pool_size"] = 15
        kwargs["max_overflow"] = 25
        kwargs["pool_timeout"] = 30
    return create_async_engine(url, **kwargs)


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = make_engine()
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _factory
    if _factory is None:
        _factory = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _factory


def configure(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Swap the global engine (tests, CLI with an explicit URL)."""
    global _engine, _factory
    _engine = engine
    _factory = async_sessionmaker(engine, expire_on_commit=False)
    return _factory


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency. The caller commits; an exception rolls back."""
    async with get_session_factory()() as session:
        yield session
