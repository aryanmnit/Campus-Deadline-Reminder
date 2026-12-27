"""Property 8: the pre-send gate is total and conservative.

Validates Requirements 15.2, 15.3, 15.4.

Over every combination of reminder status, reminder version, parent version and
parent status, the gate returns exactly one decision; it returns SEND only when
the reminder is claimed, the versions match and the parent is active; and it
never moves a row out of a terminal status.
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from api.constants import (
    DEADLINE_STATUSES,
    MAX_SEND_FAILURES,
    REMINDER_STATUSES,
    RETRY_INTERVALS_MINUTES,
    TERMINAL_REMINDER_STATUSES,
)
from worker.send import GateDecision, evaluate_gate, retry_delay

versions = st.integers(min_value=1, max_value=5)


@given(
    reminder_status=st.sampled_from(REMINDER_STATUSES),
    reminder_version=versions,
    deadline_version=versions,
    deadline_status=st.sampled_from(DEADLINE_STATUSES),
)
def test_the_gate_is_total_and_sends_only_in_the_valid_case(
    reminder_status: str,
    reminder_version: int,
    deadline_version: int,
    deadline_status: str,
) -> None:
    decision = evaluate_gate(
        reminder_status=reminder_status,
        reminder_version=reminder_version,
        deadline_version=deadline_version,
        deadline_status=deadline_status,
    )

    assert decision in set(GateDecision)

    fully_valid = (
        reminder_status == "claimed"
        and reminder_version == deadline_version
        and deadline_status == "active"
    )
    assert (decision is GateDecision.SEND) is fully_valid


@given(
    reminder_status=st.sampled_from(TERMINAL_REMINDER_STATUSES),
    reminder_version=versions,
    deadline_version=versions,
    deadline_status=st.sampled_from(DEADLINE_STATUSES),
)
def test_a_terminal_reminder_is_always_left_alone(
    reminder_status: str,
    reminder_version: int,
    deadline_version: int,
    deadline_status: str,
) -> None:
    """A sent, failed or cancelled row must never be rewritten by the gate."""
    decision = evaluate_gate(
        reminder_status=reminder_status,
        reminder_version=reminder_version,
        deadline_version=deadline_version,
        deadline_status=deadline_status,
    )
    assert decision is GateDecision.SKIP


@given(reminder_version=versions, deadline_version=versions)
def test_a_version_mismatch_cancels_rather_than_skips(
    reminder_version: int, deadline_version: int
) -> None:
    decision = evaluate_gate(
        reminder_status="claimed",
        reminder_version=reminder_version,
        deadline_version=deadline_version,
        deadline_status="active",
    )
    expected = GateDecision.SEND if reminder_version == deadline_version else GateDecision.CANCEL
    assert decision is expected


def test_an_inactive_parent_cancels() -> None:
    assert (
        evaluate_gate(
            reminder_status="claimed",
            reminder_version=2,
            deadline_version=2,
            deadline_status="cancelled",
        )
        is GateDecision.CANCEL
    )


@pytest.mark.parametrize(
    ("reminder_status", "expected"),
    [
        ("pending", GateDecision.SKIP),
        ("claimed", GateDecision.SEND),
        ("sent", GateDecision.SKIP),
        ("failed", GateDecision.SKIP),
        ("cancelled", GateDecision.SKIP),
    ],
)
def test_only_a_claimed_reminder_can_send(reminder_status: str, expected: GateDecision) -> None:
    assert (
        evaluate_gate(
            reminder_status=reminder_status,
            reminder_version=1,
            deadline_version=1,
            deadline_status="active",
        )
        is expected
    )


# --- Retry schedule, the pure half of Property 10 ----------------------


@pytest.mark.parametrize(
    ("failure_count", "expected_minutes"),
    [(1, 1), (2, 5), (3, None)],
)
def test_retry_delays_follow_the_one_five_thirty_schedule(
    failure_count: int, expected_minutes: int | None
) -> None:
    delay = retry_delay(failure_count)
    if expected_minutes is None:
        assert delay is None, "the budget is spent after the third failure"
    else:
        assert delay is not None
        assert delay.total_seconds() == expected_minutes * 60


def test_the_third_interval_is_thirty_minutes_and_is_the_last() -> None:
    """The 30-minute interval is used when scheduling after failure 2, since a
    third failure is terminal."""
    assert RETRY_INTERVALS_MINUTES == (1, 5, 30)
    assert MAX_SEND_FAILURES == 3
    assert retry_delay(MAX_SEND_FAILURES) is None


@given(failure_count=st.integers(min_value=MAX_SEND_FAILURES, max_value=20))
def test_the_budget_never_reopens(failure_count: int) -> None:
    assert retry_delay(failure_count) is None
