"""Admin view of reminder delivery.

Defaults to failures, because that is the list an admin has a reason to open.
Each row carries the student's name and address: the admin's actual job on a
failed reminder is to check the address or contact the student, and a count
alone makes that impossible.
"""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import text

from api.constants import LIST_LIMIT, REMINDER_STATUSES
from api.deps import AdminDep, SessionDep
from api.schemas import ReminderResponse

router = APIRouter(prefix="/api/reminders", tags=["reminders"])

#: The latest attempt per reminder, joined for its timestamp and error text.
_LIST_SQL = text(
    """
    SELECT r.id,
           r.deadline_id,
           d.title            AS deadline_title,
           r.user_id,
           u.name             AS student_name,
           u.email            AS student_email,
           r.days_before,
           r.send_at,
           r.next_attempt_at,
           r.status,
           r.attempts,
           r.failure_count,
           l.attempted_at     AS last_attempted_at,
           l.error_message    AS last_error
      FROM reminders r
      JOIN deadlines d ON d.id = r.deadline_id
      JOIN users u     ON u.id = r.user_id
      LEFT JOIN LATERAL (
           SELECT attempted_at, error_message
             FROM delivery_logs
            WHERE reminder_id = r.id
            ORDER BY attempted_at DESC
            LIMIT 1
      ) l ON true
     WHERE r.status = :status
     ORDER BY l.attempted_at DESC NULLS LAST, r.id DESC
     LIMIT :row_limit
    """
)


@router.get("", response_model=list[ReminderResponse])
async def list_reminders(
    _admin: AdminDep,
    session: SessionDep,
    reminder_status: Annotated[str, Query(alias="status")] = "failed",
) -> list[ReminderResponse]:
    """List reminders by status, newest attempt first.

    `GET /api/reminders` with no parameter returns failures, which keeps the
    brief's `?status=failed` working verbatim while accepting any valid status.
    """
    if reminder_status not in REMINDER_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"status must be one of {', '.join(REMINDER_STATUSES)}.",
        )

    result = await session.execute(_LIST_SQL, {"status": reminder_status, "row_limit": LIST_LIMIT})
    rows: Any = result.mappings().all()
    return [ReminderResponse(**row) for row in rows]
