"""Deadline CRUD.

Version semantics are the heart of this module:

* A change to ``due_at``, branch or cohort year bumps ``version``, cancels every
  unsent reminder of a prior version, and fans out fresh ones.
* A change to the title or description does neither. Re-mailing a student
  because someone fixed a typo is a bug, not a feature.
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.constants import DEADLINE_STATUSES, LIST_LIMIT
from api.deps import AdminDep, CurrentUserDep, SessionDep
from api.fanout import cancel_unsent_for_deadline, fan_out_deadline
from api.models import Deadline
from api.schemas import (
    DeadlineCreate,
    DeadlineResponse,
    DeadlineUpdate,
    MessageResponse,
)
from api.timeutil import (
    admission_year_from_study_year,
    now_utc,
    study_year_from_admission_year,
)

router = APIRouter(prefix="/api/deadlines", tags=["deadlines"])


def _to_response(deadline: Deadline) -> DeadlineResponse:
    study_year = (
        study_year_from_admission_year(deadline.target_admission_year, deadline.created_at)
        if deadline.target_admission_year is not None
        else None
    )
    return DeadlineResponse(
        id=deadline.id,
        title=deadline.title,
        description=deadline.description,
        due_at=deadline.due_at,
        branch=deadline.branch,  # type: ignore[arg-type]
        target_admission_year=deadline.target_admission_year,
        study_year_at_creation=study_year,
        version=deadline.version,
        status=deadline.status,  # type: ignore[arg-type]
        created_at=deadline.created_at,
        updated_at=deadline.updated_at,
    )


async def _get_or_404(session: AsyncSession, deadline_id: int) -> Deadline:
    deadline = await session.scalar(select(Deadline).where(Deadline.id == deadline_id))
    if deadline is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Deadline not found.")
    return deadline


def _require_future(due_at: datetime, at: datetime) -> None:
    """A deadline that creates no reminders is indistinguishable from a broken
    fan-out, which is the exact bug this system exists not to have."""
    if due_at <= at:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="due_at must be in the future.",
        )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=DeadlineResponse)
async def create_deadline(
    payload: DeadlineCreate, _admin: AdminDep, session: SessionDep
) -> DeadlineResponse:
    at = now_utc()
    _require_future(payload.due_at, at)

    # The study year is converted now and frozen: the cohort must keep meaning
    # the same students as the academic year rolls over.
    target_admission_year = (
        admission_year_from_study_year(payload.study_year, at)
        if payload.study_year is not None
        else None
    )

    deadline = Deadline(
        title=payload.title,
        description=payload.description,
        due_at=payload.due_at,
        branch=payload.branch,
        target_admission_year=target_admission_year,
        version=1,
        status="active",
    )
    session.add(deadline)
    await session.flush()

    # Same transaction as the insert: a deadline without its reminders never exists.
    await fan_out_deadline(
        session,
        deadline_id=deadline.id,
        version=deadline.version,
        due_at=deadline.due_at,
        branch=deadline.branch,
        target_admission_year=deadline.target_admission_year,
        now=at,
    )
    await session.refresh(deadline)
    return _to_response(deadline)


@router.put("/{deadline_id}", response_model=DeadlineResponse)
async def replace_deadline(
    deadline_id: int, payload: DeadlineUpdate, _admin: AdminDep, session: SessionDep
) -> DeadlineResponse:
    at = now_utc()
    deadline = await _get_or_404(session, deadline_id)

    if deadline.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This deadline is cancelled. Cancellation is final; create a new deadline.",
        )

    _require_future(payload.due_at, at)

    target_admission_year = (
        admission_year_from_study_year(payload.study_year, at)
        if payload.study_year is not None
        else None
    )

    cohort_or_date_changed = (
        payload.due_at != deadline.due_at
        or payload.branch != deadline.branch
        or target_admission_year != deadline.target_admission_year
    )

    deadline.title = payload.title
    deadline.description = payload.description
    deadline.due_at = payload.due_at
    deadline.branch = payload.branch
    deadline.target_admission_year = target_admission_year

    if cohort_or_date_changed:
        deadline.version += 1
        await session.flush()
        await cancel_unsent_for_deadline(
            session, deadline_id=deadline.id, below_version=deadline.version
        )
        await fan_out_deadline(
            session,
            deadline_id=deadline.id,
            version=deadline.version,
            due_at=deadline.due_at,
            branch=deadline.branch,
            target_admission_year=deadline.target_admission_year,
            now=at,
        )
    else:
        await session.flush()

    await session.refresh(deadline)
    return _to_response(deadline)


@router.delete("/{deadline_id}", response_model=MessageResponse)
async def cancel_deadline(
    deadline_id: int, _admin: AdminDep, session: SessionDep
) -> MessageResponse:
    """Mark the deadline cancelled and stop its unsent reminders.

    Idempotent: cancelling an already-cancelled deadline succeeds without
    further change. The row is never deleted.
    """
    deadline = await _get_or_404(session, deadline_id)

    if deadline.status == "cancelled":
        return MessageResponse(message="Deadline was already cancelled.")

    deadline.status = "cancelled"
    await session.flush()
    cancelled = await cancel_unsent_for_deadline(session, deadline_id=deadline.id)
    return MessageResponse(message=f"Deadline cancelled. {cancelled} unsent reminders stopped.")


@router.get("", response_model=list[DeadlineResponse])
async def list_deadlines(
    user: CurrentUserDep,
    session: SessionDep,
    deadline_status: Annotated[str | None, Query(alias="status")] = None,
    date_from: Annotated[datetime | None, Query(alias="from")] = None,
    date_to: Annotated[datetime | None, Query(alias="to")] = None,
) -> list[DeadlineResponse]:
    """Cohort-scoped for students, filterable for admins.

    Both roles get an ordered list capped at 200 rows; there is no pagination in
    version 1, and an unbounded payload is worse than a truncated one.
    """
    at = now_utc()
    statement = select(Deadline)

    if user.role == "student":
        statement = statement.where(
            Deadline.status == "active",
            Deadline.due_at > at,
            (Deadline.branch.is_(None)) | (Deadline.branch == user.branch),
            (Deadline.target_admission_year.is_(None))
            | (Deadline.target_admission_year == user.admission_year),
        )
    else:
        if deadline_status is not None:
            if deadline_status not in DEADLINE_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"status must be one of {', '.join(DEADLINE_STATUSES)}.",
                )
            statement = statement.where(Deadline.status == deadline_status)
        if date_from is not None:
            statement = statement.where(Deadline.due_at >= date_from)
        if date_to is not None:
            statement = statement.where(Deadline.due_at <= date_to)
        # Default to the useful case when no filter is supplied at all.
        if deadline_status is None and date_from is None and date_to is None:
            statement = statement.where(Deadline.status == "active", Deadline.due_at > at)

    statement = statement.order_by(Deadline.due_at.asc()).limit(LIST_LIMIT)
    rows: Any = await session.scalars(statement)
    return [_to_response(row) for row in rows]
