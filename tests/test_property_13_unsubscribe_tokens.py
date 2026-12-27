"""Property 13: unsubscribe tokens round trip, resist tampering, never expire.

Validates Requirements 13.1, 13.4, 13.5.

The token is the only thing identifying a student to an endpoint that has no
session, so three guarantees matter: it decodes back to the right id, no
mutation of it verifies, and age never invalidates it.
"""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.security import (
    TokenError,
    create_unsubscribe_token,
    verify_unsubscribe_token,
)
from api.timeutil import now_utc
from tests.factories import make_deadline, make_student

SECRET = "unsubscribe-secret-for-properties"
user_ids = st.integers(min_value=1, max_value=2**40)


# --- Round trip ---------------------------------------------------------


@given(user_id=user_ids)
def test_a_token_decodes_back_to_its_user_id(user_id: int) -> None:
    token = create_unsubscribe_token(user_id, secret=SECRET)
    assert verify_unsubscribe_token(token, secret=SECRET) == user_id


@given(user_id=user_ids)
def test_tokens_are_url_safe(user_id: int) -> None:
    """They travel in an email link, so no character may need escaping."""
    token = create_unsubscribe_token(user_id, secret=SECRET)
    assert all(character.isalnum() or character in "-_." for character in token)


@given(a=user_ids, b=user_ids)
def test_different_users_get_different_tokens(a: int, b: int) -> None:
    token_a = create_unsubscribe_token(a, secret=SECRET)
    token_b = create_unsubscribe_token(b, secret=SECRET)
    assert (token_a == token_b) == (a == b)


# --- Tamper resistance --------------------------------------------------


@settings(max_examples=100)
@given(user_id=user_ids, position=st.integers(min_value=0, max_value=200))
def test_no_single_character_mutation_verifies(user_id: int, position: int) -> None:
    token = create_unsubscribe_token(user_id, secret=SECRET)
    index = position % len(token)
    original = token[index]
    # Flip to a different character from the same alphabet.
    replacement = "A" if original != "A" else "B"
    mutated = f"{token[:index]}{replacement}{token[index + 1 :]}"

    if mutated == token:
        return
    with pytest.raises(TokenError):
        verify_unsubscribe_token(mutated, secret=SECRET)


@given(user_id=user_ids, other_secret=st.text(min_size=1, max_size=40))
def test_a_token_signed_with_another_secret_does_not_verify(
    user_id: int, other_secret: str
) -> None:
    if other_secret == SECRET:
        return
    token = create_unsubscribe_token(user_id, secret=other_secret)
    with pytest.raises(TokenError):
        verify_unsubscribe_token(token, secret=SECRET)


@pytest.mark.parametrize(
    "candidate",
    ["", ".", "abc", "abc.", ".abc", "1", "42", "MQ", "MQ.", "MQ.wrongsignature"],
)
def test_malformed_and_bare_values_are_rejected(candidate: str) -> None:
    """Requirement 13.6: a bare user id is not a token."""
    with pytest.raises(TokenError):
        verify_unsubscribe_token(candidate, secret=SECRET)


def test_a_bare_user_id_is_never_accepted() -> None:
    token = create_unsubscribe_token(7, secret=SECRET)
    payload = token.split(".")[0]
    with pytest.raises(TokenError):
        verify_unsubscribe_token(payload, secret=SECRET)
    with pytest.raises(TokenError):
        verify_unsubscribe_token("7", secret=SECRET)


# --- Age independence and idempotence -----------------------------------


def test_verification_does_not_depend_on_age() -> None:
    """There is no timestamp in the token, so there is nothing to expire.

    An unsubscribe link that stops working is never acceptable, so this is
    asserted on the token's structure rather than by waiting.
    """
    token = create_unsubscribe_token(99, secret=SECRET)
    payload, _, _ = token.partition(".")
    import base64

    decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    assert decoded == b"99", "the payload carries the id and nothing time-based"
    assert verify_unsubscribe_token(token, secret=SECRET) == 99


@settings(max_examples=10, deadline=None)
@given(clicks=st.integers(min_value=1, max_value=4))
async def test_unsubscribe_is_idempotent_over_repeated_clicks(
    client: AsyncClient,
    committing_session: AsyncSession,
    test_settings: Settings,
    clicks: int,
) -> None:
    await committing_session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await committing_session.commit()

    user_id = await make_student(committing_session, email="idem@example.com")
    deadline_id = await make_deadline(committing_session, due_at=now_utc() + timedelta(days=30))
    at = now_utc() + timedelta(days=20)
    await committing_session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at) VALUES (:d, :u, 1, 7, :at, :at)"
        ),
        {"d": deadline_id, "u": user_id, "at": at},
    )
    await committing_session.commit()

    token = create_unsubscribe_token(user_id, secret=test_settings.unsubscribe_secret)

    responses = []
    for _ in range(clicks):
        response = await client.post("/api/unsubscribe", json={"token": token})
        responses.append((response.status_code, response.json()))

    # Every click returns the same thing.
    assert all(entry == responses[0] for entry in responses)
    assert responses[0][0] == 200

    row = await committing_session.execute(
        text("SELECT subscribed FROM users WHERE id = :id"), {"id": user_id}
    )
    assert row.scalar_one() is False

    statuses = await committing_session.execute(
        text("SELECT DISTINCT status FROM reminders WHERE user_id = :id"), {"id": user_id}
    )
    assert [entry[0] for entry in statuses] == ["cancelled"]


async def test_unsubscribe_cancels_queued_reminders_not_just_future_ones(
    client: AsyncClient, committing_session: AsyncSession, test_settings: Settings
) -> None:
    """Requirement 13.3: a click stops mail already queued for tonight."""
    await committing_session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await committing_session.commit()

    user_id = await make_student(committing_session, email="queued@example.com")
    deadline_id = await make_deadline(committing_session, due_at=now_utc() + timedelta(days=30))
    await committing_session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at, status, claimed_until) VALUES "
            "(:d, :u, 1, 7, now(), now(), 'pending', NULL), "
            "(:d, :u, 1, 1, now(), now(), 'claimed', now() + interval '5 minutes')"
        ),
        {"d": deadline_id, "u": user_id},
    )
    await committing_session.commit()

    token = create_unsubscribe_token(user_id, secret=test_settings.unsubscribe_secret)
    response = await client.post("/api/unsubscribe", json={"token": token})
    assert response.status_code == 200

    rows = await committing_session.execute(
        text("SELECT days_before, status FROM reminders WHERE user_id = :id ORDER BY days_before"),
        {"id": user_id},
    )
    assert [(entry[0], entry[1]) for entry in rows] == [(1, "cancelled"), (7, "cancelled")]


async def test_a_tampered_token_is_rejected_by_the_endpoint(
    client: AsyncClient, committing_session: AsyncSession, test_settings: Settings
) -> None:
    user_id = await make_student(committing_session, email="tampered@example.com")
    token = create_unsubscribe_token(user_id, secret=test_settings.unsubscribe_secret)
    broken = f"{token[:-2]}XY"

    response = await client.post("/api/unsubscribe", json={"token": broken})
    assert response.status_code == 400

    row = await committing_session.execute(
        text("SELECT subscribed FROM users WHERE id = :id"), {"id": user_id}
    )
    assert row.scalar_one() is True, "a rejected token must change nothing"


async def test_unsubscribe_needs_no_session(
    client: AsyncClient, committing_session: AsyncSession, test_settings: Settings
) -> None:
    """It is clicked from an inbox, so there is no cookie to present."""
    user_id = await make_student(committing_session, email="nosession@example.com")
    token = create_unsubscribe_token(user_id, secret=test_settings.unsubscribe_secret)

    assert "session" not in client.cookies
    response = await client.post("/api/unsubscribe", json={"token": token})
    assert response.status_code == 200
