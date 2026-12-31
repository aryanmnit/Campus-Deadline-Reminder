#!/usr/bin/env bash
#
# Deploy the production stack: pull, build, migrate, restart - in that order.
#
#   ./infra/deploy.sh
#
# Run from the repository root on the VM. Safe to re-run; it is the only way
# the stack should be updated, because the order matters: migrations must land
# before the new API and worker start, and the worker must not be running old
# code against a new schema.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

# --project-directory and --env-file are not optional.
#
# Compose sets its project directory to the parent of the *first* -f file, so
# with `-f infra/docker-compose.yml` it looks for infra/.env when resolving
# ${VAR} interpolation and reports "required variable SITE_DOMAIN is missing a
# value" even though .env sits in the repository root. `env_file:` entries
# resolve relative to the compose file and work either way, which is why local
# development never hit this and the first real deploy did.
COMPOSE=(
    docker compose
    --project-directory "$REPO_ROOT"
    --env-file "$REPO_ROOT/.env"
    -f "$REPO_ROOT/infra/docker-compose.yml"
    -f "$REPO_ROOT/infra/docker-compose.prod.yml"
)

say() { printf '\n==> %s\n' "$1"; }

if [[ ! -f .env ]]; then
    echo "error: .env is missing. Copy .env.example and fill it in." >&2
    exit 1
fi

# Fail before touching anything if a required secret is blank. DATABASE_URL is
# absent on purpose: it is assembled from POSTGRES_PASSWORD and the other
# components, so requiring it here would reintroduce the second source of truth.
missing=()
for key in POSTGRES_PASSWORD JWT_SECRET UNSUBSCRIBE_SECRET BREVO_API_KEY \
           MAIL_FROM_EMAIL APP_BASE_URL SITE_DOMAIN ACME_EMAIL; do
    value="$(grep -E "^${key}=" .env | cut -d= -f2- || true)"
    [[ -z "${value}" ]] && missing+=("${key}")
done
if (( ${#missing[@]} > 0 )); then
    echo "error: these must be set in .env before deploying: ${missing[*]}" >&2
    exit 1
fi

say "1/6 Pulling the latest commit"
git pull --ff-only

say "2/6 Building images for $(uname -m)"
"${COMPOSE[@]}" build

say "3/6 Starting the database"
"${COMPOSE[@]}" up -d postgres
# Compose's own healthcheck gates the dependents, but wait here too so a
# failure is reported by this script rather than as a confusing dependency error.
for _ in $(seq 1 40); do
    if "${COMPOSE[@]}" exec -T postgres pg_isready -U "${POSTGRES_USER:-campus}" >/dev/null 2>&1; then
        break
    fi
    sleep 2
done

say "4/6 Checking the database credentials"
# One connection, before migrations, so a password mismatch is diagnosed in four
# lines instead of a ninety-line SQLAlchemy traceback.
db_user="$(grep -E '^POSTGRES_USER=' .env | cut -d= -f2-)"; db_user="${db_user:-campus}"
db_name="$(grep -E '^POSTGRES_DB=' .env | cut -d= -f2-)";  db_name="${db_name:-campus}"
db_password="$(grep -E '^POSTGRES_PASSWORD=' .env | cut -d= -f2-)"

if ! "${COMPOSE[@]}" exec -T -e PGPASSWORD="${db_password}" postgres \
        psql --username="${db_user}" --dbname="${db_name}" -c 'SELECT 1' >/dev/null 2>&1; then
    cat >&2 <<EOF

error: cannot authenticate to PostgreSQL as "${db_user}".

  Almost always this means the data volume was initialised with a different
  password. Postgres reads POSTGRES_PASSWORD only when it creates an empty
  data directory; on every later start the password already stored in the
  volume wins, and changing .env has no effect on it.

  Two ways out.

  1. Keep the data and reset the password in place:

       ${COMPOSE[*]} exec postgres \\
         psql --username=${db_user} --dbname=${db_name} \\
         -c "ALTER USER ${db_user} WITH PASSWORD '<the value in .env>';"

  2. Discard the data and reinitialise from .env. THIS DELETES THE DATABASE;
     take a dump first if there is anything in it:

       ${COMPOSE[*]} down -v
       make deploy

EOF
    exit 1
fi
echo "authenticated as ${db_user} against ${db_name}"

say "5/6 Applying migrations"
# Recreated every deploy: a completed container from a previous run makes
# Compose treat the `service_completed_successfully` condition as unmet, and a
# stale image is how migration 0002 once went missing.
"${COMPOSE[@]}" rm -sf migrate >/dev/null 2>&1 || true
"${COMPOSE[@]}" up --exit-code-from migrate migrate

say "6/6 Restarting the application"
"${COMPOSE[@]}" up -d --remove-orphans

say "Status"
"${COMPOSE[@]}" ps

say "Waiting for the public origin to answer"
domain="$(grep -E '^SITE_DOMAIN=' .env | cut -d= -f2-)"
for attempt in $(seq 1 30); do
    if curl -fsS "https://${domain}/api/health" >/dev/null 2>&1; then
        echo "https://${domain}/api/health is answering"
        exit 0
    fi
    sleep 3
done

echo "warning: https://${domain}/api/health did not answer in 90s." >&2
echo "On a first deploy this is usually certificate issuance; check:" >&2
echo "  ${COMPOSE[*]} logs caddy --tail 50" >&2
exit 1
