"""Authentication integration tests.

Validates Requirements 3.1-3.7, 4.5, 18.2, 18.5.
"""

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import SESSION_COOKIE
from tests.factories import DEFAULT_PASSWORD, make_admin, make_student


async def test_login_sets_an_httponly_samesite_strict_cookie(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_student(committing_session, email="cookie@example.com")

    response = await client.post(
        "/api/auth/login", json={"email": "cookie@example.com", "password": DEFAULT_PASSWORD}
    )
    assert response.status_code == 200

    raw = response.headers["set-cookie"].lower()
    assert f"{SESSION_COOKIE}=" in raw
    assert "httponly" in raw
    assert "samesite=strict" in raw
    assert "path=/" in raw
    # cookie_secure is False in tests so the cookie works over plain HTTP.
    assert "max-age=3600" in raw


async def test_me_returns_identity_with_derived_study_year(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_student(
        committing_session, email="me@example.com", branch="ECE", admission_year=2024
    )
    await client.post(
        "/api/auth/login", json={"email": "me@example.com", "password": DEFAULT_PASSWORD}
    )

    response = await client.get("/api/auth/me")
    assert response.status_code == 200

    body = response.json()
    assert body["email"] == "me@example.com"
    assert body["role"] == "student"
    assert body["branch"] == "ECE"
    assert body["subscribed"] is True
    assert body["email_verified"] is True
    assert isinstance(body["study_year"], int)
    assert "password_hash" not in body
    assert "admission_year" not in body


async def test_me_is_401_without_a_cookie(client: AsyncClient) -> None:
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_me_is_401_with_a_tampered_cookie(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_student(committing_session, email="tamper@example.com")
    await client.post(
        "/api/auth/login", json={"email": "tamper@example.com", "password": DEFAULT_PASSWORD}
    )

    client.cookies.set(SESSION_COOKIE, "not.a.jwt")
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_logout_clears_the_cookie(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_student(committing_session, email="bye@example.com")
    await client.post(
        "/api/auth/login", json={"email": "bye@example.com", "password": DEFAULT_PASSWORD}
    )
    assert (await client.get("/api/auth/me")).status_code == 200

    response = await client.post("/api/auth/logout")
    assert response.status_code == 200
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_wrong_password_and_unknown_email_are_indistinguishable(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirement 3.3: no enumeration oracle on the login endpoint."""
    await make_student(committing_session, email="known@example.com")

    wrong_password = await client.post(
        "/api/auth/login", json={"email": "known@example.com", "password": "wrong-password-x"}
    )
    unknown_email = await client.post(
        "/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-password-x"}
    )

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()


async def test_unverified_student_cannot_sign_in(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_student(committing_session, email="unverified@example.com", email_verified=False)
    response = await client.post(
        "/api/auth/login",
        json={"email": "unverified@example.com", "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 403
    assert "verify" in response.text.lower()


async def test_login_is_case_insensitive_on_the_address(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_student(committing_session, email="mixed@example.com")
    response = await client.post(
        "/api/auth/login", json={"email": "Mixed@Example.COM", "password": DEFAULT_PASSWORD}
    )
    assert response.status_code == 200


async def test_login_is_rate_limited(client: AsyncClient, committing_session: AsyncSession) -> None:
    """Requirement 18.2: 10 attempts per 15 minutes per email and IP."""
    await make_student(committing_session, email="brute@example.com")

    statuses = []
    for _ in range(12):
        response = await client.post(
            "/api/auth/login", json={"email": "brute@example.com", "password": "wrong-password"}
        )
        statuses.append(response.status_code)

    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429
    last = await client.post(
        "/api/auth/login", json={"email": "brute@example.com", "password": "wrong-password"}
    )
    assert last.status_code == 429
    assert "retry-after" in {header.lower() for header in last.headers}


async def test_rate_limit_response_does_not_reveal_existence(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirement 18.5."""
    await make_student(committing_session, email="exists@example.com")

    async def exhaust(email: str) -> tuple[int, str]:
        response = None
        for _ in range(11):
            response = await client.post(
                "/api/auth/login", json={"email": email, "password": "wrong-password"}
            )
        assert response is not None
        return response.status_code, response.text

    existing = await exhaust("exists@example.com")
    missing = await exhaust("ghost@example.com")
    assert existing == missing


async def test_admin_login_yields_the_admin_role(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    await make_admin(committing_session, email="boss@example.com")
    await client.post(
        "/api/auth/login", json={"email": "boss@example.com", "password": DEFAULT_PASSWORD}
    )

    body = (await client.get("/api/auth/me")).json()
    assert body["role"] == "admin"
    assert body["branch"] is None
    assert body["study_year"] is None


async def test_a_deleted_account_with_a_live_cookie_is_rejected(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    user_id = await make_student(committing_session, email="ghosted@example.com")
    await client.post(
        "/api/auth/login", json={"email": "ghosted@example.com", "password": DEFAULT_PASSWORD}
    )
    assert (await client.get("/api/auth/me")).status_code == 200

    await committing_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    await committing_session.commit()

    assert (await client.get("/api/auth/me")).status_code == 401
