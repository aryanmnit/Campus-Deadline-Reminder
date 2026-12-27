"""Shared Hypothesis strategies for the property tests.

Every property test draws its inputs from here so the generated domain stays
consistent across properties, and so a single fix to a strategy propagates.
"""

from datetime import UTC, datetime, timedelta

from hypothesis import strategies as st

from api.constants import (
    ADMISSION_YEAR_MAX,
    ADMISSION_YEAR_MIN,
    BRANCHES,
    DAYS_BEFORE,
    PASSWORD_MAX_BYTES,
    PASSWORD_MIN_CHARS,
    REMINDER_STATUSES,
    STUDY_YEAR_MAX,
    STUDY_YEAR_MIN,
)
from api.timeutil import IST

# --- Primitives ---------------------------------------------------------

#: Aware UTC datetimes across a range wide enough to cross many July boundaries.
utc_datetimes = st.datetimes(
    min_value=datetime(2024, 1, 1),
    max_value=datetime(2035, 12, 31, 23, 59, 59),
).map(lambda value: value.replace(tzinfo=UTC))

#: Aware UTC datetimes inside a single academic session. The window must be
#: expressed in IST and then converted: a UTC-defined window leaks across the
#: boundary, because 30 June 19:00 UTC is already 1 July in IST.
utc_datetimes_within_one_session = st.datetimes(
    min_value=datetime(2026, 7, 1, 0, 0, 0),
    max_value=datetime(2027, 6, 30, 23, 59, 59),
).map(lambda value: value.replace(tzinfo=IST).astimezone(UTC))

branches = st.sampled_from(BRANCHES)
study_years = st.integers(min_value=STUDY_YEAR_MIN, max_value=STUDY_YEAR_MAX)
admission_years = st.integers(min_value=ADMISSION_YEAR_MIN, max_value=ADMISSION_YEAR_MAX)
days_before_values = st.sampled_from(DAYS_BEFORE)
reminder_statuses = st.sampled_from(REMINDER_STATUSES)

#: NULL-as-wildcard cohort positions, mirroring deadlines.branch / target_admission_year.
optional_branches = st.one_of(st.none(), branches)
optional_study_years = st.one_of(st.none(), study_years)


# --- Credentials --------------------------------------------------------

#: Passwords spanning the character minimum and the 72-byte bcrypt ceiling,
#: including multi-byte text whose character count passes while its byte count
#: does not. That mismatch is the whole point of Property 18.
password_candidates = st.one_of(
    st.text(min_size=0, max_size=9),
    st.text(min_size=PASSWORD_MIN_CHARS, max_size=40),
    st.text(
        alphabet=st.characters(min_codepoint=0x0900, max_codepoint=0x097F),
        min_size=10,
        max_size=40,
    ),
    st.text(min_size=PASSWORD_MAX_BYTES, max_size=PASSWORD_MAX_BYTES + 20),
)


# --- Composite records --------------------------------------------------


@st.composite
def student_records(draw: st.DrawFn) -> dict[str, object]:
    """A users-table row shaped for cohort-matching properties."""
    return {
        "branch": draw(branches),
        "admission_year": draw(admission_years),
        "role": draw(st.sampled_from(["student", "student", "student", "admin"])),
        "subscribed": draw(st.booleans()),
        "email_verified": draw(st.booleans()),
    }


@st.composite
def deadline_cohorts(draw: st.DrawFn) -> dict[str, object]:
    """A deadline's targeting pair, exercising all four wildcard combinations."""
    return {
        "branch": draw(optional_branches),
        "target_admission_year": draw(st.one_of(st.none(), admission_years)),
    }


@st.composite
def reminder_rows(draw: st.DrawFn) -> dict[str, object]:
    """A reminders-table row shaped for claim-selection properties."""
    reference = draw(utc_datetimes)
    offset = draw(st.integers(min_value=-600, max_value=600))
    return {
        "status": draw(reminder_statuses),
        "send_at": reference,
        "next_attempt_at": reference + timedelta(seconds=offset),
        "claimed_until": draw(st.one_of(st.none(), utc_datetimes)),
        "attempts": draw(st.integers(min_value=0, max_value=10)),
        "failure_count": draw(st.integers(min_value=0, max_value=3)),
    }
