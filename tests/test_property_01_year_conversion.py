"""Property 1: study-year and admission-year conversion round trip.

Validates Requirements 1.2, 5.2, 12.4.

For every instant and every study year 1-4, converting to an admission year and
back yields the original; the conversion depends on the instant only through the
academic year start, so it is constant within a session and steps by exactly one
across each 1 July IST boundary.
"""

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from api.timeutil import (
    IST,
    academic_year_start,
    admission_year_from_study_year,
    study_year_from_admission_year,
)
from tests.strategies import (
    admission_years,
    study_years,
    utc_datetimes,
    utc_datetimes_within_one_session,
)


@given(study_year=study_years, at=utc_datetimes)
def test_study_year_round_trips_through_admission_year(study_year: int, at: datetime) -> None:
    admission_year = admission_year_from_study_year(study_year, at)
    assert study_year_from_admission_year(admission_year, at) == study_year


@given(admission_year=admission_years, at=utc_datetimes)
def test_admission_year_round_trips_through_study_year(admission_year: int, at: datetime) -> None:
    study_year = study_year_from_admission_year(admission_year, at)
    # Only round-trip through the validated 1-4 window; outside it the API would
    # have rejected the study year anyway.
    if 1 <= study_year <= 4:
        assert admission_year_from_study_year(study_year, at) == admission_year


@given(
    study_year=study_years, a=utc_datetimes_within_one_session, b=utc_datetimes_within_one_session
)
def test_conversion_is_constant_within_one_academic_session(
    study_year: int, a: datetime, b: datetime
) -> None:
    assert admission_year_from_study_year(study_year, a) == admission_year_from_study_year(
        study_year, b
    )


@given(study_year=study_years, year=st.integers(min_value=2025, max_value=2034))
def test_conversion_steps_by_one_across_the_july_boundary(study_year: int, year: int) -> None:
    june = datetime(year, 6, 30, 12, 0, tzinfo=IST).astimezone(UTC)
    july = datetime(year, 7, 1, 12, 0, tzinfo=IST).astimezone(UTC)
    assert (
        admission_year_from_study_year(study_year, july)
        - admission_year_from_study_year(study_year, june)
        == 1
    )


@given(at=utc_datetimes)
def test_academic_year_start_matches_the_july_rule_in_ist(at: datetime) -> None:
    ist = at.astimezone(IST)
    expected = ist.year if ist.month >= 7 else ist.year - 1
    assert academic_year_start(at) == expected


def test_july_boundary_resolves_third_year_to_the_expected_batch() -> None:
    """The worked example from the design: July 2026, 3rd year -> batch 2024."""
    july_2026 = datetime(2026, 7, 15, 10, 0, tzinfo=IST).astimezone(UTC)
    assert admission_year_from_study_year(3, july_2026) == 2024
    june_2026 = datetime(2026, 6, 15, 10, 0, tzinfo=IST).astimezone(UTC)
    assert admission_year_from_study_year(3, june_2026) == 2023


def test_boundary_is_evaluated_in_ist_not_utc() -> None:
    """IST is +05:30, so the session rolls over at 18:30 UTC on 30 June."""
    just_after = datetime(2026, 6, 30, 19, 0, tzinfo=UTC)  # 1 Jul 00:30 IST
    just_before = datetime(2026, 6, 30, 18, 0, tzinfo=UTC)  # 30 Jun 23:30 IST
    assert academic_year_start(just_after) == 2026
    assert academic_year_start(just_before) == 2025
    assert just_after - just_before == timedelta(hours=1)


@pytest.mark.parametrize("study_year", [0, 5, -1, 100])
def test_out_of_range_study_year_is_rejected(study_year: int) -> None:
    with pytest.raises(ValueError, match="study_year must be between"):
        admission_year_from_study_year(study_year, datetime(2026, 7, 1, tzinfo=UTC))


@pytest.mark.parametrize("admission_year", [1999, 2101])
def test_out_of_range_admission_year_is_rejected(admission_year: int) -> None:
    with pytest.raises(ValueError, match="admission_year must be between"):
        study_year_from_admission_year(admission_year, datetime(2026, 7, 1, tzinfo=UTC))


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(ValueError, match="must be timezone-aware"):
        academic_year_start(datetime(2026, 7, 1))
