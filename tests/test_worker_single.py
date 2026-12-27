"""Single-worker integration tests.

Validates Requirements 14.1-14.5, 15.1-15.5, 16.4.

These exercise the claim statement and the send transaction against real
PostgreSQL. Concurrency, crash recovery and the retry timing marks come in
phase 4; this file establishes that one worker does the right thing.
"""

from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.config import Settings
from api.mailer.fake import FakeMailer
from api.timeutil import now_utc
from tests.factories import make_deadline, make_student
from worker.claim import claim_batch
from worker.loop import Worker
from worker.send import Outcome

DUE_SQL = text(
    "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
    "send_at, next_attempt_at, status) VALUES (:deadline_id, :user_id, :version, 7, "
    ":send_at, :next_attempt_at, :status) RETURNING id"
)


async def _reset(session: AsyncSession) -> None:
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()


async def _seed_due_reminder(
    session: AsyncSession,
    *,
    email: str = "worker@example.com",
    version: int = 1,
    deadline_version: int = 1,
    deadline_status: str = "active",
    status: str = "pending",
    minutes_overdue: int = 5,
) -> tuple[int, int, int]:
    """Returns (reminder_id, deadline_id, user_id)."""
    user_id = await make_student(session, email=email)
    deadline_id = await make_deadline(
        session,
        due_at=now_utc() + timedelta(days=30),
        version=deadline_version,
        status=deadline_status,
    )
    at = now_utc() - timedelta(minutes=minutes_overdue)
    result = await session.execute(
        DUE_SQL,
        {
            "deadline_id": deadline_id,
            "user_id": user_id,
            "version": version,
            "send_at": at,
            "next_attempt_at": at,
            "status": status,
        },
    )
    reminder_id = int(result.scalar_one())
    await session.commit()
    return reminder_id, deadline_id, user_id


def _worker(
    session_factory: async_sessionmaker[AsyncSession],
    mailer: FakeMailer,
    settings: Settings,
) -> Worker:
    return Worker(session_factory=session_factory, mailer=mailer, settings=settings)


# --- Claiming -----------------------------------------------------------


async def test_a_due_reminder_is_claimed_and_leased(
    truncated_db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _reset(truncated_db)
    reminder_id, _, _ = await _seed_due_reminder(truncated_db)

    async with session_factory() as session:
        claimed = await claim_batch(session, batch_size=10, lease_seconds=300)
        await session.commit()

    assert [row.id for row in claimed] == [reminder_id]
    assert claimed[0].attempts == 1, "the claim statement increments attempts"

    row = await truncated_db.execute(
        text("SELECT status, claimed_until > now() FROM reminders WHERE id = :id"),
        {"id": reminder_id},
    )
    status, lease_in_future = row.one()
    assert status == "claimed"
    assert lease_in_future is True


async def test_a_future_reminder_is_not_claimed(
    truncated_db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _reset(truncated_db)
    await _seed_due_reminder(truncated_db, minutes_overdue=-60)

    async with session_factory() as session:
        claimed = await claim_batch(session, batch_size=10, lease_seconds=300)
        await session.commit()

    assert claimed == []


@pytest.mark.parametrize("status", ["sent", "failed", "cancelled"])
async def test_terminal_reminders_are_never_claimed(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    status: str,
) -> None:
    """Requirement 14.4, without the predicate naming those statuses."""
    await _reset(truncated_db)
    await _seed_due_reminder(truncated_db, status=status)

    async with session_factory() as session:
        claimed = await claim_batch(session, batch_size=10, lease_seconds=300)
        await session.commit()

    assert claimed == []


async def test_the_batch_size_is_respected_and_ordered_by_send_at(
    truncated_db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _reset(truncated_db)
    user_id = await make_student(truncated_db, email="batch@example.com")
    deadline_id = await make_deadline(truncated_db, due_at=now_utc() + timedelta(days=60))

    at = now_utc()
    for index in range(8):
        await truncated_db.execute(
            text(
                "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
                "send_at, next_attempt_at) VALUES (:deadline_id, :user_id, 1, :days_before, "
                ":send_at, :send_at)"
            ),
            {
                "deadline_id": deadline_id,
                "user_id": user_id,
                "days_before": index,
                "send_at": at - timedelta(minutes=index),
            },
        )
    await truncated_db.commit()

    async with session_factory() as session:
        claimed = await claim_batch(session, batch_size=3, lease_seconds=300)
        await session.commit()

    assert len(claimed) == 3

    # The three oldest are the ones claimed: days_before 7, 6 and 5 were seeded
    # with the earliest send_at values.
    assert {row.days_before for row in claimed} == {5, 6, 7}

    send_times = [row.send_at for row in claimed]
    assert send_times == sorted(send_times), "claim_batch returns oldest first"

    remaining = await truncated_db.execute(
        text("SELECT count(*) FROM reminders WHERE status = 'pending'")
    )
    assert remaining.scalar_one() == 5


# --- Sending ------------------------------------------------------------


async def test_a_claimed_reminder_is_sent_logged_and_marked(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    await _reset(truncated_db)
    reminder_id, _, _ = await _seed_due_reminder(truncated_db, email="sent@example.com")

    mailer = FakeMailer(failure_rate=0.0)
    outcomes = await _worker(session_factory, mailer, test_settings).claim_and_process_once()

    assert outcomes == [Outcome.SENT]
    assert mailer.recipients() == ["sent@example.com"]

    row = await truncated_db.execute(
        text("SELECT status, attempts, failure_count, claimed_until FROM reminders WHERE id = :id"),
        {"id": reminder_id},
    )
    status, attempts, failure_count, claimed_until = row.one()
    assert (status, attempts, failure_count, claimed_until) == ("sent", 1, 0, None)

    logs = await truncated_db.execute(
        text("SELECT result, error_message FROM delivery_logs WHERE reminder_id = :id"),
        {"id": reminder_id},
    )
    assert logs.all() == [("sent", None)]


async def test_the_reminder_email_carries_an_unsubscribe_link(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """Requirement 13.1, verified end to end through the worker."""
    await _reset(truncated_db)
    _, _, user_id = await _seed_due_reminder(truncated_db, email="unsub@example.com")

    mailer = FakeMailer()
    await _worker(session_factory, mailer, test_settings).claim_and_process_once()

    assert mailer.outbox
    body = mailer.outbox[0].text
    assert "/unsubscribe/" in body

    from api.security import verify_unsubscribe_token

    token = body.split("/unsubscribe/")[1].split()[0].strip()
    assert verify_unsubscribe_token(token, secret=test_settings.unsubscribe_secret) == user_id


async def test_the_email_shows_ist_not_utc(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    await _reset(truncated_db)
    await _reset(truncated_db)
    user_id = await make_student(truncated_db, email="ist@example.com")
    # 2027-01-10 17:00 IST is 11:30 UTC.
    deadline_id = await make_deadline(
        truncated_db, due_at=now_utc() + timedelta(days=40), title="IST check"
    )
    await truncated_db.execute(
        text(
            "UPDATE deadlines SET due_at = CAST('2027-01-10T11:30:00+00:00' AS timestamptz) "
            "WHERE id = :id"
        ),
        {"id": deadline_id},
    )
    at = now_utc() - timedelta(minutes=1)
    await truncated_db.execute(
        DUE_SQL,
        {
            "deadline_id": deadline_id,
            "user_id": user_id,
            "version": 1,
            "send_at": at,
            "next_attempt_at": at,
            "status": "pending",
        },
    )
    await truncated_db.commit()

    mailer = FakeMailer()
    await _worker(session_factory, mailer, test_settings).claim_and_process_once()

    assert mailer.outbox
    body = mailer.outbox[0].text
    assert "10 Jan 2027, 5:00 PM" in body, body


async def test_a_stale_version_is_cancelled_not_sent(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """Requirement 15.3: the parent moved on, so this reminder must not go out."""
    await _reset(truncated_db)
    reminder_id, _, _ = await _seed_due_reminder(
        truncated_db, email="stale@example.com", version=1, deadline_version=3
    )

    mailer = FakeMailer()
    outcomes = await _worker(session_factory, mailer, test_settings).claim_and_process_once()

    assert outcomes == [Outcome.CANCELLED]
    assert mailer.outbox == []

    row = await truncated_db.execute(
        text("SELECT status FROM reminders WHERE id = :id"), {"id": reminder_id}
    )
    assert row.scalar_one() == "cancelled"

    logs = await truncated_db.execute(
        text("SELECT count(*) FROM delivery_logs WHERE reminder_id = :id"), {"id": reminder_id}
    )
    assert logs.scalar_one() == 0, "a skipped send is not a delivery attempt"


async def test_a_cancelled_deadline_cancels_its_claimed_reminder(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """Requirement 15.4."""
    await _reset(truncated_db)
    reminder_id, _, _ = await _seed_due_reminder(
        truncated_db, email="dead@example.com", deadline_status="cancelled"
    )

    mailer = FakeMailer()
    outcomes = await _worker(session_factory, mailer, test_settings).claim_and_process_once()

    assert outcomes == [Outcome.CANCELLED]
    assert mailer.outbox == []
    row = await truncated_db.execute(
        text("SELECT status FROM reminders WHERE id = :id"), {"id": reminder_id}
    )
    assert row.scalar_one() == "cancelled"


async def test_a_failed_send_schedules_the_first_retry(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    await _reset(truncated_db)
    reminder_id, _, _ = await _seed_due_reminder(truncated_db, email="fail@example.com")

    mailer = FakeMailer(failure_rate=1.0)
    outcomes = await _worker(session_factory, mailer, test_settings).claim_and_process_once()

    assert outcomes == [Outcome.RETRY_SCHEDULED]
    assert mailer.outbox == []

    row = await truncated_db.execute(
        text(
            "SELECT status, failure_count, attempts, "
            "EXTRACT(EPOCH FROM (next_attempt_at - now())) FROM reminders WHERE id = :id"
        ),
        {"id": reminder_id},
    )
    status, failure_count, attempts, seconds_until_retry = row.one()
    assert (status, failure_count, attempts) == ("pending", 1, 1)
    assert 0 < float(seconds_until_retry) <= 60

    logs = await truncated_db.execute(
        text("SELECT result, error_message FROM delivery_logs WHERE reminder_id = :id"),
        {"id": reminder_id},
    )
    result, error_message = logs.one()
    assert result == "failed"
    assert "simulated provider failure" in error_message


async def test_nothing_due_yields_no_outcomes(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    await _reset(truncated_db)
    mailer = FakeMailer()
    outcomes = await _worker(session_factory, mailer, test_settings).claim_and_process_once()
    assert outcomes == []
    assert mailer.attempts == 0
