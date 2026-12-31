"""Application configuration.

Every secret and tunable is read from the environment. Nothing here has a
credential baked in, and `.env.example` lists each variable with an empty value.

Empty strings are treated as "unset" so that a committed `.env` skeleton with
blank values falls back to the documented defaults rather than failing to parse.
"""

from functools import lru_cache
from typing import Annotated, Any, Literal
from urllib.parse import quote

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class ConfigError(RuntimeError):
    """Raised when configuration is internally inconsistent."""


#: Fields whose documented default applies when the environment supplies "".
_BLANK_DEFAULTS = (
    "session_ttl_seconds",
    "bcrypt_cost",
    "cookie_secure",
    "claim_batch_size",
    "poll_interval_seconds",
    "lease_seconds",
    "mailer_timeout_seconds",
    "mailer_backend",
    "fake_mailer_failure_rate",
    "fake_mailer_delay_seconds",
    "app_base_url",
    "mail_from_name",
    # Without this, `ENVIRONMENT=` in a committed .env skeleton reaches the
    # Literal validator as "" and the application cannot boot at all.
    "environment",
    # Same reasoning for the DSN components. A blank POSTGRES_PORT fails to
    # parse as an integer, and a blank POSTGRES_HOST would assemble a DSN
    # reading `@:5432/campus`, which fails much further from the cause.
    # POSTGRES_PASSWORD is excluded on purpose: blank there means "not set",
    # which is a meaningful state the assembly checks for.
    "postgres_user",
    "postgres_db",
    "postgres_host",
    "postgres_port",
)


class Settings(BaseSettings):
    """Settings read from the process environment and an optional `.env` file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Database -------------------------------------------------------
    #
    # POSTGRES_PASSWORD is the single source of truth. `database_url` is
    # assembled from the components below when it is not given explicitly, so a
    # password cannot be maintained in two places and diverge.
    #
    # It stays overridable for anyone pointing at an external database: set
    # DATABASE_URL and the components are ignored.
    database_url: str = ""
    postgres_user: str = "campus"
    postgres_password: str = ""
    postgres_db: str = "campus"
    #: The service name inside the compose network; `localhost` from the host.
    postgres_host: str = "postgres"
    postgres_port: int = 5432

    # --- Security -------------------------------------------------------
    jwt_secret: str = ""
    unsubscribe_secret: str = ""
    #: Drives both the JWT `exp` and the cookie `Max-Age`, so they cannot drift.
    session_ttl_seconds: int = Field(default=604_800, ge=60)
    bcrypt_cost: int = Field(default=12, ge=4, le=16)
    #: Set false only for plain-HTTP local development.
    cookie_secure: bool = True

    # --- Signup policy --------------------------------------------------
    #: Comma-separated in the environment; empty means any valid address.
    #: NoDecode stops pydantic-settings JSON-decoding the raw value, which would
    #: reject both "" and "a,b" before the validator below ever sees them.
    allowed_email_domains: Annotated[tuple[str, ...], NoDecode] = ()

    # --- Worker tunables ------------------------------------------------
    claim_batch_size: int = Field(default=10, ge=1)
    poll_interval_seconds: float = Field(default=5.0, gt=0)
    lease_seconds: int = Field(default=300, ge=1)
    mailer_timeout_seconds: float = Field(default=10.0, gt=0)

    # --- Mail -----------------------------------------------------------
    mailer_backend: Literal["brevo", "fake"] = "fake"
    brevo_api_key: str = ""
    mail_from_email: str = ""
    mail_from_name: str = "Campus Deadlines"
    fake_mailer_failure_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    #: Artificial per-send delay for the fake mailer. Used by the crash-recovery
    #: and lease-safety tests to hold a send open; always 0 in normal operation.
    fake_mailer_delay_seconds: float = Field(default=0.0, ge=0.0)

    # --- Links ----------------------------------------------------------
    #: Public origin used to build verification and unsubscribe links.
    app_base_url: str = "http://localhost:8080"

    # --- Deployment -------------------------------------------------------
    #: "development" or "production". Production tightens the startup checks.
    #:
    #: Development is the default because a fresh clone must boot. Production is
    #: opted into explicitly; nothing infers it from the presence of a domain or
    #: a certificate, because guessing wrong in either direction is worse than
    #: being told.
    environment: Literal["development", "production"] = "development"

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @field_validator(*_BLANK_DEFAULTS, mode="before")
    @classmethod
    def _blank_means_default(cls, value: Any, info: Any) -> Any:
        """Treat an empty environment variable as absent."""
        if isinstance(value, str) and not value.strip():
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("allowed_email_domains", mode="before")
    @classmethod
    def _split_domains(cls, value: Any) -> Any:
        if isinstance(value, str):
            return tuple(part.strip().lower() for part in value.split(",") if part.strip())
        return value

    @model_validator(mode="after")
    def _assemble_database_url(self) -> "Settings":
        """Build the DSN from its parts unless one was given explicitly.

        The user and password are percent-encoded. A password containing `@`,
        `/`, `:` or `#` would otherwise silently corrupt the DSN - the parser
        would read everything after the first `@` as the host - and the failure
        surfaces as an authentication error against a host that does not exist,
        which is a thoroughly misleading place to start debugging.

        Compose cannot percent-encode, so the assembly happens here rather than
        in docker-compose.yml; the compose file passes the components.
        """
        if self.database_url.strip() or not self.postgres_password:
            return self

        user = quote(self.postgres_user, safe="")
        password = quote(self.postgres_password, safe="")
        self.database_url = (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )
        return self

    @property
    def lease_is_safe(self) -> bool:
        """A lease shorter than three mailer timeouts can expire mid-send."""
        return self.lease_seconds >= 3 * self.mailer_timeout_seconds


def validate_worker_config(settings: Settings) -> None:
    """Fail fast on configuration that manufactures duplicate deliveries.

    A lease that expires while a send is still in flight lets a second worker
    claim the same reminder, which is exactly the duplicate this design works to
    avoid. Three times the mailer timeout leaves room for the retry inside a
    single attempt plus commit.
    """
    if not settings.lease_is_safe:
        raise ConfigError(
            f"LEASE_SECONDS ({settings.lease_seconds}) must be at least 3x "
            f"MAILER_TIMEOUT_SECONDS ({settings.mailer_timeout_seconds}); "
            f"a lease shorter than a send can expire mid-flight and duplicate delivery. "
            f"Raise LEASE_SECONDS to {int(3 * settings.mailer_timeout_seconds)} or more."
        )


def validate_runtime_config(settings: Settings) -> None:
    """Fail fast on missing secrets. Applies to the API and the worker alike."""
    missing = [
        name
        for name, value in (
            ("DATABASE_URL", settings.database_url),
            ("JWT_SECRET", settings.jwt_secret),
            ("UNSUBSCRIBE_SECRET", settings.unsubscribe_secret),
        )
        if not value.strip()
    ]
    if missing:
        hint = "Copy .env.example to .env and fill them in."
        if "DATABASE_URL" in missing:
            hint = (
                "DATABASE_URL is assembled from POSTGRES_USER, POSTGRES_PASSWORD, "
                "POSTGRES_DB, POSTGRES_HOST and POSTGRES_PORT, so setting "
                "POSTGRES_PASSWORD in .env is usually all that is needed. Set "
                "DATABASE_URL directly only to point at an external database."
            )
        raise ConfigError(f"Missing required environment variables: {', '.join(missing)}. {hint}")
    if settings.mailer_backend == "brevo" and not settings.brevo_api_key.strip():
        raise ConfigError(
            "MAILER_BACKEND=brevo requires BREVO_API_KEY. Set it, or use "
            "MAILER_BACKEND=fake for local development and tests."
        )

    if settings.is_production:
        # The fake mailer silently discards everything. In production that
        # looks exactly like a working system that delivers nothing, which is
        # the worst possible failure for a reminder service.
        if settings.mailer_backend == "fake":
            raise ConfigError(
                "ENVIRONMENT=production refuses MAILER_BACKEND=fake: the fake "
                "mailer discards every message. Set MAILER_BACKEND=brevo and "
                "BREVO_API_KEY."
            )
        if not settings.cookie_secure:
            raise ConfigError(
                "ENVIRONMENT=production requires COOKIE_SECURE=true. TLS is "
                "terminated by Caddy, so the session cookie must be Secure."
            )
        if settings.app_base_url.startswith("http://"):
            raise ConfigError(
                f"ENVIRONMENT=production requires an https APP_BASE_URL; got "
                f"{settings.app_base_url!r}. Verification and unsubscribe links "
                f"are built from it."
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton."""
    return Settings()
