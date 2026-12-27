"""Verification, subscription and reminder-admin endpoints.

Validates Requirements 2.1-2.7, 13.7, 13.8, 17.1-17.5.
"""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.mailer.fake import FakeMailer
from api.security import hash_verification_token
from api.timeutil import now_utc
from tests.factories import DEFAULT_PASSWORD, make_admin, make_deadline, make_student

SIGNUP_PAYLOAD = {
    "name": "Aryan Verma",
    "email": "aryan@example.com",
    "branch": "CSE",
    "study_year": 3,
    "password": "a-strong-passphrase",
    "consent": True,
}


def token_from(mailer: FakeMailer) -> str:
    """Pull the raw verification token out of the most recent email."""
    assert mailer.outbox, "no verification email was sent"
    body = mailer.outbox[-1].text
    assert "/verify/" in body, body
    return body.split("/verify/")[1].split()[0].strip()


# --- Verification -------------------------------------------------------


async def test_a_valid_token_confirms_the_address(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    await client.post("/api/students", json=SIGNUP_PAYLOAD)
    token = token_from(mailer)

    response = await client.post("/api/verification/verify", json={"token": token})
    assert response.status_code == 200
    assert "confirmed" in response.json()["message"].lower()

    row = await committing_session.execute(
        text("SELECT email_verified FROM users WHERE email = 'aryan@example.com'")
    )
    assert row.scalar_one() is True


async def test_verification_lets_the_student_sign_in(
    client: AsyncClient, mailer: FakeMailer
) -> None:
    await client.post("/api/students", json=SIGNUP_PAYLOAD)
    blocked = await client.post(
        "/api/auth/login",
        json={"email": "aryan@example.com", "password": "a-strong-passphrase"},
    )
    assert blocked.status_code == 403

    await client.post("/api/verification/verify", json={"token": token_from(mailer)})

    allowed = await client.post(
        "/api/auth/login",
        json={"email": "aryan@example.com", "password": "a-strong-passphrase"},
    )
    assert allowed.status_code == 200


async def test_verification_backfills_existing_deadlines(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """Requirement 2.4, and required test 6 from the student's side."""
    await client.post("/api/students", json=SIGNUP_PAYLOAD)
    row = await committing_session.execute(
        text("SELECT admission_year FROM users WHERE email = 'aryan@example.com'")
    )
    admission_year = row.scalar_one()

    await make_deadline(
        committing_session,
        title="Already scheduled",
        due_at=now_utc() + timedelta(days=30),
        branch="CSE",
        target_admission_year=admission_year,
    )

    before = await committing_session.execute(text("SELECT count(*) FROM reminders"))
    assert before.scalar_one() == 0, "an unverified student has no reminders"

    response = await client.post("/api/verification/verify", json={"token": token_from(mailer)})
    assert response.status_code == 200

    after = await committing_session.execute(
        text("SELECT days_before FROM reminders ORDER BY days_before")
    )
    assert [entry[0] for entry in after] == [1, 7]


async def test_a_token_cannot_be_used_twice(client: AsyncClient, mailer: FakeMailer) -> None:
    await client.post("/api/students", json=SIGNUP_PAYLOAD)
    token = token_from(mailer)

    assert (await client.post("/api/verification/verify", json={"token": token})).status_code == 200
    second = await client.post("/api/verification/verify", json={"token": token})
    assert second.status_code == 400
    assert "already been used" in second.json()["detail"]


async def test_an_expired_token_is_distinguished_from_an_invalid_one(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """Requirement 2.5."""
    await client.post("/api/students", json=SIGNUP_PAYLOAD)
    token = token_from(mailer)

    await committing_session.execute(
        text(
            "UPDATE verification_tokens SET expires_at = now() - interval '1 hour' "
            "WHERE token_hash = :h"
        ),
        {"h": hash_verification_token(token)},
    )
    await committing_session.commit()

    expired = await client.post("/api/verification/verify", json={"token": token})
    assert expired.status_code == 400
    assert "expired" in expired.json()["detail"]

    unknown = await client.post("/api/verification/verify", json={"token": "no-such-token"})
    assert unknown.status_code == 400
    assert "not valid" in unknown.json()["detail"]
    assert unknown.json()["detail"] != expired.json()["detail"]


async def test_tokens_are_stored_hashed(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    await client.post("/api/students", json=SIGNUP_PAYLOAD)
    token = token_from(mailer)

    row = await committing_session.execute(text("SELECT token_hash FROM verification_tokens"))
    stored = row.scalar_one()
    assert stored != token
    assert stored == hash_verification_token(token)


# --- Resend --------------------------------------------------------------


async def test_resend_sends_only_to_an_unverified_student(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    await client.post("/api/students", json=SIGNUP_PAYLOAD)
    mailer.clear()

    response = await client.post("/api/verification/resend", json={"email": "aryan@example.com"})
    assert response.status_code == 202
    assert mailer.recipients() == ["aryan@example.com"]

    # Once verified, a resend sends nothing but answers the same way.
    await client.post("/api/verification/verify", json={"token": token_from(mailer)})
    mailer.clear()

    again = await client.post("/api/verification/resend", json={"email": "aryan@example.com"})
    assert again.status_code == 202
    assert again.json() == response.json()
    assert mailer.outbox == []


async def test_resend_for_an_unknown_address_is_indistinguishable(
    client: AsyncClient, mailer: FakeMailer
) -> None:
    """Requirement 2.7: no enumeration oracle."""
    known = await client.post("/api/verification/resend", json={"email": "nobody-here@example.com"})
    assert known.status_code == 202
    assert mailer.outbox == []


async def test_resend_is_rate_limited(client: AsyncClient) -> None:
    """Requirement 18.3: 3 per hour per address."""
    statuses: list[int] = []
    for _ in range(5):
        response = await client.post(
            "/api/verification/resend", json={"email": "limited@example.com"}
        )
        statuses.append(response.status_code)

    assert statuses[:3] == [202, 202, 202]
    assert statuses[3] == 429


# --- Subscription --------------------------------------------------------


async def test_a_student_can_turn_reminders_off_and_back_on(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirements 13.7 and 13.8."""
    user_id = await make_student(committing_session, email="toggle@example.com")
    row = await committing_session.execute(
        text("SELECT admission_year FROM users WHERE id = :id"), {"id": user_id}
    )
    admission_year = row.scalar_one()
    await make_deadline(
        committing_session,
        due_at=now_utc() + timedelta(days=30),
        branch="CSE",
        target_admission_year=admission_year,
    )

    await client.post(
        "/api/auth/login", json={"email": "toggle@example.com", "password": DEFAULT_PASSWORD}
    )

    off = await client.post("/api/subscription", json={"subscribed": False})
    assert off.status_code == 200
    me_off = await client.get("/api/auth/me")
    assert me_off.json()["subscribed"] is False

    on = await client.post("/api/subscription", json={"subscribed": True})
    assert on.status_code == 200
    me_on = await client.get("/api/auth/me")
    assert me_on.json()["subscribed"] is True

    # Re-subscribing runs the backfill, so the reminders come back.
    reminders = await committing_session.execute(
        text("SELECT status FROM reminders WHERE user_id = :id AND status = 'pending'"),
        {"id": user_id},
    )
    assert len(reminders.all()) == 2


async def test_resubscribing_revives_reminders_cancelled_by_unsubscribing(
    client: AsyncClient, committing_session: AsyncSession, test_settings: Settings
) -> None:
    """Regression: `ON CONFLICT DO NOTHING` made re-subscribing a no-op.

    Unsubscribing cancels the queued rows, and those rows keep occupying the
    unique key `(deadline_id, user_id, deadline_version, days_before)`. A plain
    DO NOTHING therefore skipped every re-insert, so Requirement 13.7's promise
    that "the student's upcoming reminders come back" silently failed.
    """
    from api.security import create_unsubscribe_token

    user_id = await make_student(committing_session, email="revive@example.com")
    row = await committing_session.execute(
        text("SELECT admission_year FROM users WHERE id = :id"), {"id": user_id}
    )
    admission_year = row.scalar_one()
    await make_deadline(
        committing_session,
        title="Revivable",
        due_at=now_utc() + timedelta(days=30),
        branch="CSE",
        target_admission_year=admission_year,
    )

    from api.fanout import backfill_student

    await backfill_student(
        committing_session, user_id=user_id, branch="CSE", admission_year=admission_year
    )
    await committing_session.commit()

    pending = await committing_session.execute(
        text("SELECT count(*) FROM reminders WHERE user_id = :id AND status = 'pending'"),
        {"id": user_id},
    )
    assert pending.scalar_one() == 2

    token = create_unsubscribe_token(user_id, secret=test_settings.unsubscribe_secret)
    assert (await client.post("/api/unsubscribe", json={"token": token})).status_code == 200

    cancelled = await committing_session.execute(
        text("SELECT count(*) FROM reminders WHERE user_id = :id AND status = 'cancelled'"),
        {"id": user_id},
    )
    assert cancelled.scalar_one() == 2

    await client.post(
        "/api/auth/login", json={"email": "revive@example.com", "password": DEFAULT_PASSWORD}
    )
    assert (await client.post("/api/subscription", json={"subscribed": True})).status_code == 200

    revived = await committing_session.execute(
        text("SELECT status, count(*) FROM reminders WHERE user_id = :id GROUP BY status"),
        {"id": user_id},
    )
    assert dict(revived.all()) == {"pending": 2}, "the cancelled rows were not revived"


async def test_reviving_does_not_resurrect_a_delivered_reminder(
    client: AsyncClient, committing_session: AsyncSession, test_settings: Settings
) -> None:
    """The revive clause touches cancelled rows only."""
    from api.fanout import backfill_student

    user_id = await make_student(committing_session, email="delivered@example.com")
    row = await committing_session.execute(
        text("SELECT admission_year FROM users WHERE id = :id"), {"id": user_id}
    )
    admission_year = row.scalar_one()
    await make_deadline(
        committing_session,
        due_at=now_utc() + timedelta(days=30),
        branch="CSE",
        target_admission_year=admission_year,
    )
    await backfill_student(
        committing_session, user_id=user_id, branch="CSE", admission_year=admission_year
    )
    await committing_session.execute(
        text("UPDATE reminders SET status = 'sent' WHERE user_id = :id AND days_before = 7"),
        {"id": user_id},
    )
    await committing_session.commit()

    await backfill_student(
        committing_session, user_id=user_id, branch="CSE", admission_year=admission_year
    )
    await committing_session.commit()

    rows = await committing_session.execute(
        text("SELECT days_before, status FROM reminders WHERE user_id = :id ORDER BY days_before"),
        {"id": user_id},
    )
    assert [(entry[0], entry[1]) for entry in rows] == [(1, "pending"), (7, "sent")]


async def test_turning_reminders_off_cancels_queued_mail(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    user_id = await make_student(committing_session, email="quiet@example.com")
    deadline_id = await make_deadline(committing_session, due_at=now_utc() + timedelta(days=30))
    await committing_session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) VALUES (:d, :u, 1, 7, now(), now())"
        ),
        {"d": deadline_id, "u": user_id},
    )
    await committing_session.commit()

    await client.post(
        "/api/auth/login", json={"email": "quiet@example.com", "password": DEFAULT_PASSWORD}
    )
    assert (await client.post("/api/subscription", json={"subscribed": False})).status_code == 200

    rows = await committing_session.execute(
        text("SELECT DISTINCT status FROM reminders WHERE user_id = :id"), {"id": user_id}
    )
    assert [entry[0] for entry in rows] == ["cancelled"]


async def test_subscription_requires_a_student_session(client: AsyncClient) -> None:
    assert (await client.post("/api/subscription", json={"subscribed": True})).status_code == 401


# --- Admin reminder view --------------------------------------------------


async def test_reminder_list_defaults_to_failures_with_student_detail(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirements 17.1 and 17.3."""
    user_id = await make_student(
        committing_session, email="bounced@example.com", name="Bounced Student"
    )
    deadline_id = await make_deadline(
        committing_session, title="Fee payment", due_at=now_utc() + timedelta(days=30)
    )
    result = await committing_session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at, status, attempts, failure_count) VALUES "
            "(:d, :u, 1, 7, now(), now(), 'failed', 3, 3) RETURNING id"
        ),
        {"d": deadline_id, "u": user_id},
    )
    reminder_id = int(result.scalar_one())
    await committing_session.execute(
        text(
            "INSERT INTO delivery_logs (reminder_id, attempted_at, result, error_message) VALUES "
            "(:r, now() - interval '2 minutes', 'failed', 'mailbox full'), "
            "(:r, now() - interval '1 minute', 'failed', 'mailbox unavailable')"
        ),
        {"r": reminder_id},
    )
    await committing_session.commit()

    await make_admin(committing_session, email="admin@example.com")
    await client.post(
        "/api/auth/login", json={"email": "admin@example.com", "password": DEFAULT_PASSWORD}
    )

    response = await client.get("/api/reminders")
    assert response.status_code == 200

    rows = response.json()
    assert len(rows) == 1
    row = rows[0]
    assert row["student_name"] == "Bounced Student"
    assert row["student_email"] == "bounced@example.com"
    assert row["deadline_title"] == "Fee payment"
    assert row["attempts"] == 3
    assert row["failure_count"] == 3
    # The most recent attempt's error, not the first.
    assert row["last_error"] == "mailbox unavailable"


async def test_reminder_list_accepts_any_valid_status(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirement 17.2."""
    await make_admin(committing_session, email="admin@example.com")
    await client.post(
        "/api/auth/login", json={"email": "admin@example.com", "password": DEFAULT_PASSWORD}
    )

    for status_value in ("pending", "claimed", "sent", "failed", "cancelled"):
        response = await client.get("/api/reminders", params={"status": status_value})
        assert response.status_code == 200, status_value

    invalid = await client.get("/api/reminders", params={"status": "bogus"})
    assert invalid.status_code == 422


async def test_reminder_list_is_admin_only(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirement 17.5: this is the only place student contact details appear."""
    await make_student(committing_session, email="nosy@example.com")
    await client.post(
        "/api/auth/login", json={"email": "nosy@example.com", "password": DEFAULT_PASSWORD}
    )
    assert (await client.get("/api/reminders")).status_code == 403


@pytest.mark.parametrize("path", ["/api/reminders"])
async def test_reminder_list_rejects_anonymous_callers(client: AsyncClient, path: str) -> None:
    assert (await client.get(path)).status_code == 401
