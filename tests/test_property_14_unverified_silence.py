"""Property 14: unverified students receive only verification mail.

Validates Requirement 2.6.

Across any sequence of deadline, fan-out and worker operations, the outbox must
contain no message addressed to an unverified student other than verification
and signup-notice mail. This is the consent guarantee: the system never emails
an address nobody has confirmed.
"""

from datetime import timedelta

from httpx import AsyncClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.config import Settings
from api.fanout import backfill_student, fan_out_deadline
from api.mailer.fake import FakeMailer
from api.timeutil import now_utc
from tests.factories import make_deadline, make_student
from worker.loop import Worker

#: Subjects the system is permitted to send an unverified address.
ALLOWED_SUBJECTS = (
    "Confirm your email for campus deadline reminders",
    "Someone tried to sign up with your address",
)

operations = st.sampled_from(["create_deadline", "fan_out", "backfill", "run_worker"])


async def _reset(session: AsyncSession) -> None:
    await session.execute(
        text(
            "TRUNCATE delivery_logs, reminders, verification_tokens, "
            "password_reset_tokens, rate_limit_events, deadlines, users "
            "RESTART IDENTITY CASCADE"
        )
    )
    await session.commit()


@settings(max_examples=25, deadline=None)
@given(
    script=st.lists(operations, min_size=1, max_size=8),
    verified_too=st.booleans(),
)
async def test_an_unverified_student_gets_no_reminder_mail(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    script: list[str],
    verified_too: bool,
) -> None:
    session = truncated_db
    await _reset(session)

    unverified_id = await make_student(
        session, email="unverified@example.com", email_verified=False
    )
    if verified_too:
        await make_student(session, email="verified@example.com", email_verified=True)

    mailer = FakeMailer(failure_rate=0.0)
    worker = Worker(session_factory=session_factory, mailer=mailer, settings=test_settings)
    deadline_ids: list[int] = []

    for operation in script:
        if operation == "create_deadline":
            due_at = now_utc() + timedelta(days=30)
            deadline_ids.append(
                await make_deadline(
                    session, due_at=due_at, branch="CSE", target_admission_year=2024
                )
            )

        elif operation == "fan_out":
            for deadline_id in deadline_ids:
                await fan_out_deadline(
                    session,
                    deadline_id=deadline_id,
                    version=1,
                    due_at=now_utc() + timedelta(days=30),
                    branch="CSE",
                    target_admission_year=2024,
                )
            await session.commit()

        elif operation == "backfill":
            # Called directly, as if a caller forgot to check eligibility: the
            # SQL predicate must still refuse an unverified student.
            await backfill_student(
                session, user_id=unverified_id, branch="CSE", admission_year=2024
            )
            await session.commit()

        elif operation == "run_worker":
            # Make everything claimable, then drain.
            await session.execute(
                text(
                    "UPDATE reminders SET next_attempt_at = now() - interval '1 second' "
                    "WHERE status = 'pending'"
                )
            )
            await session.commit()
            for _ in range(3):
                if not await worker.claim_and_process_once():
                    break

    # --- The invariant -------------------------------------------------
    assert "unverified@example.com" not in mailer.recipients(), (
        "a reminder reached an address nobody confirmed"
    )

    # No reminder row should exist for the unverified student at all.
    rows = await session.execute(
        text("SELECT count(*) FROM reminders WHERE user_id = :id"), {"id": unverified_id}
    )
    assert rows.scalar_one() == 0

    for message in mailer.outbox:
        if message.to == "unverified@example.com":
            assert message.subject in ALLOWED_SUBJECTS


async def test_signup_mail_is_the_only_mail_an_unverified_address_receives(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """The permitted exception, stated explicitly."""
    await committing_session.execute(
        text(
            "TRUNCATE delivery_logs, reminders, verification_tokens, "
            "password_reset_tokens, rate_limit_events, deadlines, users "
            "RESTART IDENTITY CASCADE"
        )
    )
    await committing_session.commit()

    response = await client.post(
        "/api/students",
        json={
            "name": "Unconfirmed",
            "email": "unconfirmed@example.com",
            "branch": "CSE",
            "study_year": 3,
            "password": "a-strong-passphrase",
            "consent": True,
        },
    )
    assert response.status_code == 202

    assert [message.subject for message in mailer.outbox] == [ALLOWED_SUBJECTS[0]]
    assert mailer.recipients() == ["unconfirmed@example.com"]


async def test_verifying_then_backfilling_does_deliver(
    client: AsyncClient,
    committing_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """The mirror case: once confirmed, mail flows.

    Without this the property above could pass by never sending anything.
    """
    await committing_session.execute(
        text(
            "TRUNCATE delivery_logs, reminders, verification_tokens, "
            "password_reset_tokens, rate_limit_events, deadlines, users "
            "RESTART IDENTITY CASCADE"
        )
    )
    await committing_session.commit()

    user_id = await make_student(
        committing_session, email="confirmed@example.com", email_verified=True
    )
    deadline_id = await make_deadline(
        committing_session,
        due_at=now_utc() + timedelta(days=30),
        branch="CSE",
        target_admission_year=2024,
    )
    await fan_out_deadline(
        committing_session,
        deadline_id=deadline_id,
        version=1,
        due_at=now_utc() + timedelta(days=30),
        branch="CSE",
        target_admission_year=2024,
    )
    await committing_session.execute(
        text("UPDATE reminders SET next_attempt_at = now() - interval '1 second'")
    )
    await committing_session.commit()

    mailer = FakeMailer(failure_rate=0.0)
    worker = Worker(session_factory=session_factory, mailer=mailer, settings=test_settings)
    await worker.claim_and_process_once()

    # Two reminders per deadline, at 7 and 1 days before, both to this student.
    assert set(mailer.recipients()) == {"confirmed@example.com"}
    assert len(mailer.outbox) == 2
    assert user_id > 0
