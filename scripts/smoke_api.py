"""End-to-end smoke check for the API against a live PostgreSQL instance.

Exercises signup, the unverified-login block, admin login, deadline creation and
listing, using the in-process ASGI transport so no server needs to be running.

    uv run python -m scripts.smoke_api
"""

import asyncio
import sys

from httpx import ASGITransport, AsyncClient

from api.config import get_settings
from api.db import create_engine, create_session_factory
from api.mailer.fake import FakeMailer
from api.main import create_app


async def run() -> int:
    settings = get_settings()
    mailer = FakeMailer()
    app = create_app(settings=settings, mailer=mailer)

    engine = create_engine(settings.database_url)
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)

    failures: list[str] = []

    def check(label: str, actual: object, expected: object) -> None:
        ok = actual == expected
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: {actual!r}")
        if not ok:
            failures.append(f"{label}: expected {expected!r}, got {actual!r}")

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
            print("health")
            check("status", (await client.get("/api/health")).status_code, 200)

            print("signup")
            signup = await client.post(
                "/api/students",
                json={
                    "name": "Smoke Student",
                    "email": "smoke-student@campus.test",
                    "branch": "CSE",
                    "study_year": 3,
                    "password": "a-strong-passphrase",
                    "consent": True,
                },
            )
            check("status", signup.status_code, 202)
            check(
                "verification mail recipients", mailer.recipients(), ["smoke-student@campus.test"]
            )
            check(
                "body carries no user object",
                set(signup.json()) == {"message"},
                True,
            )

            print("login before verification")
            blocked = await client.post(
                "/api/auth/login",
                json={"email": "smoke-student@campus.test", "password": "a-strong-passphrase"},
            )
            check("status", blocked.status_code, 403)

            print("admin login")
            admin = await client.post(
                "/api/auth/login",
                json={"email": "admin@campus.test", "password": "admin-local-password"},
            )
            check("status", admin.status_code, 200)
            cookie = admin.headers.get("set-cookie", "").lower()
            check("httponly cookie", "httponly" in cookie, True)
            check("samesite strict", "samesite=strict" in cookie, True)

            print("auth/me")
            me = await client.get("/api/auth/me")
            check("status", me.status_code, 200)
            check("role", me.json()["role"], "admin")

            print("create deadline")
            created = await client.post(
                "/api/deadlines",
                json={
                    "title": "Smoke exam form",
                    "description": "Submit it",
                    "due_at": "2027-01-10T17:00:00+05:30",
                    "branch": "CSE",
                    "study_year": 3,
                },
            )
            check("status", created.status_code, 201)
            check("version", created.json()["version"], 1)
            check("status field", created.json()["status"], "active")

            print("list deadlines")
            listed = await client.get("/api/deadlines")
            check("status", listed.status_code, 200)
            check(
                "contains the new deadline",
                any(row["title"] == "Smoke exam form" for row in listed.json()),
                True,
            )

            print("student endpoint rejects admin")
            check(
                "status",
                (await client.patch("/api/students/me", json={"name": "x"})).status_code,
                403,
            )
    finally:
        await engine.dispose()

    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("All smoke checks passed.")
    return 0


def main() -> int:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
