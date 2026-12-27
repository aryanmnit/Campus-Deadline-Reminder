"""Claiming due reminders.

One statement. An `UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED)`
takes exclusive, time-limited ownership of a batch in a single round trip. There
is deliberately no select-then-update path anywhere: two workers reading the
same rows and then writing them is precisely the race `SKIP LOCKED` removes.

Terminal statuses need no mention in the predicate. A reminder is claimable only
while it is `pending` with a due `next_attempt_at`, or `claimed` with a lapsed
lease, so `sent`, `failed` and `cancelled` fall outside both branches.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

CLAIM_SQL = text(
    """
    UPDATE reminders
       SET status = 'claimed',
           claimed_until = now() + make_interval(secs => CAST(:lease_seconds AS double precision)),
           attempts = attempts + 1,
           updated_at = now()
     WHERE id IN (
           SELECT id FROM reminders
            WHERE (status = 'pending' AND next_attempt_at <= now())
               OR (status = 'claimed' AND claimed_until < now())
            ORDER BY send_at
            LIMIT CAST(:batch_size AS integer)
            FOR UPDATE SKIP LOCKED
           )
    RETURNING id, deadline_id, user_id, deadline_version, days_before,
              send_at, next_attempt_at, attempts, failure_count, claimed_until
    """
)


@dataclass(frozen=True, slots=True)
class ClaimedReminder:
    """A reminder this worker now owns until ``claimed_until``."""

    id: int
    deadline_id: int
    user_id: int
    deadline_version: int
    days_before: int
    send_at: datetime
    next_attempt_at: datetime
    attempts: int
    failure_count: int
    claimed_until: datetime


async def claim_batch(
    session: AsyncSession, *, batch_size: int, lease_seconds: int
) -> list[ClaimedReminder]:
    """Claim up to `batch_size` due reminders.

    The caller must commit: ownership is not established until the transaction
    lands.

    The ORDER BY inside the subquery decides *which* rows are claimed - the
    oldest due first - but `UPDATE ... RETURNING` makes no promise about the
    order rows come back in, so the batch is sorted here. Processing oldest
    first keeps a backlog draining in the order it accumulated.
    """
    result = await session.execute(
        CLAIM_SQL, {"batch_size": batch_size, "lease_seconds": float(lease_seconds)}
    )
    claimed = [ClaimedReminder(**row) for row in result.mappings()]
    claimed.sort(key=lambda reminder: (reminder.send_at, reminder.id))
    return claimed
