"""Initial schema: users, deadlines, reminders, delivery_logs,
verification_tokens, rate_limit_events.

Mirrors api/models.py. An integration test compares the migrated schema against
the ORM metadata, so the two cannot drift apart silently.

Revision ID: 0001
Revises:
Create Date: 2026-12-25

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from api.constants import (
    ADMISSION_YEAR_MAX,
    ADMISSION_YEAR_MIN,
    BRANCHES,
    DEADLINE_STATUSES,
    DELIVERY_RESULTS,
    REMINDER_STATUSES,
    USER_ROLES,
    sql_in_check,
)

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.String(length=8), nullable=False),
        sa.Column("branch", sa.String(length=8), nullable=True),
        sa.Column("admission_year", sa.SmallInteger(), nullable=True),
        sa.Column("subscribed", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "email_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(sql_in_check("role", USER_ROLES), name="users_role_check"),
        sa.CheckConstraint(sql_in_check("branch", BRANCHES), name="users_branch_check"),
        sa.CheckConstraint(
            f"admission_year BETWEEN {ADMISSION_YEAR_MIN} AND {ADMISSION_YEAR_MAX}",
            name="users_admission_year_check",
        ),
        sa.CheckConstraint(
            "(role = 'student' AND branch IS NOT NULL AND admission_year IS NOT NULL)"
            " OR (role = 'admin' AND branch IS NULL AND admission_year IS NULL)",
            name="users_role_cohort_check",
        ),
    )
    # Case-insensitive email uniqueness without the citext extension.
    op.execute("CREATE UNIQUE INDEX users_email_lower_key ON users (lower(email))")
    # Matches the fan-out predicate exactly; admins, unsubscribed and unverified
    # students are not in the index at all.
    op.execute(
        "CREATE INDEX users_cohort_idx ON users (branch, admission_year) "
        "WHERE subscribed AND email_verified AND role = 'student'"
    )

    op.create_table(
        "deadlines",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("branch", sa.String(length=8), nullable=True),
        sa.Column("target_admission_year", sa.SmallInteger(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("status", sa.String(length=10), server_default=sa.text("'active'"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            sql_in_check("status", DEADLINE_STATUSES), name="deadlines_status_check"
        ),
        sa.CheckConstraint(sql_in_check("branch", BRANCHES), name="deadlines_branch_check"),
        sa.CheckConstraint(
            f"target_admission_year BETWEEN {ADMISSION_YEAR_MIN} AND {ADMISSION_YEAR_MAX}",
            name="deadlines_target_admission_year_check",
        ),
        sa.CheckConstraint("version >= 1", name="deadlines_version_check"),
    )
    op.execute("CREATE INDEX deadlines_due_idx ON deadlines (due_at) WHERE status = 'active'")

    op.create_table(
        "reminders",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("deadline_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("deadline_version", sa.Integer(), nullable=False),
        sa.Column("days_before", sa.SmallInteger(), nullable=False),
        sa.Column("send_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "status", sa.String(length=10), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("failure_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("claimed_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["deadline_id"], ["deadlines.id"], name="reminders_deadline_id_fkey"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="reminders_user_id_fkey"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            sql_in_check("status", REMINDER_STATUSES), name="reminders_status_check"
        ),
        sa.CheckConstraint("days_before >= 0", name="reminders_days_before_check"),
        sa.CheckConstraint("attempts >= 0", name="reminders_attempts_check"),
        sa.CheckConstraint("failure_count >= 0", name="reminders_failure_count_check"),
    )
    # Stops a reminder being created twice, and makes the fan-out and backfill
    # INSERTs idempotent through ON CONFLICT DO NOTHING.
    op.create_index(
        "reminders_identity_key",
        "reminders",
        ["deadline_id", "user_id", "deadline_version", "days_before"],
        unique=True,
    )
    op.execute(
        "CREATE INDEX reminders_due_idx ON reminders (next_attempt_at) WHERE status = 'pending'"
    )
    op.execute(
        "CREATE INDEX reminders_lease_idx ON reminders (claimed_until) WHERE status = 'claimed'"
    )

    op.create_table(
        "delivery_logs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("reminder_id", sa.BigInteger(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.String(length=10), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["reminder_id"], ["reminders.id"], name="delivery_logs_reminder_id_fkey"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            sql_in_check("result", DELIVERY_RESULTS), name="delivery_logs_result_check"
        ),
    )
    op.create_index("delivery_logs_reminder_idx", "delivery_logs", ["reminder_id", "attempted_at"])

    op.create_table(
        "verification_tokens",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="verification_tokens_user_id_fkey"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="verification_tokens_token_hash_key"),
    )
    op.create_index("verification_tokens_user_idx", "verification_tokens", ["user_id"])

    op.create_table(
        "rate_limit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("rate_limit_lookup_idx", "rate_limit_events", ["key", "created_at"])


def downgrade() -> None:
    op.drop_table("rate_limit_events")
    op.drop_table("verification_tokens")
    op.drop_table("delivery_logs")
    op.drop_table("reminders")
    op.drop_table("deadlines")
    op.drop_table("users")
