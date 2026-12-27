"""Command-line entry points.

The admin account exists only through `seed-admin`. There is deliberately no API
endpoint that creates an administrator, so nobody can register themselves as one.

Usage:
    uv run python -m api.cli seed-admin
"""

import argparse
import asyncio
import os
import sys

from sqlalchemy import func, select

from api.config import get_settings
from api.db import create_engine, create_session_factory
from api.models import User
from api.security import PasswordPolicyError, hash_password
from api.validators import EmailFormatError, normalise_email


async def seed_admin() -> int:
    """Create the admin account. Returns a process exit code.

    Exposed as a coroutine so tests can await it directly instead of nesting
    ``asyncio.run`` inside an already-running loop.
    """
    email_raw = os.environ.get("ADMIN_EMAIL", "").strip()
    password = os.environ.get("ADMIN_PASSWORD", "")
    name = os.environ.get("ADMIN_NAME", "").strip() or "Administrator"

    missing = [
        variable
        for variable, value in (("ADMIN_EMAIL", email_raw), ("ADMIN_PASSWORD", password))
        if not value
    ]
    if missing:
        print(
            f"error: {' and '.join(missing)} must be set to seed the admin account.",
            file=sys.stderr,
        )
        return 2

    try:
        email = normalise_email(email_raw)
    except EmailFormatError as exc:
        print(f"error: ADMIN_EMAIL is not a valid address: {exc}", file=sys.stderr)
        return 2

    settings = get_settings()
    if not settings.database_url.strip():
        print("error: DATABASE_URL must be set.", file=sys.stderr)
        return 2

    try:
        password_hash = hash_password(password, cost=settings.bcrypt_cost)
    except PasswordPolicyError as exc:
        print(f"error: ADMIN_PASSWORD rejected: {exc}", file=sys.stderr)
        return 2

    engine = create_engine(settings.database_url)
    try:
        factory = create_session_factory(engine)
        async with factory() as session:
            existing = await session.scalar(select(User).where(func.lower(User.email) == email))
            if existing is not None:
                print(f"No action taken: an account already exists for {email}.")
                return 0

            session.add(
                User(
                    name=name,
                    email=email,
                    password_hash=password_hash,
                    role="admin",
                    branch=None,
                    admission_year=None,
                    subscribed=False,
                    # Seeded out of band; there is nothing to verify.
                    email_verified=True,
                )
            )
            await session.commit()
        print(f"Admin account created for {email}.")
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="api.cli", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "seed-admin",
        help="Create the admin account from ADMIN_EMAIL and ADMIN_PASSWORD.",
    )
    args = parser.parse_args(argv)

    if args.command == "seed-admin":
        if sys.platform == "win32":
            # psycopg's async mode cannot drive the default ProactorEventLoop.
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        return asyncio.run(seed_admin())

    # argparse rejects anything else before reaching here.
    parser.error(f"unknown command {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
