"""Concurrency, crash recovery and lease safety.

Validates Requirements 14.6, 14.7, 15.5, 20.5.

These are the brief's headline reliability claims, so they run against real
PostgreSQL with real concurrency. SQLite is never substituted: `FOR UPDATE SKIP
LOCKED` does not exist there and every assertion below would be vacuous.
"""

import asyncio
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from api.config import Settings
from api.db import create_session_factory
from api.mailer.base import SendFailed
from api.mailer.fake import FakeMailer
from api.timeutil import now_utc
from tests.factories import make_deadline, make_student
from worker.loop import Worker
from worker.send import Outcome

REPO_ROOT = Path(__file__).resolve().parents[1]


async def _reset(session: AsyncSession) -> None:
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()


async def _seed_many(session: AsyncSession, count: int) -> int:
    """Seed `count` due reminders across `count` students. Returns the deadline id."""
    deadline_id = await make_deadline(
        session, due_at=now_utc() + timedelta(days=90), branch=None, target_admission_year=None
    )
    at = now_utc() - timedelta(minutes=5)

    # One statement, not `count` round trips: seeding 1,000 rows one at a time
    # would dominate the test's runtime.
    await session.execute(
        text(
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year, "
            "subscribed, email_verified) "
            "SELECT 'Student ' || i, 'load' || i || '@example.com', 'x', 'student', 'CSE', "
            "2024, true, true FROM generate_series(1, :count) AS i"
        ),
        {"count": count},
    )
    await session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) "
            "SELECT :deadline_id, u.id, 1, 7, :at, :at FROM users u WHERE u.role = 'student'"
        ),
        {"deadline_id": deadline_id, "at": at},
    )
    await session.commit()
    return deadline_id


async def _counts(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(text("SELECT status, count(*) FROM reminders GROUP BY status"))
    return {status: count for status, count in rows}


async def _duplicate_successful_sends(session: AsyncSession) -> list[tuple[int, int]]:
    """Reminders with more than one successful delivery_logs row."""
    rows = await session.execute(
        text(
            "SELECT reminder_id, count(*) FROM delivery_logs WHERE result = 'sent' "
            "GROUP BY reminder_id HAVING count(*) > 1"
        )
    )
    return [(int(reminder_id), int(count)) for reminder_id, count in rows]


# --- Required test 1: three replicas, 1,000 reminders -------------------


@pytest.mark.slow
async def test_three_replicas_deliver_one_thousand_reminders_without_duplicates(
    truncated_db: AsyncSession, engine: AsyncEngine, test_settings: Settings
) -> None:
    """Exactly 1,000 sent, zero duplicate successful sends, nothing lost."""
    await _reset(truncated_db)
    total = 1000
    await _seed_many(truncated_db, total)

    settings = test_settings.model_copy(update={"claim_batch_size": 25})

    async def replica() -> list[Outcome]:
        # Each replica gets its own session factory, as separate processes would.
        factory = create_session_factory(engine)
        worker = Worker(
            session_factory=factory, mailer=FakeMailer(failure_rate=0.0), settings=settings
        )
        collected: list[Outcome] = []
        while True:
            outcomes = await worker.claim_and_process_once()
            if not outcomes:
                break
            collected.extend(outcomes)
        return collected

    started = time.perf_counter()
    results = await asyncio.gather(replica(), replica(), replica())
    elapsed = time.perf_counter() - started

    sent_outcomes = [outcome for batch in results for outcome in batch]
    assert len(sent_outcomes) == total, "every reminder must be accounted for exactly once"
    assert all(outcome is Outcome.SENT for outcome in sent_outcomes)

    counts = await _counts(truncated_db)
    assert counts == {"sent": total}, f"lost or stranded reminders: {counts}"

    duplicates = await _duplicate_successful_sends(truncated_db)
    assert duplicates == [], f"duplicate successful sends: {duplicates}"

    logs = await truncated_db.execute(
        text("SELECT count(*) FROM delivery_logs WHERE result = 'sent'")
    )
    assert logs.scalar_one() == total

    print(
        f"\n  3 replicas delivered {total} reminders in {elapsed:.2f}s "
        f"({total / elapsed:.0f}/s), 0 lost, 0 duplicated"
    )


async def test_two_replicas_never_claim_the_same_row(
    truncated_db: AsyncSession, engine: AsyncEngine, test_settings: Settings
) -> None:
    """SKIP LOCKED at the claim level, independent of sending."""
    await _reset(truncated_db)
    await _seed_many(truncated_db, 40)

    from worker.claim import claim_batch

    factory_a = create_session_factory(engine)
    factory_b = create_session_factory(engine)

    async def claim(factory: async_sessionmaker[AsyncSession]) -> set[int]:
        async with factory() as session:
            claimed = await claim_batch(session, batch_size=20, lease_seconds=300)
            await session.commit()
        return {row.id for row in claimed}

    first, second = await asyncio.gather(claim(factory_a), claim(factory_b))

    assert first & second == set(), "two workers claimed the same reminder"
    assert len(first) + len(second) == 40


# --- Required test 2: SIGKILL mid-send ----------------------------------


@pytest.mark.slow
async def test_a_killed_worker_releases_its_reminder_after_the_lease_lapses(
    truncated_db: AsyncSession,
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    database_url: str,
    test_settings: Settings,
) -> None:
    """Required test 2, with a real process killed ungracefully mid-send.

    The child holds a claim open inside a deliberately slow FakeMailer send and
    is killed without cleanup, leaving a `claimed` row with a live lease. Once
    the lease lapses the reminder must be reclaimed and delivered.
    """
    await _reset(truncated_db)
    user_id = await make_student(truncated_db, email="killed@example.com")
    deadline_id = await make_deadline(truncated_db, due_at=now_utc() + timedelta(days=60))
    at = now_utc() - timedelta(minutes=1)
    result = await truncated_db.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) VALUES (:d, :u, 1, 7, :at, :at) RETURNING id"
        ),
        {"d": deadline_id, "u": user_id, "at": at},
    )
    reminder_id = int(result.scalar_one())
    await truncated_db.commit()

    # A 3-second lease with a 1-second mailer timeout satisfies the 3x startup
    # rule while keeping the test short.
    child_env = {
        **os.environ,
        "DATABASE_URL": database_url,
        "JWT_SECRET": test_settings.jwt_secret,
        "UNSUBSCRIBE_SECRET": test_settings.unsubscribe_secret,
        "MAILER_BACKEND": "fake",
        "FAKE_MAILER_DELAY_SECONDS": "60",
        "MAILER_TIMEOUT_SECONDS": "1",
        "LEASE_SECONDS": "3",
        "POLL_INTERVAL_SECONDS": "0.2",
        "CLAIM_BATCH_SIZE": "1",
        "BCRYPT_COST": "4",
        "PYTHONUNBUFFERED": "1",
        # Safety valve: if this pytest process is interrupted before the kill
        # below, the child still exits instead of polling the test database
        # forever and consuming other tests' reminders.
        "WORKER_EXIT_AFTER_SECONDS": "120",
    }
    # asyncio's subprocess support requires the ProactorEventLoop on Windows,
    # which psycopg cannot drive, so the child is spawned with the blocking API
    # and every wait is pushed off the event loop.
    child = subprocess.Popen(  # noqa: ASYNC220
        [sys.executable, "-m", "worker.loop"],
        cwd=str(REPO_ROOT),
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        # Wait for the child to take the claim.
        claimed = False
        for _ in range(100):
            await asyncio.sleep(0.2)
            row = await truncated_db.execute(
                text("SELECT status, attempts FROM reminders WHERE id = :id"),
                {"id": reminder_id},
            )
            status, attempts = row.one()
            await truncated_db.commit()
            if status == "claimed" and attempts == 1:
                claimed = True
                break
        assert claimed, (
            "the child worker never claimed the reminder; output:\n"
            f"{child.stdout.read() if child.stdout else ''}"
        )
    finally:
        # SIGKILL equivalent: no signal handler runs, nothing is committed.
        # On Windows this is TerminateProcess, which is likewise uncatchable.
        child.kill()
        await asyncio.to_thread(child.wait, 30)
        # Close the pipe explicitly. Letting the GC do it raises an unraisable
        # exception at interpreter teardown, which `filterwarnings = ["error"]`
        # turns into a failure attributed to whichever test runs last.
        if child.stdout is not None:
            child.stdout.close()

    assert child.returncode != 0, "the worker must have died abruptly, not exited cleanly"

    row = await truncated_db.execute(
        text("SELECT status FROM reminders WHERE id = :id"), {"id": reminder_id}
    )
    assert row.scalar_one() == "claimed", "the dead worker left its claim behind"
    await truncated_db.commit()

    # Before the lease lapses, the reminder is nobody else's to take.
    survivor = Worker(
        session_factory=session_factory,
        mailer=FakeMailer(failure_rate=0.0),
        settings=test_settings.model_copy(update={"lease_seconds": 3}),
    )
    assert await survivor.claim_and_process_once() == [], "claimed too early"

    # Wait out the 3-second lease.
    await asyncio.sleep(3.5)

    outcomes = await survivor.claim_and_process_once()
    assert outcomes == [Outcome.SENT], "the reminder was not recovered"

    row = await truncated_db.execute(
        text("SELECT status, attempts, failure_count FROM reminders WHERE id = :id"),
        {"id": reminder_id},
    )
    status, attempts, failure_count = row.one()
    assert status == "sent"
    assert attempts == 2, "the reclaim is a second claim"
    assert failure_count == 0, "a crash is not a send failure"

    logs = await truncated_db.execute(
        text("SELECT result FROM delivery_logs WHERE reminder_id = :id"), {"id": reminder_id}
    )
    assert [row[0] for row in logs] == ["sent"], "the killed attempt never reached the mailer"


# --- Lease safety -------------------------------------------------------


@pytest.mark.slow
async def test_a_slow_send_inside_the_lease_is_not_reclaimed(
    truncated_db: AsyncSession,
    engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    """Requirement 20.5.

    A send lasting longer than the poll interval but shorter than the lease must
    not be taken by a second worker. This is the race the 3x startup assertion
    exists to prevent.
    """
    await _reset(truncated_db)
    user_id = await make_student(truncated_db, email="slow@example.com")
    deadline_id = await make_deadline(truncated_db, due_at=now_utc() + timedelta(days=60))
    at = now_utc() - timedelta(minutes=1)
    result = await truncated_db.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) VALUES (:d, :u, 1, 7, :at, :at) RETURNING id"
        ),
        {"d": deadline_id, "u": user_id, "at": at},
    )
    reminder_id = int(result.scalar_one())
    await truncated_db.commit()

    settings = test_settings.model_copy(
        update={"poll_interval_seconds": 0.2, "lease_seconds": 30, "mailer_timeout_seconds": 5}
    )
    slow_mailer = FakeMailer(failure_rate=0.0, delay_seconds=1.5)
    fast_mailer = FakeMailer(failure_rate=0.0)

    slow_worker = Worker(
        session_factory=create_session_factory(engine), mailer=slow_mailer, settings=settings
    )
    other_worker = Worker(
        session_factory=create_session_factory(engine), mailer=fast_mailer, settings=settings
    )

    async def poll_repeatedly() -> list[Outcome]:
        # A head start, so the slow worker is guaranteed to be the one holding
        # the claim. Without it the two race for the single reminder and the
        # test asserts nothing about leases.
        await asyncio.sleep(0.3)
        collected: list[Outcome] = []
        for _ in range(8):
            collected.extend(await other_worker.claim_and_process_once())
            await asyncio.sleep(0.2)
        return collected

    slow_result, other_result = await asyncio.gather(
        slow_worker.claim_and_process_once(), poll_repeatedly()
    )

    assert slow_result == [Outcome.SENT]
    assert other_result == [], "a second worker took a reminder still being sent"
    assert slow_mailer.recipients() == ["slow@example.com"]
    assert fast_mailer.outbox == []

    logs = await truncated_db.execute(
        text("SELECT count(*) FROM delivery_logs WHERE reminder_id = :id"), {"id": reminder_id}
    )
    assert logs.scalar_one() == 1, "exactly one delivery, not two"


# --- Mid-send cancellation ----------------------------------------------


async def test_an_unsubscribe_committed_mid_send_wins_the_row(
    truncated_db: AsyncSession,
    engine: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """Requirement 15.5.

    The mail has already left, so the delivery is logged; but the conditional
    terminal write must not overwrite the `cancelled` status an unsubscribe
    committed while the provider call was in flight.
    """
    await _reset(truncated_db)
    user_id = await make_student(truncated_db, email="raced@example.com")
    deadline_id = await make_deadline(truncated_db, due_at=now_utc() + timedelta(days=60))
    at = now_utc() - timedelta(minutes=1)
    result = await truncated_db.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) VALUES (:d, :u, 1, 7, :at, :at) RETURNING id"
        ),
        {"d": deadline_id, "u": user_id, "at": at},
    )
    reminder_id = int(result.scalar_one())
    await truncated_db.commit()

    cancelling_factory = create_session_factory(engine)

    class CancellingMailer:
        """Commits an unsubscribe from another connection, then succeeds.

        This reproduces the exact interleaving: cancellation lands after the gate
        passed but before the terminal write.
        """

        def __init__(self) -> None:
            self.outbox: list[str] = []

        async def send(self, *, to: str, subject: str, html: str, text_body: str = "") -> None:
            async with cancelling_factory() as session:
                await session.execute(
                    text(
                        "UPDATE reminders SET status = 'cancelled', claimed_until = NULL "
                        "WHERE id = :id"
                    ),
                    {"id": reminder_id},
                )
                await session.commit()
            self.outbox.append(to)

    class Adapter:
        def __init__(self, inner: CancellingMailer) -> None:
            self.inner = inner

        async def send(self, *, to: str, subject: str, html: str, text: str) -> None:
            await self.inner.send(to=to, subject=subject, html=html)

    inner = CancellingMailer()
    worker = Worker(session_factory=session_factory, mailer=Adapter(inner), settings=test_settings)
    outcomes = await worker.claim_and_process_once()

    assert outcomes == [Outcome.SENT], "the send itself succeeded"
    assert inner.outbox == ["raced@example.com"], "the mail really did leave"

    row = await truncated_db.execute(
        text("SELECT status FROM reminders WHERE id = :id"), {"id": reminder_id}
    )
    assert row.scalar_one() == "cancelled", (
        "the conditional write overwrote a cancellation that landed mid-send"
    )

    logs = await truncated_db.execute(
        text("SELECT result FROM delivery_logs WHERE reminder_id = :id"), {"id": reminder_id}
    )
    assert [log[0] for log in logs] == ["sent"], "a delivered message is always recorded"


async def test_a_failing_send_does_not_lose_the_reminder(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """A provider error returns the reminder to the queue rather than dropping it."""
    await _reset(truncated_db)
    await _seed_many(truncated_db, 5)

    class AlwaysFails:
        async def send(self, *, to: str, subject: str, html: str, text: str) -> None:
            raise SendFailed("provider is down")

    worker = Worker(session_factory=session_factory, mailer=AlwaysFails(), settings=test_settings)
    outcomes = await worker.claim_and_process_once()

    assert outcomes == [Outcome.RETRY_SCHEDULED] * 5
    counts = await _counts(truncated_db)
    assert counts == {"pending": 5}, "nothing may be lost when the provider fails"
