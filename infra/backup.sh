#!/usr/bin/env bash
#
# Nightly database dump to local disk.
#
#   ./infra/backup.sh            # write backups/campus-YYYY-MM-DD-HHMM.sql.gz
#
# Install as a cron job (see the README):
#   0 3 * * * cd /home/ubuntu/campus-deadline-reminder && ./infra/backup.sh >> backups/backup.log 2>&1
#
# Local disk only. A single-VM free tier has nowhere else to put it, so this
# protects against a bad migration or a mistaken DELETE, not against losing the
# VM. Copy a dump off the box periodically if the data starts to matter.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

# See deploy.sh: without --project-directory, Compose looks for infra/.env when
# resolving ${VAR} interpolation and the required variables appear to be missing.
COMPOSE=(
    docker compose
    --project-directory "$REPO_ROOT"
    --env-file "$REPO_ROOT/.env"
    -f "$REPO_ROOT/infra/docker-compose.yml"
    -f "$REPO_ROOT/infra/docker-compose.prod.yml"
)
BACKUP_DIR="backups"
RETAIN_DAYS=14

mkdir -p "${BACKUP_DIR}"

stamp="$(date -u +%Y-%m-%d-%H%M)"
target="${BACKUP_DIR}/campus-${stamp}.sql.gz"

db_user="$(grep -E '^POSTGRES_USER=' .env | cut -d= -f2-)"
db_name="$(grep -E '^POSTGRES_DB=' .env | cut -d= -f2-)"
db_user="${db_user:-campus}"
db_name="${db_name:-campus}"

echo "$(date -u +%FT%TZ) dumping ${db_name} to ${target}"

# --clean --if-exists so the dump can be restored over an existing database.
"${COMPOSE[@]}" exec -T postgres \
    pg_dump --username="${db_user}" --dbname="${db_name}" --clean --if-exists \
    | gzip -9 > "${target}"

size="$(du -h "${target}" | cut -f1)"
echo "$(date -u +%FT%TZ) wrote ${target} (${size})"

# A zero-length dump is worse than none, because it looks like a backup.
if [[ ! -s "${target}" ]]; then
    echo "error: the dump is empty; removing it" >&2
    rm -f "${target}"
    exit 1
fi

deleted="$(find "${BACKUP_DIR}" -name 'campus-*.sql.gz' -mtime "+${RETAIN_DAYS}" -print -delete | wc -l)"
echo "$(date -u +%FT%TZ) pruned ${deleted} dump(s) older than ${RETAIN_DAYS} days"
