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
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from hypothesis import HealthCheck, settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from api.config import Settings
from api.db import create_engine, create_session_factory
from api.mailer.fake import FakeMailer
from api.main import create_app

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
settings.register_profile(
    "fast",
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "project"))


TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"
DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://campus:campus@localhost:5432/campus_test"

#: Application settings that must never leak in from the developer's shell or a
#: local .env. A test asserting documented defaults has to see a clean slate.
_APP_ENV_VARS = (
    "DATABASE_URL",
    "JWT_SECRET",
    "UNSUBSCRIBE_SECRET",
    "SESSION_TTL_SECONDS",
    "BCRYPT_COST",
    "COOKIE_SECURE",
    "ALLOWED_EMAIL_DOMAINS",
    "CLAIM_BATCH_SIZE",
    "POLL_INTERVAL_SECONDS",
    "LEASE_SECONDS",
    "MAILER_TIMEOUT_SECONDS",
    "MAILER_BACKEND",
    "BREVO_API_KEY",
    "MAIL_FROM_EMAIL",
    "MAIL_FROM_NAME",
    "FAKE_MAILER_FAILURE_RATE",
    "FAKE_MAILER_DELAY_SECONDS",
    "APP_BASE_URL",
    "ADMIN_EMAIL",
    "ADMIN_PASSWORD",
    "ADMIN_NAME",
)


@pytest.fixture(autouse=True)
def isolated_app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove ambient application configuration for the duration of each test.

    Two sources leak in otherwise:

    * the shell, e.g. exporting BCRYPT_COST=4 for a local smoke run;
    * the `.env` file the Docker stack uses, which sets POLL_INTERVAL_SECONDS=2
      and a DSN naming the in-network `postgres` host.

    Both would silently change what the configuration tests observe, so the
    dotenv source is switched off and the known variables are cleared.
    """
    from api.config import Settings, get_settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in _APP_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()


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
        "password_reset_tokens, rate_limit_events, deadlines, users "
        "RESTART IDENTITY CASCADE"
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


# --- Application fixtures ----------------------------------------------

TRUNCATE_ALL = text(
    "TRUNCATE delivery_logs, reminders, verification_tokens, "
    "rate_limit_events, deadlines, users RESTART IDENTITY CASCADE"
)


@pytest.fixture
def test_settings(database_url: str) -> Settings:
    """Settings for tests: cost 4 bcrypt, fake mailer, no Secure cookie."""
    return Settings(
        database_url=database_url,
        jwt_secret="test-jwt-secret-" + "x" * 24,
        unsubscribe_secret="test-unsub-secret-" + "y" * 24,
        bcrypt_cost=4,
        cookie_secure=False,
        mailer_backend="fake",
        app_base_url="http://testserver",
        session_ttl_seconds=3600,
    )


@pytest.fixture
def mailer() -> FakeMailer:
    return FakeMailer(failure_rate=0.0)


@pytest.fixture
async def app(
    engine: AsyncEngine, test_settings: Settings, mailer: FakeMailer
) -> AsyncIterator[FastAPI]:
    """An app wired to the test engine, with every table truncated around it.

    The lifespan is bypassed and state is set directly, so no ASGI lifespan
    helper package is needed.
    """
    factory = create_session_factory(engine)
    async with factory() as session:
        await session.execute(TRUNCATE_ALL)
        await session.commit()

    instance = create_app(settings=test_settings, mailer=mailer)
    instance.state.engine = engine
    instance.state.session_factory = factory
    try:
        yield instance
    finally:
        async with factory() as session:
            await session.execute(TRUNCATE_ALL)
            await session.commit()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http


@pytest.fixture
async def committing_session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session whose writes are visible to the API client's own sessions."""
    factory = create_session_factory(engine)
    async with factory() as session:
        yield session


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """The raw factory, for code that commits outside a request transaction."""
    return create_session_factory(engine)


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> Iterator[None] | None:
    """Mark every test that touches a database fixture as `integration`."""
    database_fixtures = {"db", "engine", "raw_connection", "truncated_db", "migrated_database"}
    for item in items:
        if database_fixtures & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.integration)
    return None
