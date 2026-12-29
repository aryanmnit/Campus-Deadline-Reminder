"""Single source of truth for domain constants.

Pydantic schemas, SQLAlchemy models and the Alembic CHECK constraints all read
from this module, so the API and the database cannot disagree about which
branches, statuses or year bounds are legal. Adding a branch is a one-line edit
here plus a one-line migration that regenerates the CHECK.
"""

from typing import Final, Literal

# --- Cohorts ------------------------------------------------------------

BRANCHES: Final[tuple[str, ...]] = ("CSE", "ECE", "ME", "CE", "EE", "IT")
Branch = Literal["CSE", "ECE", "ME", "CE", "EE", "IT"]

#: Year of study, as spoken by the API and the UI. Never stored.
STUDY_YEAR_MIN: Final[int] = 1
STUDY_YEAR_MAX: Final[int] = 4

#: Batch year, as stored in the database. Immutable per student.
ADMISSION_YEAR_MIN: Final[int] = 2000
ADMISSION_YEAR_MAX: Final[int] = 2100

#: The Indian session starts in July: months >= this belong to the year that starts now.
ACADEMIC_YEAR_START_MONTH: Final[int] = 7

# --- Time ---------------------------------------------------------------

IST_ZONE_NAME: Final[str] = "Asia/Kolkata"

#: Reminders fire at 09:00 IST, not at the deadline's own clock time.
SEND_HOUR_IST: Final[int] = 9

#: Offsets, in days before the deadline, at which reminders are sent.
DAYS_BEFORE: Final[tuple[int, ...]] = (7, 1)

# --- Enumerations mirrored by database CHECK constraints ----------------

USER_ROLES: Final[tuple[str, ...]] = ("student", "admin")
UserRole = Literal["student", "admin"]

DEADLINE_STATUSES: Final[tuple[str, ...]] = ("active", "cancelled")
DeadlineStatus = Literal["active", "cancelled"]

REMINDER_STATUSES: Final[tuple[str, ...]] = (
    "pending",
    "claimed",
    "sent",
    "failed",
    "cancelled",
)
ReminderStatus = Literal["pending", "claimed", "sent", "failed", "cancelled"]

#: Reminder statuses from which no transition is possible.
TERMINAL_REMINDER_STATUSES: Final[tuple[str, ...]] = ("sent", "failed", "cancelled")

#: Reminder statuses that a cancellation converts to 'cancelled'.
CANCELLABLE_REMINDER_STATUSES: Final[tuple[str, ...]] = ("pending", "claimed")

DELIVERY_RESULTS: Final[tuple[str, ...]] = ("sent", "failed")
DeliveryResult = Literal["sent", "failed"]

# --- Retry policy -------------------------------------------------------

#: Minutes to wait after the 1st, 2nd and 3rd failed send.
RETRY_INTERVALS_MINUTES: Final[tuple[int, ...]] = (1, 5, 30)

#: failure_count at which a reminder becomes terminally 'failed'.
MAX_SEND_FAILURES: Final[int] = 3

# --- Credentials --------------------------------------------------------

PASSWORD_MIN_CHARS: Final[int] = 10
#: bcrypt silently truncates beyond 72 bytes, so reject rather than truncate.
PASSWORD_MAX_BYTES: Final[int] = 72

VERIFICATION_TOKEN_TTL_HOURS: Final[int] = 24

#: Shorter than the verification window on purpose: a reset token can change a
#: credential, so it is a higher-privilege secret with a smaller blast radius.
PASSWORD_RESET_TOKEN_TTL_HOURS: Final[int] = 1

# --- Read limits --------------------------------------------------------

#: Hard row cap on every list endpoint, in place of pagination.
LIST_LIMIT: Final[int] = 200

# --- Rate limits: (max_events, window_seconds) --------------------------

RATE_LIMIT_LOGIN: Final[tuple[int, int]] = (10, 15 * 60)
RATE_LIMIT_SIGNUP: Final[tuple[int, int]] = (5, 60 * 60)
RATE_LIMIT_VERIFICATION_RESEND: Final[tuple[int, int]] = (3, 60 * 60)
RATE_LIMIT_PASSWORD_RESET_EMAIL: Final[tuple[int, int]] = (3, 60 * 60)
RATE_LIMIT_PASSWORD_RESET_IP: Final[tuple[int, int]] = (5, 60 * 60)

#: Rate-limit events older than this are pruned by the worker loop.
RATE_LIMIT_RETENTION_HOURS: Final[int] = 24


# --- Helpers for migration DDL ------------------------------------------


def sql_value_list(values: tuple[str, ...]) -> str:
    """Render a tuple of literals as a SQL IN list: 'a', 'b', 'c'.

    Values here are module-level constants, never user input.
    """
    return ", ".join(f"'{value}'" for value in values)


def sql_in_check(column: str, values: tuple[str, ...]) -> str:
    """Render a CHECK constraint body restricting a column to `values`."""
    return f"{column} IN ({sql_value_list(values)})"
