"""Schema assertions against the migrated database.

Validates Requirements 21.1, 21.2, 21.6, 21.7, 21.8, 22.6.

These read information_schema and pg_indexes rather than trusting the ORM, so a
migration that diverges from api/models.py fails here.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.models import Base

DOMAIN_TABLES = ("users", "deadlines", "reminders")
APPEND_ONLY_TABLES = (
    "delivery_logs",
    "rate_limit_events",
    "verification_tokens",
    "password_reset_tokens",
)
ALL_TABLES = (*DOMAIN_TABLES, *APPEND_ONLY_TABLES)


async def test_every_expected_table_exists(db: AsyncSession) -> None:
    rows = await db.execute(
        text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        )
    )
    present = {row[0] for row in rows}
    assert set(ALL_TABLES) <= present


async def test_every_timestamp_column_is_timestamptz(db: AsyncSession) -> None:
    """Requirement 21.1: no column stores a local time."""
    rows = await db.execute(
        text(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' AND data_type LIKE 'timestamp%'"
        )
    )
    offenders = [
        (table, column, data_type)
        for table, column, data_type in rows
        if data_type != "timestamp with time zone"
    ]
    assert offenders == []


async def test_every_primary_key_is_bigint_identity(db: AsyncSession) -> None:
    """Requirement 21.2: bigint identity keys, no UUIDs."""
    rows = await db.execute(
        text(
            "SELECT c.table_name, c.data_type, c.is_identity "
            "FROM information_schema.columns c "
            "JOIN information_schema.key_column_usage k "
            "  ON k.table_name = c.table_name AND k.column_name = c.column_name "
            "JOIN information_schema.table_constraints t "
            "  ON t.constraint_name = k.constraint_name "
            "WHERE c.table_schema = 'public' AND t.constraint_type = 'PRIMARY KEY'"
        )
    )
    observed = {table: (data_type, is_identity) for table, data_type, is_identity in rows}
    for table in ALL_TABLES:
        assert observed[table] == ("bigint", "YES"), table


async def test_no_uuid_columns_anywhere(db: AsyncSession) -> None:
    rows = await db.execute(
        text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND data_type = 'uuid'"
        )
    )
    assert list(rows) == []


@pytest.mark.parametrize("table", DOMAIN_TABLES)
async def test_domain_tables_have_created_and_updated_at(db: AsyncSession, table: str) -> None:
    """Requirement 21.8, first half."""
    rows = await db.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = :table"
        ),
        {"table": table},
    )
    columns = {row[0] for row in rows}
    assert {"created_at", "updated_at"} <= columns


@pytest.mark.parametrize("table", APPEND_ONLY_TABLES)
async def test_append_only_tables_have_created_at_only(db: AsyncSession, table: str) -> None:
    """Requirement 21.8, second half: updated_at on never-updated rows is noise."""
    rows = await db.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = :table"
        ),
        {"table": table},
    )
    columns = {row[0] for row in rows}
    assert "created_at" in columns
    assert "updated_at" not in columns


async def test_required_indexes_exist_with_their_partial_predicates(db: AsyncSession) -> None:
    """Requirements 21.6 and 21.7."""
    rows = await db.execute(
        text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")
    )
    definitions = {name: definition for name, definition in rows}

    assert "reminders_identity_key" in definitions
    identity = definitions["reminders_identity_key"]
    assert "UNIQUE" in identity
    for column in ("deadline_id", "user_id", "deadline_version", "days_before"):
        assert column in identity

    due = definitions["reminders_due_idx"]
    assert "next_attempt_at" in due
    assert "WHERE ((status)::text = 'pending'::text)" in due

    lease = definitions["reminders_lease_idx"]
    assert "claimed_until" in lease
    assert "WHERE ((status)::text = 'claimed'::text)" in lease

    cohort = definitions["users_cohort_idx"]
    assert "branch" in cohort
    assert "admission_year" in cohort
    assert "subscribed" in cohort
    assert "email_verified" in cohort
    assert "'student'" in cohort

    email = definitions["users_email_lower_key"]
    assert "UNIQUE" in email
    assert "lower(email)" in email


@pytest.mark.parametrize(
    ("constraint", "statement"),
    [
        (
            "users_branch_check",
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year) "
            "VALUES ('x', 'x@example.com', 'h', 'student', 'XXX', 2024)",
        ),
        (
            "users_role_cohort_check",
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year) "
            "VALUES ('x', 'x@example.com', 'h', 'admin', 'CSE', 2024)",
        ),
        (
            "users_role_cohort_check",
            "INSERT INTO users (name, email, password_hash, role) "
            "VALUES ('x', 'x@example.com', 'h', 'student')",
        ),
        (
            "users_admission_year_check",
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year) "
            "VALUES ('x', 'x@example.com', 'h', 'student', 'CSE', 1999)",
        ),
        (
            "users_role_check",
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year) "
            # 7 chars: short enough to reach the CHECK rather than the varchar(8) limit.
            "VALUES ('x', 'x@example.com', 'h', 'teacher', 'CSE', 2024)",
        ),
        (
            "deadlines_status_check",
            "INSERT INTO deadlines (title, due_at, status) "
            "VALUES ('t', now() + interval '1 day', 'archived')",
        ),
        (
            "reminders_status_check",
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at, status) VALUES (1, 1, 1, 7, now(), now(), 'queued')",
        ),
    ],
)
async def test_check_constraints_reject_invalid_values(
    db: AsyncSession, constraint: str, statement: str
) -> None:
    """Requirements 21.3, 21.4, 21.9 observed through behaviour, not catalogue.

    Each insert runs in its own savepoint so a rejected statement does not
    poison the fixture's outer transaction.
    """
    with pytest.raises(Exception, match=constraint):
        async with db.begin_nested():
            await db.execute(text(statement))


async def test_email_uniqueness_is_case_insensitive(db: AsyncSession) -> None:
    await db.execute(
        text(
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year) "
            "VALUES ('a', 'Student@Example.com', 'h', 'student', 'CSE', 2024)"
        )
    )
    with pytest.raises(Exception, match="users_email_lower_key"):
        async with db.begin_nested():
            await db.execute(
                text(
                    "INSERT INTO users (name, email, password_hash, role, admission_year, branch) "
                    "VALUES ('b', 'student@example.com', 'h', 'student', 2024, 'CSE')"
                )
            )


async def test_migrated_schema_matches_orm_metadata(db: AsyncSession) -> None:
    """Requirement 22.6: guards against drift, since create_all is never used."""
    rows = await db.execute(
        text(
            "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public'"
        )
    )
    live: dict[tuple[str, str], str] = {
        (table, column): is_nullable for table, column, is_nullable in rows
    }

    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            key = (table.name, column.name)
            assert key in live, f"{table.name}.{column.name} missing from the migrated schema"
            expected = "YES" if column.nullable else "NO"
            assert live[key] == expected, f"{table.name}.{column.name} nullability differs"
