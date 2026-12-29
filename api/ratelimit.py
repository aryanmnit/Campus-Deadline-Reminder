"""Database-backed rate limiting.

A small table and a windowed count, so there is no in-memory state to lose on
restart and no new dependency. The worker prunes old rows as part of its
existing polling loop.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.constants import RATE_LIMIT_RETENTION_HOURS
from api.db import execute_rowcount
from api.timeutil import now_utc


@dataclass(frozen=True, slots=True)
class RateLimited(Exception):
    """Raised when a key has exhausted its allowance for the current window."""

    key: str
    retry_after_seconds: int


def login_key(email: str, client_ip: str) -> str:
    return f"login:{email}:{client_ip}"


def signup_key(client_ip: str) -> str:
    return f"signup:{client_ip}"


def verification_resend_key(email: str) -> str:
    return f"verify-resend:{email}"


def password_reset_email_key(email: str) -> str:
    return f"password-reset-email:{email}"


def password_reset_ip_key(client_ip: str) -> str:
    return f"password-reset-ip:{client_ip}"


async def _check_and_record(
    session: AsyncSession,
    *,
    key: str,
    limit: int,
    window_seconds: int,
    at: datetime,
) -> None:
    window_start = at - timedelta(seconds=window_seconds)

    result = await session.execute(
        text(
            "SELECT count(*), min(created_at) FROM rate_limit_events "
            "WHERE key = :key AND created_at > :window_start"
        ),
        {"key": key, "window_start": window_start},
    )
    count, oldest = result.one()

    if count >= limit:
        # The allowance frees up when the oldest in-window event leaves it.
        retry_after = window_seconds
        if oldest is not None:
            retry_after = max(
                1, int((oldest + timedelta(seconds=window_seconds) - at).total_seconds())
            )
        raise RateLimited(key=key, retry_after_seconds=retry_after)

    await session.execute(
        text("INSERT INTO rate_limit_events (key, created_at) VALUES (:key, :created_at)"),
        {"key": key, "created_at": at},
    )


async def enforce(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    key: str,
    limit: int,
    window_seconds: int,
    now: datetime | None = None,
) -> None:
    """Record an attempt against `key`, or raise :class:`RateLimited`.

    Runs in its own session and commits immediately, deliberately outside the
    caller's transaction. A failed login rolls its request transaction back, and
    an attempt counter that rolled back with it would never accumulate - which
    is to say, would not limit anything.

    Rejects when the number of prior events inside the window has already
    reached `limit`. Events older than the window are ignored entirely, so an
    allowance recovers gradually rather than resetting on a fixed boundary.
    """
    at = now or now_utc()
    async with session_factory() as session:
        try:
            await _check_and_record(
                session, key=key, limit=limit, window_seconds=window_seconds, at=at
            )
        except RateLimited:
            await session.rollback()
            raise
        await session.commit()


async def prune(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Delete events older than the retention window. Returns rows removed."""
    at = now or now_utc()
    cutoff = at - timedelta(hours=RATE_LIMIT_RETENTION_HOURS)
    return await execute_rowcount(
        session,
        text("DELETE FROM rate_limit_events WHERE created_at < :cutoff"),
        {"cutoff": cutoff},
    )
