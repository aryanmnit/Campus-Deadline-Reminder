"""Async engine and session factory.

The DSN is the same one Alembic uses; psycopg3 serves both the sync migration
path and the async application path.
"""

from collections.abc import AsyncIterator, Mapping
from typing import Any, cast

from sqlalchemy import CursorResult, Executable
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_engine(database_url: str, *, echo: bool = False) -> AsyncEngine:
    """Build the async engine.

    ``pool_pre_ping`` costs one round trip per checkout and buys immunity to
    connections killed by a Postgres restart, which happens routinely in local
    Docker use.
    """
    return create_async_engine(
        database_url,
        echo=echo,
        pool_pre_ping=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def execute_rowcount(
    session: AsyncSession,
    statement: Executable,
    params: Mapping[str, Any] | None = None,
) -> int:
    """Execute a DML statement and return the number of rows it affected.

    ``rowcount`` lives on ``CursorResult``, which ``AsyncSession.execute`` is not
    typed to return; this keeps the cast in one place instead of at every call.
    """
    result = await session.execute(statement, params)
    return cast(CursorResult[Any], result).rowcount or 0


async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Yield a session and commit it, rolling back on any exception."""
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
