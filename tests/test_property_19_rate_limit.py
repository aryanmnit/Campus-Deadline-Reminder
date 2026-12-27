"""Property 19: rate-limit windows count correctly.

Validates Requirement 18.2.

A request is rejected exactly when the number of prior events for the same key
inside the window has reached the limit, and events older than the window never
affect the decision.
"""

from datetime import timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.constants import (
    RATE_LIMIT_LOGIN,
    RATE_LIMIT_SIGNUP,
    RATE_LIMIT_VERIFICATION_RESEND,
)
from api.ratelimit import RateLimited, enforce, prune
from api.timeutil import now_utc


async def _clear(session: AsyncSession) -> None:
    await session.execute(text("TRUNCATE rate_limit_events RESTART IDENTITY"))
    await session.commit()


async def _seed(session: AsyncSession, key: str, ages: list[int], at: object) -> None:
    for age in ages:
        await session.execute(
            text("INSERT INTO rate_limit_events (key, created_at) VALUES (:key, :created_at)"),
            {"key": key, "created_at": at - timedelta(seconds=age)},  # type: ignore[operator]
        )
    await session.commit()


@settings(max_examples=40)
@given(
    limit=st.integers(min_value=1, max_value=6),
    ages=st.lists(st.integers(min_value=0, max_value=1200), min_size=0, max_size=12),
)
async def test_rejection_matches_the_in_window_count(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    limit: int,
    ages: list[int],
) -> None:
    await _clear(truncated_db)

    window_seconds = 600
    at = now_utc()
    key = "property-19"
    await _seed(truncated_db, key, ages, at)

    in_window = sum(1 for age in ages if age < window_seconds)
    should_reject = in_window >= limit

    if should_reject:
        with pytest.raises(RateLimited):
            await enforce(
                session_factory, key=key, limit=limit, window_seconds=window_seconds, now=at
            )
    else:
        await enforce(session_factory, key=key, limit=limit, window_seconds=window_seconds, now=at)


@settings(max_examples=25)
@given(limit=st.integers(min_value=1, max_value=5))
async def test_the_allowance_is_exactly_the_limit(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    limit: int,
) -> None:
    await _clear(truncated_db)
    at = now_utc()

    for _ in range(limit):
        await enforce(session_factory, key="exact", limit=limit, window_seconds=900, now=at)

    with pytest.raises(RateLimited):
        await enforce(session_factory, key="exact", limit=limit, window_seconds=900, now=at)


async def test_events_outside_the_window_are_ignored(
    truncated_db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _clear(truncated_db)
    at = now_utc()
    await _seed(truncated_db, "old", [7200] * 20, at)

    # Twenty events, all older than the window: the allowance is untouched.
    await enforce(session_factory, key="old", limit=3, window_seconds=900, now=at)


async def test_retry_after_points_at_when_the_allowance_frees_up(
    truncated_db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _clear(truncated_db)
    at = now_utc()
    await _seed(truncated_db, "ra", [300], at)

    with pytest.raises(RateLimited) as caught:
        await enforce(session_factory, key="ra", limit=1, window_seconds=900, now=at)

    # The oldest event was 300s ago, so it leaves the 900s window in 600s.
    assert caught.value.retry_after_seconds == pytest.approx(600, abs=2)


async def test_keys_do_not_interfere(
    truncated_db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _clear(truncated_db)
    at = now_utc()

    for _ in range(5):
        await enforce(session_factory, key="user-a", limit=5, window_seconds=900, now=at)

    # A different key starts with a full allowance.
    await enforce(session_factory, key="user-b", limit=5, window_seconds=900, now=at)


async def test_a_recorded_attempt_survives_a_rolled_back_caller(
    truncated_db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """The reason enforce owns its session.

    A failed login rolls its request transaction back. If the attempt counter
    rolled back with it, the limiter would never accumulate anything.
    """
    await _clear(truncated_db)
    at = now_utc()

    async with session_factory() as caller:
        await caller.execute(text("SELECT 1"))
        await enforce(session_factory, key="survives", limit=5, window_seconds=900, now=at)
        await caller.rollback()

    count = await truncated_db.execute(
        text("SELECT count(*) FROM rate_limit_events WHERE key = 'survives'")
    )
    assert count.scalar_one() == 1


async def test_prune_removes_only_expired_events(truncated_db: AsyncSession) -> None:
    await _clear(truncated_db)
    at = now_utc()
    await truncated_db.execute(
        text(
            "INSERT INTO rate_limit_events (key, created_at) VALUES "
            "('keep', :recent), ('drop', :ancient)"
        ),
        {"recent": at - timedelta(hours=1), "ancient": at - timedelta(hours=48)},
    )
    await truncated_db.commit()

    removed = await prune(truncated_db, now=at)
    await truncated_db.commit()

    assert removed == 1
    rows = await truncated_db.execute(text("SELECT key FROM rate_limit_events"))
    assert [row[0] for row in rows] == ["keep"]


def test_the_configured_limits_match_the_requirements() -> None:
    assert RATE_LIMIT_LOGIN == (10, 15 * 60)
    assert RATE_LIMIT_VERIFICATION_RESEND == (3, 60 * 60)
    assert RATE_LIMIT_SIGNUP == (5, 60 * 60)
