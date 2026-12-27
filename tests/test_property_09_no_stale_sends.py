"""Property 9: no stale-version reminder is ever sent.

Validates Requirements 6.6, 9.5.

Across interleavings of deadline edits, cancellations and worker cycles, every
message in the outbox must correspond to a reminder whose deadline_version
equalled its parent's version at send time, and whose parent was active then.

This is the brief's central safety claim: "a changed or cancelled deadline stops
the old, unsent reminders".
"""

from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.config import Settings
from api.fanout import cancel_unsent_for_deadline, fan_out_deadline
from api.mailer.fake import FakeMailer
from api.timeutil import now_utc
from tests.factories import make_deadline, make_student
from worker.loop import Worker

#: The operations an admin or a worker can interleave.
operations = st.sampled_from(["move_date", "cancel_deadline", "run_worker", "backfill"])


async def _reset(session: AsyncSession) -> None:
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()


async def _assert_new_sends_were_current(session: AsyncSession, *, already_seen: set[int]) -> None:
    """Assert that every newly delivered reminder matched its parent just now.

    Called straight after each worker cycle, so the deadline's current version
    and status are still the ones that applied when the message was sent.
    """
    rows = await session.execute(
        text(
            "SELECT r.id, r.deadline_version, d.version, d.status "
            "FROM reminders r JOIN deadlines d ON d.id = r.deadline_id "
            "WHERE EXISTS (SELECT 1 FROM delivery_logs l "
            "              WHERE l.reminder_id = r.id AND l.result = 'sent')"
        )
    )
    for reminder_id, reminder_version, deadline_version, deadline_status in rows:
        if reminder_id in already_seen:
            continue
        already_seen.add(int(reminder_id))
        assert reminder_version == deadline_version, (
            f"reminder {reminder_id} was sent at version {reminder_version} "
            f"while its deadline stood at {deadline_version}"
        )
        assert deadline_status == "active", (
            f"reminder {reminder_id} was sent while its deadline was {deadline_status}"
        )


@settings(max_examples=25, deadline=None)
@given(script=st.lists(operations, min_size=1, max_size=10))
async def test_no_outbox_message_belongs_to_a_superseded_version(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    script: list[str],
) -> None:
    session = truncated_db
    await _reset(session)

    user_id = await make_student(session, email="stale@example.com")
    due_at = now_utc() + timedelta(days=30)
    deadline_id = await make_deadline(
        session, due_at=due_at, branch="CSE", target_admission_year=2024
    )

    # Seed one immediately-due reminder at version 1.
    at = now_utc() - timedelta(minutes=1)
    await session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) VALUES (:d, :u, 1, 7, :at, :at)"
        ),
        {"d": deadline_id, "u": user_id, "at": at},
    )
    await session.commit()

    mailer = FakeMailer(failure_rate=0.0)
    worker = Worker(session_factory=session_factory, mailer=mailer, settings=test_settings)

    version = 1
    cancelled = False
    seen_sent: set[int] = set()

    for operation in script:
        if operation == "move_date" and not cancelled:
            version += 1
            due_at = due_at + timedelta(days=5)
            await session.execute(
                text(
                    "UPDATE deadlines SET version = :version, due_at = :due_at, "
                    "updated_at = now() WHERE id = :id"
                ),
                {"version": version, "due_at": due_at, "id": deadline_id},
            )
            await session.commit()
            await cancel_unsent_for_deadline(
                session, deadline_id=deadline_id, below_version=version
            )
            await session.commit()
            await fan_out_deadline(
                session,
                deadline_id=deadline_id,
                version=version,
                due_at=due_at,
                branch="CSE",
                target_admission_year=2024,
            )
            await session.commit()
            # Make the fresh reminders immediately claimable.
            await session.execute(
                text(
                    "UPDATE reminders SET next_attempt_at = now() - interval '1 second' "
                    "WHERE deadline_id = :id AND status = 'pending'"
                ),
                {"id": deadline_id},
            )
            await session.commit()

        elif operation == "cancel_deadline" and not cancelled:
            cancelled = True
            await session.execute(
                text("UPDATE deadlines SET status = 'cancelled' WHERE id = :id"),
                {"id": deadline_id},
            )
            await session.commit()
            await cancel_unsent_for_deadline(session, deadline_id=deadline_id)
            await session.commit()

        elif operation == "backfill" and not cancelled:
            await fan_out_deadline(
                session,
                deadline_id=deadline_id,
                version=version,
                due_at=due_at,
                branch="CSE",
                target_admission_year=2024,
            )
            await session.commit()

        elif operation == "run_worker":
            await worker.claim_and_process_once()
            # Checked here, not at the end: the invariant is about the state at
            # the moment of sending. A reminder legitimately sent at version 1
            # is still correct after a later edit moves the deadline to
            # version 2, so inspecting only final rows would reject valid runs.
            await _assert_new_sends_were_current(session, already_seen=seen_sent)

    # Drain whatever remains claimable, checking after each cycle.
    for _ in range(4):
        if not await worker.claim_and_process_once():
            break
        await _assert_new_sends_were_current(session, already_seen=seen_sent)

    # Every delivered message is accounted for by a delivery_logs row.
    delivered = await session.execute(
        text("SELECT count(*) FROM delivery_logs WHERE result = 'sent'")
    )
    assert delivered.scalar_one() == len(mailer.outbox)

    # Versions never run ahead of their parent, whatever the interleaving.
    ahead = await session.execute(
        text(
            "SELECT count(*) FROM reminders r JOIN deadlines d ON d.id = r.deadline_id "
            "WHERE r.deadline_version > d.version"
        )
    )
    assert ahead.scalar_one() == 0

    if cancelled:
        remaining = await session.execute(
            text("SELECT count(*) FROM reminders WHERE status IN ('pending', 'claimed')")
        )
        assert remaining.scalar_one() == 0, "a cancelled deadline left sendable reminders"


async def test_an_old_version_reminder_is_never_sent_after_a_move(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """The worked case behind Property 9, asserted directly."""
    session = truncated_db
    await _reset(session)

    user_id = await make_student(session, email="moved@example.com")
    due_at = now_utc() + timedelta(days=10)
    deadline_id = await make_deadline(
        session, due_at=due_at, branch="CSE", target_admission_year=2024
    )

    at = now_utc() - timedelta(minutes=1)
    result = await session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) VALUES (:d, :u, 1, 7, :at, :at) RETURNING id"
        ),
        {"d": deadline_id, "u": user_id, "at": at},
    )
    old_reminder_id = int(result.scalar_one())
    await session.commit()

    # The admin moves the date: version 2, old reminder superseded.
    await session.execute(
        text("UPDATE deadlines SET version = 2, due_at = :due_at WHERE id = :id"),
        {"due_at": due_at + timedelta(days=5), "id": deadline_id},
    )
    await session.commit()

    mailer = FakeMailer(failure_rate=0.0)
    worker = Worker(session_factory=session_factory, mailer=mailer, settings=test_settings)
    await worker.claim_and_process_once()

    row = await session.execute(
        text("SELECT status FROM reminders WHERE id = :id"), {"id": old_reminder_id}
    )
    assert row.scalar_one() == "cancelled"
    assert mailer.outbox == [], "a superseded reminder reached the mailer"

    logs = await session.execute(
        text("SELECT count(*) FROM delivery_logs WHERE reminder_id = :id"),
        {"id": old_reminder_id},
    )
    assert logs.scalar_one() == 0
