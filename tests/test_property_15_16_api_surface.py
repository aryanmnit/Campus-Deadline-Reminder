"""Properties 15 and 16: list bounds and route-table invariants.

* Property 15 - list endpoints are ordered and bounded (Requirements 8.4, 17.4).
* Property 16 - every route is /api-prefixed, and admin-only routes reject a
  student session with 403 and no state change (Requirements 4.5, 22.2).
"""

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.constants import LIST_LIMIT
from api.timeutil import now_utc
from tests.factories import make_admin, make_deadline, make_student

#: (method, path) pairs the design marks admin-only.
ADMIN_ONLY_ROUTES = [
    ("POST", "/api/deadlines"),
    ("PUT", "/api/deadlines/1"),
    ("DELETE", "/api/deadlines/1"),
]


def all_paths(app: FastAPI) -> list[str]:
    """Every public path the application serves.

    Read from the OpenAPI document rather than ``app.routes``: FastAPI 0.169
    keeps included routers nested behind ``_IncludedRouter`` wrappers, so a
    shallow scan of ``app.routes`` sees almost nothing. The schema is also the
    surface a client actually sees.
    """
    return sorted(app.openapi()["paths"])


def request_body_schemas(app: FastAPI) -> dict[str, Any]:
    """Component schemas reachable from a request body, keyed by name."""
    schema = app.openapi()
    components: dict[str, Any] = schema.get("components", {}).get("schemas", {})
    referenced: set[str] = set()

    for operations in schema["paths"].values():
        for operation in operations.values():
            body = operation.get("requestBody")
            if not body:
                continue
            for media in body.get("content", {}).values():
                ref = media.get("schema", {}).get("$ref", "")
                if ref.startswith("#/components/schemas/"):
                    referenced.add(ref.rsplit("/", 1)[1])

    return {name: components[name] for name in referenced if name in components}


def test_every_registered_route_is_api_prefixed(app: FastAPI) -> None:
    """Requirement 22.2: nginx routes on the /api prefix, so nothing may escape it."""
    offenders = [path for path in all_paths(app) if not path.startswith("/api")]
    assert offenders == [], f"routes outside the /api prefix: {offenders}"


def test_the_route_table_is_not_empty(app: FastAPI) -> None:
    """Guards the test above from passing vacuously."""
    assert len(all_paths(app)) >= 8


def test_the_expected_endpoints_are_registered(app: FastAPI) -> None:
    paths = set(all_paths(app))
    for expected in (
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/me",
        "/api/students",
        "/api/students/me",
        "/api/deadlines",
        "/api/deadlines/{deadline_id}",
    ):
        assert expected in paths, f"{expected} is not registered"


def test_no_endpoint_accepts_a_role_or_verification_field(app: FastAPI) -> None:
    """Requirements 4.1 and 12.2: privilege and verification are never inputs.

    Checked against request bodies only; `role` is legitimately part of the
    `/api/auth/me` response.
    """
    bodies = request_body_schemas(app)
    assert bodies, "no request bodies found - the check would pass vacuously"

    forbidden = {"role", "email_verified", "subscribed"}
    for name, definition in bodies.items():
        properties: set[str] = set(definition.get("properties", {}))
        leaked = properties & forbidden
        # SubscriptionRequest legitimately carries `subscribed`; it is the
        # student's own preference, not a privilege.
        if name == "SubscriptionRequest":
            leaked -= {"subscribed"}
        assert not leaked, f"{name} accepts {sorted(leaked)}"


@pytest.mark.parametrize(("method", "path"), ADMIN_ONLY_ROUTES)
async def test_admin_routes_reject_a_student_session(
    client: AsyncClient,
    committing_session: AsyncSession,
    method: str,
    path: str,
) -> None:
    await make_student(committing_session, email="student@example.com")
    await client.post(
        "/api/auth/login",
        json={"email": "student@example.com", "password": "correct-horse-battery"},
    )

    before = await committing_session.execute(text("SELECT count(*) FROM deadlines"))
    response = await client.request(
        method,
        path,
        json={
            "title": "Injected",
            "description": "",
            "due_at": (now_utc() + timedelta(days=10)).isoformat(),
            "branch": "CSE",
            "study_year": 3,
        },
    )
    after = await committing_session.execute(text("SELECT count(*) FROM deadlines"))

    assert response.status_code == 403
    assert before.scalar_one() == after.scalar_one(), "a rejected request changed state"


@pytest.mark.parametrize(("method", "path"), ADMIN_ONLY_ROUTES)
async def test_admin_routes_reject_an_anonymous_caller(
    client: AsyncClient, method: str, path: str
) -> None:
    response = await client.request(method, path, json={})
    assert response.status_code == 401


async def test_deadline_list_is_ordered_and_capped(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Property 15: ordered by due_at ascending, never more than LIST_LIMIT rows."""
    await make_admin(committing_session, email="admin@example.com")
    at = now_utc()

    # Insert out of order so ordering cannot pass by accident.
    for index in list(range(0, LIST_LIMIT + 40, 2)) + list(range(1, LIST_LIMIT + 40, 2)):
        await make_deadline(
            committing_session,
            title=f"Deadline {index}",
            due_at=at + timedelta(days=1, hours=index),
        )

    await client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": "correct-horse-battery"},
    )
    response = await client.get("/api/deadlines")
    assert response.status_code == 200

    rows = response.json()
    assert len(rows) == LIST_LIMIT
    due_dates = [row["due_at"] for row in rows]
    assert due_dates == sorted(due_dates)


@settings(max_examples=20)
@given(count=st.integers(min_value=0, max_value=12))
async def test_student_list_is_ordered_for_any_population(
    client: AsyncClient, committing_session: AsyncSession, count: int
) -> None:
    # Each example signs in again, so the login limiter's window has to be
    # cleared too; it is keyed on email and IP, both constant here. Capped at 20
    # examples because every example costs an HTTP round trip and a bcrypt
    # verify - the ordering relation does not need 200 draws to be convincing.
    await committing_session.execute(
        text(
            "TRUNCATE delivery_logs, reminders, deadlines, rate_limit_events, users "
            "RESTART IDENTITY CASCADE"
        )
    )
    await committing_session.commit()

    await make_student(committing_session, email="ordered@example.com")
    at = now_utc()
    for index in range(count):
        await make_deadline(
            committing_session,
            title=f"D{index}",
            due_at=at + timedelta(days=2, hours=(count - index) * 3),
        )

    await client.post(
        "/api/auth/login",
        json={"email": "ordered@example.com", "password": "correct-horse-battery"},
    )
    response = await client.get("/api/deadlines")
    assert response.status_code == 200

    due_dates = [row["due_at"] for row in response.json()]
    assert len(due_dates) == count
    assert due_dates == sorted(due_dates)


async def test_timestamps_are_iso_8601_utc(
    client: AsyncClient, committing_session: AsyncSession
) -> None:
    """Requirement 8.5: the wire format is UTC; the browser converts to IST."""
    await make_student(committing_session, email="iso@example.com")
    await make_deadline(committing_session, due_at=now_utc() + timedelta(days=20))
    await client.post(
        "/api/auth/login",
        json={"email": "iso@example.com", "password": "correct-horse-battery"},
    )

    rows = (await client.get("/api/deadlines")).json()
    assert rows
    for row in rows:
        for field in ("due_at", "created_at", "updated_at"):
            assert row[field].endswith("Z") or row[field].endswith("+00:00"), row[field]
