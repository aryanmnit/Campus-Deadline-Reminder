"""Property 7: claim selection and batch bound.

Validates Requirements 14.3, 14.4, 14.5.

The claim query must return exactly the reference predicate - pending with a due
next_attempt_at, or claimed with a lapsed lease - restricted to the send_at
ordered prefix of CLAIM_BATCH_SIZE, and never a terminal row.
"""

from datetime import datetime, timedelta
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.timeutil import now_utc
from tests.factories import make_deadline, make_student
from worker.claim import claim_batch


def is_claimable(row: dict[str, Any], at: datetime) -> bool:
    """Reference implementation of the claim predicate, in plain Python."""
    if row["status"] == "pending":
        return bool(row["next_attempt_at"] <= at)
    if row["status"] == "claimed":
        return row["claimed_until"] is not None and row["claimed_until"] < at
    # sent, failed and cancelled are terminal and fall outside both branches.
    return False


@settings(max_examples=30)
@given(
    rows=st.lists(
        st.fixed_dictionaries(
            {
                "status": st.sampled_from(["pending", "claimed", "sent", "failed", "cancelled"]),
                "due_offset": st.integers(min_value=-600, max_value=600),
                "lease_offset": st.one_of(st.none(), st.integers(min_value=-600, max_value=600)),
            }
        ),
        min_size=1,
        max_size=14,
    ),
    batch_size=st.integers(min_value=1, max_value=6),
)
async def test_claim_matches_the_reference_predicate_and_prefix(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    rows: list[dict[str, Any]],
    batch_size: int,
) -> None:
    session = truncated_db
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()

    user_id = await make_student(session, email="claim@example.com")
    deadline_id = await make_deadline(session, due_at=now_utc() + timedelta(days=90))

    at = now_utc()
    seeded: list[dict[str, Any]] = []

    for index, row in enumerate(rows):
        next_attempt_at = at + timedelta(seconds=row["due_offset"])
        claimed_until = (
            at + timedelta(seconds=row["lease_offset"]) if row["lease_offset"] is not None else None
        )
        result = await session.execute(
            text(
                "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
                "send_at, next_attempt_at, status, claimed_until) VALUES (:deadline_id, "
                ":user_id, 1, :days_before, :send_at, :next_attempt_at, :status, :claimed_until) "
                "RETURNING id"
            ),
            {
                "deadline_id": deadline_id,
                "user_id": user_id,
                # days_before makes each row unique against the identity index.
                "days_before": index,
                "send_at": at - timedelta(seconds=index),
                "next_attempt_at": next_attempt_at,
                "status": row["status"],
                "claimed_until": claimed_until,
            },
        )
        seeded.append(
            {
                "id": int(result.scalar_one()),
                "status": row["status"],
                "send_at": at - timedelta(seconds=index),
                "next_attempt_at": next_attempt_at,
                "claimed_until": claimed_until,
            }
        )
    await session.commit()

    async with session_factory() as worker_session:
        claimed = await claim_batch(worker_session, batch_size=batch_size, lease_seconds=300)
        await worker_session.commit()

    claimed_ids = {row.id for row in claimed}

    # The reference set, ordered the way the query orders it, then truncated.
    eligible = [row for row in seeded if is_claimable(row, now_utc())]
    eligible.sort(key=lambda row: row["send_at"])
    expected_ids = {row["id"] for row in eligible[:batch_size]}

    assert claimed_ids == expected_ids
    assert len(claimed) <= batch_size


@settings(max_examples=25)
@given(batch_size=st.integers(min_value=1, max_value=8))
async def test_the_batch_never_exceeds_its_bound(
    truncated_db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    batch_size: int,
) -> None:
    session = truncated_db
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()

    user_id = await make_student(session, email="bound@example.com")
    deadline_id = await make_deadline(session, due_at=now_utc() + timedelta(days=90))

    at = now_utc()
    for index in range(20):
        await session.execute(
            text(
                "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
                "send_at, next_attempt_at) VALUES (:deadline_id, :user_id, 1, :days_before, "
                ":send_at, :send_at)"
            ),
            {
                "deadline_id": deadline_id,
                "user_id": user_id,
                "days_before": index,
                "send_at": at - timedelta(minutes=index),
            },
        )
    await session.commit()

    async with session_factory() as worker_session:
        claimed = await claim_batch(worker_session, batch_size=batch_size, lease_seconds=300)
        await worker_session.commit()

    assert len(claimed) == batch_size
    # Oldest first: the 20 rows were seeded with descending send_at.
    assert [row.days_before for row in claimed] == sorted(
        [row.days_before for row in claimed], reverse=True
    )


async def test_a_lapsed_lease_is_reclaimable_and_a_live_one_is_not(
    truncated_db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """The two halves of Requirement 14.3's second branch."""
    session = truncated_db
    await session.execute(
        text("TRUNCATE delivery_logs, reminders, deadlines, users RESTART IDENTITY CASCADE")
    )
    await session.commit()

    user_id = await make_student(session, email="lease@example.com")
    deadline_id = await make_deadline(session, due_at=now_utc() + timedelta(days=90))

    at = now_utc()
    await session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at, status, claimed_until) VALUES "
            "(:d, :u, 1, 7, :send_at, :send_at, 'claimed', :lapsed), "
            "(:d, :u, 1, 1, :send_at, :send_at, 'claimed', :live)"
        ),
        {
            "d": deadline_id,
            "u": user_id,
            "send_at": at - timedelta(minutes=10),
            "lapsed": at - timedelta(seconds=1),
            "live": at + timedelta(minutes=5),
        },
    )
    await session.commit()

    async with session_factory() as worker_session:
        claimed = await claim_batch(worker_session, batch_size=10, lease_seconds=300)
        await worker_session.commit()

    assert [row.days_before for row in claimed] == [7], "only the lapsed lease is reclaimable"
