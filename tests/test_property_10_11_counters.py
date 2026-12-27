"""Properties 10 and 11: retry schedule, absorbing failure, and counters.

* Property 10 - retries land at 1, 5 and 30 minutes, the third failure is
  terminal, and nothing reopens it (Requirements 16.1, 16.3).
* Property 11 - `attempts` counts claims including reclaims, `failure_count`
  counts failed sends only, and `delivery_logs` has one row per attempt that
  reached the mailer (Requirements 14.8, 16.4, 16.5).

These run against the database, so they test the SQL the worker actually emits
rather than a model of it.
"""

from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.config import Settings
from api.constants import MAX_SEND_FAILURES, RETRY_INTERVALS_MINUTES
from api.mailer.fake import FakeMailer
from api.timeutil import now_utc
from tests.factories import make_deadline, make_student
from worker.loop import Worker
from worker.send import Outcome


async def _reset(session: AsyncSession) -> None:
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()


async def _seed(session: AsyncSession, *, email: str = "counter@example.com") -> int:
    user_id = await make_student(session, email=email)
    deadline_id = await make_deadline(session, due_at=now_utc() + timedelta(days=60))
    at = now_utc() - timedelta(minutes=1)
    result = await session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) VALUES (:d, :u, 1, 7, :at, :at) RETURNING id"
        ),
        {"d": deadline_id, "u": user_id, "at": at},
    )
    reminder_id = int(result.scalar_one())
    await session.commit()
    return reminder_id


async def _make_due_again(session: AsyncSession, reminder_id: int) -> None:
    """Fast-forward the clock by pulling next_attempt_at back to now.

    The schedule itself is asserted from the recorded delay, so moving the row
    rather than the clock keeps the test deterministic.
    """
    await session.execute(
        text("UPDATE reminders SET next_attempt_at = now() - interval '1 second' WHERE id = :id"),
        {"id": reminder_id},
    )
    await session.commit()


# --- Property 10 --------------------------------------------------------


async def test_retries_land_on_the_one_five_thirty_marks_then_fail(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """Required test 3, asserted on the scheduled delay at each step."""
    await _reset(truncated_db)
    reminder_id = await _seed(truncated_db)

    mailer = FakeMailer(failure_rate=1.0)
    worker = Worker(session_factory=session_factory, mailer=mailer, settings=test_settings)

    observed_delays: list[float] = []

    for attempt in range(1, MAX_SEND_FAILURES + 1):
        outcomes = await worker.claim_and_process_once()

        row = await truncated_db.execute(
            text(
                "SELECT status, attempts, failure_count, "
                "EXTRACT(EPOCH FROM (next_attempt_at - (SELECT max(attempted_at) "
                "FROM delivery_logs WHERE reminder_id = :id))) AS delay_seconds "
                "FROM reminders WHERE id = :id"
            ),
            {"id": reminder_id},
        )
        status, attempts, failure_count, delay_seconds = row.one()

        assert attempts == attempt, "every claim increments attempts"
        assert failure_count == attempt, "every failed send increments failure_count"

        if attempt < MAX_SEND_FAILURES:
            assert outcomes == [Outcome.RETRY_SCHEDULED]
            assert status == "pending"
            observed_delays.append(round(float(delay_seconds) / 60))
            await _make_due_again(truncated_db, reminder_id)
        else:
            assert outcomes == [Outcome.FAILED]
            assert status == "failed"

    # Scheduled delays after failures 1 and 2. The third failure is terminal, so
    # the 30-minute interval is never used as a wait - the budget ends first.
    assert observed_delays == [
        RETRY_INTERVALS_MINUTES[0],
        RETRY_INTERVALS_MINUTES[1],
    ]

    logs = await truncated_db.execute(
        text("SELECT result, count(*) FROM delivery_logs WHERE reminder_id = :id GROUP BY result"),
        {"id": reminder_id},
    )
    assert dict(logs.all()) == {"failed": MAX_SEND_FAILURES}


async def test_a_failed_reminder_is_never_claimed_again(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """Property 10's absorbing half: `failed` admits no further transition."""
    await _reset(truncated_db)
    reminder_id = await _seed(truncated_db)

    worker = Worker(
        session_factory=session_factory,
        mailer=FakeMailer(failure_rate=1.0),
        settings=test_settings,
    )
    for _ in range(MAX_SEND_FAILURES):
        await worker.claim_and_process_once()
        await _make_due_again(truncated_db, reminder_id)

    row = await truncated_db.execute(
        text("SELECT status FROM reminders WHERE id = :id"), {"id": reminder_id}
    )
    assert row.scalar_one() == "failed"

    # Even with next_attempt_at in the past, the predicate excludes it.
    before = await truncated_db.execute(
        text("SELECT count(*) FROM delivery_logs WHERE reminder_id = :id"), {"id": reminder_id}
    )
    for _ in range(3):
        assert await worker.claim_and_process_once() == []
    after = await truncated_db.execute(
        text("SELECT count(*) FROM delivery_logs WHERE reminder_id = :id"), {"id": reminder_id}
    )

    assert before.scalar_one() == after.scalar_one() == MAX_SEND_FAILURES


# --- Property 11 --------------------------------------------------------


@settings(max_examples=15, deadline=None)
@given(failures_then_success=st.integers(min_value=0, max_value=2))
async def test_attempts_counts_claims_and_failure_count_counts_failures(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    failures_then_success: int,
) -> None:
    await _reset(truncated_db)
    reminder_id = await _seed(truncated_db)

    failing = Worker(
        session_factory=session_factory,
        mailer=FakeMailer(failure_rate=1.0),
        settings=test_settings,
    )
    for _ in range(failures_then_success):
        await failing.claim_and_process_once()
        await _make_due_again(truncated_db, reminder_id)

    succeeding = Worker(
        session_factory=session_factory,
        mailer=FakeMailer(failure_rate=0.0),
        settings=test_settings,
    )
    await succeeding.claim_and_process_once()

    row = await truncated_db.execute(
        text("SELECT status, attempts, failure_count FROM reminders WHERE id = :id"),
        {"id": reminder_id},
    )
    status, attempts, failure_count = row.one()

    expected_attempts = failures_then_success + 1
    assert status == "sent"
    assert attempts == expected_attempts
    assert failure_count == failures_then_success

    logs = await truncated_db.execute(
        text("SELECT result, count(*) FROM delivery_logs WHERE reminder_id = :id GROUP BY result"),
        {"id": reminder_id},
    )
    counts: dict[str, int] = dict(logs.all())
    assert counts.get("sent", 0) == 1
    assert counts.get("failed", 0) == failures_then_success
    assert sum(counts.values()) == expected_attempts, "one log row per attempt"


async def test_a_reclaim_after_a_crash_increments_attempts_not_failures(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """Requirement 14.8: a crash is not a send failure.

    The crash is simulated at the row level - a claimed row with a lapsed lease
    is exactly what a killed worker leaves behind. Requirement 14.7 exercises a
    real SIGKILL separately.
    """
    await _reset(truncated_db)
    reminder_id = await _seed(truncated_db)

    await truncated_db.execute(
        text(
            "UPDATE reminders SET status = 'claimed', attempts = 1, "
            "claimed_until = now() - interval '1 second' WHERE id = :id"
        ),
        {"id": reminder_id},
    )
    await truncated_db.commit()

    mailer = FakeMailer(failure_rate=0.0)
    worker = Worker(session_factory=session_factory, mailer=mailer, settings=test_settings)
    assert await worker.claim_and_process_once() == [Outcome.SENT]

    row = await truncated_db.execute(
        text("SELECT status, attempts, failure_count FROM reminders WHERE id = :id"),
        {"id": reminder_id},
    )
    assert row.one() == ("sent", 2, 0)

    logs = await truncated_db.execute(
        text("SELECT count(*) FROM delivery_logs WHERE reminder_id = :id"), {"id": reminder_id}
    )
    assert logs.scalar_one() == 1, "the crashed attempt never reached the mailer"
