"""Sending one claimed reminder.

Two things here carry the reliability guarantees:

1. **The pre-send gate.** Immediately before the mailer call, inside the send
   transaction, the reminder's status and its parent deadline's version and
   status are re-read. A stale or cancelled reminder is skipped, not sent.
2. **The conditional terminal write.** The success update carries
   ``AND status = 'claimed'``, so an unsubscribe or cancellation that commits
   mid-send wins the row instead of being overwritten.

Delivery is at-least-once. A crash between a successful provider call and the
commit that records it duplicates exactly one email, and no amount of ordering
here removes that: the provider has no idempotency key.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import Settings
from api.constants import MAX_SEND_FAILURES, RETRY_INTERVALS_MINUTES
from api.db import execute_rowcount
from api.mailer.base import Mailer, SendFailed
from api.notifications import describe_audience, send_reminder_email
from api.security import create_unsubscribe_token
from api.timeutil import now_utc, study_year_from_admission_year
from worker.claim import ClaimedReminder


class GateDecision(Enum):
    """What the pre-send gate concluded."""

    SEND = "send"
    #: Leave the row alone; another owner or a cancellation holds it.
    SKIP = "skip"
    #: Supersede the row: its deadline moved or was cancelled.
    CANCEL = "cancel"


class Outcome(Enum):
    SENT = "sent"
    FAILED = "failed"
    RETRY_SCHEDULED = "retry_scheduled"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    VANISHED = "vanished"


def evaluate_gate(
    *,
    reminder_status: str,
    reminder_version: int,
    deadline_version: int,
    deadline_status: str,
) -> GateDecision:
    """Decide whether a claimed reminder may still be sent.

    Pure, total over every combination of its inputs, and conservative: it
    returns SEND only when the reminder is still claimed, its version matches
    its parent exactly, and the parent is active.
    """
    if reminder_status != "claimed":
        return GateDecision.SKIP
    if reminder_version != deadline_version:
        return GateDecision.CANCEL
    if deadline_status != "active":
        return GateDecision.CANCEL
    return GateDecision.SEND


def retry_delay(failure_count: int) -> timedelta | None:
    """Delay before the nth failure's retry, or None once the budget is spent.

    ``failure_count`` is the count *after* incrementing for the failure just
    observed, so the first failure looks up the first interval.
    """
    if failure_count >= MAX_SEND_FAILURES:
        return None
    return timedelta(minutes=RETRY_INTERVALS_MINUTES[failure_count - 1])


@dataclass(frozen=True, slots=True)
class SendContext:
    """Everything the gate re-read, in one row."""

    reminder_status: str
    reminder_version: int
    deadline_version: int
    deadline_status: str
    deadline_title: str
    deadline_description: str
    due_at: datetime
    deadline_branch: str | None
    target_admission_year: int | None
    user_email: str
    user_name: str
    user_subscribed: bool


_CONTEXT_SQL = text(
    """
    SELECT r.status           AS reminder_status,
           r.deadline_version AS reminder_version,
           d.version          AS deadline_version,
           d.status           AS deadline_status,
           d.title            AS deadline_title,
           d.description      AS deadline_description,
           d.due_at           AS due_at,
           d.branch           AS deadline_branch,
           d.target_admission_year AS target_admission_year,
           u.email            AS user_email,
           u.name             AS user_name,
           u.subscribed       AS user_subscribed
      FROM reminders r
      JOIN deadlines d ON d.id = r.deadline_id
      JOIN users u     ON u.id = r.user_id
     WHERE r.id = CAST(:reminder_id AS bigint)
    """
)

_MARK_SENT_SQL = text(
    """
    UPDATE reminders
       SET status = 'sent', claimed_until = NULL, updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
    """
)

_MARK_CANCELLED_SQL = text(
    """
    UPDATE reminders
       SET status = 'cancelled', claimed_until = NULL, updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
    """
)

_SCHEDULE_RETRY_SQL = text(
    """
    UPDATE reminders
       SET status = 'pending',
           claimed_until = NULL,
           failure_count = failure_count + 1,
           next_attempt_at = CAST(:next_attempt_at AS timestamptz),
           updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
    """
)

_MARK_FAILED_SQL = text(
    """
    UPDATE reminders
       SET status = 'failed',
           claimed_until = NULL,
           failure_count = failure_count + 1,
           updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
    """
)

_LOG_SQL = text(
    """
    INSERT INTO delivery_logs (reminder_id, attempted_at, result, error_message)
    VALUES (CAST(:reminder_id AS bigint), CAST(:attempted_at AS timestamptz),
            :result, :error_message)
    """
)


async def _log_attempt(
    session: AsyncSession,
    *,
    reminder_id: int,
    attempted_at: datetime,
    result: str,
    error_message: str | None,
) -> None:
    await session.execute(
        _LOG_SQL,
        {
            "reminder_id": reminder_id,
            "attempted_at": attempted_at,
            "result": result,
            "error_message": error_message,
        },
    )


async def read_context(session: AsyncSession, reminder_id: int) -> SendContext | None:
    row = (await session.execute(_CONTEXT_SQL, {"reminder_id": reminder_id})).mappings().first()
    return SendContext(**row) if row else None


async def process_reminder(
    session: AsyncSession,
    *,
    reminder: ClaimedReminder,
    mailer: Mailer,
    settings: Settings,
) -> Outcome:
    """Send one claimed reminder, recording exactly one delivery_logs row per
    attempt that reached the mailer.

    The caller owns the transaction boundary: one transaction per reminder, so a
    single bad row cannot poison a whole batch.
    """
    context = await read_context(session, reminder.id)
    if context is None:
        # The reminder or its parent was deleted out from under us.
        return Outcome.VANISHED

    decision = evaluate_gate(
        reminder_status=context.reminder_status,
        reminder_version=context.reminder_version,
        deadline_version=context.deadline_version,
        deadline_status=context.deadline_status,
    )

    if decision is GateDecision.SKIP:
        return Outcome.SKIPPED

    if decision is GateDecision.CANCEL:
        await execute_rowcount(session, _MARK_CANCELLED_SQL, {"reminder_id": reminder.id})
        return Outcome.CANCELLED

    study_year = (
        study_year_from_admission_year(context.target_admission_year, context.due_at)
        if context.target_admission_year is not None
        else None
    )
    attempted_at = now_utc()

    try:
        await send_reminder_email(
            mailer,
            to=context.user_email,
            name=context.user_name,
            title=context.deadline_title,
            description=context.deadline_description,
            due_at=context.due_at,
            days_before=reminder.days_before,
            audience=describe_audience(context.deadline_branch, study_year),
            unsubscribe_token=create_unsubscribe_token(
                reminder.user_id, secret=settings.unsubscribe_secret
            ),
            base_url=settings.app_base_url,
        )
    except SendFailed as exc:
        failure_count = reminder.failure_count + 1
        delay = retry_delay(failure_count)

        if delay is None:
            await execute_rowcount(session, _MARK_FAILED_SQL, {"reminder_id": reminder.id})
            outcome = Outcome.FAILED
        else:
            await execute_rowcount(
                session,
                _SCHEDULE_RETRY_SQL,
                {"reminder_id": reminder.id, "next_attempt_at": attempted_at + delay},
            )
            outcome = Outcome.RETRY_SCHEDULED

        await _log_attempt(
            session,
            reminder_id=reminder.id,
            attempted_at=attempted_at,
            result="failed",
            error_message=str(exc)[:1000],
        )
        return outcome

    # The mail has left. The status write is conditional so a cancellation that
    # committed while the provider call was in flight keeps the row; the log is
    # written either way, because the message really was delivered.
    await execute_rowcount(session, _MARK_SENT_SQL, {"reminder_id": reminder.id})
    await _log_attempt(
        session,
        reminder_id=reminder.id,
        attempted_at=attempted_at,
        result="sent",
        error_message=None,
    )
    return Outcome.SENT
