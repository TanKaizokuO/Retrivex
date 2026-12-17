"""Async Alembic environment. The URL is `config.attributes["sqlalchemy_url"]` or the settings."""

import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

import retrivex.db.models  # noqa: F401  (registers every model on Base.metadata)
from retrivex.config import get_settings
from retrivex.db.base import Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    override = config.attributes.get("sqlalchemy_url")
    return str(override) if override else get_settings().database_url


def run_migrations_offline() -> None:
    """Emit SQL without a connection."""
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
