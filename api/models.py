"""SQLAlchemy 2.x declarative models.

The constraints and indexes declared here are the same ones the initial Alembic
migration creates; an integration test asserts the migrated schema matches this
metadata, so drift between the two fails the build. Nothing calls
``metadata.create_all`` at runtime - migrations are the only path to a schema.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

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


class Base(DeclarativeBase):
    """Declarative base for every model."""


def _pk() -> Mapped[int]:
    """bigint identity primary key. No UUIDs: nothing here is client-generated."""
    return mapped_column(BigInteger, Identity(always=False), primary_key=True)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class User(Base):
    """A student or the single seeded admin.

    Students carry a branch and an immutable ``admission_year`` (batch year);
    admins carry neither. The CHECK constraint enforces that split so the
    application cannot create a half-formed row.
    """

    __tablename__ = "users"

    id: Mapped[int] = _pk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(String(8), nullable=False)
    branch: Mapped[str | None] = mapped_column(String(8))
    admission_year: Mapped[int | None] = mapped_column(SmallInteger)
    subscribed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    email_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    __table_args__ = (
        CheckConstraint(sql_in_check("role", USER_ROLES), name="users_role_check"),
        CheckConstraint(sql_in_check("branch", BRANCHES), name="users_branch_check"),
        CheckConstraint(
            f"admission_year BETWEEN {ADMISSION_YEAR_MIN} AND {ADMISSION_YEAR_MAX}",
            name="users_admission_year_check",
        ),
        CheckConstraint(
            "(role = 'student' AND branch IS NOT NULL AND admission_year IS NOT NULL)"
            " OR (role = 'admin' AND branch IS NULL AND admission_year IS NULL)",
            name="users_role_cohort_check",
        ),
        # Case-insensitive uniqueness without the citext extension.
        Index("users_email_lower_key", func.lower(text("email")), unique=True),
        # Covers the fan-out predicate exactly; admins and unverified or
        # unsubscribed students are excluded from the index entirely.
        Index(
            "users_cohort_idx",
            "branch",
            "admission_year",
            postgresql_where=text("subscribed AND email_verified AND role = 'student'"),
        ),
    )


class Deadline(Base):
    """A dated obligation targeted at a cohort.

    ``branch`` and ``target_admission_year`` are both nullable, where NULL means
    "all". A study year submitted by an admin is converted to
    ``target_admission_year`` at creation time and frozen, so the deadline keeps
    targeting the same students as the academic year rolls over.
    """

    __tablename__ = "deadlines"

    id: Mapped[int] = _pk()
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    branch: Mapped[str | None] = mapped_column(String(8))
    target_admission_year: Mapped[int | None] = mapped_column(SmallInteger)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default=text("'active'"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    __table_args__ = (
        CheckConstraint(sql_in_check("status", DEADLINE_STATUSES), name="deadlines_status_check"),
        CheckConstraint(sql_in_check("branch", BRANCHES), name="deadlines_branch_check"),
        CheckConstraint(
            f"target_admission_year BETWEEN {ADMISSION_YEAR_MIN} AND {ADMISSION_YEAR_MAX}",
            name="deadlines_target_admission_year_check",
        ),
        CheckConstraint("version >= 1", name="deadlines_version_check"),
        Index("deadlines_due_idx", "due_at", postgresql_where=text("status = 'active'")),
    )


class Reminder(Base):
    """One queued email: one student, one deadline, one offset, one version.

    ``attempts`` counts claims, including reclaims after a crash.
    ``failure_count`` counts failed sends only, and is what exhausts the retry
    budget. ``next_attempt_at`` starts equal to ``send_at`` and moves forward on
    each failure.
    """

    __tablename__ = "reminders"

    id: Mapped[int] = _pk()
    deadline_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("deadlines.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    deadline_version: Mapped[int] = mapped_column(Integer, nullable=False)
    days_before: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    send_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    claimed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    __table_args__ = (
        CheckConstraint(sql_in_check("status", REMINDER_STATUSES), name="reminders_status_check"),
        CheckConstraint("days_before >= 0", name="reminders_days_before_check"),
        CheckConstraint("attempts >= 0", name="reminders_attempts_check"),
        CheckConstraint("failure_count >= 0", name="reminders_failure_count_check"),
        # Stops the same reminder being created twice; also what makes the
        # fan-out and backfill INSERTs idempotent via ON CONFLICT DO NOTHING.
        Index(
            "reminders_identity_key",
            "deadline_id",
            "user_id",
            "deadline_version",
            "days_before",
            unique=True,
        ),
        Index(
            "reminders_due_idx",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "reminders_lease_idx",
            "claimed_until",
            postgresql_where=text("status = 'claimed'"),
        ),
    )


class DeliveryLog(Base):
    """Append-only record of one send attempt. No ``updated_at`` by design."""

    __tablename__ = "delivery_logs"

    id: Mapped[int] = _pk()
    reminder_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("reminders.id"), nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    result: Mapped[str] = mapped_column(String(10), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint(
            sql_in_check("result", DELIVERY_RESULTS), name="delivery_logs_result_check"
        ),
        Index("delivery_logs_reminder_idx", "reminder_id", "attempted_at"),
    )


class VerificationToken(Base):
    """Single-use, 24-hour email verification token, stored hashed.

    A leaked backup therefore yields no usable verification links.
    """

    __tablename__ = "verification_tokens"

    id: Mapped[int] = _pk()
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index("verification_tokens_user_idx", "user_id"),)


class PasswordResetToken(Base):
    """Single-use, one-hour password reset token, stored hashed.

    Deliberately a separate table from :class:`VerificationToken` rather than a
    `kind` column: the two have different lifetimes and different consequences,
    and conflating them would invite a confirmation link being accepted where a
    reset token is expected.
    """

    __tablename__ = "password_reset_tokens"

    id: Mapped[int] = _pk()
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index("password_reset_tokens_user_idx", "user_id"),)


class RateLimitEvent(Base):
    """Append-only rate-limit counter row. No ``updated_at`` by design.

    Pruned by the worker loop once older than the retention window.
    """

    __tablename__ = "rate_limit_events"

    id: Mapped[int] = _pk()
    key: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index("rate_limit_lookup_idx", "key", "created_at"),)
