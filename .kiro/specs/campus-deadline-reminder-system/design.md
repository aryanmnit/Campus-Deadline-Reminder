# Design Document

## Overview

A single repository holding a FastAPI application with two entry points (HTTP API and queue worker), a React single-page app, and the infrastructure to run both behind one nginx origin. PostgreSQL is the only stateful component and serves as both the data store and the job queue.

The design turns on four decisions:

1. **The queue is a table.** Workers take exclusive, time-limited ownership of reminder rows with one `UPDATE ... FOR UPDATE SKIP LOCKED` statement. No broker, no scheduler library, no in-process timers.
2. **Cohorts are stored as `admission_year`, never as year of study.** A batch year is immutable; a year of study goes stale every July. Conversion happens at the API boundary in one tested helper, so the database never needs a promotion job.
3. **Fan-out is set-based.** Creating a deadline for a cohort is two `INSERT ... SELECT` statements (one per `days_before` value), not a Python loop over students.
4. **One origin, one cookie.** nginx serves the bundle and proxies `/api/*`, so there is no CORS and the JWT lives in an httpOnly `SameSite=Strict` cookie that JavaScript cannot read.

Delivery is at-least-once by design. The pre-send staleness check closes the window for cancelled and stale-version reminders, but a crash between a successful provider call and its commit can duplicate exactly one email. This is accepted and documented rather than engineered around.

## Key Decisions

| Decision | Choice | Rationale |
| --- | --- | --- |
| Queue substrate | PostgreSQL rows + `SKIP LOCKED` | One fewer moving part; transactional with the domain data, so a deadline edit and its reminder cancellations commit together. |
| Cohort year storage | `admission_year` (batch year) | Immutable. Converting at the query boundary removes the annual promotion job and the July correctness cliff. |
| Cohort wildcards | Nullable `branch` and `target_admission_year`, NULL = all | Gives "CSE year 3", "all branches year 3", "CSE all years" and "everyone" with no extra columns or endpoints. |
| Deadline cohort freeze | study_year converted to `target_admission_year` at create time | A deadline must keep targeting the same humans as the academic year rolls over. |
| Branch domain | `varchar(8)` + CHECK | `ALTER TYPE` on a PostgreSQL enum is awkward; adding a branch is a one-line CHECK migration. |
| Primary keys | `bigint` identity | Nothing is distributed or client-generated; `reminders` is the high-volume table and 8 bytes beats 16. |
| Retry scheduling | `next_attempt_at` column, hand-rolled intervals | Three fixed intervals need no library. |
| Give-up condition | `failure_count` separate from `attempts` | `attempts` counts claims including crash reclaims; only genuine send failures may exhaust the budget. |
| Password hashing | `bcrypt` package directly | passlib is effectively unmaintained and breaks against bcrypt 4.x. |
| Mail provider | Brevo transactional HTTP API via `httpx` | Its free tier verifies a sender address rather than a whole domain, so it can actually mail arbitrary classmate addresses. |
| Session transport | httpOnly + Secure + SameSite=Strict cookie | Not readable by XSS; `SameSite=Strict` on a single origin is the CSRF defence, so no CSRF token library. |
| Frontend state | Component state + one typed fetch wrapper | At seven routes, a store is cost without benefit. |
| Python version | Pinned to 3.12 in `.python-version`, `requires-python`, the image base and CI | One interpreter everywhere; no "works locally" drift. |
| Property testing | Hypothesis, dev-only, exact pin | Shrinking turns a failing property into a minimal counterexample instead of a raw one. |
| Time zone handling | `zoneinfo("Asia/Kolkata")` and Postgres `AT TIME ZONE 'Asia/Kolkata'` | Both read IANA tzdata, so the Python and SQL send-time computations agree by construction — and that agreement is property-tested. |

## Architecture

```mermaid
flowchart TB
    subgraph browser[Browser]
        SPA[React 18 SPA<br/>httpOnly cookie]
    end
    subgraph edge[nginx - single origin]
        STATIC[Static bundle]
        PROXY[/api/* reverse proxy/]
    end
    subgraph app[Application]
        API[FastAPI<br/>api entry point]
        W1[Worker 1]
        W2[Worker 2]
        W3[Worker 3]
    end
    PG[(PostgreSQL 16<br/>data + job queue)]
    MAIL[Brevo transactional API]
    INBOX[Student inbox]

    SPA --> STATIC
    SPA --> PROXY
    PROXY --> API
    API -->|writes deadlines,<br/>set-based fan-out| PG
    W1 -->|claim / send / log| PG
    W2 --> PG
    W3 --> PG
    W1 --> MAIL
    W2 --> MAIL
    W3 --> MAIL
    MAIL --> INBOX
```

### Reminder lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending: fan-out (send_at in future)
    pending --> claimed: claim query, next_attempt_at <= now()
    claimed --> pending: send failed, failure_count < 3
    claimed --> claimed: lease lapsed, reclaimed by another worker
    claimed --> sent: send succeeded
    claimed --> failed: third send failure
    claimed --> cancelled: pre-send gate rejects (stale version / inactive deadline)
    pending --> cancelled: deadline edited or cancelled, student unsubscribed
    claimed --> cancelled: deadline edited or cancelled, student unsubscribed
    sent --> [*]
    failed --> [*]
    cancelled --> [*]
```

`sent`, `failed` and `cancelled` are absorbing. The claim query's predicate (`pending` with a due `next_attempt_at`, or `claimed` with a lapsed lease) excludes all three without naming them.

## Repository Layout

```
/api                    FastAPI application package
  main.py               ASGI app, router registration, startup checks
  config.py             pydantic-settings Settings, single source of env truth
  db.py                 async engine, session factory
  models.py             SQLAlchemy 2.x declarative models
  security.py           bcrypt, JWT issue/verify, HMAC unsubscribe tokens
  timeutil.py           IST helpers: academic year, year conversion, send_at
  constants.py          BRANCHES, DAYS_BEFORE, status literals (shared with DB CHECKs)
  deps.py               current_user / require_admin dependencies
  ratelimit.py          DB-backed window counter
  fanout.py             set-based INSERT ... SELECT statements (API + backfill)
  mailer/
    base.py             Mailer protocol
    brevo.py            BrevoMailer (httpx)
    fake.py             FakeMailer (configurable failure rate)
    templates/          Jinja2 HTML + text bodies
  routers/              auth, students, deadlines, reminders, unsubscribe, verification
  cli.py                seed-admin command
/worker
  loop.py               poll -> claim -> send -> record, plus rate-limit pruning
  claim.py              the single claim statement
  send.py               pre-send gate, send transaction, retry scheduling
/web
  src/api/client.ts     the only module that knows URLs; throws on non-2xx
  src/api/types.ts      every response type
  src/routes/           Signup, Login, Verify, Deadlines, Unsubscribe, AdminDeadlines, AdminReminders
  src/components/       Field, ErrorBanner, Loading, AudienceLabel, SubscriptionToggle
  src/lib/datetime.ts   Intl.DateTimeFormat IST formatting, days remaining
/infra
  docker-compose.yml    postgres, api, worker (x3), web
  nginx.conf            static + /api proxy
  Dockerfile.api  Dockerfile.web
/migrations             Alembic
/scripts/loadtest.py    seeds N reminders, runs 3 workers, prints sent/lost/duplicate
/tests                  backend tests (unit, property, integration)
  strategies.py         shared Hypothesis strategies
```

## Components and Interfaces

### Time and cohort helpers (`api/timeutil.py`)

The smallest module and the one most things depend on. Pure functions, no I/O.

```python
IST = ZoneInfo("Asia/Kolkata")

def academic_year_start(now_utc: datetime) -> int:
    """Y if IST month >= 7 else Y-1 (Indian July session)."""

def admission_year_from_study_year(study_year: int, now_utc: datetime) -> int:
    """academic_year_start(now) - (study_year - 1)"""

def study_year_from_admission_year(admission_year: int, now_utc: datetime) -> int:
    """academic_year_start(now) - admission_year + 1  (may exceed 4)"""

def send_at_utc(due_at_utc: datetime, days_before: int) -> datetime:
    """09:00 IST on the calendar day `days_before` days before due_at as seen in IST,
    returned as an aware UTC datetime."""
```

`send_at_utc` takes the IST calendar date of `due_at`, subtracts `days_before` days, pins the clock to 09:00 IST, and converts back to UTC. The deadline's own clock time is deliberately discarded.

The backfill path needs the same rule inside SQL, expressed once in `fanout.py`:

```sql
((date_trunc('day', (d.due_at AT TIME ZONE 'Asia/Kolkata') - make_interval(days => :days_before))
  + interval '9 hours') AT TIME ZONE 'Asia/Kolkata')
```

Two implementations of one rule is a duplication risk, so their equivalence is a tested property rather than an assumption.

### Mailer (`api/mailer/base.py`)

```python
class Mailer(Protocol):
    async def send(self, to: str, subject: str, html: str, text: str) -> None: ...
```

One method, no provider types in the signature. `BrevoMailer` posts JSON to `https://api.brevo.com/v3/smtp/email` with an `api-key` header and a `MAILER_TIMEOUT_SECONDS` timeout, raising `SendFailed(message)` on any non-2xx or transport error. `FakeMailer(failure_rate: float)` raises the same exception, records every send in an in-memory outbox, and is the only implementation any test uses.

### API client (`web/src/api/client.ts`)

A single module exporting typed functions (`login`, `me`, `listDeadlines`, `createDeadline`, …). It is the only place a URL string appears, it always sets `credentials: 'same-origin'`, it throws `ApiError` on non-2xx, and it raises a distinguishable `UnauthorizedError` on 401 so the router can redirect to `/login`. No component calls `fetch`.

### Worker loop (`worker/loop.py`)

```
validate_config()                     # fails fast, see Requirement 20.4
while not shutting_down:
    batch = claim(CLAIM_BATCH_SIZE)   # one UPDATE ... SKIP LOCKED
    for reminder in batch:
        await process(reminder)       # own transaction per reminder
    prune_rate_limit_events()         # every Nth iteration
    if not batch: await sleep(POLL_INTERVAL_SECONDS)
```

Each reminder is processed in its own transaction so one bad row cannot poison a batch. `SIGTERM` stops the loop after the current reminder; `SIGKILL` leaves rows `claimed` until the lease lapses, which is the recovery path tested in Requirement 14.7.

## Data Models

```sql
CREATE TABLE users (
    id              bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    name            text        NOT NULL,
    email           text        NOT NULL,
    password_hash   text        NOT NULL,
    role            varchar(8)  NOT NULL CHECK (role IN ('student','admin')),
    branch          varchar(8)           CHECK (branch IN ('CSE','ECE','ME','CE','EE','IT')),
    admission_year  smallint             CHECK (admission_year BETWEEN 2000 AND 2100),
    subscribed      boolean     NOT NULL DEFAULT true,
    email_verified  boolean     NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT role_cohort CHECK (
        (role = 'student' AND branch IS NOT NULL AND admission_year IS NOT NULL)
     OR (role = 'admin'   AND branch IS NULL     AND admission_year IS NULL))
);
CREATE UNIQUE INDEX users_email_lower_key ON users (lower(email));

CREATE TABLE deadlines (
    id                    bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    title                 text        NOT NULL,
    description           text        NOT NULL DEFAULT '',
    due_at                timestamptz NOT NULL,
    branch                varchar(8)           CHECK (branch IN ('CSE','ECE','ME','CE','EE','IT')),
    target_admission_year smallint             CHECK (target_admission_year BETWEEN 2000 AND 2100),
    version               int         NOT NULL DEFAULT 1,
    status                varchar(10) NOT NULL DEFAULT 'active'
                                      CHECK (status IN ('active','cancelled')),
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE reminders (
    id               bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    deadline_id      bigint      NOT NULL REFERENCES deadlines(id),
    user_id          bigint      NOT NULL REFERENCES users(id),
    deadline_version int         NOT NULL,
    days_before      smallint    NOT NULL,
    send_at          timestamptz NOT NULL,
    next_attempt_at  timestamptz NOT NULL,
    status           varchar(10) NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','claimed','sent','failed','cancelled')),
    attempts         int         NOT NULL DEFAULT 0,
    failure_count    int         NOT NULL DEFAULT 0,
    claimed_until    timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE delivery_logs (
    id            bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    reminder_id   bigint      NOT NULL REFERENCES reminders(id),
    attempted_at  timestamptz NOT NULL,
    result        varchar(10) NOT NULL CHECK (result IN ('sent','failed')),
    error_message text,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE verification_tokens (
    id         bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id    bigint      NOT NULL REFERENCES users(id),
    token_hash text        NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL,
    used_at    timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Added by migration 0002. Mirrors verification_tokens exactly, but with a
-- one-hour expiry: a reset token is a higher-privilege credential than a
-- confirmation link, so it lives a twenty-fourth as long.
CREATE TABLE password_reset_tokens (
    id         bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id    bigint      NOT NULL REFERENCES users(id),
    token_hash text        NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL,
    used_at    timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX password_reset_tokens_user_idx ON password_reset_tokens (user_id);

CREATE TABLE rate_limit_events (
    id         bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    key        text        NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Required indexes
CREATE UNIQUE INDEX reminders_identity_key
    ON reminders (deadline_id, user_id, deadline_version, days_before);
CREATE INDEX reminders_due_idx
    ON reminders (next_attempt_at) WHERE status = 'pending';
CREATE INDEX reminders_lease_idx
    ON reminders (claimed_until) WHERE status = 'claimed';
CREATE INDEX users_cohort_idx
    ON users (branch, admission_year)
    WHERE subscribed AND email_verified AND role = 'student';
CREATE INDEX rate_limit_lookup_idx ON rate_limit_events (key, created_at);
CREATE INDEX deadlines_due_idx ON deadlines (due_at) WHERE status = 'active';
```

Notes on deviations from the brief's column list, all of them resolutions you approved: `next_attempt_at` and `failure_count` on `reminders`; `email_verified` on `users`; `admission_year` replacing `year`; `target_admission_year` on `deadlines`; `created_at`/`updated_at` everywhere, with `updated_at` omitted from the two append-only tables; `verification_tokens` and `rate_limit_events` as new tables. `users.email` is `text` with a unique index on `lower(email)` rather than `citext`, because `citext` is an extension and the lower-index achieves the same case-insensitive uniqueness.

Verification tokens are stored hashed. A leaked database backup then yields no usable verification links.

### Core SQL

**Claim** — one statement, never select-then-update:

```sql
UPDATE reminders
   SET status = 'claimed',
       claimed_until = now() + make_interval(secs => :lease_seconds),
       attempts = attempts + 1,
       updated_at = now()
 WHERE id IN (
       SELECT id FROM reminders
        WHERE (status = 'pending' AND next_attempt_at <= now())
           OR (status = 'claimed' AND claimed_until < now())
        ORDER BY send_at
        LIMIT :batch_size
        FOR UPDATE SKIP LOCKED)
RETURNING *;
```

**Fan-out from a deadline** — one statement per `days_before`, skipped entirely when the computed `send_at` is not in the future:

```sql
INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before,
                       send_at, next_attempt_at, status, attempts, failure_count)
SELECT :deadline_id, u.id, :version, :days_before, :send_at, :send_at, 'pending', 0, 0
  FROM users u
 WHERE u.role = 'student' AND u.subscribed AND u.email_verified
   AND (:branch IS NULL OR u.branch = :branch)
   AND (:target_admission_year IS NULL OR u.admission_year = :target_admission_year)
ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO NOTHING;
```

**Backfill from a student** — the mirror image, with `send_at` computed in SQL and the past filtered out by the same expression:

```sql
INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before,
                       send_at, next_attempt_at, status, attempts, failure_count)
SELECT d.id, :user_id, d.version, :days_before, s.send_at, s.send_at, 'pending', 0, 0
  FROM deadlines d
 CROSS JOIN LATERAL (SELECT ((date_trunc('day',
        (d.due_at AT TIME ZONE 'Asia/Kolkata') - make_interval(days => :days_before))
        + interval '9 hours') AT TIME ZONE 'Asia/Kolkata') AS send_at) s
 WHERE d.status = 'active'
   AND d.due_at > now()
   AND s.send_at > now()
   AND (d.branch IS NULL OR d.branch = :branch)
   AND (d.target_admission_year IS NULL OR d.target_admission_year = :admission_year)
ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO NOTHING;
```

Note the predicate inverts between the two directions: fan-out asks "does this student match the deadline's wildcards", backfill asks "does this deadline's wildcards admit this student". Both reduce to the same relation, which is why one property checks them against a single reference implementation.

**Pre-send gate**, inside the send transaction, immediately before the mailer call:

```sql
SELECT r.status, r.deadline_version, d.version, d.status, u.email, u.name, u.id
  FROM reminders r JOIN deadlines d ON d.id = r.deadline_id
                   JOIN users u ON u.id = r.user_id
 WHERE r.id = :id;
```

Decision table:

| Observation | Action |
| --- | --- |
| `r.status <> 'claimed'` | Skip. Leave the row alone; another owner or a cancellation holds it. |
| `r.deadline_version <> d.version` | Skip, set `cancelled`. |
| `d.status <> 'active'` | Skip, set `cancelled`. |
| otherwise | Send. |

**Terminal write after a successful send** is conditional, so an unsubscribe or cancellation committed mid-send is not clobbered:

```sql
UPDATE reminders SET status = 'sent', claimed_until = NULL, updated_at = now()
 WHERE id = :id AND status = 'claimed';
```

If that affects zero rows the mail has already left; the `delivery_logs` row is still written with `result = 'sent'`, and the reminder keeps its `cancelled` status. That asymmetry is deliberate and is part of the at-least-once caveat.

## API Surface

Every path is prefixed `/api`. Authentication is the session cookie.

| Method and path | Auth | Purpose |
| --- | --- | --- |
| `POST /api/students` | none | Sign up. Always `202`, never reveals existence. |
| `PATCH /api/students/me` | student | Change name, branch, study_year. Re-cohorts reminders. |
| `POST /api/auth/login` | none | Set session cookie. |
| `POST /api/auth/logout` | any | Clear session cookie. |
| `GET /api/auth/me` | any | Identity, role, branch, derived study_year, subscribed. |
| `POST /api/verification/verify` | none | Consume a verification token. |
| `POST /api/verification/resend` | none | Always `202`. |
| `POST /api/auth/password-reset/request` | none | Always `202`, never reveals existence. |
| `POST /api/auth/password-reset/confirm` | none | Consume a reset token and set a new password. Does not sign in. |
| `GET /api/deadlines` | any | Cohort-scoped for students, filterable for admins. |
| `POST /api/deadlines` | admin | Create and fan out. |
| `PUT /api/deadlines/{id}` | admin | Full replace; may bump version and re-fan-out. |
| `DELETE /api/deadlines/{id}` | admin | Cancel deadline and its unsent reminders. |
| `GET /api/reminders` | admin | Defaults to `status=failed`; includes student name, email, error. |
| `POST /api/unsubscribe` | none | HMAC token only. Idempotent. |
| `POST /api/subscription` | student | Re-subscribe and backfill. |

## Frontend Routes

| Route | Guard | Notes |
| --- | --- | --- |
| `/signup` | public | Field-level validation; submit disabled without consent; routes to a "check your email" screen on `202`. |
| `/login` | public | |
| `/verify/:token` | public | Calls the API on mount, shows success, expired or invalid. |
| `/forgot-password` | public | Email field; confirmation identical whether or not the address is registered. |
| `/reset-password/:token` | public | New password with the reveal toggle; distinguishes expired from invalid; routes to `/login` on success. |
| `/deadlines` | student | IST dates, days remaining, subscription toggle, empty-state message when derived study_year exceeds 4. |
| `/unsubscribe/:token` | public | Confirm then result; repeated visits show the same confirmation. |
| `/admin/deadlines` | admin | List, create, edit, cancel; two "All"-capable dropdowns and an audience label. |
| `/admin/reminders?status=failed` | admin | Failure table with student and error message. |

Guards read `GET /api/auth/me` once at app mount into a small context. Every route that touches the network renders an explicit loading state and an error banner; nothing fails silently.

## Error Handling

| Condition | Response | Notes |
| --- | --- | --- |
| Validation failure | `422` with field errors | Pydantic; the React forms render them per field. |
| Bad credentials | `401`, body identical for unknown email and wrong password | No enumeration oracle. |
| Unverified login | `403` with a verify-your-email message | |
| Non-admin on an admin route | `403`, no state change | |
| Edit or cancel of a cancelled deadline | `409` | |
| Invalid or tampered unsubscribe token | `400` | |
| Expired vs invalid verification token | `400`, reason distinguishes them | Safe: the token is single-use and already known to the holder. |
| Rate limit exceeded | `429` with `Retry-After` | Body never depends on whether the account exists. |
| Mail provider non-2xx or timeout | `SendFailed` → retry schedule | Recorded in `delivery_logs.error_message`. |
| `LEASE_SECONDS < 3 × MAILER_TIMEOUT_SECONDS` | worker exits non-zero at startup | A lease shorter than a send manufactures duplicates. |
| Unhandled server error | `500`, no internal detail in the body | Logged server-side with a correlation id. |

## Testing Strategy

Four layers, deliberately uneven in size.

**Unit tests** cover the pure helpers: `timeutil`, `security` (JWT and HMAC), the retry schedule transition, the pre-send decision table, and the rate-limit window counter. Fast, no database.

**Property tests** cover the universally-quantified behaviours listed below.

**Integration tests** run against real PostgreSQL 16 in Docker, started by a session-scoped fixture that applies Alembic migrations. SQLite is never substituted — `FOR UPDATE SKIP LOCKED` does not exist there and the entire concurrency design would go untested. These cover the six required backend scenarios:

1. Three worker replicas against 1,000 seeded due reminders with `FakeMailer`: exactly 1,000 `sent`, zero duplicate successful `delivery_logs` rows.
2. A worker `SIGKILL`ed mid-send: its claimed rows are reclaimed after `claimed_until` lapses and are still delivered.
3. `FakeMailer(failure_rate=1.0)`: retries land at the 1, 5 and 30-minute marks, status becomes `failed` after the third failure, one `delivery_logs` row per attempt.
4. `PUT` moving a `due_at`: old unsent reminders become `cancelled`, new rows exist at the new version, no old-version reminder is ever sent afterwards.
5. A reminder whose computed `send_at` is in the past is never created.
6. A student signing up after a deadline exists receives its future reminders.

Plus: a slow send exceeding `POLL_INTERVAL_SECONDS` but inside `LEASE_SECONDS` is not reclaimed; a title-only edit leaves `version` and every reminder row untouched; an unsubscribe committed against a `claimed` row wins over the worker's terminal write.

**Frontend tests** are deliberately three, with Vitest and React Testing Library, and coverage is explicitly not a goal:

7. The signup form shows field-level validation errors and blocks submit without consent.
8. The deadline list renders UTC timestamps as the correct IST dates.
9. A non-admin visiting `/admin/deadlines` is redirected.

**Schema assertions** run as one integration test reading `information_schema` and `pg_indexes`: every timestamp column is `timestamptz`, every primary key is `bigint` identity, the four required indexes exist with their partial predicates, and the migrated schema matches ORM metadata (guarding against drift, since `create_all` is never used at runtime).

### Property-testing harness

Properties run on **Hypothesis**, pinned to an exact version as a dev-only dependency. Shared strategies live in `tests/strategies.py`: aware UTC datetimes, branches, study years, admission years, password candidates (including multi-byte strings around the 72-byte bcrypt boundary), user populations, deadline cohorts and reminder state tuples. Composite strategies build whole populations so the cohort and claim-selection properties can compare a SQL result against a reference Python predicate over the same generated input.

Settings: a project profile registered in `conftest.py` with `max_examples=200`, `deadline=None` for the database-backed properties (a Postgres round trip blows Hypothesis's default per-example deadline), and `suppress_health_check=[HealthCheck.function_scoped_fixture]` where a property legitimately needs the transactional session fixture. Failures shrink to a minimal counterexample and are persisted in `.hypothesis/` for replay; that directory is gitignored.

Stateful properties (9, 10, 11, 14 — the ones quantified over operation sequences) use `hypothesis.stateful.RuleBasedStateMachine` with the reminder lifecycle as rules and the invariants as `@invariant` methods, rather than hand-generated event lists.

## Correctness Properties

### Property 1: Study-year and admission-year conversion round trip

For every instant `t` and every study year `y` in 1..4, converting `y` to an admission year at `t` and back at `t` yields `y`; and the conversion depends on `t` only through `academic_year_start(t)`, so it is constant within an academic year and increments by exactly one across each 1 July IST boundary.

**Validates: Requirements 1.2, 5.2, 12.4**

### Property 2: Send-time computation

For every `due_at` and every `days_before` in {7, 1}, `send_at_utc(due_at, days_before)` falls at exactly 09:00:00 IST, on the IST calendar date `days_before` days before the IST calendar date of `due_at`, regardless of `due_at`'s own clock time. The SQL expression used by the backfill returns a value identical to the Python helper for every generated input.

**Validates: Requirements 10.1, 10.3**

### Property 3: UTC storage and IST presentation round trip

For every instant stored, reading it back and converting to IST yields the same wall-clock value that was converted in; the API serialises it as an ISO-8601 string with a UTC designator; and the Jinja2 email body renders the same IST wall clock as the API's value converted client-side.

**Validates: Requirements 8.5, 10.2, 19.5**

### Property 4: No reminder is created with a send time in the past

For every deadline and every student, across both the fan-out and the backfill entry points, every reminder row that exists immediately after the operation has `send_at > now()` as evaluated at the moment of insert.

**Validates: Requirements 10.4, 11.3**

### Property 5: Cohort matching equals its reference model

For every generated population of students and every generated deadline cohort, including all four wildcard combinations, the set of students selected by the fan-out statement, the set selected by the backfill statement, and the set computed by a reference Python predicate are identical; and no user with `role = 'admin'`, `subscribed = false` or `email_verified = false` appears in any of them.

**Validates: Requirements 8.1, 9.2**

### Property 6: Fan-out is idempotent

For every deadline and population, running the fan-out statements any number of times produces exactly the same set of reminder rows as running them once, with no duplicate-key error raised.

**Validates: Requirements 9.3**

### Property 7: Claim selection and batch bound

For every generated population of reminder rows, the set returned by the claim query equals the reference predicate (`pending` with `next_attempt_at <= now()`, or `claimed` with `claimed_until < now()`) restricted to the `send_at`-ordered prefix of size `CLAIM_BATCH_SIZE`; and the returned set never contains a row whose status is `sent`, `failed` or `cancelled`.

**Validates: Requirements 14.3, 14.4, 14.5**

### Property 8: The pre-send gate is total and conservative

For every combination of reminder status, reminder version, parent version and parent status, the gate returns exactly one of skip, skip-and-cancel, or send; it returns send only when the reminder is `claimed`, the versions are equal and the parent is `active`; and it never transitions a row out of `sent`, `failed` or `cancelled`.

**Validates: Requirements 15.2, 15.3, 15.4**

### Property 9: No stale-version reminder is ever sent

For every interleaving of deadline edits, cancellations and worker claim-and-send cycles, every entry in the mailer outbox corresponds to a reminder whose `deadline_version` equalled its parent deadline's `version` at the moment of sending, and whose parent was `active` at that moment.

**Validates: Requirements 6.6, 9.5**

### Property 10: Retry schedule and absorbing failure

For every sequence of send outcomes, the `next_attempt_at` set after the n-th consecutive failure is `now()` plus 1, 5 and 30 minutes for n = 1, 2, 3 respectively; `failure_count` reaching 3 sets status `failed`; and once a reminder is `failed` no further sequence of claims can move it to any other status.

**Validates: Requirements 16.1, 16.3**

### Property 11: Counter separation and one log row per attempt

For every sequence of claims, crashes and send outcomes applied to a reminder, `attempts` equals the number of claims performed on it (including reclaims after a crash), `failure_count` equals the number of failed sends only, and the number of `delivery_logs` rows equals the number of attempts that reached the mailer.

**Validates: Requirements 14.8, 16.4, 16.5**

### Property 12: Cancellation maps exactly the unsent statuses

For every reminder status, the cancellation operation used by deadline edit, deadline cancel and unsubscribe maps `pending` and `claimed` to `cancelled` and acts as the identity on `sent`, `failed` and `cancelled`.

**Validates: Requirements 6.5**

### Property 13: Unsubscribe tokens round trip, resist tampering, and never expire

For every student id, the issued token verifies back to that same id; for every single-character mutation of a valid token, and for every token signed with a different secret, verification fails; verification succeeds irrespective of how long ago the token was issued; and applying unsubscribe with the same token any number of times leaves the same state and returns the same response as applying it once.

**Validates: Requirements 13.1, 13.4, 13.5**

### Property 14: Unverified students receive only verification mail

For every sequence of deadline, fan-out and worker operations, the mailer outbox contains no message addressed to a student whose `email_verified` was `false` at send time, other than verification and signup-notice messages.

**Validates: Requirements 2.6**

### Property 15: List endpoints are ordered and bounded

For every generated set of deadlines and reminders, `GET /api/deadlines` returns rows in non-decreasing `due_at` order and `GET /api/reminders` in non-increasing last-attempt order, and neither returns more than 200 rows.

**Validates: Requirements 8.4, 17.4**

### Property 16: Route table invariants

For every route registered on the application, its path begins with `/api`; and for every route the design marks admin-only, a request carrying a student session receives `403` and leaves the database byte-identical.

**Validates: Requirements 4.5, 22.2**

### Property 17: Configuration validation

For every pair of `LEASE_SECONDS` and `MAILER_TIMEOUT_SECONDS`, worker startup succeeds exactly when `LEASE_SECONDS >= 3 × MAILER_TIMEOUT_SECONDS` and otherwise exits non-zero; and for every `SESSION_TTL_SECONDS`, the JWT `exp` and the cookie `Max-Age` derive the same lifetime.

**Validates: Requirements 20.4, 3.2**

### Property 18: Password bounds are measured in the units that matter

For every candidate password, the API accepts it only when its character length is at least 10 and its UTF-8 encoding is at most 72 bytes; in particular every multi-byte string whose character count passes but whose byte count exceeds 72 is rejected rather than silently truncated by bcrypt.

**Validates: Requirements 1.6**

### Property 20: Reset tokens are hashed, time-bounded and single-use

For every generated token, the value stored in `password_reset_tokens.token_hash` never equals the token itself and equals its SHA-256 digest; verification succeeds only while the instant lies inside the one-hour window and fails on either side of it; and no sequence of confirmations succeeds twice with the same token, whatever order the attempts arrive in.

**Validates: Requirements 25.3, 25.6, 25.7**

### Property 19: Rate-limit windows count correctly

For every generated sequence of attempt timestamps and every configured (limit, window) pair, a request is rejected exactly when the number of prior events for the same key within the window is at least the limit, and events older than the window never affect the decision.

**Validates: Requirements 18.2**

## Documented Limits

These go in the README verbatim, not just in this document:

- **At-least-once delivery.** A crash between a successful provider call and the commit that records it duplicates exactly one email. Reducing this further would require either a provider-side idempotency key or two-phase commit, both out of scope.
- **Unsubscribe secret rotation breaks every link ever mailed.** Because unsubscribe tokens never expire by design, rotating `UNSUBSCRIBE_SECRET` invalidates links in inboxes going back to the first send. Rotate only with a dual-secret verification window.
- **No session revocation.** There is no server-side session table and no refresh token, so a stolen cookie remains valid until `SESSION_TTL_SECONDS` elapses. Logout clears the browser's copy only, and a password reset does not sign other sessions out.
- **Scale ceiling.** Fan-out is one statement, but a 100,000-student cohort still writes 200,000 reminder rows per deadline and the single claim query becomes the bottleneck well before the mailer does. The first thing to break is provider throughput at 300 sends/day on Brevo's free tier.
