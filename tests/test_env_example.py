"""`.env.example` must be a usable configuration on its own.

Validates Requirements 20.2 and 26.12.

Every value in `.env.example` is empty by design, so no credential is ever
committed. That makes it the weakest possible input, and it is exactly what CI
copies to `.env` before starting the stack.

A setting that cannot survive an empty string therefore breaks a fresh clone and
the CI stack job at once. That already happened: `ENVIRONMENT` was added as a
`Literal["development", "production"]` with a correct default, but it was not in
the blank-to-default list, so `ENVIRONMENT=` reached the validator as `""` and
every Python service exited at startup with a ValidationError.

These tests are the generalised guard, so the next required field cannot repeat
it.
"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from api.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = REPO_ROOT / ".env.example"


def declared_variables() -> dict[str, str]:
    """Every `KEY=value` line in .env.example, comments excluded."""
    variables: dict[str, str] = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        variables[key.strip()] = value.strip()
    return variables


def test_settings_construct_from_env_example_with_no_overrides() -> None:
    """The headline guard: a fresh clone must boot.

    `_env_file` is passed explicitly because the test suite otherwise disables
    dotenv loading, which is what let this bug through locally.
    """
    settings = Settings(_env_file=str(ENV_EXAMPLE))  # type: ignore[call-arg]

    # And it lands on the documented defaults rather than anything surprising.
    assert settings.environment == "development"
    assert settings.mailer_backend == "fake"
    assert settings.claim_batch_size == 10
    assert settings.lease_seconds == 300
    assert settings.bcrypt_cost == 12
    assert settings.allowed_email_domains == ()


def test_the_empty_configuration_is_not_production() -> None:
    """Production must be opted into, never inferred."""
    settings = Settings(_env_file=str(ENV_EXAMPLE))  # type: ignore[call-arg]
    assert settings.is_production is False


@pytest.mark.parametrize("field_name", sorted(Settings.model_fields))
def test_every_setting_accepts_an_empty_string(field_name: str) -> None:
    """Each field individually survives `KEY=` in the environment.

    Parametrised per field so a failure names the offending setting instead of
    reporting that "the configuration broke".
    """
    try:
        Settings(**{field_name: ""})  # type: ignore[arg-type]
    except ValidationError as error:
        pytest.fail(
            f"{field_name.upper()}= is rejected, so .env.example cannot satisfy it. "
            f"Add {field_name!r} to _BLANK_DEFAULTS in api/config.py so a blank "
            f"value falls back to the documented default.\n{error}"
        )


def test_every_setting_appears_in_env_example() -> None:
    """A variable the operator cannot discover may as well not be configurable.

    Presence anywhere in the file counts, including a comment: `DATABASE_URL` is
    documented as an optional override but deliberately not declared, because
    declaring it invites maintaining a password in two places.
    """
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    missing = [name.upper() for name in Settings.model_fields if name.upper() not in text]
    assert missing == [], f"not mentioned in .env.example: {missing}"


def test_no_dotenv_file_is_tracked_by_git() -> None:
    """A committed .env leaks every secret at once.

    `.env` was already ignored, but a nested copy was not: an `infra/.env`
    created to work around the Compose project-directory problem would have been
    committable and holds exactly the same secrets.
    """
    import subprocess

    result = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip("not a git checkout")

    tracked = [
        path
        for path in result.stdout.splitlines()
        if Path(path).name == ".env" or Path(path).name.startswith(".env.")
    ]
    allowed = {".env.example"}
    offenders = [path for path in tracked if Path(path).name not in allowed]
    assert offenders == [], f"these must never be committed: {offenders}"


def test_gitignore_covers_nested_dotenv_files() -> None:
    ignored = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "**/.env" in ignored
    assert "!.env.example" in ignored


def test_every_value_in_env_example_is_empty() -> None:
    """Requirement 20.1: no credential, and no accidental default, is committed."""
    assigned = {key: value for key, value in declared_variables().items() if value}
    assert assigned == {}, f".env.example must have empty values: {assigned}"


def test_the_deployment_variables_are_documented_there() -> None:
    declared = declared_variables()
    for key in ("ENVIRONMENT", "SITE_DOMAIN", "ACME_EMAIL"):
        assert key in declared, f"{key} is missing from .env.example"
