"""Signup, profile and admin-seed tests.

Validates Requirements 1.1-1.12, 4.1-4.4, 11.1, 12.1-12.4.
"""

import os
from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.cli import main as cli_main
from api.cli import seed_admin
from api.mailer.fake import FakeMailer
from api.timeutil import admission_year_from_study_year, now_utc
from tests.factories import DEFAULT_PASSWORD, make_student

SIGNUP = "/api/students"


def _signup_payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "name": "Aryan Verma",
        "email": "aryan@example.com",
        "branch": "CSE",
        "study_year": 3,
        "password": "a-strong-passphrase",
        "consent": True,
    }
    return {**base, **overrides}


# --- Signup -------------------------------------------------------------


async def test_signup_creates_an_unverified_student_and_returns_202(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    response = await client.post(SIGNUP, json=_signup_payload())
    assert response.status_code == 202
    assert "id" not in response.json()

    row = await committing_session.execute(
        text(
            "SELECT role, branch, admission_year, subscribed, email_verified, password_hash "
            "FROM users WHERE email = 'aryan@example.com'"
        )
    )
    role, branch, admission_year, subscribed, verified, password_hash = row.one()
    assert role == "student"
    assert branch == "CSE"
    assert admission_year == admission_year_from_study_year(3, now_utc())
    assert subscribed is True
    assert verified is False
    assert password_hash.startswith("$2b$")
    assert "a-strong-passphrase" not in password_hash

    assert mailer.recipients() == ["aryan@example.com"]
    assert "verify/" in mailer.outbox[0].text


async def test_study_year_is_stored_as_admission_year(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await client.post(SIGNUP, json=_signup_payload(study_year=1))
    row = await committing_session.execute(
        text("SELECT admission_year FROM users WHERE email = 'aryan@example.com'")
    )
    assert row.scalar_one() == admission_year_from_study_year(1, now_utc())


@pytest.mark.parametrize("consent", [False, None])
async def test_signup_without_consent_is_rejected(
    client: AsyncClient, committing_session: AsyncSession, consent: object
) -> None:
    payload = _signup_payload()
    if consent is None:
        payload.pop("consent")
    else:
        payload["consent"] = consent

    response = await client.post(SIGNUP, json=payload)
    assert response.status_code == 422

    count = await committing_session.execute(text("SELECT count(*) FROM users"))
    assert count.scalar_one() == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("branch", "XXX"),
        ("study_year", 0),
        ("study_year", 5),
        ("email", "not-an-email"),
        ("email", "missing@tld"),
        ("password", "short"),
        ("name", ""),
    ],
)
async def test_invalid_signup_fields_are_rejected(
    client: AsyncClient, field: str, value: object
) -> None:
    response = await client.post(SIGNUP, json=_signup_payload(**{field: value}))
    assert response.status_code == 422, f"{field}={value!r} was accepted"


async def test_multibyte_password_over_the_byte_ceiling_is_rejected(
    client: AsyncClient,
) -> None:
    response = await client.post(SIGNUP, json=_signup_payload(password="\u0905" * 30))
    assert response.status_code == 422
    assert "byte" in response.text.lower()


async def test_existing_unverified_address_gets_a_fresh_verification_mail(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """Requirement 1.10, and the response must match a brand-new signup."""
    first = await client.post(SIGNUP, json=_signup_payload())
    mailer.clear()

    second = await client.post(SIGNUP, json=_signup_payload(name="Someone Else"))
    assert second.status_code == first.status_code == 202
    assert second.json() == first.json()

    count = await committing_session.execute(text("SELECT count(*) FROM users"))
    assert count.scalar_one() == 1

    assert mailer.recipients() == ["aryan@example.com"]
    assert "verify/" in mailer.outbox[0].text


async def test_existing_verified_address_gets_a_login_notice_not_a_verification_link(
    client: AsyncClient, committing_session: AsyncSession, mailer: FakeMailer
) -> None:
    """Requirement 1.11."""
    await make_student(committing_session, email="aryan@example.com", email_verified=True)
    mailer.clear()

    response = await client.post(SIGNUP, json=_signup_payload())
    assert response.status_code == 202

    assert mailer.recipients() == ["aryan@example.com"]
    body = mailer.outbox[0].text
    assert "/login" in body
    assert "verify/" not in body


async def test_all_three_signup_outcomes_return_identical_responses(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirement 1.12: the response is never an existence oracle."""
    new_address = await client.post(SIGNUP, json=_signup_payload(email="new@example.com"))

    await client.post(SIGNUP, json=_signup_payload(email="unverified@example.com"))
    repeat_unverified = await client.post(
        SIGNUP, json=_signup_payload(email="unverified@example.com")
    )

    await make_student(committing_session, email="verified@example.com")
    already_verified = await client.post(SIGNUP, json=_signup_payload(email="verified@example.com"))

    assert new_address.status_code == repeat_unverified.status_code == 202
    assert already_verified.status_code == 202
    assert new_address.json() == repeat_unverified.json() == already_verified.json()


async def test_signup_is_rate_limited_per_ip(client: AsyncClient) -> None:
    statuses: list[int] = []
    for index in range(7):
        response = await client.post(SIGNUP, json=_signup_payload(email=f"user{index}@example.com"))
        statuses.append(response.status_code)
    assert statuses[:5] == [202] * 5
    assert statuses[5] == 429


async def test_domain_allowlist_is_enforced_when_configured(
    app: FastAPI, client: AsyncClient
) -> None:
    app.state.settings.allowed_email_domains = ("college.edu",)

    rejected = await client.post(SIGNUP, json=_signup_payload(email="someone@gmail.com"))
    assert rejected.status_code == 422
    assert "college.edu" in rejected.text

    accepted = await client.post(SIGNUP, json=_signup_payload(email="someone@college.edu"))
    assert accepted.status_code == 202


# --- Profile ------------------------------------------------------------


async def test_cohort_change_cancels_mismatched_and_backfills_new(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirement 12.3."""
    user_id = await make_student(committing_session, email="switch@example.com", branch="CSE")
    row = await committing_session.execute(
        text("SELECT admission_year FROM users WHERE id = :id"), {"id": user_id}
    )
    admission_year = row.scalar_one()

    await committing_session.execute(
        text(
            "INSERT INTO deadlines (title, description, due_at, branch, target_admission_year) "
            "VALUES ('CSE only', '', :due_at, 'CSE', :year), "
            "('ECE only', '', :due_at, 'ECE', :year)"
        ),
        {"due_at": now_utc() + timedelta(days=30), "year": admission_year},
    )
    await committing_session.commit()

    from api.fanout import backfill_student

    await backfill_student(
        committing_session, user_id=user_id, branch="CSE", admission_year=admission_year
    )
    await committing_session.commit()

    await client.post(
        "/api/auth/login", json={"email": "switch@example.com", "password": DEFAULT_PASSWORD}
    )
    response = await client.patch("/api/students/me", json={"branch": "ECE"})
    assert response.status_code == 200
    assert response.json()["branch"] == "ECE"

    rows = await committing_session.execute(
        text(
            "SELECT d.title, r.status FROM reminders r JOIN deadlines d ON d.id = r.deadline_id "
            "ORDER BY d.title, r.days_before"
        )
    )
    by_title: dict[str, set[str]] = {}
    for title, status in rows:
        by_title.setdefault(title, set()).add(status)

    assert by_title["CSE only"] == {"cancelled"}
    assert by_title["ECE only"] == {"pending"}


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "new@example.com"},
        {"role": "admin"},
        {"email_verified": True},
        {"subscribed": False},
        {},
    ],
)
async def test_profile_patch_rejects_protected_fields(
    client: AsyncClient, committing_session: AsyncSession, payload: dict[str, object]
) -> None:
    """Requirement 12.2."""
    await make_student(committing_session, email="locked@example.com")
    await client.post(
        "/api/auth/login", json={"email": "locked@example.com", "password": DEFAULT_PASSWORD}
    )

    response = await client.patch("/api/students/me", json=payload)
    assert response.status_code == 422


async def test_admin_cannot_use_the_student_profile_endpoint(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    from tests.factories import make_admin

    await make_admin(committing_session, email="admin@example.com")
    await client.post(
        "/api/auth/login", json={"email": "admin@example.com", "password": DEFAULT_PASSWORD}
    )
    response = await client.patch("/api/students/me", json={"name": "Renamed"})
    assert response.status_code == 403


# --- Admin seed CLI ------------------------------------------------------


async def test_seed_admin_creates_then_is_a_no_op(
    committing_session: AsyncSession, database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Requirements 4.2 and 4.3."""
    await committing_session.execute(text("DELETE FROM users WHERE role = 'admin'"))
    await committing_session.commit()

    tracked = ("ADMIN_EMAIL", "ADMIN_PASSWORD", "DATABASE_URL", "BCRYPT_COST")
    previous = {key: os.environ.get(key) for key in tracked}
    os.environ.update(
        {
            "ADMIN_EMAIL": "seeded-admin@example.com",
            "ADMIN_PASSWORD": "a-strong-admin-pass",
            "DATABASE_URL": database_url,
            "BCRYPT_COST": "4",
        }
    )
    try:
        from api.config import get_settings

        get_settings.cache_clear()

        # Awaited directly: asyncio.run cannot nest inside the test's loop.
        assert await seed_admin() == 0
        assert "created" in capsys.readouterr().out.lower()

        assert await seed_admin() == 0
        assert "no action taken" in capsys.readouterr().out.lower()
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        from api.config import get_settings

        get_settings.cache_clear()

    row = await committing_session.execute(
        text(
            "SELECT role, branch, admission_year, email_verified FROM users "
            "WHERE email = 'seeded-admin@example.com'"
        )
    )
    role, branch, admission_year, verified = row.one()
    assert (role, branch, admission_year, verified) == ("admin", None, None, True)

    count = await committing_session.execute(
        text("SELECT count(*) FROM users WHERE email = 'seeded-admin@example.com'")
    )
    assert count.scalar_one() == 1

    await committing_session.execute(
        text("DELETE FROM users WHERE email = 'seeded-admin@example.com'")
    )
    await committing_session.commit()


@pytest.mark.parametrize("missing", ["ADMIN_EMAIL", "ADMIN_PASSWORD"])
def test_seed_admin_exits_non_zero_without_credentials(
    missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Requirement 4.4."""
    previous = {key: os.environ.get(key) for key in ("ADMIN_EMAIL", "ADMIN_PASSWORD")}
    os.environ["ADMIN_EMAIL"] = "admin@example.com"
    os.environ["ADMIN_PASSWORD"] = "a-strong-admin-pass"
    os.environ.pop(missing, None)
    try:
        assert cli_main(["seed-admin"]) == 2
        assert missing in capsys.readouterr().err
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
