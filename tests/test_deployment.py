"""Production deployment guarantees.

Validates Requirements 26.1-26.10.

These assert the shape of the production configuration, so a careless edit to
the compose files or the nginx config fails the build rather than the VM.
"""

import re
from pathlib import Path

import pytest

from api.config import ConfigError, Settings, validate_runtime_config

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_COMPOSE = (REPO_ROOT / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
PROD_COMPOSE = (REPO_ROOT / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
CADDYFILE = (REPO_ROOT / "infra" / "Caddyfile").read_text(encoding="utf-8")
NGINX_CONF = (REPO_ROOT / "infra" / "nginx.conf").read_text(encoding="utf-8")
DOCKERFILE_WEB = (REPO_ROOT / "infra" / "Dockerfile.web").read_text(encoding="utf-8")
DOCKERFILE_CADDY = (REPO_ROOT / "infra" / "Dockerfile.caddy").read_text(encoding="utf-8")
DEPLOY_SH = (REPO_ROOT / "infra" / "deploy.sh").read_text(encoding="utf-8")
BACKUP_SH = (REPO_ROOT / "infra" / "backup.sh").read_text(encoding="utf-8")
MAKEFILE = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")


def service_block(compose: str, name: str) -> str:
    """The YAML block for one service, up to the next top-level service key.

    Splitting on a fixed indent does not work: a two-space split also matches
    the four-space lines inside the block.
    """
    match = re.search(
        rf"^  {re.escape(name)}:\n(.*?)(?=^  \S|\Z)",
        compose,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match is not None, f"no service named {name!r} in the compose file"
    return match.group(1)


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgresql+psycopg://u:p@localhost:5432/d",
        "jwt_secret": "x" * 32,
        "unsubscribe_secret": "y" * 32,
    }
    return Settings(**{**base, **overrides})  # type: ignore[arg-type]


# --- Nothing but the TLS terminator is publicly reachable -------------------


def test_the_database_port_is_bound_to_loopback() -> None:
    """Requirement 26.3: a world-reachable Postgres is the classic VM mistake."""
    assert '"127.0.0.1:5432:5432"' in BASE_COMPOSE
    assert '"5432:5432"' not in BASE_COMPOSE


def test_the_web_port_is_bound_to_loopback() -> None:
    assert '"127.0.0.1:8080:80"' in BASE_COMPOSE
    assert '"8080:80"' not in BASE_COMPOSE


def test_the_api_port_is_never_published() -> None:
    api_block = service_block(BASE_COMPOSE, "api")
    assert "ports:" not in api_block, "the API must be reachable only through nginx"
    assert "expose:" in api_block


def test_only_caddy_publishes_public_ports() -> None:
    """Requirement 26.2."""
    published = re.findall(r'^\s+- "(\d+):(\d+)"', PROD_COMPOSE, flags=re.MULTILINE)
    assert sorted(published) == [("443", "443"), ("80", "80")]

    caddy_block = service_block(PROD_COMPOSE, "caddy")
    assert '"80:80"' in caddy_block
    assert '"443:443"' in caddy_block


# --- Caddy ------------------------------------------------------------------


def test_caddy_proxies_to_nginx_not_the_api() -> None:
    """nginx keeps its tested job; Caddy only terminates TLS."""
    assert "reverse_proxy web:80" in CADDYFILE
    assert "api:8000" not in CADDYFILE


def test_caddy_reads_its_domain_and_email_from_the_environment() -> None:
    assert "{$SITE_DOMAIN}" in CADDYFILE
    assert "{$ACME_EMAIL}" in CADDYFILE
    # No hostname or address may be committed.
    assert "duckdns.org" not in CADDYFILE


def test_caddy_sets_transport_security_headers() -> None:
    assert "Strict-Transport-Security" in CADDYFILE
    assert "Content-Security-Policy" in CADDYFILE
    assert "X-Frame-Options" in CADDYFILE


def test_caddy_serves_a_plaintext_health_route_outside_the_https_redirect() -> None:
    """The fourth healthcheck aimed at the wrong target.

    The probe asked for http://127.0.0.1:80/, Caddy answered with its automatic
    HTTP->HTTPS redirect, and wget followed the 308 back into Caddy over TLS
    with no usable SNI. The handshake failed, the probe recorded a failure, and
    FailingStreak reached 300 against a container that was serving the site
    perfectly. The probe was grading the redirect chain, not liveness.
    """
    # A site block bound to the HTTP port for any Host, so the probe may
    # address the container as 127.0.0.1 rather than as the public domain.
    assert "http://:80 {" in CADDYFILE
    assert "handle /healthz {" in CADDYFILE
    assert 'respond "ok" 200' in CADDYFILE

    # The health route must come before the catch-all redirect, or it would be
    # shadowed by it and the bug would be back.
    assert CADDYFILE.index("handle /healthz") < CADDYFILE.index("redir https://")


def test_the_health_route_is_cheap_and_unauthenticated() -> None:
    """A liveness probe must not dial an upstream, touch disk, or need a secret."""
    health_block = CADDYFILE[CADDYFILE.index("http://:80 {") : CADDYFILE.index("{$SITE_DOMAIN} {")]
    for forbidden in ("reverse_proxy", "basic_auth", "file_server", "root "):
        assert forbidden not in health_block, f"the health route must not use {forbidden!r}"


def test_the_health_route_is_kept_out_of_the_access_log() -> None:
    """2,880 probe entries a day would bury real traffic."""
    health_block = CADDYFILE[CADDYFILE.index("http://:80 {") : CADDYFILE.index("{$SITE_DOMAIN} {")]
    assert "output discard" in health_block


def test_caddy_is_built_so_the_probe_has_a_wget_that_can_refuse_redirects() -> None:
    """BusyBox wget has no --max-redirect at all.

    Given the flag it exits 1 with "unrecognized option", which is
    indistinguishable from a failing probe. Writing the flag against the stock
    caddy:2.8-alpine image would have replaced a wrong probe with a broken one.
    """
    assert "FROM caddy:2.8-alpine" in DOCKERFILE_CADDY
    assert "apk add --no-cache wget" in DOCKERFILE_CADDY
    # The build fails rather than the deploy if the option ever disappears.
    assert "wget --max-redirect=0 --help" in DOCKERFILE_CADDY

    caddy_block = service_block(PROD_COMPOSE, "caddy")
    assert "dockerfile: infra/Dockerfile.caddy" in caddy_block
    assert "image: caddy:2.8-alpine" not in caddy_block


def test_the_web_image_also_carries_gnu_wget() -> None:
    """Its healthcheck carries the same flag, so it needs the same wget."""
    assert "apk add --no-cache wget" in DOCKERFILE_WEB


def test_the_compose_file_requires_the_domain_to_be_set() -> None:
    """A blank SITE_DOMAIN would make Caddy serve on a null hostname."""
    assert "SITE_DOMAIN:?" in PROD_COMPOSE
    assert "ACME_EMAIL:?" in PROD_COMPOSE


# --- The three fixed defects --------------------------------------------------


def test_nginx_resolves_the_api_at_request_time() -> None:
    """Requirement 26.4.

    With a literal upstream, nginx caches the api container's address for the
    life of the process, so recreating api 502s until nginx restarts too.
    """
    assert "resolver 127.0.0.11" in NGINX_CONF
    assert "set $api_upstream" in NGINX_CONF
    # The variable form does not append the location URI, so it must be explicit.
    assert "proxy_pass $api_upstream$request_uri;" in NGINX_CONF
    assert "proxy_pass http://api:8000;" not in NGINX_CONF


def test_the_web_healthcheck_probes_the_ipv4_loopback() -> None:
    """`localhost` resolved to ::1 while nginx listened only on 0.0.0.0."""
    assert "http://127.0.0.1:80/" in DOCKERFILE_WEB
    assert "http://localhost/" not in DOCKERFILE_WEB
    assert "--start-period" in DOCKERFILE_WEB


def test_the_python_services_share_one_image_tag() -> None:
    """A partial rebuild must not be able to leave migrate on a stale image."""
    tags = re.findall(r"^\s+image: (campus-deadline-reminder-app)$", BASE_COMPOSE, re.MULTILINE)
    assert len(tags) == 3, "api, worker and migrate must all name the same image"

    for service in ("migrate", "api", "worker"):
        assert "campus-deadline-reminder-app" in service_block(BASE_COMPOSE, service), service


def test_every_compose_invocation_sets_the_project_directory() -> None:
    """Requirement 26.9, and the Bug 1 fix.

    Compose takes its project directory from the parent of the first -f file, so
    `-f infra/docker-compose.yml` makes it look for infra/.env when resolving
    ${VAR} and reports the required variables as missing. The flags are now
    load-bearing twice over, because the build contexts are project-relative
    too.
    """
    for name, source in (
        ("deploy.sh", DEPLOY_SH),
        ("backup.sh", BACKUP_SH),
        ("Makefile", MAKEFILE),
    ):
        assert "--project-directory" in source, f"{name} must set --project-directory"
        assert "--env-file" in source, f"{name} must set --env-file"

    # No invocation may start with a bare `-f`, which is the broken form.
    for name, source in (("deploy.sh", DEPLOY_SH), ("backup.sh", BACKUP_SH)):
        assert "docker compose -f" not in source, f"{name} has an unflagged invocation"


def test_the_build_contexts_are_project_relative() -> None:
    """`context: ..` resolved above the repository once the flag was added."""
    assert "context: .." not in BASE_COMPOSE
    assert "context: .." not in PROD_COMPOSE
    assert "context: ." in BASE_COMPOSE
    # env_file follows the same rule, for the same reason.
    assert "env_file: ../.env" not in BASE_COMPOSE
    assert "env_file: .env" in BASE_COMPOSE


def test_the_deploy_script_checks_credentials_before_migrating() -> None:
    """A password mismatch must be diagnosed, not shown as a stack trace."""
    preflight = DEPLOY_SH.index("Checking the database credentials")
    migrations = DEPLOY_SH.index("--exit-code-from migrate")
    assert preflight < migrations

    # The diagnosis has to name the cause and both recovery paths.
    assert "POSTGRES_PASSWORD only when it creates an empty" in DEPLOY_SH
    assert "ALTER USER" in DEPLOY_SH
    assert "down -v" in DEPLOY_SH
    assert "THIS DELETES THE DATABASE" in DEPLOY_SH


def test_the_load_harness_refuses_production() -> None:
    """It truncates every table before seeding."""
    harness = (REPO_ROOT / "scripts" / "loadtest.py").read_text(encoding="utf-8")
    assert "is_production" in harness
    assert "refusing to run against ENVIRONMENT=production" in harness


def test_the_deploy_script_recreates_the_migrate_container() -> None:
    """A completed container makes Compose treat the dependency as unmet."""
    assert "rm -sf migrate" in DEPLOY_SH
    assert "--exit-code-from migrate" in DEPLOY_SH


# --- Deployment order and operations ---------------------------------------------


def test_the_deploy_script_runs_pull_build_migrate_restart_in_order() -> None:
    """Requirement 26.9."""
    order = [
        DEPLOY_SH.index("git pull"),
        DEPLOY_SH.index('"${COMPOSE[@]}" build'),
        DEPLOY_SH.index("--exit-code-from migrate"),
        DEPLOY_SH.index("up -d --remove-orphans"),
    ]
    assert order == sorted(order), "the deploy steps are out of order"


def test_the_deploy_script_refuses_to_run_without_secrets() -> None:
    for key in ("JWT_SECRET", "UNSUBSCRIBE_SECRET", "BREVO_API_KEY", "SITE_DOMAIN"):
        assert key in DEPLOY_SH


def test_migrations_never_run_from_application_startup() -> None:
    """Requirement 26.8."""
    main = (REPO_ROOT / "api" / "main.py").read_text(encoding="utf-8")
    loop = (REPO_ROOT / "worker" / "loop.py").read_text(encoding="utf-8")
    for source in (main, loop):
        assert "alembic" not in source.lower()
        assert "create_all" not in source


def test_the_backup_script_dumps_and_prunes() -> None:
    """Requirement 26.10."""
    assert "pg_dump" in BACKUP_SH
    assert "--clean --if-exists" in BACKUP_SH
    assert "-mtime" in BACKUP_SH
    # An empty dump is worse than none, because it looks like a backup.
    assert "the dump is empty" in BACKUP_SH


def test_the_makefile_exposes_the_operational_targets() -> None:
    for target in ("deploy:", "seed-admin:", "backup:", "restore:", "prod-logs:", "arm64-check:"):
        assert target in MAKEFILE


def test_production_runs_a_single_worker_replica() -> None:
    """Requirement 26.7."""
    worker_block = service_block(PROD_COMPOSE, "worker")
    assert "replicas: 1" in worker_block

    base_worker = service_block(BASE_COMPOSE, "worker")
    assert "replicas: 3" in base_worker, "the base file keeps the load-test topology"


def test_postgres_is_tuned_for_a_one_gibibyte_box() -> None:
    """Azure B2ts_v2 has 1 GiB shared by five containers, not a dedicated DB host."""
    for setting in (
        "shared_buffers=128MB",
        "effective_cache_size=256MB",
        "work_mem=4MB",
        "maintenance_work_mem=32MB",
        "max_connections=20",
    ):
        assert setting in PROD_COMPOSE, setting


def test_every_production_service_has_a_memory_limit() -> None:
    """One container must not be able to OOM the box and take sshd with it."""
    for service in ("postgres", "api", "worker", "web", "caddy"):
        block = service_block(PROD_COMPOSE, service)
        assert "memory:" in block, f"{service} has no memory limit"


def test_the_memory_limits_fit_in_one_gibibyte() -> None:
    limits = [int(value) for value in re.findall(r"memory: (\d+)M\b", PROD_COMPOSE)]
    assert len(limits) == 5, f"expected five limits, found {limits}"
    # Leave room for the kernel, sshd and the Docker daemon itself.
    assert sum(limits) <= 800, f"limits total {sum(limits)}M, too close to 1024M"


# --- Production startup checks -------------------------------------------------


def test_production_refuses_the_fake_mailer() -> None:
    """Requirement 26.5: a fake mailer in production looks like a working system
    that delivers nothing."""
    settings = _settings(
        environment="production",
        mailer_backend="fake",
        cookie_secure=True,
        app_base_url="https://example.test",
    )
    with pytest.raises(ConfigError, match="MAILER_BACKEND=fake"):
        validate_runtime_config(settings)


def test_production_requires_a_secure_cookie() -> None:
    """Requirement 26.6."""
    settings = _settings(
        environment="production",
        mailer_backend="brevo",
        brevo_api_key="key",
        cookie_secure=False,
        app_base_url="https://example.test",
    )
    with pytest.raises(ConfigError, match="COOKIE_SECURE"):
        validate_runtime_config(settings)


def test_production_requires_an_https_base_url() -> None:
    """Links in email are built from it, so a plain-http value ships bad links."""
    settings = _settings(
        environment="production",
        mailer_backend="brevo",
        brevo_api_key="key",
        cookie_secure=True,
        app_base_url="http://example.test",
    )
    with pytest.raises(ConfigError, match="https APP_BASE_URL"):
        validate_runtime_config(settings)


def test_a_correct_production_configuration_starts() -> None:
    settings = _settings(
        environment="production",
        mailer_backend="brevo",
        brevo_api_key="key",
        mail_from_email="noreply@example.test",
        cookie_secure=True,
        app_base_url="https://example.test",
    )
    validate_runtime_config(settings)


def test_development_still_accepts_the_fake_mailer() -> None:
    validate_runtime_config(_settings(mailer_backend="fake", cookie_secure=False))


def test_production_is_set_on_every_python_service() -> None:
    for service in ("migrate", "api", "worker"):
        assert "ENVIRONMENT: production" in service_block(PROD_COMPOSE, service), service


# --- ARM64 ---------------------------------------------------------------------


def test_the_arm64_wheel_checker_exists_and_is_wired_up() -> None:
    """Requirement 26.1."""
    checker = REPO_ROOT / "scripts" / "check_arm64_wheels.py"
    assert checker.is_file()
    assert "aarch64-manylinux_2_28" in checker.read_text(encoding="utf-8")
    assert "arm64-check" in MAKEFILE

    workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "linux/arm64" in workflow
    assert "check_arm64_wheels" in workflow


@pytest.mark.parametrize(
    "image",
    ["python:3.12-slim", "node:22-slim", "nginx:1.27-alpine", "postgres:16", "caddy:2.8-alpine"],
)
def test_every_base_image_is_one_with_arm64_support(image: str) -> None:
    """Documented rather than queried: all five publish linux/arm64 manifests."""
    sources = BASE_COMPOSE + PROD_COMPOSE
    sources += (REPO_ROOT / "infra" / "Dockerfile.api").read_text(encoding="utf-8")
    sources += DOCKERFILE_WEB
    # caddy:2.8-alpine moved out of the compose file and into a Dockerfile when
    # the image started being built to add GNU wget.
    sources += DOCKERFILE_CADDY
    assert image in sources
