"""Property 3: UTC storage and IST presentation round trip.

Validates Requirements 8.5, 10.2, 19.5.

An instant stored in Postgres reads back as the same IST wall clock; the API
serialises it as ISO-8601 UTC; and the rendered email body shows that same IST
wall clock. One instant, three representations, no drift.
"""

from datetime import UTC, datetime

from hypothesis import given
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.notifications import describe_audience, format_ist, render
from api.timeutil import IST
from tests.strategies import utc_datetimes


@given(moment=utc_datetimes)
async def test_storage_round_trips_the_ist_wall_clock(db: AsyncSession, moment: datetime) -> None:
    row = await db.execute(
        text("SELECT CAST(:moment AS timestamptz) AS stored"), {"moment": moment}
    )
    stored = row.scalar_one()

    assert stored == moment
    assert stored.astimezone(IST) == moment.astimezone(IST)
    assert stored.astimezone(IST).strftime("%Y-%m-%d %H:%M") == moment.astimezone(IST).strftime(
        "%Y-%m-%d %H:%M"
    )


@given(moment=utc_datetimes)
async def test_postgres_and_python_agree_on_the_ist_conversion(
    db: AsyncSession, moment: datetime
) -> None:
    """The email templates convert in Python; the backfill converts in SQL."""
    row = await db.execute(
        text(
            "SELECT to_char(CAST(:moment AS timestamptz) AT TIME ZONE 'Asia/Kolkata', "
            "'YYYY-MM-DD HH24:MI') AS ist"
        ),
        {"moment": moment},
    )
    from_sql = row.scalar_one()
    assert from_sql == moment.astimezone(IST).strftime("%Y-%m-%d %H:%M")


@given(moment=utc_datetimes)
def test_the_email_body_renders_the_ist_wall_clock(moment: datetime) -> None:
    html, text_body = render(
        "reminder",
        name="Aryan",
        title="Exam form",
        description="",
        due_at_ist=format_ist(moment),
        days_before=7,
        audience=describe_audience("CSE", 3),
        when_phrase="in 7 days",
        unsubscribe_url="http://testserver/unsubscribe/token",
    )
    expected = moment.astimezone(IST).strftime("%d %b %Y")
    assert expected in text_body
    assert expected in html


@given(moment=utc_datetimes)
def test_ist_formatting_is_never_the_utc_clock_unless_they_coincide(
    moment: datetime,
) -> None:
    """IST is +05:30, so the rendered hour differs from UTC by 5h30m."""
    local = moment.astimezone(IST)
    assert local.utcoffset() is not None
    assert local.utcoffset().total_seconds() == 5.5 * 3600  # type: ignore[union-attr]


def test_a_worked_instant_renders_as_expected() -> None:
    """2027-01-03 03:30 UTC is 09:00 IST on the same day."""
    moment = datetime(2027, 1, 3, 3, 30, tzinfo=UTC)
    assert format_ist(moment) == "03 Jan 2027, 9:00 AM"
    assert format_ist(moment, with_time=False) == "03 Jan 2027"


def test_late_evening_utc_is_the_next_day_in_ist() -> None:
    """The date boundary matters: 20:00 UTC is already tomorrow in India."""
    moment = datetime(2027, 1, 3, 20, 0, tzinfo=UTC)
    assert format_ist(moment, with_time=False) == "04 Jan 2027"


async def test_api_serialises_timestamps_as_utc(db: AsyncSession) -> None:
    """Requirement 8.5 at the serialisation layer, not just on the wire."""
    from api.schemas import DeadlineResponse

    moment = datetime(2027, 1, 10, 11, 30, tzinfo=UTC)
    payload = DeadlineResponse(
        id=1,
        title="Exam form",
        description="",
        due_at=moment,
        branch="CSE",
        target_admission_year=2024,
        study_year_at_creation=3,
        version=1,
        status="active",
        created_at=moment,
        updated_at=moment,
    ).model_dump(mode="json")

    assert payload["due_at"].endswith("Z") or payload["due_at"].endswith("+00:00")
    assert "11:30" in payload["due_at"], "the wire format must stay UTC, not IST"
