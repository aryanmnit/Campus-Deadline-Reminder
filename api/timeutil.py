"""Time and cohort conversion helpers.

Pure functions, no I/O. Two rules live here and nowhere else:

1. The database stores ``admission_year`` (the immutable batch year); the API and
   the UI speak ``study_year`` (1-4). Conversion happens at the boundary, so no
   annual promotion job is needed and nothing breaks every July.
2. A reminder fires at 09:00 IST on the day ``days_before`` days before the
   deadline's IST calendar date - never at the deadline's own clock time.

IST is resolved through :mod:`zoneinfo` rather than a hard-coded +05:30 offset.
"""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from api.constants import (
    ACADEMIC_YEAR_START_MONTH,
    ADMISSION_YEAR_MAX,
    ADMISSION_YEAR_MIN,
    IST_ZONE_NAME,
    SEND_HOUR_IST,
    STUDY_YEAR_MAX,
    STUDY_YEAR_MIN,
)

IST = ZoneInfo(IST_ZONE_NAME)

__all__ = [
    "IST",
    "academic_year_start",
    "admission_year_from_study_year",
    "now_utc",
    "send_at_utc",
    "study_year_from_admission_year",
]


def now_utc() -> datetime:
    """Current instant as an aware UTC datetime."""
    return datetime.now(tz=UTC)


def _require_aware(value: datetime, name: str) -> datetime:
    """Reject naive datetimes at the boundary; local time is never stored."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware; naive datetimes are never accepted")
    return value


def academic_year_start(at: datetime) -> int:
    """Year in which the current Indian academic session started, as seen in IST.

    July onwards belongs to the session starting that calendar year; January to
    June still belongs to the session that started the previous year.
    """
    ist = _require_aware(at, "at").astimezone(IST)
    if ist.month >= ACADEMIC_YEAR_START_MONTH:
        return ist.year
    return ist.year - 1


def admission_year_from_study_year(study_year: int, at: datetime) -> int:
    """Convert a year of study (1-4) to the batch year it implies at instant `at`.

    In July 2026, "3rd year" resolves to the batch admitted in 2024.
    """
    if not STUDY_YEAR_MIN <= study_year <= STUDY_YEAR_MAX:
        raise ValueError(
            f"study_year must be between {STUDY_YEAR_MIN} and {STUDY_YEAR_MAX}, got {study_year}"
        )
    return academic_year_start(at) - (study_year - 1)


def study_year_from_admission_year(admission_year: int, at: datetime) -> int:
    """Convert a batch year to its year of study at instant `at`.

    May return a value above :data:`STUDY_YEAR_MAX` for students past their
    fourth year, or below 1 for a batch that has not started. Callers decide how
    to present that; this function does not clamp.
    """
    if not ADMISSION_YEAR_MIN <= admission_year <= ADMISSION_YEAR_MAX:
        raise ValueError(
            f"admission_year must be between {ADMISSION_YEAR_MIN} and "
            f"{ADMISSION_YEAR_MAX}, got {admission_year}"
        )
    return academic_year_start(at) - admission_year + 1


def send_at_utc(due_at: datetime, days_before: int) -> datetime:
    """Instant at which the `days_before` reminder for `due_at` should be sent.

    Takes the IST calendar date of ``due_at``, subtracts ``days_before`` days,
    pins the clock to 09:00 IST, and converts back to UTC. The deadline's own
    clock time is deliberately discarded.
    """
    if days_before < 0:
        raise ValueError(f"days_before must not be negative, got {days_before}")
    due_ist = _require_aware(due_at, "due_at").astimezone(IST)
    send_date = due_ist.date() - timedelta(days=days_before)
    send_ist = datetime.combine(send_date, time(hour=SEND_HOUR_IST), tzinfo=IST)
    return send_ist.astimezone(UTC)
