"""Property 18: password bounds are measured in the units that matter.

Validates Requirement 1.6.

A password is accepted only when its character length is at least 10 and its
UTF-8 encoding is at most 72 bytes. Multi-byte strings that pass the character
check but exceed the byte ceiling must be rejected, not silently truncated by
bcrypt.
"""

import bcrypt
import pytest
from hypothesis import given

from api.constants import PASSWORD_MAX_BYTES, PASSWORD_MIN_CHARS
from api.security import (
    PasswordPolicyError,
    hash_password,
    validate_password,
    verify_password,
)
from tests.strategies import password_candidates

#: Cost 4 is the bcrypt minimum; these tests hash thousands of candidates.
TEST_COST = 4


@given(password=password_candidates)
def test_acceptance_matches_the_character_and_byte_rule(password: str) -> None:
    should_pass = (
        len(password) >= PASSWORD_MIN_CHARS and len(password.encode("utf-8")) <= PASSWORD_MAX_BYTES
    )
    if should_pass:
        validate_password(password)
    else:
        with pytest.raises(PasswordPolicyError):
            validate_password(password)


@given(password=password_candidates)
def test_accepted_passwords_round_trip_through_bcrypt(password: str) -> None:
    try:
        validate_password(password)
    except PasswordPolicyError:
        return
    digest = hash_password(password, cost=TEST_COST)
    assert verify_password(password, digest)
    assert not verify_password(password + "x", digest)


def test_multibyte_password_within_character_limit_is_rejected_on_bytes() -> None:
    """Devanagari takes three bytes per character: 30 chars is 90 bytes."""
    password = "\u0905" * 30
    assert len(password) >= PASSWORD_MIN_CHARS
    assert len(password.encode("utf-8")) > PASSWORD_MAX_BYTES
    with pytest.raises(PasswordPolicyError, match="bytes when UTF-8 encoded"):
        validate_password(password)


def test_the_failure_this_guard_prevents_is_real() -> None:
    """bcrypt 5.x raises past 72 bytes rather than truncating silently.

    Either way the byte ceiling has to be enforced upstream: without it, an
    over-long password reaches bcrypt and surfaces as a 500 instead of a
    field-level 422. This test pins the library behaviour our guard depends on,
    so a future bcrypt that goes back to truncating does not pass unnoticed.
    """
    over_limit = ("a" * PASSWORD_MAX_BYTES + "DIFFERENT").encode("utf-8")
    with pytest.raises(ValueError, match="72 bytes"):
        bcrypt.hashpw(over_limit, bcrypt.gensalt(rounds=TEST_COST))


def test_the_guard_converts_that_failure_into_a_policy_error() -> None:
    with pytest.raises(PasswordPolicyError):
        hash_password("a" * (PASSWORD_MAX_BYTES + 1), cost=TEST_COST)


@pytest.mark.parametrize("password", ["", "short", "a" * (PASSWORD_MIN_CHARS - 1)])
def test_too_short_is_rejected(password: str) -> None:
    with pytest.raises(PasswordPolicyError, match="at least"):
        validate_password(password)


def test_exact_boundaries_are_accepted() -> None:
    validate_password("a" * PASSWORD_MIN_CHARS)
    validate_password("a" * PASSWORD_MAX_BYTES)
    with pytest.raises(PasswordPolicyError):
        validate_password("a" * (PASSWORD_MAX_BYTES + 1))


def test_verify_rejects_a_malformed_hash_without_raising() -> None:
    assert not verify_password("correct horse battery", "not-a-bcrypt-hash")
