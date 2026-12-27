"""Property 5: cohort matching equals its reference model.

Validates Requirements 8.1, 9.2.

The fan-out selection, the backfill selection and a reference Python predicate
must agree for every generated population and all four wildcard combinations.
Admins, unsubscribed students and unverified students never appear in any of
them.
"""

from datetime import timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.fanout import backfill_student, fan_out_deadline
from api.timeutil import now_utc
from tests.factories import make_deadline, make_student
from tests.strategies import deadline_cohorts, student_records


def matches(
    *,
    user_branch: str,
    user_admission_year: int,
    user_role: str,
    user_subscribed: bool,
    user_verified: bool,
    cohort_branch: str | None,
    cohort_admission_year: int | None,
) -> bool:
    """Reference implementation of eligibility, in plain Python.

    NULL in a cohort position means "all". Role is checked explicitly rather
    than inferred from the NULL columns an admin carries.
    """
    if user_role != "student" or not user_subscribed or not user_verified:
        return False
    if cohort_branch is not None and user_branch != cohort_branch:
        return False
    return not (cohort_admission_year is not None and user_admission_year != cohort_admission_year)


# Each example seeds up to twelve users with bcrypt hashes and runs the SQL,
# so the draw count is bounded. The relation it checks is small and discrete.
@settings(max_examples=40)
@given(population=st.lists(student_records(), min_size=1, max_size=12), cohort=deadline_cohorts())
async def test_fan_out_selects_exactly_the_reference_set(
    truncated_db: AsyncSession,
    population: list[dict[str, object]],
    cohort: dict[str, object],
) -> None:
    session = truncated_db
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()

    expected: set[int] = set()
    for index, record in enumerate(population):
        user_id = await make_student(
            session,
            email=f"student{index}@example.com",
            branch=str(record["branch"]),
            admission_year=int(record["admission_year"]),  # type: ignore[call-overload]
            subscribed=bool(record["subscribed"]),
            email_verified=bool(record["email_verified"]),
        )
        if str(record["role"]) == "admin":
            # Represent the admin case by flipping the role on an existing row,
            # which the CHECK constraint requires to have null cohort columns.
            await session.execute(
                text(
                    "UPDATE users SET role = 'admin', branch = NULL, admission_year = NULL "
                    "WHERE id = :id"
                ),
                {"id": user_id},
            )
            await session.commit()
            continue

        if matches(
            user_branch=str(record["branch"]),
            user_admission_year=int(record["admission_year"]),  # type: ignore[call-overload]
            user_role="student",
            user_subscribed=bool(record["subscribed"]),
            user_verified=bool(record["email_verified"]),
            cohort_branch=cohort["branch"],  # type: ignore[arg-type]
            cohort_admission_year=cohort["target_admission_year"],  # type: ignore[arg-type]
        ):
            expected.add(user_id)

    due_at = now_utc() + timedelta(days=30)
    deadline_id = await make_deadline(
        session,
        due_at=due_at,
        branch=cohort["branch"],  # type: ignore[arg-type]
        target_admission_year=cohort["target_admission_year"],  # type: ignore[arg-type]
    )

    await fan_out_deadline(
        session,
        deadline_id=deadline_id,
        version=1,
        due_at=due_at,
        branch=cohort["branch"],  # type: ignore[arg-type]
        target_admission_year=cohort["target_admission_year"],  # type: ignore[arg-type]
    )
    await session.commit()

    rows = await session.execute(
        text("SELECT DISTINCT user_id FROM reminders WHERE deadline_id = :id"),
        {"id": deadline_id},
    )
    assert {row[0] for row in rows} == expected


@settings(max_examples=40)
@given(population=st.lists(student_records(), min_size=1, max_size=8), cohort=deadline_cohorts())
async def test_backfill_selects_the_same_set_from_the_other_direction(
    truncated_db: AsyncSession,
    population: list[dict[str, object]],
    cohort: dict[str, object],
) -> None:
    """Fan-out asks "does this student match the deadline"; backfill asks "does
    this deadline admit this student". Both must reduce to the same relation."""
    session = truncated_db
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()

    due_at = now_utc() + timedelta(days=30)
    deadline_id = await make_deadline(
        session,
        due_at=due_at,
        branch=cohort["branch"],  # type: ignore[arg-type]
        target_admission_year=cohort["target_admission_year"],  # type: ignore[arg-type]
    )

    for index, record in enumerate(population):
        if str(record["role"]) == "admin":
            continue
        branch = str(record["branch"])
        admission_year = int(record["admission_year"])  # type: ignore[call-overload]
        subscribed = bool(record["subscribed"])
        verified = bool(record["email_verified"])

        user_id = await make_student(
            session,
            email=f"backfill{index}@example.com",
            branch=branch,
            admission_year=admission_year,
            subscribed=subscribed,
            email_verified=verified,
        )

        # The backfill statement re-checks the student's own eligibility, so it
        # is called here even for unsubscribed and unverified students: they
        # must come back with nothing.
        await backfill_student(
            session, user_id=user_id, branch=branch, admission_year=admission_year
        )
        await session.commit()

        rows = await session.execute(
            text("SELECT count(*) FROM reminders WHERE user_id = :id"), {"id": user_id}
        )
        created = rows.scalar_one()
        should_create = matches(
            user_branch=branch,
            user_admission_year=admission_year,
            user_role="student",
            user_subscribed=subscribed,
            user_verified=verified,
            cohort_branch=cohort["branch"],  # type: ignore[arg-type]
            cohort_admission_year=cohort["target_admission_year"],  # type: ignore[arg-type]
        )
        assert (created > 0) is should_create, (
            f"deadline {deadline_id} cohort={cohort} student branch={branch} "
            f"year={admission_year} subscribed={subscribed} verified={verified} "
            f"created={created}"
        )


@pytest.mark.parametrize(
    ("cohort_branch", "cohort_year", "student_branch", "student_year", "expected"),
    [
        ("CSE", 2024, "CSE", 2024, True),
        ("CSE", 2024, "ECE", 2024, False),
        ("CSE", 2024, "CSE", 2023, False),
        (None, 2024, "ECE", 2024, True),
        ("CSE", None, "CSE", 2021, True),
        (None, None, "ME", 2099, True),
    ],
)
def test_wildcard_combinations_in_the_reference_model(
    cohort_branch: str | None,
    cohort_year: int | None,
    student_branch: str,
    student_year: int,
    expected: bool,
) -> None:
    assert (
        matches(
            user_branch=student_branch,
            user_admission_year=student_year,
            user_role="student",
            user_subscribed=True,
            user_verified=True,
            cohort_branch=cohort_branch,
            cohort_admission_year=cohort_year,
        )
        is expected
    )


@pytest.mark.parametrize(
    ("role", "subscribed", "verified"),
    [("admin", True, True), ("student", False, True), ("student", True, False)],
)
def test_ineligible_users_never_match(role: str, subscribed: bool, verified: bool) -> None:
    assert not matches(
        user_branch="CSE",
        user_admission_year=2024,
        user_role=role,
        user_subscribed=subscribed,
        user_verified=verified,
        cohort_branch=None,
        cohort_admission_year=None,
    )
