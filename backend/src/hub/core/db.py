"""Async SQLAlchemy engine and session factory shared by the API and repositories."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from hub.core.settings import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    return create_async_engine(get_settings().sqlalchemy_async_url, pool_pre_ping=True)


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request."""
    async with get_sessionmaker()() as session:
        yield session


@dataclass
class DatabaseStatus:
    server_version: str
    pgvector_version: str | None
    queue_ready: bool
    migration: str | None


async def check_database() -> DatabaseStatus:
    """Connect and report what Phase 0 needs: the server, pgvector, the job queue schema
    and the applied Alembic revision. Raises if the database is unreachable."""
    async with get_engine().connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT current_setting('server_version') AS server_version, "
                    "(SELECT extversion FROM pg_extension WHERE extname = 'vector') AS pgvector, "
                    "to_regclass('procrastinate_jobs') IS NOT NULL AS queue_ready, "
                    "to_regclass('alembic_version') IS NOT NULL AS has_alembic"
                )
            )
        ).one()
        migration = None
        if row.has_alembic:
            migration = (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one_or_none()
    return DatabaseStatus(row.server_version, row.pgvector, row.queue_ready, migration)
