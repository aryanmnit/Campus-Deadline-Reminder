"""Property 2: send-time computation.

Validates Requirements 10.1, 10.3.

send_at is 09:00 IST on the IST calendar day `days_before` days before due_at,
regardless of the deadline's own clock time. The SQL expression the backfill
uses returns the identical value for every input - the rule is written twice, so
the agreement has to be tested rather than assumed.
"""

from datetime import datetime, timedelta

from hypothesis import given
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.constants import DAYS_BEFORE, SEND_HOUR_IST
from api.fanout import SEND_AT_SQL
from api.timeutil import IST, send_at_utc
from tests.strategies import days_before_values, utc_datetimes


@given(due_at=utc_datetimes, days_before=days_before_values)
def test_send_at_is_nine_am_ist(due_at: datetime, days_before: int) -> None:
    send_at = send_at_utc(due_at, days_before)
    local = send_at.astimezone(IST)
    assert (local.hour, local.minute, local.second) == (SEND_HOUR_IST, 0, 0)


@given(due_at=utc_datetimes, days_before=days_before_values)
def test_send_at_lands_on_the_right_ist_calendar_day(due_at: datetime, days_before: int) -> None:
    send_at = send_at_utc(due_at, days_before)
    expected_date = due_at.astimezone(IST).date() - timedelta(days=days_before)
    assert send_at.astimezone(IST).date() == expected_date


@given(due_at=utc_datetimes, days_before=days_before_values)
def test_the_deadlines_own_clock_time_is_discarded(due_at: datetime, days_before: int) -> None:
    """Two deadlines on the same IST day produce the same send instant."""
    same_day_other_time = (
        due_at.astimezone(IST).replace(hour=23, minute=59).astimezone(due_at.tzinfo)
    )
    assert send_at_utc(due_at, days_before) == send_at_utc(same_day_other_time, days_before)


@given(due_at=utc_datetimes)
def test_the_seven_day_reminder_precedes_the_one_day_reminder(due_at: datetime) -> None:
    assert send_at_utc(due_at, 7) < send_at_utc(due_at, 1)
    assert send_at_utc(due_at, 7) + timedelta(days=6) == send_at_utc(due_at, 1)


def test_the_worked_example_from_the_brief() -> None:
    """10 January deadline -> reminders on 3 and 9 January, at 09:00 IST."""
    due_at = datetime(2027, 1, 10, 17, 0, tzinfo=IST)
    seven = send_at_utc(due_at, 7).astimezone(IST)
    one = send_at_utc(due_at, 1).astimezone(IST)
    assert (seven.date().isoformat(), seven.hour) == ("2027-01-03", 9)
    assert (one.date().isoformat(), one.hour) == ("2027-01-09", 9)


class TestSqlAgreesWithPython:
    """The backfill computes send_at in SQL; the deadline path computes it in
    Python. Both implement one rule, so they must agree exactly."""

    @given(due_at=utc_datetimes, days_before=days_before_values)
    async def test_sql_matches_python_for_generated_inputs(
        self, db: AsyncSession, due_at: datetime, days_before: int
    ) -> None:
        row = await db.execute(
            text(
                f"SELECT {SEND_AT_SQL} AS send_at "
                "FROM (SELECT CAST(:due_at AS timestamptz) AS due_at) d"
            ),
            {"due_at": due_at, "days_before": days_before},
        )
        from_sql = row.scalar_one()
        assert from_sql == send_at_utc(due_at, days_before)

    async def test_sql_matches_python_across_a_dst_free_year(self, db: AsyncSession) -> None:
        """IST has no DST, but the test pins that assumption for every month."""
        for month in range(1, 13):
            due_at = datetime(2027, month, 15, 13, 45, tzinfo=IST)
            for days_before in DAYS_BEFORE:
                row = await db.execute(
                    text(
                        f"SELECT {SEND_AT_SQL} AS send_at "
                        "FROM (SELECT CAST(:due_at AS timestamptz) AS due_at) d"
                    ),
                    {"due_at": due_at, "days_before": days_before},
                )
                assert row.scalar_one() == send_at_utc(due_at, days_before)
