"""Async engine and session factory. No sync DB calls anywhere."""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from packages.core.config import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    """Get the cached async database engine."""
    settings = get_settings()
    return create_async_engine(
        settings.async_database_url,
        pool_pre_ping=True,
        # A failed statement's error then never repeats its bound values:
        # transcripts, résumé text and answers stay out of tracebacks (§10).
        hide_parameters=True,
        # Compiling a query takes longer than running any of ours: the counts on
        # the matches page took 139 ms with it and 48 ms without (2026-12-26).
        connect_args={"server_settings": {"jit": "off"}},
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Get the cached async session factory."""
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency. One session per request."""
    async with get_sessionmaker()() as session:
        yield session
