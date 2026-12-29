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

cd "$(dirname "$0")/.."

COMPOSE=(docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml)

say() { printf '\n==> %s\n' "$1"; }

if [[ ! -f .env ]]; then
    echo "error: .env is missing. Copy .env.example and fill it in." >&2
    exit 1
fi

# Fail before touching anything if a required secret is blank.
missing=()
for key in DATABASE_URL JWT_SECRET UNSUBSCRIBE_SECRET BREVO_API_KEY \
           MAIL_FROM_EMAIL APP_BASE_URL SITE_DOMAIN ACME_EMAIL; do
    value="$(grep -E "^${key}=" .env | cut -d= -f2- || true)"
    [[ -z "${value}" ]] && missing+=("${key}")
done
if (( ${#missing[@]} > 0 )); then
    echo "error: these must be set in .env before deploying: ${missing[*]}" >&2
    exit 1
fi

say "1/5 Pulling the latest commit"
git pull --ff-only

say "2/5 Building images for $(uname -m)"
"${COMPOSE[@]}" build

say "3/5 Starting the database"
"${COMPOSE[@]}" up -d postgres
# Compose's own healthcheck gates the dependents, but wait here too so a
# failure is reported by this script rather than as a confusing dependency error.
for _ in $(seq 1 40); do
    if "${COMPOSE[@]}" exec -T postgres pg_isready -U "${POSTGRES_USER:-campus}" >/dev/null 2>&1; then
        break
    fi
    sleep 2
done

say "4/5 Applying migrations"
# Recreated every deploy: a completed container from a previous run makes
# Compose treat the `service_completed_successfully` condition as unmet, and a
# stale image is how migration 0002 once went missing.
"${COMPOSE[@]}" rm -sf migrate >/dev/null 2>&1 || true
"${COMPOSE[@]}" up --exit-code-from migrate migrate

say "5/5 Restarting the application"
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
