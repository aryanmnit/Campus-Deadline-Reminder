"""Property 20: reset tokens are hashed, time-bounded and single-use.

Validates Requirements 25.3, 25.6, 25.7.

A reset token can change a credential, so three guarantees matter: the stored
value is never the token, the window is exactly one hour, and one token can
never be spent twice however the attempts interleave.
"""

import hashlib
from datetime import timedelta

import pytest
from httpx import AsyncClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.constants import PASSWORD_RESET_TOKEN_TTL_HOURS
from api.security import generate_password_reset_token, hash_password_reset_token
from api.timeutil import now_utc
from tests.factories import make_student

NEW_PASSWORD = "a-brand-new-passphrase"


# --- Hashing ------------------------------------------------------------


@settings(max_examples=50)
@given(seed=st.integers(min_value=0, max_value=10_000))
def test_the_stored_value_is_never_the_token(seed: int) -> None:
    assert seed >= 0  # the draw only varies the number of generations
    raw, token_hash = generate_password_reset_token()

    assert token_hash != raw
    assert raw not in token_hash
    assert token_hash == hashlib.sha256(raw.encode("utf-8")).hexdigest()
    assert len(token_hash) == 64


def test_tokens_are_url_safe_and_long_enough() -> None:
    """32 random bytes, rendered URL-safe, so the link survives an email client."""
    for _ in range(50):
        raw, _ = generate_password_reset_token()
        assert all(character.isalnum() or character in "-_" for character in raw)
        # token_urlsafe(32) renders 32 bytes as ~43 base64url characters.
        assert len(raw) >= 43


def test_tokens_do_not_repeat() -> None:
    tokens = {generate_password_reset_token()[0] for _ in range(500)}
    assert len(tokens) == 500


def test_hashing_is_deterministic() -> None:
    raw, token_hash = generate_password_reset_token()
    assert hash_password_reset_token(raw) == token_hash


# --- The expiry window ----------------------------------------------------


@settings(max_examples=40, deadline=None)
@given(offset_minutes=st.integers(min_value=-240, max_value=240))
async def test_confirmation_succeeds_only_inside_the_one_hour_window(
    client: AsyncClient, committing_session: AsyncSession, offset_minutes: int
) -> None:
    """The token is valid exactly while `now` precedes `expires_at`."""
    await committing_session.execute(
        text(
            "TRUNCATE delivery_logs, reminders, password_reset_tokens, "
            "verification_tokens, rate_limit_events, deadlines, users "
            "RESTART IDENTITY CASCADE"
        )
    )
    await committing_session.commit()

    user_id = await make_student(committing_session, email="window@example.com")
    raw, token_hash = generate_password_reset_token()

    # Place the expiry relative to now, so the draw walks both sides of it.
    expires_at = now_utc() + timedelta(minutes=offset_minutes)
    await committing_session.execute(
        text(
            "INSERT INTO password_reset_tokens (user_id, token_hash, expires_at) "
            "VALUES (:u, :h, :e)"
        ),
        {"u": user_id, "h": token_hash, "e": expires_at},
    )
    await committing_session.commit()

    response = await client.post(
        "/api/auth/password-reset/confirm", json={"token": raw, "password": NEW_PASSWORD}
    )

    still_valid = expires_at > now_utc()
    if still_valid:
        assert response.status_code == 200, response.text
    else:
        assert response.status_code == 400
        assert "expired" in response.json()["detail"]


def test_the_window_is_one_hour() -> None:
    assert PASSWORD_RESET_TOKEN_TTL_HOURS == 1


# --- Single use -----------------------------------------------------------


@settings(max_examples=10, deadline=None)
@given(attempts=st.integers(min_value=2, max_value=5))
async def test_no_sequence_of_confirmations_succeeds_twice(
    client: AsyncClient, committing_session: AsyncSession, attempts: int
) -> None:
    await committing_session.execute(
        text(
            "TRUNCATE delivery_logs, reminders, password_reset_tokens, "
            "verification_tokens, rate_limit_events, deadlines, users "
            "RESTART IDENTITY CASCADE"
        )
    )
    await committing_session.commit()

    user_id = await make_student(committing_session, email="once@example.com")
    raw, token_hash = generate_password_reset_token()
    await committing_session.execute(
        text(
            "INSERT INTO password_reset_tokens (user_id, token_hash, expires_at) "
            "VALUES (:u, :h, now() + interval '1 hour')"
        ),
        {"u": user_id, "h": token_hash},
    )
    await committing_session.commit()

    statuses = []
    for index in range(attempts):
        response = await client.post(
            "/api/auth/password-reset/confirm",
            json={"token": raw, "password": f"{NEW_PASSWORD}-{index}"},
        )
        statuses.append(response.status_code)

    assert statuses[0] == 200
    assert all(status == 400 for status in statuses[1:]), statuses
    assert statuses.count(200) == 1, "a reset token was spent more than once"

    used = await committing_session.execute(
        text("SELECT count(*) FROM password_reset_tokens WHERE used_at IS NOT NULL")
    )
    assert used.scalar_one() == 1


@pytest.mark.parametrize("candidate", ["", "   ", "not-a-token", "a" * 43])
async def test_unknown_tokens_are_rejected_as_invalid_not_expired(
    client: AsyncClient, candidate: str
) -> None:
    response = await client.post(
        "/api/auth/password-reset/confirm",
        json={"token": candidate, "password": NEW_PASSWORD},
    )
    # An empty token fails schema validation; anything else is simply unknown.
    assert response.status_code in (400, 422)
    if response.status_code == 400:
        assert "not valid" in response.json()["detail"]
