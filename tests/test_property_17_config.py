"""Property 17: configuration validation.

Validates Requirements 20.4, 3.2.

Worker startup succeeds exactly when LEASE_SECONDS >= 3 x MAILER_TIMEOUT_SECONDS,
and the JWT exp and the cookie Max-Age derive one lifetime from one variable.
"""

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from api.config import ConfigError, Settings, validate_worker_config
from api.security import create_session_token, decode_session_token


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgresql+psycopg://u:p@localhost:5432/d",
        "jwt_secret": "x" * 32,
        "unsubscribe_secret": "y" * 32,
    }
    return Settings(**{**base, **overrides})  # type: ignore[arg-type]


@given(
    lease_seconds=st.integers(min_value=1, max_value=3600),
    mailer_timeout_seconds=st.floats(min_value=0.1, max_value=600, allow_nan=False),
)
def test_startup_succeeds_exactly_when_the_lease_covers_three_timeouts(
    lease_seconds: int, mailer_timeout_seconds: float
) -> None:
    settings = _settings(lease_seconds=lease_seconds, mailer_timeout_seconds=mailer_timeout_seconds)
    safe = lease_seconds >= 3 * mailer_timeout_seconds

    if safe:
        validate_worker_config(settings)
    else:
        with pytest.raises(ConfigError, match="LEASE_SECONDS"):
            validate_worker_config(settings)


@given(ttl_seconds=st.integers(min_value=60, max_value=60 * 60 * 24 * 30))
def test_jwt_expiry_derives_from_the_single_ttl_setting(ttl_seconds: int) -> None:
    settings = _settings(session_ttl_seconds=ttl_seconds)
    # Issued at the real clock: decoding verifies `exp`, so a token minted at a
    # fixed historical instant with a short TTL would simply be expired.
    issued_at = datetime.now(tz=UTC).replace(microsecond=0)

    token = create_session_token(
        user_id=7,
        role="student",
        secret=settings.jwt_secret,
        ttl_seconds=settings.session_ttl_seconds,
        now=issued_at,
    )
    claims = decode_session_token(token, secret=settings.jwt_secret)

    # The cookie Max-Age is set from the same field, so one variable governs both.
    assert int((claims.expires_at - issued_at).total_seconds()) == settings.session_ttl_seconds


def test_defaults_match_the_documented_values() -> None:
    settings = _settings()
    assert settings.claim_batch_size == 10
    assert settings.poll_interval_seconds == 5
    assert settings.lease_seconds == 300
    assert settings.mailer_timeout_seconds == 10
    assert settings.bcrypt_cost == 12
    assert settings.session_ttl_seconds == 604_800
    validate_worker_config(settings)


def test_blank_environment_values_fall_back_to_defaults() -> None:
    """A committed .env skeleton has empty values; they must not break parsing."""
    settings = _settings(
        claim_batch_size="",
        poll_interval_seconds="",
        lease_seconds="",
        mailer_timeout_seconds="",
        bcrypt_cost="",
        session_ttl_seconds="",
        mailer_backend="",
    )
    assert settings.claim_batch_size == 10
    assert settings.lease_seconds == 300
    assert settings.mailer_backend == "fake"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ()),
        ("college.edu", ("college.edu",)),
        ("College.EDU, example.ac.in ", ("college.edu", "example.ac.in")),
    ],
)
def test_allowed_email_domains_parses_a_comma_list(raw: str, expected: tuple[str, ...]) -> None:
    assert _settings(allowed_email_domains=raw).allowed_email_domains == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ()),
        ("college.edu", ("college.edu",)),
        ("College.EDU, example.ac.in ", ("college.edu", "example.ac.in")),
    ],
)
def test_allowed_email_domains_parses_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: tuple[str, ...]
) -> None:
    """Regression: pydantic-settings JSON-decodes complex types from the
    environment, which rejected both "" and "a,b" before NoDecode was applied.

    Passing the value through the constructor does not exercise that path, so
    this test goes through the environment specifically.
    """
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/d")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.setenv("UNSUBSCRIBE_SECRET", "y" * 32)
    monkeypatch.setenv("ALLOWED_EMAIL_DOMAINS", raw)

    assert Settings().allowed_email_domains == expected
