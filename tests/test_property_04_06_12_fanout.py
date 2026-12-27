"""Properties 4, 6 and 12: fan-out invariants.

* Property 4 - no reminder is ever created with a send time in the past
  (Requirements 10.4, 11.3).
* Property 6 - fan-out is idempotent (Requirement 9.3).
* Property 12 - cancellation maps exactly the unsent statuses (Requirement 6.5).
"""

from datetime import timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.constants import CANCELLABLE_REMINDER_STATUSES, REMINDER_STATUSES
from api.fanout import (
    backfill_student,
    cancel_unsent_for_deadline,
    cancel_unsent_for_user,
    fan_out_deadline,
)
from api.timeutil import now_utc, send_at_utc
from tests.factories import make_deadline, make_student


async def _reset(session: AsyncSession) -> None:
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()


# --- Property 4 ---------------------------------------------------------


@settings(max_examples=40)
@given(hours_ahead=st.integers(min_value=-240, max_value=24 * 30))
async def test_no_reminder_is_created_with_a_past_send_at(
    truncated_db: AsyncSession, hours_ahead: int
) -> None:
    """Covers both entry points across deadlines that are past, imminent and far off."""
    session = truncated_db
    await _reset(session)

    at = now_utc()
    due_at = at + timedelta(hours=hours_ahead)
    user_id = await make_student(session, email="p4@example.com")
    deadline_id = await make_deadline(session, due_at=due_at)

    await fan_out_deadline(
        session,
        deadline_id=deadline_id,
        version=1,
        due_at=due_at,
        branch="CSE",
        target_admission_year=2024,
        now=at,
    )
    await backfill_student(session, user_id=user_id, branch="CSE", admission_year=2024, now=at)
    await session.commit()

    rows = await session.execute(text("SELECT send_at FROM reminders"))
    for (send_at,) in rows:
        assert send_at > at, f"created a reminder already due at {send_at}"


async def test_an_imminent_deadline_creates_only_the_feasible_reminder(
    truncated_db: AsyncSession,
) -> None:
    """Two days out: the 7-day reminder is impossible, the 1-day one is not."""
    session = truncated_db
    await _reset(session)

    at = now_utc()
    due_at = at + timedelta(days=2)
    await make_student(session, email="imminent@example.com")
    deadline_id = await make_deadline(session, due_at=due_at)

    await fan_out_deadline(
        session,
        deadline_id=deadline_id,
        version=1,
        due_at=due_at,
        branch="CSE",
        target_admission_year=2024,
        now=at,
    )
    await session.commit()

    rows = await session.execute(text("SELECT days_before FROM reminders ORDER BY days_before"))
    created = [row[0] for row in rows]
    expected = [days for days in (1, 7) if send_at_utc(due_at, days) > at]
    assert created == expected


# --- Property 6 ---------------------------------------------------------


@settings(max_examples=25)
@given(runs=st.integers(min_value=2, max_value=5), students=st.integers(min_value=1, max_value=5))
async def test_repeated_fan_out_creates_nothing_extra(
    truncated_db: AsyncSession, runs: int, students: int
) -> None:
    session = truncated_db
    await _reset(session)

    at = now_utc()
    due_at = at + timedelta(days=30)
    for index in range(students):
        await make_student(session, email=f"p6-{index}@example.com")
    deadline_id = await make_deadline(session, due_at=due_at)

    first = await fan_out_deadline(
        session,
        deadline_id=deadline_id,
        version=1,
        due_at=due_at,
        branch="CSE",
        target_admission_year=2024,
        now=at,
    )
    await session.commit()

    for _ in range(runs - 1):
        again = await fan_out_deadline(
            session,
            deadline_id=deadline_id,
            version=1,
            due_at=due_at,
            branch="CSE",
            target_admission_year=2024,
            now=at,
        )
        await session.commit()
        assert again == 0, "ON CONFLICT DO NOTHING should insert nothing on a re-run"

    total = await session.execute(text("SELECT count(*) FROM reminders"))
    assert total.scalar_one() == first == students * 2


async def test_backfill_is_idempotent_too(truncated_db: AsyncSession) -> None:
    session = truncated_db
    await _reset(session)

    at = now_utc()
    user_id = await make_student(session, email="p6-backfill@example.com")
    await make_deadline(session, due_at=at + timedelta(days=30))

    first = await backfill_student(
        session, user_id=user_id, branch="CSE", admission_year=2024, now=at
    )
    await session.commit()
    second = await backfill_student(
        session, user_id=user_id, branch="CSE", admission_year=2024, now=at
    )
    await session.commit()

    assert first == 2
    assert second == 0


# --- Property 12 --------------------------------------------------------


@settings(max_examples=25)
@given(status=st.sampled_from(REMINDER_STATUSES))
async def test_cancellation_maps_only_the_unsent_statuses(
    truncated_db: AsyncSession, status: str
) -> None:
    session = truncated_db
    await _reset(session)

    at = now_utc()
    user_id = await make_student(session, email="p12@example.com")
    deadline_id = await make_deadline(session, due_at=at + timedelta(days=30))
    await session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at, status) VALUES (:deadline_id, :user_id, 1, 7, "
            ":send_at, :send_at, :status)"
        ),
        {
            "deadline_id": deadline_id,
            "user_id": user_id,
            "send_at": at + timedelta(days=23),
            "status": status,
        },
    )
    await session.commit()

    await cancel_unsent_for_deadline(session, deadline_id=deadline_id)
    await session.commit()

    row = await session.execute(text("SELECT status FROM reminders"))
    result = row.scalar_one()

    if status in CANCELLABLE_REMINDER_STATUSES:
        assert result == "cancelled"
    else:
        assert result == status, "cancellation must be the identity on terminal rows"


@pytest.mark.parametrize("status", REMINDER_STATUSES)
async def test_user_cancellation_has_the_same_mapping(
    truncated_db: AsyncSession, status: str
) -> None:
    """Unsubscribe cancels by user; the status mapping must not differ."""
    session = truncated_db
    await _reset(session)

    at = now_utc()
    user_id = await make_student(session, email="p12-user@example.com")
    deadline_id = await make_deadline(session, due_at=at + timedelta(days=30))
    await session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at, status) VALUES (:deadline_id, :user_id, 1, 1, "
            ":send_at, :send_at, :status)"
        ),
        {
            "deadline_id": deadline_id,
            "user_id": user_id,
            "send_at": at + timedelta(days=29),
            "status": status,
        },
    )
    await session.commit()

    await cancel_unsent_for_user(session, user_id=user_id)
    await session.commit()

    row = await session.execute(text("SELECT status FROM reminders"))
    expected = "cancelled" if status in CANCELLABLE_REMINDER_STATUSES else status
    assert row.scalar_one() == expected
