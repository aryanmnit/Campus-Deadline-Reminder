"""The database connection string has one source of truth.

Validates Requirement 20.1 and the Bug 2 fix.

`POSTGRES_PASSWORD` and a password embedded in a separately maintained
`DATABASE_URL` were two sources of truth for one secret. They diverged on a real
deploy and produced `password authentication failed for user "campus"` against a
freshly created volume, which reads like a Postgres fault rather than a
configuration one.

The DSN is now assembled from the components, with the password percent-encoded,
and `DATABASE_URL` remains an explicit override for an external database.
"""

from urllib.parse import quote, urlsplit

import pytest

from api.config import Settings


def _settings(**overrides: object) -> Settings:
    return Settings(**overrides)  # type: ignore[arg-type]


def test_the_dsn_is_assembled_from_the_components() -> None:
    settings = _settings(
        postgres_user="campus",
        postgres_password="s3cret",
        postgres_db="campus",
        postgres_host="postgres",
        postgres_port=5432,
    )
    assert settings.database_url == "postgresql+psycopg://campus:s3cret@postgres:5432/campus"


def test_an_explicit_database_url_wins() -> None:
    """Anyone pointing at an external database keeps full control."""
    explicit = "postgresql+psycopg://elsewhere:pw@db.example.test:6432/other"
    settings = _settings(database_url=explicit, postgres_password="ignored")
    assert settings.database_url == explicit


def test_no_dsn_without_a_password() -> None:
    """An empty .env must not produce a half-formed connection string."""
    assert _settings().database_url == ""


@pytest.mark.parametrize(
    "password",
    [
        "p@ssword",
        "pa/ss",
        "pa:ss",
        "pa#ss",
        "pa?ss",
        "pa ss",
        "pa%ss",
        "@/:#?%",
        "ünïcødé",
    ],
)
def test_special_characters_in_the_password_cannot_corrupt_the_dsn(password: str) -> None:
    """A bare `@` would make the parser read the rest as the host.

    The resulting error is an authentication failure against a host that does
    not exist, which sends you looking in entirely the wrong place.
    """
    settings = _settings(postgres_password=password, postgres_host="postgres")

    parsed = urlsplit(settings.database_url)
    assert parsed.hostname == "postgres"
    assert parsed.port == 5432
    assert parsed.path == "/campus"
    # The password survives the round trip intact.
    assert parsed.password is not None
    assert parsed.password == quote(password, safe="")


def test_a_username_with_special_characters_is_encoded_too() -> None:
    settings = _settings(postgres_user="camp us@x", postgres_password="pw")
    parsed = urlsplit(settings.database_url)
    assert parsed.hostname == "postgres"
    assert parsed.username == quote("camp us@x", safe="")


def test_the_host_is_configurable_for_running_outside_compose() -> None:
    settings = _settings(postgres_password="pw", postgres_host="localhost", postgres_port=5433)
    assert "@localhost:5433/" in settings.database_url


def test_the_missing_secret_message_names_postgres_password() -> None:
    """The error has to point at the one variable that needs setting."""
    from api.config import ConfigError, validate_runtime_config

    settings = _settings(jwt_secret="x" * 32, unsubscribe_secret="y" * 32)
    with pytest.raises(ConfigError) as caught:
        validate_runtime_config(settings)

    message = str(caught.value)
    assert "POSTGRES_PASSWORD" in message
    assert "DATABASE_URL" in message


def test_env_example_declares_no_database_url() -> None:
    """Requiring it back would reintroduce the second source of truth."""
    from pathlib import Path

    example = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    assigned = [line for line in example.splitlines() if line.strip().startswith("DATABASE_URL=")]
    assert assigned == [], "DATABASE_URL must not be a declared variable in .env.example"
    # Still documented, as an optional override.
    assert "DATABASE_URL" in example


def test_the_compose_file_passes_components_not_a_dsn() -> None:
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[1] / "infra" / "docker-compose.yml").read_text(
        encoding="utf-8"
    )

    assert "POSTGRES_PASSWORD: ${POSTGRES_PASSWORD" in compose
    assert "DATABASE_URL: ${DATABASE_URL:-}" in compose
    # No literal DSN with an embedded password anywhere.
    assert "postgresql+psycopg://campus:campus@" not in compose


def test_alembic_reads_the_assembled_dsn() -> None:
    """The migration step must not read DATABASE_URL independently."""
    from pathlib import Path

    env_py = (Path(__file__).resolve().parents[1] / "migrations" / "env.py").read_text(
        encoding="utf-8"
    )

    assert "Settings()" in env_py
    assert 'os.environ.get("DATABASE_URL"' not in env_py
