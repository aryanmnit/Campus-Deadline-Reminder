"""Row builders for tests.

These write through a committing session so the API's own request-scoped
sessions can see them.
"""

from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.security import hash_password
from api.timeutil import now_utc

#: bcrypt minimum; tests create hundreds of users.
TEST_COST = 4
DEFAULT_PASSWORD = "correct-horse-battery"

#: The one canonical truncation order, used by every fixture and test.
#:
#: TRUNCATE takes an AccessExclusiveLock on each table in the order listed, and
#: CASCADE pulls in anything referencing them. Two sessions truncating the same
#: tables in different orders deadlock, which is exactly what happened when
#: password_reset_tokens was added to some lists and reached only by cascade in
#: others. Ordering is therefore defined here and nowhere else.
ALL_TABLES = (
    "delivery_logs",
    "reminders",
    "verification_tokens",
    "password_reset_tokens",
    "rate_limit_events",
    "deadlines",
    "users",
)

#: Arbitrary, shared by every truncating session in the suite.
_TRUNCATE_LOCK_ID = 8_724_301

#: The advisory lock serialises truncation across connections.
#:
#: Several fixtures hold their own connection at once - the app's request
#: sessions, `committing_session`, `truncated_db` - and a consistent table order
#: alone is not enough when one of them is mid-transaction while another starts
#: truncating. The lock is transaction-scoped, so it is released by the commit
#: that follows and never leaks.
TRUNCATE_ALL = text(
    f"SELECT pg_advisory_xact_lock({_TRUNCATE_LOCK_ID}); "
    f"TRUNCATE {', '.join(ALL_TABLES)} RESTART IDENTITY CASCADE"
)


async def reset_database(session: AsyncSession) -> None:
    """Empty every table in the canonical order and commit."""
    await session.execute(TRUNCATE_ALL)
    await session.commit()


async def make_student(
    session: AsyncSession,
    *,
    email: str,
    branch: str = "CSE",
    admission_year: int = 2024,
    name: str = "Test Student",
    subscribed: bool = True,
    email_verified: bool = True,
    password: str = DEFAULT_PASSWORD,
) -> int:
    result = await session.execute(
        text(
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year, "
            "subscribed, email_verified) VALUES (:name, :email, :password_hash, 'student', "
            ":branch, :admission_year, :subscribed, :email_verified) RETURNING id"
        ),
        {
            "name": name,
            "email": email,
            "password_hash": hash_password(password, cost=TEST_COST),
            "branch": branch,
            "admission_year": admission_year,
            "subscribed": subscribed,
            "email_verified": email_verified,
        },
    )
    await session.commit()
    return int(result.scalar_one())


async def make_admin(
    session: AsyncSession,
    *,
    email: str = "admin@example.com",
    name: str = "Administrator",
    password: str = DEFAULT_PASSWORD,
) -> int:
    result = await session.execute(
        text(
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year, "
            "subscribed, email_verified) VALUES (:name, :email, :password_hash, 'admin', "
            "NULL, NULL, false, true) RETURNING id"
        ),
        {
            "name": name,
            "email": email,
            "password_hash": hash_password(password, cost=TEST_COST),
        },
    )
    await session.commit()
    return int(result.scalar_one())


async def make_deadline(
    session: AsyncSession,
    *,
    title: str = "Exam form",
    due_at: datetime | None = None,
    branch: str | None = "CSE",
    target_admission_year: int | None = 2024,
    version: int = 1,
    status: str = "active",
) -> int:
    result = await session.execute(
        text(
            "INSERT INTO deadlines (title, description, due_at, branch, "
            "target_admission_year, version, status) VALUES (:title, '', :due_at, :branch, "
            ":target_admission_year, :version, :status) RETURNING id"
        ),
        {
            "title": title,
            "due_at": due_at or (now_utc() + timedelta(days=30)),
            "branch": branch,
            "target_admission_year": target_admission_year,
            "version": version,
            "status": status,
        },
    )
    await session.commit()
    return int(result.scalar_one())


async def login(client: object, email: str, password: str = DEFAULT_PASSWORD) -> None:
    """Sign in, leaving the session cookie on the client's cookie jar."""
    response = await client.post(  # type: ignore[attr-defined]
        "/api/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
