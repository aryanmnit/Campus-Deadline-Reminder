"""README completeness.

Validates Requirement 23.5.

A weak check by nature, but it stops the documented limits from quietly
disappearing: the at-least-once caveat and the unsubscribe-secret warning are
operational facts someone has to read before deploying.
"""

from pathlib import Path

import pytest

from api.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]
README = (REPO_ROOT / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "heading",
    [
        "## Measured numbers",
        "## Architecture",
        "## Running it",
        "## Environment variables",
        "## Known limits",
    ],
)
def test_the_required_sections_exist(heading: str) -> None:
    assert heading in README


def test_the_at_least_once_caveat_is_documented() -> None:
    """Requirement 15.6."""
    assert "at-least-once" in README
    assert "duplicates exactly one email" in README


def test_the_unsubscribe_secret_rotation_warning_is_documented() -> None:
    assert "Rotating `UNSUBSCRIBE_SECRET`" in README
    assert "dual-secret" in README


def test_the_absence_of_session_revocation_is_documented() -> None:
    assert "No session revocation" in README


def test_every_setting_is_documented() -> None:
    """A variable the operator cannot discover may as well not be configurable."""
    undocumented = [name.upper() for name in Settings.model_fields if name.upper() not in README]
    assert undocumented == [], f"not documented in the README: {undocumented}"


def test_the_measured_numbers_are_filled_in() -> None:
    """The brief asks for real numbers, not a placeholder table."""
    assert "[number]" not in README
    assert "1,000" in README
    assert "10,000" in README
    # sent / lost / duplicated, the three the harness prints.
    for column in ("Sent", "Lost", "Duplicated"):
        assert f"| {column} " in README or f" {column} |" in README


def test_the_index_rationale_is_documented() -> None:
    assert "Indexes, and why" in README
    for index_hint in ("next_attempt_at", "claimed_until", "SKIP LOCKED"):
        assert index_hint in README


def test_the_load_test_command_is_documented() -> None:
    assert "scripts.loadtest" in README
    assert "--kill-one" in README
