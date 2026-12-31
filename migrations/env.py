"""Alembic environment.

Migrations run synchronously through psycopg3 using the same DSN the async
application uses; psycopg3 serves both. Running them synchronously keeps this
file free of event-loop plumbing, and migrations are an explicit deploy step
rather than something the API does at startup.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from api.config import Settings
from api.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    """The same DSN the application uses.

    Read through Settings rather than straight from the environment, so the
    assembly from POSTGRES_* components and the percent-encoding of the password
    happen in exactly one place. Reading DATABASE_URL directly here was how the
    migration step could disagree with the running application.
    """
    settings = Settings()
    url = settings.database_url.strip()
    if not url:
        raise RuntimeError(
            "No database connection string. Set POSTGRES_PASSWORD (the DSN is "
            "assembled from POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB, "
            "POSTGRES_HOST and POSTGRES_PORT), or set DATABASE_URL explicitly to "
            "point at an external database."
        )
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
