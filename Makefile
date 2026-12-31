# Operational entry points. Run from the repository root.
#
# Local development uses the base compose file; everything prefixed `prod-`
# layers infra/docker-compose.prod.yml on top and is meant for the VM.

SHELL := /bin/bash

# --project-directory and --env-file are required, not cosmetic.
#
# Compose sets its project directory to the parent of the first -f file, so with
# `-f infra/docker-compose.yml` it looks for infra/.env when resolving ${VAR}
# interpolation and reports the required variables as missing, even though .env
# is in the repository root. `env_file:` entries resolve relative to the compose
# file and work either way, which is why local development never hit this.
ROOT  := $(shell pwd)
BASE  := docker compose --project-directory $(ROOT) --env-file $(ROOT)/.env
DEV   := $(BASE) -f $(ROOT)/infra/docker-compose.yml
PROD  := $(DEV) -f $(ROOT)/infra/docker-compose.prod.yml

.PHONY: help
help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# --- Local development ---------------------------------------------------

.PHONY: up
up: ## Start the local stack
	$(DEV) up -d --build

.PHONY: down
down: ## Stop the local stack, keeping the data volume
	$(DEV) down

.PHONY: test
test: ## Run the backend and frontend suites
	uv run ruff check .
	uv run mypy
	TEST_DATABASE_URL=postgresql+psycopg://campus:campus@localhost:5432/campus_test uv run pytest -q
	cd web && npm test

.PHONY: loadtest
loadtest: ## Run the load harness against the TEST database, never production
	uv run python -m scripts.loadtest --reminders 1000 --workers 3

.PHONY: arm64-check
arm64-check: ## Verify every runtime dependency has an ARM64 wheel
	uv run python -m scripts.check_arm64_wheels

# --- Production on the VM --------------------------------------------------

.PHONY: deploy
deploy: ## Pull, build, migrate, restart - the only supported update path
	./infra/deploy.sh

.PHONY: prod-ps
prod-ps: ## Show production container status
	$(PROD) ps

.PHONY: prod-logs
prod-logs: ## Follow production logs (make prod-logs SERVICE=worker)
	$(PROD) logs -f --tail 100 $(SERVICE)

.PHONY: prod-migrate
prod-migrate: ## Apply migrations only
	$(PROD) rm -sf migrate
	$(PROD) up --exit-code-from migrate migrate

.PHONY: seed-admin
seed-admin: ## Create the admin account from ADMIN_EMAIL and ADMIN_PASSWORD
	$(PROD) run --rm api python -m api.cli seed-admin

.PHONY: backup
backup: ## Dump the database to backups/
	./infra/backup.sh

.PHONY: restore
restore: ## Restore a dump: make restore DUMP=backups/campus-....sql.gz
	@test -n "$(DUMP)" || { echo "usage: make restore DUMP=backups/campus-....sql.gz"; exit 1; }
	@test -f "$(DUMP)" || { echo "no such dump: $(DUMP)"; exit 1; }
	@echo "This overwrites the live database. Ctrl-C within 5 seconds to abort."
	@sleep 5
	$(PROD) stop api worker
	gunzip -c "$(DUMP)" | $(PROD) exec -T postgres \
		psql --username=$${POSTGRES_USER:-campus} --dbname=$${POSTGRES_DB:-campus}
	$(PROD) start api worker
	@echo "Restored from $(DUMP)."

.PHONY: prod-config
prod-config: ## Validate the merged production compose configuration
	$(PROD) config --quiet && echo "production compose configuration is valid"
