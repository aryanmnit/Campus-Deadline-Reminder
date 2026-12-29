"""Password reset integration tests.

Validates Requirements 25.1, 25.2, 25.5-25.10.
"""

from datetime import timedelta

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.mailer.fake import FakeMailer
from api.security import hash_password_reset_token, verify_password
from api.timeutil import now_utc
from tests.factories import DEFAULT_PASSWORD, make_deadline, make_student

REQUEST = "/api/auth/password-reset/request"
CONFIRM = "/api/auth/password-reset/confirm"
NEW_PASSWORD = "a-brand-new-passphrase"


def token_from(mailer: FakeMailer) -> str:
    """Pull the raw reset token out of the most recent email."""
    assert mailer.outbox, "no reset email was sent"
    body = mailer.outbox[-1].text
    assert "/reset-password/" in body, body
    return body.split("/reset-password/")[1].split()[0].strip()


# --- Happy path -----------------------------------------------------------


async def test_the_full_reset_journey(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    await make_student(committing_session, email="forgetful@example.com")

    requested = await client.post(REQUEST, json={"email": "forgetful@example.com"})
    assert requested.status_code == 202
    assert mailer.recipients() == ["forgetful@example.com"]
    assert "expires in one hour" in mailer.outbox[-1].text

    confirmed = await client.post(
        CONFIRM, json={"token": token_from(mailer), "password": NEW_PASSWORD}
    )
    assert confirmed.status_code == 200

    # No session was established by the reset itself.
    assert "session" not in client.cookies
    assert (await client.get("/api/auth/me")).status_code == 401

    # The new password works and the old one does not.
    old = await client.post(
        "/api/auth/login",
        json={"email": "forgetful@example.com", "password": DEFAULT_PASSWORD},
    )
    assert old.status_code == 401

    new = await client.post(
        "/api/auth/login", json={"email": "forgetful@example.com", "password": NEW_PASSWORD}
    )
    assert new.status_code == 200


async def test_the_new_password_is_stored_as_a_bcrypt_hash(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    await make_student(committing_session, email="hashed@example.com")
    await client.post(REQUEST, json={"email": "hashed@example.com"})
    await client.post(CONFIRM, json={"token": token_from(mailer), "password": NEW_PASSWORD})

    row = await committing_session.execute(
        text("SELECT password_hash FROM users WHERE email = 'hashed@example.com'")
    )
    stored = row.scalar_one()
    assert stored.startswith("$2b$")
    assert NEW_PASSWORD not in stored
    assert verify_password(NEW_PASSWORD, stored)


async def test_tokens_are_stored_hashed(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    await make_student(committing_session, email="hash@example.com")
    await client.post(REQUEST, json={"email": "hash@example.com"})
    token = token_from(mailer)

    row = await committing_session.execute(text("SELECT token_hash FROM password_reset_tokens"))
    stored = row.scalar_one()
    assert stored != token
    assert stored == hash_password_reset_token(token)


# --- Token lifecycle ------------------------------------------------------


async def test_an_expired_token_is_rejected(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    await make_student(committing_session, email="late@example.com")
    await client.post(REQUEST, json={"email": "late@example.com"})
    token = token_from(mailer)

    await committing_session.execute(
        text(
            "UPDATE password_reset_tokens SET expires_at = now() - interval '1 minute' "
            "WHERE token_hash = :h"
        ),
        {"h": hash_password_reset_token(token)},
    )
    await committing_session.commit()

    response = await client.post(CONFIRM, json={"token": token, "password": NEW_PASSWORD})
    assert response.status_code == 400
    assert "expired" in response.json()["detail"]

    # The password is unchanged.
    assert (
        await client.post(
            "/api/auth/login",
            json={"email": "late@example.com", "password": DEFAULT_PASSWORD},
        )
    ).status_code == 200


async def test_a_used_token_is_rejected_on_every_repeat(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    await make_student(committing_session, email="repeat@example.com")
    await client.post(REQUEST, json={"email": "repeat@example.com"})
    token = token_from(mailer)

    first = await client.post(CONFIRM, json={"token": token, "password": NEW_PASSWORD})
    assert first.status_code == 200

    for _ in range(3):
        again = await client.post(
            CONFIRM, json={"token": token, "password": "yet-another-passphrase"}
        )
        assert again.status_code == 400
        assert "already been used" in again.json()["detail"]

    # The password is the one set by the single successful confirmation.
    assert (
        await client.post(
            "/api/auth/login",
            json={"email": "repeat@example.com", "password": NEW_PASSWORD},
        )
    ).status_code == 200


async def test_a_second_request_invalidates_the_first_token(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """Requirement 25.6: confirming voids every other outstanding token."""
    await make_student(committing_session, email="twice@example.com")

    await client.post(REQUEST, json={"email": "twice@example.com"})
    first_token = token_from(mailer)
    await client.post(REQUEST, json={"email": "twice@example.com"})
    second_token = token_from(mailer)
    assert first_token != second_token

    # Spending the newer one voids the older.
    assert (
        await client.post(CONFIRM, json={"token": second_token, "password": NEW_PASSWORD})
    ).status_code == 200

    stale = await client.post(
        CONFIRM, json={"token": first_token, "password": "a-third-passphrase"}
    )
    assert stale.status_code == 400
    assert "already been used" in stale.json()["detail"]

    outstanding = await committing_session.execute(
        text("SELECT count(*) FROM password_reset_tokens WHERE used_at IS NULL")
    )
    assert outstanding.scalar_one() == 0


# --- Existence neutrality --------------------------------------------------


async def test_the_response_is_identical_for_registered_and_unregistered(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """Requirement 25.1."""
    await make_student(committing_session, email="known@example.com")

    registered = await client.post(REQUEST, json={"email": "known@example.com"})
    unregistered = await client.post(REQUEST, json={"email": "ghost@example.com"})

    assert registered.status_code == unregistered.status_code == 202
    assert registered.content == unregistered.content, "the bodies must be byte-identical"

    # Only the real address received mail.
    assert mailer.recipients() == ["known@example.com"]


async def test_no_token_is_created_for_an_unknown_address(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await client.post(REQUEST, json={"email": "nobody@example.com"})
    rows = await committing_session.execute(text("SELECT count(*) FROM password_reset_tokens"))
    assert rows.scalar_one() == 0


# --- Password policy --------------------------------------------------------


async def test_the_same_password_bounds_as_signup_apply(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """Requirement 25.5."""
    await make_student(committing_session, email="policy@example.com")
    await client.post(REQUEST, json={"email": "policy@example.com"})
    token = token_from(mailer)

    too_short = await client.post(CONFIRM, json={"token": token, "password": "short"})
    assert too_short.status_code == 422

    # Devanagari is three bytes per character: 30 characters is 90 bytes.
    too_long = await client.post(CONFIRM, json={"token": token, "password": "\u0905" * 30})
    assert too_long.status_code == 422
    assert "byte" in too_long.text.lower()

    # A rejected attempt must not spend the token.
    assert (
        await client.post(CONFIRM, json={"token": token, "password": NEW_PASSWORD})
    ).status_code == 200


# --- Verification and backfill -----------------------------------------------


async def test_a_reset_by_an_unverified_user_verifies_and_backfills(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """Requirement 25.8: receiving the link proves control of the inbox."""
    user_id = await make_student(
        committing_session, email="unverified@example.com", email_verified=False
    )
    row = await committing_session.execute(
        text("SELECT admission_year FROM users WHERE id = :id"), {"id": user_id}
    )
    admission_year = row.scalar_one()
    await make_deadline(
        committing_session,
        title="Waiting deadline",
        due_at=now_utc() + timedelta(days=30),
        branch="CSE",
        target_admission_year=admission_year,
    )

    before = await committing_session.execute(
        text("SELECT count(*) FROM reminders WHERE user_id = :id"), {"id": user_id}
    )
    assert before.scalar_one() == 0

    await client.post(REQUEST, json={"email": "unverified@example.com"})
    assert (
        await client.post(CONFIRM, json={"token": token_from(mailer), "password": NEW_PASSWORD})
    ).status_code == 200

    verified = await committing_session.execute(
        text("SELECT email_verified FROM users WHERE id = :id"), {"id": user_id}
    )
    assert verified.scalar_one() is True

    after = await committing_session.execute(
        text("SELECT days_before FROM reminders WHERE user_id = :id ORDER BY days_before"),
        {"id": user_id},
    )
    assert [entry[0] for entry in after] == [1, 7]

    # And the account can now sign in, which it could not before.
    assert (
        await client.post(
            "/api/auth/login",
            json={"email": "unverified@example.com", "password": NEW_PASSWORD},
        )
    ).status_code == 200


async def test_a_reset_by_a_verified_user_does_not_duplicate_reminders(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    user_id = await make_student(committing_session, email="already@example.com")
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

    from api.fanout import backfill_student

    await backfill_student(
        committing_session, user_id=user_id, branch="CSE", admission_year=admission_year
    )
    await committing_session.commit()

    await client.post(REQUEST, json={"email": "already@example.com"})
    await client.post(CONFIRM, json={"token": token_from(mailer), "password": NEW_PASSWORD})

    rows = await committing_session.execute(
        text("SELECT count(*) FROM reminders WHERE user_id = :id"), {"id": user_id}
    )
    assert rows.scalar_one() == 2


# --- Rate limiting -------------------------------------------------------------


async def test_requests_are_rate_limited_per_email(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirement 25.10: 3 per hour per address."""
    await make_student(committing_session, email="spammed@example.com")

    statuses: list[int] = []
    for _ in range(5):
        response = await client.post(REQUEST, json={"email": "spammed@example.com"})
        statuses.append(response.status_code)

    assert statuses[:3] == [202, 202, 202]
    assert statuses[3] == 429


async def test_requests_are_rate_limited_per_ip_across_addresses(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """5 per hour per IP, so probing many addresses from one machine is capped."""
    statuses: list[int] = []
    for index in range(7):
        response = await client.post(REQUEST, json={"email": f"probe{index}@example.com"})
        statuses.append(response.status_code)

    assert statuses[:5] == [202] * 5
    assert statuses[5] == 429


async def test_the_rate_limit_response_reveals_nothing(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_student(committing_session, email="real@example.com")

    async def exhaust(email: str) -> tuple[int, bytes]:
        last = await client.post(REQUEST, json={"email": email})
        for _ in range(5):
            last = await client.post(REQUEST, json={"email": email})
        return last.status_code, last.content

    real = await exhaust("real@example.com")
    fake = await exhaust("fake@example.com")
    assert real[0] == fake[0] == 429
    assert real[1] == fake[1]


async def test_the_limit_response_carries_retry_after(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_student(committing_session, email="retry@example.com")
    last = None
    for _ in range(6):
        last = await client.post(REQUEST, json={"email": "retry@example.com"})
    assert last is not None
    assert last.status_code == 429
    assert "retry-after" in {header.lower() for header in last.headers}
