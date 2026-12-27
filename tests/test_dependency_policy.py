"""Dependency policy enforcement.

Validates Requirements 23.2 and 23.4.

The approved package lists are deliberately short. This test makes the policy
mechanical rather than a matter of discipline: an unapproved package, an
unpinned version, or a missing lock file fails the build.
"""

import json
import re
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
PACKAGE_JSON = json.loads((REPO_ROOT / "web" / "package.json").read_text(encoding="utf-8"))

# --- The approved lists, transcribed from the brief ---------------------

APPROVED_BACKEND_RUNTIME = {
    "fastapi",
    "uvicorn",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "pydantic",
    "pydantic-settings",
    "pyjwt",
    "bcrypt",
    "httpx",
    "jinja2",
}
APPROVED_BACKEND_DEV = {"pytest", "pytest-asyncio", "ruff", "mypy", "hypothesis"}

APPROVED_FRONTEND_RUNTIME = {"react", "react-dom", "react-router-dom"}
APPROVED_FRONTEND_DEV = {
    "vite",
    "@vitejs/plugin-react",
    "typescript",
    "@types/react",
    "@types/react-dom",
    "vitest",
    "@testing-library/react",
    "@testing-library/jest-dom",
    "jsdom",
}

#: Packages whose names forbid themselves. Each was ruled out for a reason.
FORBIDDEN_BACKEND = {
    "passlib": "unmaintained and breaks against bcrypt 4.x; use bcrypt directly",
    "python-jose": "use PyJWT",
    "celery": "PostgreSQL is the queue",
    "redis": "PostgreSQL is the queue",
    "apscheduler": "the worker is the scheduler",
    "tenacity": "the retry schedule is hand-rolled in the database",
    "backoff": "the retry schedule is hand-rolled in the database",
    "email-validator": "address checking is hand-rolled in api/validators.py",
    "psutil": "not needed; tests reap their own children",
}
FORBIDDEN_FRONTEND = {
    "tailwindcss": "plain CSS only",
    "@mui/material": "no UI kit",
    "antd": "no UI kit",
    "bootstrap": "no UI kit",
    "redux": "component state is sufficient",
    "@reduxjs/toolkit": "component state is sufficient",
    "zustand": "component state is sufficient",
    "@tanstack/react-query": "a typed fetch wrapper is sufficient",
    "axios": "fetch is sufficient",
    "moment": "use Intl.DateTimeFormat",
    "dayjs": "use Intl.DateTimeFormat",
    "date-fns": "use Intl.DateTimeFormat",
    "luxon": "use Intl.DateTimeFormat",
    "formik": "no form library",
    "react-hook-form": "no form library",
    "@testing-library/user-event": "fireEvent ships inside @testing-library/react",
}


def base_name(requirement: str) -> str:
    """ "uvicorn[standard]==0.58.0" -> "uvicorn"."""
    return re.split(r"[\[=<>~!;\s]", requirement, maxsplit=1)[0].strip().lower()


# --- Backend ------------------------------------------------------------


def test_backend_runtime_packages_are_exactly_the_approved_set() -> None:
    declared = {base_name(entry) for entry in PYPROJECT["project"]["dependencies"]}
    assert declared == APPROVED_BACKEND_RUNTIME, (
        f"unexpected: {sorted(declared - APPROVED_BACKEND_RUNTIME)}, "
        f"missing: {sorted(APPROVED_BACKEND_RUNTIME - declared)}"
    )


def test_backend_dev_packages_are_exactly_the_approved_set() -> None:
    declared = {base_name(entry) for entry in PYPROJECT["dependency-groups"]["dev"]}
    assert declared == APPROVED_BACKEND_DEV, (
        f"unexpected: {sorted(declared - APPROVED_BACKEND_DEV)}, "
        f"missing: {sorted(APPROVED_BACKEND_DEV - declared)}"
    )


def test_every_backend_dependency_is_pinned_to_an_exact_version() -> None:
    entries = [
        *PYPROJECT["project"]["dependencies"],
        *PYPROJECT["dependency-groups"]["dev"],
    ]
    unpinned = [entry for entry in entries if "==" not in entry]
    assert unpinned == [], f"not pinned with ==: {unpinned}"

    ranged = [entry for entry in entries if any(op in entry for op in (">=", "<=", "~=", ">", "<"))]
    assert ranged == [], f"version ranges are not allowed: {ranged}"


def test_python_is_pinned_to_3_12() -> None:
    assert PYPROJECT["project"]["requires-python"] == "==3.12.*"
    assert (REPO_ROOT / ".python-version").read_text(encoding="utf-8").strip() == "3.12"


@pytest.mark.parametrize("package", sorted(FORBIDDEN_BACKEND))
def test_forbidden_backend_packages_are_absent(package: str) -> None:
    declared = {
        base_name(entry)
        for entry in (
            *PYPROJECT["project"]["dependencies"],
            *PYPROJECT["dependency-groups"]["dev"],
        )
    }
    assert package not in declared, f"{package}: {FORBIDDEN_BACKEND[package]}"


def test_the_backend_lock_file_is_committed() -> None:
    lock = REPO_ROOT / "uv.lock"
    assert lock.is_file()
    assert lock.stat().st_size > 0


# --- Frontend -------------------------------------------------------------


def test_frontend_runtime_packages_are_exactly_the_approved_set() -> None:
    declared = set(PACKAGE_JSON["dependencies"])
    assert declared == APPROVED_FRONTEND_RUNTIME, (
        f"unexpected: {sorted(declared - APPROVED_FRONTEND_RUNTIME)}, "
        f"missing: {sorted(APPROVED_FRONTEND_RUNTIME - declared)}"
    )


def test_frontend_dev_packages_are_exactly_the_approved_set() -> None:
    declared = set(PACKAGE_JSON["devDependencies"])
    assert declared == APPROVED_FRONTEND_DEV, (
        f"unexpected: {sorted(declared - APPROVED_FRONTEND_DEV)}, "
        f"missing: {sorted(APPROVED_FRONTEND_DEV - declared)}"
    )


def test_every_frontend_dependency_is_pinned_to_an_exact_version() -> None:
    entries = {**PACKAGE_JSON["dependencies"], **PACKAGE_JSON["devDependencies"]}
    loose = {
        name: version
        for name, version in entries.items()
        if not re.fullmatch(r"\d+\.\d+\.\d+", version)
    }
    assert loose == {}, f"not pinned to an exact version: {loose}"


def test_react_is_on_the_eighteen_line() -> None:
    """The stack specifies React 18; npm installs 19 by default."""
    assert PACKAGE_JSON["dependencies"]["react"].startswith("18.")
    assert PACKAGE_JSON["dependencies"]["react-dom"].startswith("18.")
    assert PACKAGE_JSON["devDependencies"]["@types/react"].startswith("18.")


@pytest.mark.parametrize("package", sorted(FORBIDDEN_FRONTEND))
def test_forbidden_frontend_packages_are_absent(package: str) -> None:
    declared = {**PACKAGE_JSON["dependencies"], **PACKAGE_JSON["devDependencies"]}
    assert package not in declared, f"{package}: {FORBIDDEN_FRONTEND[package]}"


def test_the_frontend_lock_file_is_committed() -> None:
    lock = REPO_ROOT / "web" / "package-lock.json"
    assert lock.is_file()
    assert lock.stat().st_size > 0


# --- Test database ---------------------------------------------------------


def test_the_test_database_is_postgres() -> None:
    """Requirement 23.2, asserted on the default the fixtures use."""
    from tests.conftest import DEFAULT_TEST_DATABASE_URL

    assert DEFAULT_TEST_DATABASE_URL.startswith("postgresql+psycopg://")
    assert "sqlite" not in DEFAULT_TEST_DATABASE_URL


def test_sqlite_is_never_referenced() -> None:
    offenders: list[str] = []
    this_file = Path(__file__).resolve()
    for directory in ("api", "worker", "tests", "scripts", "migrations"):
        for path in (REPO_ROOT / directory).rglob("*.py"):
            # This checker necessarily contains the string it searches for.
            if path.resolve() == this_file:
                continue
            content = path.read_text(encoding="utf-8").lower()
            # Mentioning it in a comment explaining why it is excluded is fine;
            # importing or connecting to it is not.
            if "sqlite://" in content or "import sqlite3" in content:
                offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], f"SQLite is referenced in: {offenders}"


# --- Secrets ----------------------------------------------------------------


def test_no_committed_file_holds_a_real_looking_credential() -> None:
    """Requirement 20.1, checked crudely but usefully.

    `.env` is gitignored; `.env.example` must list every variable with no value.
    """
    example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assigned = [
        line
        for line in example.splitlines()
        if "=" in line and not line.strip().startswith("#") and line.split("=", 1)[1].strip()
    ]
    assert assigned == [], f".env.example must have empty values: {assigned}"


def test_gitignore_covers_the_dangerous_paths() -> None:
    ignored = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for entry in (".env", "node_modules", ".hypothesis"):
        assert entry in ignored, f".gitignore must cover {entry}"
