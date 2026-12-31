# Campus Deadline Reminder System

Stores college deadlines and emails the right students 7 days and 1 day before each
one. Exam form, fee and placement dates are otherwise scattered across notices and
group messages, so students miss them.

The reminder scheduler is built here rather than taken off the shelf: PostgreSQL is
both the data store and the job queue. Workers claim due reminders with a
time-limited lease using `FOR UPDATE SKIP LOCKED`, so a crashed worker's reminders
are picked up again and a failed send is retried on a fixed schedule before being
given up on. There is no Redis, no Celery, and no message broker.

## Measured numbers

Local run: Docker Desktop on Windows, PostgreSQL 16.16, three workers, `FakeMailer`,
claim batch 25.

| Scenario | Seeded | Sent | Lost | Duplicated | Elapsed | Throughput |
| --- | --- | --- | --- | --- | --- | --- |
| 3 workers, clean run | 1,000 | 1,000 | 0 | 0 | 6.44s | 155/s |
| 3 workers, one `SIGKILL`ed mid-run | 1,000 | 1,000 | 0 | 0 | 28.71s | 35/s |
| 3 workers, larger batch | 10,000 | 10,000 | 0 | 0 | 104.78s | 95/s |

The killed-worker run is slower because its claims only become reclaimable after the
6-second lease lapses; that wait is the recovery mechanism working, not overhead.

Reproduce:

```bash
uv run python -m scripts.loadtest --reminders 1000 --workers 3
uv run python -m scripts.loadtest --reminders 1000 --workers 3 --kill-one
```

The harness exits non-zero if anything was lost or duplicated, so CI runs it as a gate.

**Definitions.** *sent* is reminders with status `sent`. *lost* is reminders neither
delivered nor deliberately stopped once every worker has stopped. *duplicated* is
reminders with more than one successful `delivery_logs` row.

## Architecture

```
browser ──► nginx :8080 ──┬──► static React bundle
                          └──► /api/* ──► FastAPI :8000 ──┐
                                                          ▼
          worker ×3 ──► claim · send · log ──────────► PostgreSQL 16
             │                                     (data + job queue)
             └──► email provider ──► student inbox
```

One origin. nginx serves the built bundle and reverse-proxies `/api/*` to the API, so
cross-origin requests never occur. That is what lets the session live in an httpOnly,
`Secure`, `SameSite=Strict` cookie instead of `localStorage`, and why there is no CORS
middleware and no CSRF token library.

### How a reminder reaches an inbox

1. An admin creates a deadline for a cohort. Within the same transaction, one
   `INSERT ... SELECT` per offset creates a reminder for every matching student. The
   fan-out is set-based; Python never loops over users.
2. `send_at` is **09:00 IST** on the day 7 and 1 days before the deadline's IST
   calendar date — not the deadline's own clock time. Computed in IST, stored as UTC.
3. Workers poll. Each claim is a single statement that takes a time-limited lease:

   ```sql
   UPDATE reminders
      SET status = 'claimed', claimed_until = now() + lease, attempts = attempts + 1
    WHERE id IN (SELECT id FROM reminders
                  WHERE (status = 'pending' AND next_attempt_at <= now())
                     OR (status = 'claimed' AND claimed_until < now())
                  ORDER BY send_at LIMIT :batch FOR UPDATE SKIP LOCKED)
   RETURNING *;
   ```

4. Immediately before calling the mailer, inside the send transaction, the worker
   re-reads the reminder's status and its deadline's version and status. A stale or
   cancelled reminder is skipped, never sent.
5. On success the terminal write is conditional (`AND status = 'claimed'`), so an
   unsubscribe that commits mid-send wins the row rather than being overwritten.
6. On failure the reminder returns to `pending` with `next_attempt_at` set to
   **1, then 5, then 30 minutes** later. The third failure is terminal.

### Repository layout

```
api/        FastAPI application: routers, models, fan-out SQL, mailer, CLI
worker/     Queue worker: claim.py, send.py, loop.py
web/        React 18 + TypeScript, built by Vite
infra/      Dockerfiles, docker-compose.yml, nginx.conf
migrations/ Alembic
scripts/    loadtest.py and the smoke scripts
tests/      Backend tests: unit, property (Hypothesis), integration
```

## Running it

Requirements: Docker, and for local development uv and Node 22.

```bash
cp .env.example .env     # then fill in the values below
docker compose -f infra/docker-compose.yml up -d --build
docker compose -f infra/docker-compose.yml run --rm api python -m api.cli seed-admin
```

The app is then on <http://localhost:8080>. The API is not published directly; it is
reachable only through nginx, which is the point.

Scale the workers:

```bash
docker compose -f infra/docker-compose.yml up -d --scale worker=3
```

### Local development without Docker

```bash
uv sync --all-groups
docker compose -f infra/docker-compose.yml up -d postgres
export POSTGRES_PASSWORD=campus POSTGRES_HOST=localhost
uv run alembic upgrade head
uv run uvicorn api.main:app --reload       # terminal 1
uv run python -m worker.loop               # terminal 2
cd web && npm install && npm run dev       # terminal 3, proxies /api to :8000
```

### Tests

```bash
# Backend. Needs PostgreSQL; create the database once:
#   docker exec campus-deadline-reminder-postgres-1 psql -U campus -d postgres \
#     -c "CREATE DATABASE campus_test"
export TEST_DATABASE_URL=postgresql+psycopg://campus:campus@localhost:5432/campus_test
uv run pytest -q

# Faster, for iteration: 25 Hypothesis examples instead of 200
HYPOTHESIS_PROFILE=fast uv run pytest -q

cd web && npm test
```

Integration tests run against real PostgreSQL. SQLite is never substituted:
`FOR UPDATE SKIP LOCKED` does not exist there, so the entire concurrency design would
go untested. A test asserts this rather than trusting it.

## Environment variables

Every value is read from the environment. `.env` is gitignored; `.env.example` lists
each variable with an empty value.

| Variable | Default | Purpose |
| --- | --- | --- |
| `POSTGRES_USER` | `campus` | Database role. |
| `POSTGRES_PASSWORD` | — | **The only database secret.** Required. |
| `POSTGRES_DB` | `campus` | Database name. |
| `POSTGRES_HOST` | `postgres` | The compose service name; `localhost` from the host. |
| `POSTGRES_PORT` | `5432` | |
| `DATABASE_URL` | assembled | Optional override for an external database. Leave unset. |
| `JWT_SECRET` | — | Signs session cookies. Required. |
| `UNSUBSCRIBE_SECRET` | — | Signs unsubscribe tokens. Required. See the warning below. |
| `SESSION_TTL_SECONDS` | `604800` | Drives both the JWT `exp` and the cookie `Max-Age`. |
| `FAKE_MAILER_DELAY_SECONDS` | `0.0` | Artificial send delay; used only by tests. |
| `BCRYPT_COST` | `12` | Tests use 4. |
| `COOKIE_SECURE` | `true` | Set false only for plain-HTTP local development. |
| `ALLOWED_EMAIL_DOMAINS` | empty | Comma-separated allowlist; empty accepts any address. |
| `CLAIM_BATCH_SIZE` | `10` | Reminders per claim. |
| `POLL_INTERVAL_SECONDS` | `5` | Wait between empty polls. |
| `LEASE_SECONDS` | `300` | Claim lifetime. Must be ≥ 3 × the mailer timeout. |
| `MAILER_TIMEOUT_SECONDS` | `10` | Per-send HTTP timeout. |
| `MAILER_BACKEND` | `fake` | `brevo` or `fake`. |
| `BREVO_API_KEY` | empty | Required when `MAILER_BACKEND=brevo`. |
| `MAIL_FROM_EMAIL` | empty | Must be a verified Brevo sender. |
| `MAIL_FROM_NAME` | `Campus Deadlines` | |
| `FAKE_MAILER_FAILURE_RATE` | `0.0` | Failure probability for the fake mailer. |
| `FAKE_MAILER_DELAY_SECONDS` | `0.0` | Artificial send delay; used only by tests. |
| `APP_BASE_URL` | `http://localhost:8080` | Builds verification and unsubscribe links. |
| `ENVIRONMENT` | `development` | `production` tightens the startup checks; see below. |
| `SITE_DOMAIN` | — | Domain Caddy obtains a certificate for. Production only. |
| `ACME_EMAIL` | — | Where Let's Encrypt sends expiry warnings. Production only. |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` / `ADMIN_NAME` | — | Read only by `seed-admin`. |

With `ENVIRONMENT=production` the API and worker refuse to start when
`MAILER_BACKEND=fake`, when `COOKIE_SECURE` is false, or when `APP_BASE_URL` is plain
HTTP. The first of those is the one that matters: a fake mailer in production looks
exactly like a working system that delivers nothing, which is the worst possible
failure for a reminder service.

The worker refuses to start if `LEASE_SECONDS < 3 × MAILER_TIMEOUT_SECONDS`. A lease
that expires while a send is still in flight lets a second worker claim the same
reminder, which manufactures exactly the duplicate this design works to avoid.

### Sending real email

`MAILER_BACKEND=fake` is the default and needs no account. For real delivery, create a
Brevo account, verify a sender address, and set `BREVO_API_KEY` and `MAIL_FROM_EMAIL`.
Brevo was chosen because its free tier verifies a *sender address* rather than a whole
domain, so it can deliver to arbitrary classmate addresses without owning a domain.

No test needs the key: `BrevoMailer` is tested against a stubbed transport, and the
load harness never touches the network.

## Deploying

One small Ubuntu 22.04 VM runs the whole stack from the committed Compose files, with
Caddy in front terminating TLS. nginx keeps its existing job unchanged: serve the
bundle and proxy `/api/*` to the API. Caddy is the only container holding public ports.

The deployment in use is an **Azure B2ts_v2** (x86_64, 1 GiB RAM, East Asia) at
`campus-deadlines.duckdns.org`. The Oracle Cloud ARM64 variant is kept below as an
alternative — the stack runs on both architectures, and `make arm64-check` plus the
ARM64 CI job keep that true.

```
internet ──► :80 :443 Caddy ──► web (nginx) ──┬──► static bundle
                  │                           └──► /api/* ──► api
                  │                                             │
            Let's Encrypt                     worker ×1 ────────┴──► postgres
                                                              (127.0.0.1 only)
```

Everything below is yours to run. Nothing is provisioned for you and no secret is
committed.

### 1. Create the VM (Azure)

In the Azure portal:

1. **Virtual machines → Create → Azure virtual machine.**
2. Image: **Ubuntu Server 22.04 LTS — x64 Gen2.**
3. Size: **B2ts_v2** (2 vCPU, 1 GiB). Region: East Asia, or whichever is nearest your
   users; it only affects latency.
4. Authentication: **SSH public key**, using an existing key.
5. Inbound ports: tick **SSH (22)**, **HTTP (80)** and **HTTPS (443)**. This writes the
   NSG rules for you. If you skip it, add them afterwards under
   **Networking → Network settings → Add inbound port rule**.
6. Create, and note the public IP.

Unlike Oracle's images, the Azure Ubuntu image does **not** ship host firewall rules
that block traffic — the NSG is the only layer you need to open. Leave `ufw` disabled.

### 2. Add swap — required at 1 GiB

The VM has 1 GiB of RAM and no swap by default. Docker image builds and `npm ci` both
peak above that, and an out-of-memory kill during a build is both confusing and
destructive.

```bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# Prefer RAM, but allow swap for build peaks rather than OOM-killing.
sudo sysctl vm.swappiness=10
sudo sysctl vm.vfs_cache_pressure=50
printf 'vm.swappiness=10\nvm.vfs_cache_pressure=50\n' | sudo tee /etc/sysctl.d/99-swap.conf

free -h     # confirm 2.0Gi of swap
```

With that in place the frontend build is not a problem: `npm run build` completed in
about **3 seconds** on this VM. There is no need for prebuilt images from a registry —
building on the box is fine, and keeps the deploy a single `git pull` away from the
source.

### 3. Install Docker and make

```bash
sudo apt-get update && sudo apt-get install -y ca-certificates curl make
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo tee /etc/apt/keyrings/docker.asc > /dev/null
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo usermod -aG docker $USER && newgrp docker
docker compose version
```

`arch=amd64` is the one line that differs from the ARM instructions; on an ARM VM it is
`arch=arm64`.

<details>
<summary><strong>Alternative: Oracle Cloud Always Free (ARM64)</strong></summary>

The stack also runs on Oracle's free Ampere tier, which gives far more RAM. Two things
differ.

**Creating the VM.** Compute → Instances → Create instance; image **Canonical Ubuntu
22.04** (the **aarch64** build); shape **Ampere → VM.Standard.A1.Flex**, 2 OCPU and
12 GB; a public subnet with **Assign a public IPv4 address**; your SSH key. If "Out of
host capacity" appears, Ampere is temporarily full in that availability domain — try
another AD or retry later. With 12 GB the swap file in §2 is optional, and the Postgres
tuning in `docker-compose.prod.yml` is conservative rather than necessary.

**Opening ports takes two layers, not one.** This is the most common reason a new OCI
VM looks unreachable: Oracle filters in the VCN *and* ships iptables rules on the host
that accept only SSH. The security list alone is not enough.

Layer 1, the VCN security list — Networking → Virtual Cloud Networks → your VCN → your
subnet → Security Lists → Default → Add Ingress Rules:

| Source | IP protocol | Destination port |
| --- | --- | --- |
| `0.0.0.0/0` | TCP | `80` |
| `0.0.0.0/0` | TCP | `443` |

Layer 2, the host firewall, over SSH:

```bash
# Insert before the catch-all REJECT that Oracle's image installs.
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save      # survives reboot
sudo iptables -L INPUT -n --line-numbers | head -12   # confirm both ACCEPTs
```

Do not `ufw enable` on these images unless you intend to manage the whole ruleset with
ufw: it writes a parallel chain and the two interact confusingly.

Everything from §4 onwards is identical. `make arm64-check` verifies every runtime
dependency has an ARM64 wheel, and CI builds both images for `linux/arm64`.

</details>

### 4. Point a hostname at the VM

Let's Encrypt will not issue a certificate for a bare IP, so you need a name.
[DuckDNS](https://www.duckdns.org) is free and adequate:

1. Sign in, create a subdomain, e.g. `campus-deadlines`.
2. Set its IP to the VM's public IPv4 address and **Update**.
3. Verify from your laptop before going further — a certificate request against a
   name that does not resolve yet burns a Let's Encrypt rate-limit slot:

```bash
dig +short campus-deadlines.duckdns.org    # must print the VM's IP
```

DuckDNS records do not expire while the IP is static, so no updater cron is needed for
a fixed OCI public IP. If you later switch to an ephemeral IP, add DuckDNS's updater
script to cron.

### 5. Clone and configure

```bash
git clone <your-repository-url> campus-deadline-reminder
cd campus-deadline-reminder
cp .env.example .env
```

Fill in `.env`. These five are yours to paste; the repository contains no values:

| Variable | Where it comes from |
| --- | --- |
| `JWT_SECRET` | Generate: `openssl rand -base64 48` |
| `UNSUBSCRIBE_SECRET` | Generate: `openssl rand -base64 48` |
| `POSTGRES_PASSWORD` | Generate: `openssl rand -base64 24` |
| `BREVO_API_KEY` | Brevo → SMTP & API → API keys. Verify a sender address first. |
| `ADMIN_PASSWORD` | Choose one, at least 10 characters. |

And set these to match your deployment:

```ini
ENVIRONMENT=production
SITE_DOMAIN=campus-deadlines.duckdns.org
ACME_EMAIL=you@example.com
APP_BASE_URL=https://campus-deadlines.duckdns.org
COOKIE_SECURE=true
MAILER_BACKEND=brevo
MAIL_FROM_EMAIL=the-verified-brevo-sender@example.com
POSTGRES_USER=campus
POSTGRES_DB=campus
ADMIN_EMAIL=you@example.com
```

**There is no `DATABASE_URL` to write.** The connection string is assembled from
`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST` and
`POSTGRES_PORT`, and the password is percent-encoded, so a `@` or `/` in it cannot
corrupt the DSN. One secret, one place. Set `DATABASE_URL` explicitly only to point at
a database this stack does not manage.

```bash
chmod 600 .env     # it holds every secret
```

### 6. First deploy

```bash
make deploy
```

That runs, in order: `git pull`, build, start the database, **check the database
credentials**, apply migrations to completion, restart the application. It refuses to
start if any required secret is blank, and waits for `https://$SITE_DOMAIN/api/health`
before reporting success.

The credential check exists because a password mismatch otherwise surfaced as a
ninety-line SQLAlchemy traceback; it now prints the cause and the two recovery
commands.

The first run takes several minutes — it builds the images natively on the VM and
Caddy obtains the certificate. If the health check times out, the cause is almost
always certificate issuance:

```bash
make prod-logs SERVICE=caddy
```

### 7. Seed the admin, once

```bash
make seed-admin
```

Re-running it is safe: it reports "no action taken" if the account exists. There is no
endpoint that creates an administrator, by design.

### 8. Nightly backups

```bash
mkdir -p backups
crontab -e
```

```cron
0 3 * * * cd /home/ubuntu/campus-deadline-reminder && ./infra/backup.sh >> backups/backup.log 2>&1
```

`make backup` runs it by hand. Dumps are gzipped `pg_dump --clean --if-exists` files
kept for 14 days, and the script deletes a zero-length dump rather than leaving
something that looks like a backup but is not.

**Restore:**

```bash
make restore DUMP=backups/campus-2027-01-10-0300.sql.gz
```

That stops the API and worker, replays the dump over the live database, and starts
them again. It pauses five seconds first, because it overwrites current data.

This is local-disk only. On a single free-tier VM there is nowhere else to put it, so
it protects against a bad migration or a mistaken delete, not against losing the VM.
Copy a dump off the box periodically once the data matters:

```bash
scp ubuntu@<vm-ip>:campus-deadline-reminder/backups/campus-*.sql.gz ./
```

### 9. Rollback

Images are built from the working tree, so rolling back is checking out the previous
commit and deploying again:

```bash
git log --oneline -5
git checkout <previous-commit>
make deploy
```

**Migrations do not roll back automatically.** Every migration here has a `downgrade`,
but running one is a deliberate act:

```bash
docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml \
  run --rm migrate alembic downgrade -1
```

Restore from a dump instead if the schema change dropped or rewrote data — a
`downgrade` recreates structure, not content. The safe order for a bad deploy is:
roll the code back first, confirm the old code runs against the new schema (it
usually does, since these migrations only add tables), and only downgrade if it does
not.

### 10. Smoke-test checklist

Run these against the live HTTPS URL after the first deploy and after any deploy that
touches auth, mail or the worker.

| # | Check | How | Expected |
| --- | --- | --- | --- |
| 1 | Certificate is valid | `curl -vI https://$SITE_DOMAIN 2>&1 \| grep -E "SSL cert\|issuer\|expire"` | Issued by Let's Encrypt, not expired, matches the hostname |
| 2 | Single origin, no CORS | `curl -sI -H 'Origin: https://elsewhere.example' https://$SITE_DOMAIN/api/health \| grep -i access-control` | No output |
| 3 | Database not reachable | `nc -zv $SITE_DOMAIN 5432` from your laptop | Connection refused or timeout |
| 4 | Signup | Open `/signup`, register with a real address you can read | "Check your inbox" screen |
| 5 | Verification mail arrives | Check that inbox | Mail from your Brevo sender, link to `/verify/...`, states 24-hour expiry |
| 6 | Verification works | Click the link | "Your email address is confirmed" |
| 7 | Login | Sign in with the new account | Lands on `/deadlines` |
| 8 | Password reveal | Toggle "Show" on the login form | Characters appear; the form does not submit |
| 9 | Admin creates a deadline | Sign in as admin, `/admin/deadlines`, add one for that student's branch and year, due in ~9 days | Appears in the list; the audience line reads back correctly |
| 10 | Reminder rows exist | `docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml exec postgres psql -U campus -d campus -c "SELECT days_before, send_at AT TIME ZONE 'Asia/Kolkata' FROM reminders ORDER BY days_before"` | Two rows, at 09:00 IST, 7 and 1 days before the deadline |
| 11 | A forced send delivers | `... exec postgres psql -U campus -d campus -c "UPDATE reminders SET next_attempt_at = now() - interval '1 minute' WHERE days_before = 7"` then `make prod-logs SERVICE=worker` | Log line `reminder N -> sent`, and the mail arrives |
| 12 | Delivery recorded once | `... -c "SELECT result, count(*) FROM delivery_logs GROUP BY result"` | One `sent` row per reminder, no duplicates |
| 13 | Unsubscribe while logged out | Open the unsubscribe link from that email in a private window | Confirmation page; clicking it reports success |
| 14 | Unsubscribe took effect | `... -c "SELECT subscribed FROM users WHERE email = '...'"` | `f`, and that student's pending reminders are `cancelled` |
| 15 | Password reset | `/forgot-password`, then follow the emailed link | Generic confirmation; link sets a new password; you land on sign-in, **not** signed in |
| 16 | New password works | Sign in with it, then try the old one | New succeeds, old gives 401 |
| 17 | Admin failure view | `/admin/reminders?status=failed` | Loads; empty is the expected result on a healthy system |
| 18 | Worker survives a restart | `docker compose ... restart api` then reload `/deadlines` | No 502 — nginx re-resolves the API at request time |

Checks 4 to 16 use real email, so keep an eye on Brevo's free tier: **300 sends a day**.
Each signup costs one message, each reminder one more.

**Never point the load-test harness at production.** `scripts/loadtest.py` truncates
every table before it seeds, so it would delete every deadline, student and delivery
record. It refuses to run when `ENVIRONMENT=production`, but the habit matters more
than the guard: `make loadtest` is for the test database only.

## Troubleshooting

Every entry below is a failure that happened on a real deploy and cost real time.

### `required variable SITE_DOMAIN is missing a value`

Also appears for `ACME_EMAIL` or `POSTGRES_PASSWORD`, while `.env` plainly contains
them.

Compose sets its project directory to the parent of the **first** `-f` file, so
`-f infra/docker-compose.yml` makes it look for `infra/.env` when resolving `${VAR}`
interpolation. The root `.env` is never read. Confusingly, `env_file:` entries resolve
relative to the compose file and work fine, which is why local development never hit
this and the first production deploy did.

Fixed by passing `--project-directory` and `--env-file` on every invocation, which
`deploy.sh` and the Makefile now do. If you invoke Compose by hand, do the same:

```bash
docker compose --project-directory "$PWD" --env-file "$PWD/.env" \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml ps
```

Do **not** work around it with a symlink at `infra/.env` — that is a second copy of
every secret, one `git add` away from being committed.

### `password authentication failed for user "campus"`

Even against what looks like a fresh volume.

Postgres reads `POSTGRES_PASSWORD` **only** when it initialises an empty data
directory. On every later start, the password already stored in the volume wins and
changing `.env` has no effect. Previously this was compounded by the password living
in two places — `POSTGRES_PASSWORD` and a hand-written `DATABASE_URL` — which could
disagree; the DSN is now assembled from the components, so that half is gone.

`make deploy` checks the credentials before migrating and prints both recovery paths.
To fix it by hand, either reset the password in place and keep the data:

```bash
docker compose --project-directory "$PWD" --env-file "$PWD/.env" \
  -f infra/docker-compose.yml -f infra/docker-compose.prod.yml exec postgres \
  psql --username=campus --dbname=campus \
  -c "ALTER USER campus WITH PASSWORD 'the value in .env';"
```

or discard the volume and let it reinitialise — **this deletes the database**, so take
a dump first if it holds anything:

```bash
make backup
docker compose ... down -v
make deploy
```

### 502 from nginx after recreating the api container

nginx resolves `api` once at startup and caches the address for the life of the
process, so a recreated container leaves it proxying to an address nobody answers
until nginx is restarted too.

Fixed in `infra/nginx.conf` with a runtime resolver and a variable upstream. Note that
`proxy_pass` with a variable does not append the location URI, so `$request_uri` is
appended explicitly — dropping it silently strips the `/api` prefix and every call
404s.

### The web container reports `unhealthy` with connection refused

The healthcheck used `http://localhost/`, which resolves to `::1` first in that image,
while nginx listens only on `0.0.0.0:80`. The server was fine; the probe was asking the
wrong address. Fixed by probing `http://127.0.0.1:80/`, with a `--start-period` for the
second before nginx binds.

### `error mounting ".../Caddyfile" to rootfs ...: not a directory`

Or the same for any other bind-mounted file.

Relative paths in the compose files resolve from the **project directory**, which
`--project-directory` sets to the repository root — not from `infra/`, where the
compose file lives. So `./Caddyfile` pointed at the repository root, where no such
file exists.

Two details make this harder to read than it should be:

- **Docker creates a missing bind-mount source as an empty directory.** It then tries
  to mount that directory over a file path inside the container, so the error
  complains about directories instead of saying the file is not there. If you hit
  this, delete the stray directory Docker created at the root — it will be there.
- **`docker compose config` renders the configuration happily.** It resolves
  interpolation, not the filesystem, so the CI job meant to catch configuration
  problems could not see this one.

Fixed by mounting `./infra/Caddyfile`, and by a test that resolves every relative
bind-mount source, build context, dockerfile and `env_file` in both compose files from
the repository root and asserts each exists and none starts with `..`. The same root
cause had already broken the build once, via `context: ..`.

The `backups/` directory is committed with a `.gitkeep` for the same reason: it is
bind-mounted, and if Docker creates it first it is owned by root, after which the
nightly dump fails with a permission error.

### Migrations fail with `Can't locate revision identified by '0002'`

A per-service image tag went stale. `api`, `worker` and `migrate` build from the same
Dockerfile, and when each had its own tag, rebuilding some but not all left `migrate`
running an image without the newest migration. All three now declare
`image: campus-deadline-reminder-app`, and a test asserts exactly that.

If you see it anyway, rebuild everything and recreate the migrate container, which is
what `make deploy` does:

```bash
docker compose ... build
docker compose ... rm -sf migrate
docker compose ... up --exit-code-from migrate migrate
```

### The caddy container reports `unhealthy` while the site serves fine over HTTPS

`docker inspect` shows a `FailingStreak` in the hundreds, and the probe output reads:

```
SSL routines:ssl3_read_bytes:tlsv1 alert internal error, SSL alert 80
... Connection reset by peer
```

The probe asked for `http://127.0.0.1:80/`, and Caddy answers port 80 with its
automatic HTTP→HTTPS redirect. `wget --spider` followed the 308 to
`https://$SITE_DOMAIN/`, which loops straight back into Caddy, and that handshake
fails because the request carries no usable SNI. **The probe was grading the redirect
chain, not liveness** — it could never have passed, and the site was never unwell.

Fixed with a dedicated plaintext health route in `infra/Caddyfile`: an `http://:80`
site block that matches `/healthz` and responds `200 ok`, exempt from the redirect and
kept out of the access log. The probe now asks for `http://127.0.0.1:80/healthz` with
`--max-redirect=0`, so a redirect is a failure rather than something to follow.

One trap worth knowing if you touch this: **`--max-redirect=0` is a GNU wget option
that BusyBox wget does not have.** Given the flag, BusyBox exits 1 with `unrecognized
option`, which looks exactly like a failing probe — the stock `caddy:2.8-alpine` and
`nginx:alpine` images carry only BusyBox. Both images therefore install GNU wget
(428 KiB) and assert at build time that the flag is accepted, which is why Caddy is
built from `infra/Dockerfile.caddy` rather than pulled.

This was the third healthcheck in this project aimed at the wrong target, after the
`::1` one above and the stale `migrate` image tag below, so the class is now closed
from both ends:

- `tests/test_healthchecks.py` parses both compose files and the Dockerfile
  `HEALTHCHECK` instructions and asserts every HTTP probe names `127.0.0.1`
  explicitly and passes `--max-redirect=0`. No probe can pass or fail on a redirect,
  and the rule cannot be dodged by moving a probe between the two kinds of file.
- The `prod-stack` CI job starts the real production overlay and waits for every
  container that declares a healthcheck to report healthy within its own configured
  budget, then checks that `/healthz` answers 200 with no redirect while `/` still
  returns 308. An unhealthy container fails the build instead of going unnoticed.

Certificate issuance is unaffected by the `:80` block. Caddy answers the ACME HTTP-01
challenge ahead of any user-defined handler, so the catch-all redirect cannot shadow
it.

## Known limits

**Delivery is at-least-once, not exactly-once.** A crash between a successful provider
call and the commit that records it duplicates exactly one email. The provider has no
idempotency key, so no ordering of our writes removes this; the pre-send gate and the
conditional terminal write narrow the window but cannot close it. Reducing it further
would need a provider-side idempotency key or two-phase commit, both out of scope.

**Rotating `UNSUBSCRIBE_SECRET` invalidates every unsubscribe link ever mailed.**
Unsubscribe tokens never expire by design, because a link that stops working is the
one failure mode that is never acceptable in a reminder email. The cost is that the
secret is effectively permanent. Rotate only with a dual-secret verification window:
accept both the old and new secret for as long as old mail might still be opened.

**No session revocation.** There is no server-side session table and no refresh token,
so a stolen cookie stays valid until `SESSION_TTL_SECONDS` elapses. Logout clears the
browser's copy only.

**A password reset does not sign other sessions out.** This follows from the same
absence of a session table: changing the password invalidates no cookie already issued,
so a session opened before the reset keeps working until its TTL expires. If the reset
was prompted by a suspected compromise, the honest advice today is to wait out
`SESSION_TTL_SECONDS`. Fixing it properly needs a server-side session store or a
per-user token epoch checked on every request.

**The admin reminder view shows student email addresses.** That is deliberate: the
admin's job on a failed reminder is to check the address or contact the student, and a
count alone makes that impossible. It is the only endpoint exposing student contact
details, and it is admin-only, enforced server-side.

**Scale ceiling.** Fan-out is one statement per offset, but a 100,000-student cohort
still writes 200,000 reminder rows per deadline, and the single claim query becomes
the bottleneck well before the database does. In practice the provider breaks first:
Brevo's free tier allows 300 sends a day.

**Out of scope in version 1:** per-deadline configurable offsets, reactivating a
cancelled deadline, pagination (both list endpoints cap at 200 rows), an SMTP mailer,
token revocation and refresh tokens, student email-address changes, an admin student
directory or CSV export, reading dates automatically from notices, a mobile app, and
WhatsApp delivery.

## Design decisions worth explaining

**`admission_year`, never year of study.** A batch year is immutable; a year of study
goes stale every July. The database stores `admission_year` and the API converts at the
boundary, so there is no annual promotion job and nothing breaks at the session
rollover. A deadline's cohort is frozen to a `target_admission_year` at creation, so it
keeps targeting the same students as the academic year turns.

**`attempts` and `failure_count` are separate.** `attempts` counts claims, including
reclaims after a crash. `failure_count` counts failed sends only, and is what exhausts
the retry budget. Conflating them would let two crashes consume a reminder's retries.

**Cohort wildcards are NULL.** `branch` and `target_admission_year` are nullable on
`deadlines`, where NULL means "all". That yields "CSE year 3", "all branches year 3",
"CSE all years" and "everyone" with no extra columns and no extra endpoints.

**`branch` is a CHECK, not a PostgreSQL enum.** `ALTER TYPE` on an enum is awkward;
adding a branch is a one-line CHECK migration.

### PostgreSQL tuning on 1 GiB

`infra/docker-compose.prod.yml` sets these, and the reasoning is the shape of the box
rather than the database in isolation — five containers share 1 GiB:

| Setting | Value | Why |
| --- | --- | --- |
| `shared_buffers` | 128MB | 12.5% of RAM. The usual 25% guidance assumes the database owns the machine; here the API, worker, nginx and Caddy all want memory and the working set is a few thousand rows. |
| `effective_cache_size` | 256MB | Advisory only — what the planner may assume the OS caches. Costs nothing and keeps the index scans the claim query depends on preferred over sequential ones. |
| `work_mem` | 4MB | Per sort, per connection. The largest query here reads 200 rows, so this is already generous; the risk at 1 GiB is many connections each taking a multiple of it. |
| `maintenance_work_mem` | 32MB | Only `VACUUM` and index builds use it. |
| `max_connections` | 20 | The API and worker pools are 5 + 10 overflow each but never saturate. The real cost of a high limit is per-connection overhead, which at this memory size matters more than the ceiling. |

Every service also carries a memory limit — postgres 280M, api 200M, worker 144M, web
64M, caddy 64M, totalling 752M. The sum is deliberately under 1 GiB so the kernel,
sshd and dockerd keep headroom: an OOM-killed sshd is an unreachable VM, and that is a
much worse outcome than a restarted container. A test asserts the total stays below
800M.

### Indexes, and why

```sql
CREATE UNIQUE INDEX ON reminders (deadline_id, user_id, deadline_version, days_before);
CREATE INDEX ON reminders (next_attempt_at) WHERE status = 'pending';
CREATE INDEX ON reminders (claimed_until)   WHERE status = 'claimed';
CREATE INDEX ON users (branch, admission_year)
  WHERE subscribed AND email_verified AND role = 'student';
```

The unique index stops a reminder being created twice and is what makes fan-out
idempotent through `ON CONFLICT`. The two partial indexes on `reminders` cover exactly
the claim query's two branches and stay small, because the vast majority of rows are
terminal. The partial index on `users` matches the fan-out predicate exactly, so
admins and unverified or unsubscribed students are not in it at all.

## Testing approach

278 backend tests and 35 frontend tests. The backend suite has three layers: unit
tests for the pure helpers, **property tests** for the universally-quantified
behaviour, and integration tests against real PostgreSQL.

Nineteen properties are expressed with Hypothesis, covering the time conversion, the
cohort predicate against a reference implementation, claim selection, the pre-send
gate, the retry state machine, the counters, token signing, and the "no stale version
is ever sent" invariant. Hypothesis earned its place several times over; two examples:

- It shrank to `a = 2026-07-01 00:00 UTC, b = 2027-06-30 19:00 UTC` and exposed that a
  "single academic session" window defined in UTC straddles the July boundary in IST,
  because 30 June 19:00 UTC is already 1 July in India.
- On Property 9 it shrank to `['run_worker', 'move_date']` and showed the assertion
  itself was wrong: a reminder sent at version 1 stays correct after a later edit moves
  the deadline to version 2. The invariant concerns state at send time, not final
  state.

Two real bugs it found, both now fixed with regression tests: re-subscribing could not
restore reminders, because `ON CONFLICT DO NOTHING` matched the cancelled rows the
unsubscribe had left; and the backfill filtered deadlines by cohort but never
re-checked the student's own eligibility, so an unverified address could acquire
queued reminders.

## Interview questions this project answers

**How do you stop two workers sending the same reminder?** One `UPDATE ... WHERE id IN
(SELECT ... FOR UPDATE SKIP LOCKED)` statement. `SKIP LOCKED` lets a second worker step
over rows the first has locked rather than blocking on them, and because selection and
update are one statement there is no window between reading and claiming.

**Why can a reminder still be sent twice?** Because the provider call and the database
commit cannot be made atomic. If the process dies after the send and before the commit,
the lease lapses and another worker legitimately re-sends.

**Why PostgreSQL as the queue, and when would you switch?** At this volume the queue is
a table, and keeping it in the same transaction as the domain data means a deadline edit
and its reminder cancellations commit together — which a broker cannot give you. Switch
when throughput outgrows a single `UPDATE ... RETURNING` per poll, or when you need
fan-out to independent consumers.

**Which indexes did you add, and why?** See above.

**What breaks first with 100,000 students?** The mail provider, then the claim query.
Fan-out stays one statement, but the row count per deadline grows linearly and all
workers serialise on the same partial index.
