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
        kwargs["pool_size"] = 5
        kwargs["max_overflow"] = 5
        # Fail in 10 s instead of making a visitor wait 30 s when every connection is busy.
        kwargs["pool_timeout"] = 10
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
