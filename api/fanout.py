"""Set-based reminder creation.

Two directions, one relation:

* :func:`fan_out_deadline` - given a deadline, insert a reminder for every
  matching student. One statement per ``days_before`` value.
* :func:`backfill_student` - given a student, insert reminders for every active
  future deadline whose cohort admits them. Also one statement per value.

Neither iterates over rows in Python. Both rely on the unique index
``(deadline_id, user_id, deadline_version, days_before)`` and
``ON CONFLICT DO NOTHING`` for idempotence, which is what makes a re-run after a
partial failure safe.

The IST send-time rule is expressed twice - once in Python for the deadline
direction, once in SQL for the backfill direction, where many deadlines are
processed in one statement. Property 2 asserts the two agree for every input.
"""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.constants import DAYS_BEFORE, IST_ZONE_NAME, SEND_HOUR_IST
from api.db import execute_rowcount
from api.timeutil import now_utc, send_at_utc

#: 09:00 IST on the day `days_before` days before due_at, as a UTC instant.
#: Mirrors api.timeutil.send_at_utc. Interpolated constants only; never user input.
SEND_AT_SQL = (
    f"((date_trunc('day', (d.due_at AT TIME ZONE '{IST_ZONE_NAME}') "
    f"- make_interval(days => CAST(:days_before AS integer))) "
    f"+ interval '{SEND_HOUR_IST} hours') AT TIME ZONE '{IST_ZONE_NAME}')"
)

_REMINDER_COLUMNS = (
    "deadline_id, user_id, deadline_version, days_before, "
    "send_at, next_attempt_at, status, attempts, failure_count"
)

#: Eligibility, stated once. role is filtered explicitly rather than inferred
#: from the NULL cohort columns an admin carries.
_ELIGIBLE_STUDENT = "u.role = 'student' AND u.subscribed AND u.email_verified"


# Wildcard positions are compared as `CAST(:param AS type) IS NULL`, so Postgres
# can infer a type for a parameter that appears only in a NULL test.
_BRANCH_PARAM = "CAST(:branch AS varchar(8))"
_TARGET_YEAR_PARAM = "CAST(:target_admission_year AS smallint)"

FAN_OUT_SQL = text(
    f"""
    INSERT INTO reminders ({_REMINDER_COLUMNS})
    SELECT CAST(:deadline_id AS bigint), u.id, CAST(:version AS integer),
           CAST(:days_before AS smallint), CAST(:send_at AS timestamptz),
           CAST(:send_at AS timestamptz), 'pending', 0, 0
      FROM users u
     WHERE {_ELIGIBLE_STUDENT}
       AND ({_BRANCH_PARAM} IS NULL OR u.branch = {_BRANCH_PARAM})
       AND ({_TARGET_YEAR_PARAM} IS NULL OR u.admission_year = {_TARGET_YEAR_PARAM})
    ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO NOTHING
    """
)


BACKFILL_SQL = text(
    f"""
    INSERT INTO reminders ({_REMINDER_COLUMNS})
    SELECT d.id, u.id, d.version, CAST(:days_before AS smallint),
           s.send_at, s.send_at, 'pending', 0, 0
      FROM deadlines d
     CROSS JOIN LATERAL (SELECT {SEND_AT_SQL} AS send_at) s
      JOIN users u ON u.id = CAST(:user_id AS bigint)
     WHERE {_ELIGIBLE_STUDENT}
       AND d.status = 'active'
       AND d.due_at > CAST(:now AS timestamptz)
       AND s.send_at > CAST(:now AS timestamptz)
       AND (d.branch IS NULL OR d.branch = CAST(:branch AS varchar(8)))
       AND (d.target_admission_year IS NULL
            OR d.target_admission_year = CAST(:admission_year AS smallint))
    ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO UPDATE
       SET status = 'pending',
           next_attempt_at = EXCLUDED.next_attempt_at,
           claimed_until = NULL,
           updated_at = now()
     WHERE reminders.status = 'cancelled'
    """
)


async def fan_out_deadline(
    session: AsyncSession,
    *,
    deadline_id: int,
    version: int,
    due_at: datetime,
    branch: str | None,
    target_admission_year: int | None,
    now: datetime | None = None,
) -> int:
    """Create reminders for every student matching this deadline's cohort.

    A ``days_before`` offset whose computed ``send_at`` is not strictly in the
    future is skipped entirely: no row is created, rather than a row that can
    never fire. Returns the number of reminders inserted.
    """
    at = now or now_utc()
    inserted = 0

    for days_before in DAYS_BEFORE:
        send_at = send_at_utc(due_at, days_before)
        if send_at <= at:
            continue
        inserted += await execute_rowcount(
            session,
            FAN_OUT_SQL,
            {
                "deadline_id": deadline_id,
                "version": version,
                "days_before": days_before,
                "send_at": send_at,
                "branch": branch,
                "target_admission_year": target_admission_year,
            },
        )

    return inserted


async def backfill_student(
    session: AsyncSession,
    *,
    user_id: int,
    branch: str,
    admission_year: int,
    now: datetime | None = None,
) -> int:
    """Create reminders for this student across every active future deadline.

    Used on verification, on re-subscribe, and after a cohort change. Reminders
    whose send time has already passed are filtered out inside the statement.

    The statement re-checks the student's own eligibility rather than trusting
    the caller to have done so. Every caller does check, but an invariant worth
    having is worth enforcing where it cannot be bypassed: an unverified or
    unsubscribed student must never acquire a queued reminder.

    A conflicting row that is ``cancelled`` is revived rather than skipped.
    Unsubscribing cancels a student's queued reminders, and those rows keep
    occupying the unique key, so a plain ``DO NOTHING`` would make re-subscribing
    a no-op - the reminders would never come back. Only ``cancelled`` rows are
    touched; ``sent``, ``failed``, ``pending`` and ``claimed`` are left alone.

    Returns the number of reminders inserted or revived.
    """
    at = now or now_utc()
    inserted = 0

    for days_before in DAYS_BEFORE:
        inserted += await execute_rowcount(
            session,
            BACKFILL_SQL,
            {
                "user_id": user_id,
                "days_before": days_before,
                "branch": branch,
                "admission_year": admission_year,
                "now": at,
            },
        )

    return inserted


CANCEL_UNSENT_FOR_DEADLINE_SQL = text(
    """
    UPDATE reminders
       SET status = 'cancelled', claimed_until = NULL, updated_at = now()
     WHERE deadline_id = CAST(:deadline_id AS bigint)
       AND status IN ('pending', 'claimed')
       AND (CAST(:below_version AS integer) IS NULL
            OR deadline_version < CAST(:below_version AS integer))
    """
)


async def cancel_unsent_for_deadline(
    session: AsyncSession, *, deadline_id: int, below_version: int | None = None
) -> int:
    """Cancel a deadline's unsent reminders.

    ``below_version`` restricts the cancellation to superseded versions, which is
    what a date change needs; omit it to cancel every unsent reminder, which is
    what cancelling the deadline needs. ``sent`` and ``failed`` rows are left
    alone as a delivery record.
    """
    return await execute_rowcount(
        session,
        CANCEL_UNSENT_FOR_DEADLINE_SQL,
        {"deadline_id": deadline_id, "below_version": below_version},
    )


CANCEL_UNSENT_FOR_USER_SQL = text(
    """
    UPDATE reminders
       SET status = 'cancelled', claimed_until = NULL, updated_at = now()
     WHERE user_id = :user_id
       AND status IN ('pending', 'claimed')
    """
)


async def cancel_unsent_for_user(session: AsyncSession, *, user_id: int) -> int:
    """Cancel every unsent reminder queued for one student, as unsubscribe does."""
    return await execute_rowcount(session, CANCEL_UNSENT_FOR_USER_SQL, {"user_id": user_id})


CANCEL_MISMATCHED_FOR_USER_SQL = text(
    """
    UPDATE reminders r
       SET status = 'cancelled', claimed_until = NULL, updated_at = now()
      FROM deadlines d
     WHERE r.deadline_id = d.id
       AND r.user_id = :user_id
       AND r.status IN ('pending', 'claimed')
       AND NOT (
             (d.branch IS NULL OR d.branch = :branch)
         AND (d.target_admission_year IS NULL OR d.target_admission_year = :admission_year)
       )
    """
)


async def cancel_mismatched_for_user(
    session: AsyncSession, *, user_id: int, branch: str, admission_year: int
) -> int:
    """Cancel unsent reminders whose cohort no longer matches the student.

    Used after a profile change: the student keeps reminders that still apply
    and loses the ones that no longer do.
    """
    return await execute_rowcount(
        session,
        CANCEL_MISMATCHED_FOR_USER_SQL,
        {"user_id": user_id, "branch": branch, "admission_year": admission_year},
    )
