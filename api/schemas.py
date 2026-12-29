"""Request and response models.

The API speaks ``study_year`` (1-4); the database stores ``admission_year``.
Conversion happens in the routers, never in these models, because it depends on
the current instant.

Every timestamp leaves the API as ISO-8601 with a UTC designator.
"""

from datetime import UTC, datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from api.constants import (
    STUDY_YEAR_MAX,
    STUDY_YEAR_MIN,
    Branch,
    DeadlineStatus,
    ReminderStatus,
    UserRole,
)
from api.validators import EmailFormatError, normalise_email

StudyYear = Annotated[int, Field(ge=STUDY_YEAR_MIN, le=STUDY_YEAR_MAX)]
Name = Annotated[str, Field(min_length=1, max_length=120)]
Title = Annotated[str, Field(min_length=1, max_length=200)]
Description = Annotated[str, Field(max_length=2000)]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _validate_email(value: str) -> str:
    try:
        return normalise_email(value)
    except EmailFormatError as exc:
        raise ValueError(str(exc)) from exc


def _require_utc(value: datetime) -> datetime:
    """Reject naive datetimes; normalise anything aware to UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone offset, e.g. 2027-01-10T09:00:00Z")
    return value.astimezone(UTC)


# --- Accounts -----------------------------------------------------------


class StudentCreate(_Base):
    name: Name
    email: str
    branch: Branch
    study_year: StudyYear
    password: str
    #: Required by the brief: enrolment is opt-in, never implicit.
    consent: bool

    _normalise_email = field_validator("email")(_validate_email)

    @field_validator("consent")
    @classmethod
    def _consent_must_be_given(cls, value: bool) -> bool:
        if not value:
            raise ValueError("You must agree to receive deadline reminders to sign up.")
        return value


class StudentUpdate(_Base):
    """Profile patch. Email, role, verification and subscription are not editable here."""

    name: Name | None = None
    branch: Branch | None = None
    study_year: StudyYear | None = None

    @model_validator(mode="after")
    def _at_least_one_field(self) -> Self:
        if self.name is None and self.branch is None and self.study_year is None:
            raise ValueError("Supply at least one of name, branch or study_year.")
        return self


class LoginRequest(_Base):
    email: str
    password: str

    _normalise_email = field_validator("email")(_validate_email)


class EmailRequest(_Base):
    email: str

    _normalise_email = field_validator("email")(_validate_email)


class TokenRequest(_Base):
    token: str = Field(min_length=1, max_length=512)


class PasswordResetConfirm(_Base):
    """A reset token and the password to set with it.

    The password bounds are enforced by the same validator signup uses, so the
    two paths cannot drift apart.
    """

    token: str = Field(min_length=1, max_length=512)
    password: str


class SubscriptionRequest(_Base):
    subscribed: bool


class MeResponse(BaseModel):
    id: int
    name: str
    email: str
    role: UserRole
    branch: Branch | None
    #: Derived from admission_year at read time. May exceed 4 for alumni.
    study_year: int | None
    subscribed: bool
    email_verified: bool


class MessageResponse(BaseModel):
    message: str


# --- Deadlines ----------------------------------------------------------


class DeadlineCreate(_Base):
    title: Title
    description: Description = ""
    due_at: datetime
    #: None means "all branches".
    branch: Branch | None = None
    #: None means "all years". Converted to target_admission_year at create time.
    study_year: StudyYear | None = None

    _utc = field_validator("due_at")(_require_utc)


class DeadlineUpdate(_Base):
    """Full replace: PUT with every mutable field present.

    A missing field is a 422 rather than a silent no-op, so there is no PATCH on
    deadlines.
    """

    title: Title
    description: Description
    due_at: datetime
    branch: Branch | None
    study_year: StudyYear | None

    _utc = field_validator("due_at")(_require_utc)


class DeadlineResponse(BaseModel):
    id: int
    title: str
    description: str
    due_at: datetime
    branch: Branch | None
    target_admission_year: int | None
    #: Study year the cohort was in when the deadline was created. Frozen.
    study_year_at_creation: int | None
    version: int
    status: DeadlineStatus
    created_at: datetime
    updated_at: datetime


# --- Reminders ----------------------------------------------------------


class ReminderResponse(BaseModel):
    """Admin failure view. Carries the student's address because the admin's job
    on a failed reminder is to check it or contact them."""

    id: int
    deadline_id: int
    deadline_title: str
    user_id: int
    student_name: str
    student_email: str
    days_before: int
    send_at: datetime
    next_attempt_at: datetime
    status: ReminderStatus
    attempts: int
    failure_count: int
    last_attempted_at: datetime | None
    last_error: str | None
