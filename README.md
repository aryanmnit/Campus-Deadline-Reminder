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
export DATABASE_URL=postgresql+psycopg://campus:campus@localhost:5432/campus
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
| `DATABASE_URL` | — | `postgresql+psycopg://user:pass@host:5432/db`. Required. |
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
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` / `ADMIN_NAME` | — | Read only by `seed-admin`. |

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
