"""Pytest and Hypothesis configuration shared by every test.

Integration tests run against a real PostgreSQL 16 instance. SQLite is never
substituted: ``FOR UPDATE SKIP LOCKED`` does not exist there, and the entire
concurrency design would go untested.
"""

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator

import pytest
from hypothesis import HealthCheck, settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from api.db import create_engine, create_session_factory

# psycopg's async mode cannot drive Windows' default ProactorEventLoop. CI and
# the containers run Linux, so this only affects local development runs.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

#: Database-backed properties round-trip to PostgreSQL, which blows Hypothesis's
#: default 200ms per-example deadline, and some legitimately need the
#: function-scoped transactional session fixture.
settings.register_profile(
    "project",
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
settings.register_profile("fast", max_examples=25, deadline=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "project"))


TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"
DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://campus:campus@localhost:5432/campus_test"


def _test_database_url() -> str:
    url = os.environ.get(TEST_DATABASE_URL_ENV, DEFAULT_TEST_DATABASE_URL).strip()
    # Requirement 23.2: never substitute SQLite.
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError(
            f"{TEST_DATABASE_URL_ENV} must be a postgresql+psycopg DSN; got {url!r}. "
            "FOR UPDATE SKIP LOCKED does not exist outside PostgreSQL."
        )
    return url


@pytest.fixture(scope="session")
def database_url() -> str:
    return _test_database_url()


@pytest.fixture(scope="session")
def migrated_database(database_url: str) -> str:
    """Apply Alembic migrations to the test database once per session."""
    env = {**os.environ, "DATABASE_URL": database_url}
    # Fixed argv, no shell.
    result = subprocess.run(
        ["uv", "run", "alembic", "upgrade", "head"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(
            "alembic upgrade head failed. Is PostgreSQL running?\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return database_url


@pytest.fixture(scope="session")
async def engine(migrated_database: str) -> AsyncIterator[AsyncEngine]:
    created = create_engine(migrated_database)
    try:
        yield created
    finally:
        await created.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session wrapped in a transaction that is always rolled back.

    Each test therefore starts from the migrated-but-empty schema without the
    cost of recreating it.
    """
    async with engine.connect() as connection:
        transaction = await connection.begin()
        factory = create_session_factory(engine)
        async with factory(bind=connection) as session:
            try:
                yield session
            finally:
                await session.close()
                await transaction.rollback()


@pytest.fixture
async def raw_connection(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A rolled-back raw connection, for tests asserting on emitted SQL."""
    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            yield connection
        finally:
            await transaction.rollback()


@pytest.fixture
async def truncated_db(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A committing session for tests that need several real connections to see
    the same rows, such as the concurrency and lease tests.

    Truncates every domain table before and after, since nothing is rolled back.
    """
    factory = create_session_factory(engine)
    statement = text(
        "TRUNCATE delivery_logs, reminders, verification_tokens, "
        "rate_limit_events, deadlines, users RESTART IDENTITY CASCADE"
    )
    async with factory() as session:
        await session.execute(statement)
        await session.commit()
        try:
            yield session
        finally:
            await session.rollback()
            await session.execute(statement)
            await session.commit()


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> Iterator[None] | None:
    """Mark every test that touches a database fixture as `integration`."""
    database_fixtures = {"db", "engine", "raw_connection", "truncated_db", "migrated_database"}
    for item in items:
        if database_fixtures & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.integration)
    return None
