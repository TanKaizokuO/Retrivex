"""Async engine, session factory and the per-request session dependency."""

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from retrivex.config import Settings


def create_unpooled_engine(settings: Settings) -> AsyncEngine:
    """An engine that opens a connection per use (nothing to dispose). For the usage ledger, which
    must not wait for the pool while its caller holds a pooled connection."""
    return create_async_engine(
        settings.database_url, echo=False, poolclass=NullPool, hide_parameters=True
    )


def create_engine(settings: Settings) -> AsyncEngine:
    """Create the async engine (connects lazily)."""
    return create_async_engine(
        settings.database_url,
        echo=False,
        hide_parameters=True,  # bound values stay out of error text (see `safe_errors`)
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Session factory bound to `engine`."""
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, rolled back on error, closed always."""
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with sessionmaker() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
