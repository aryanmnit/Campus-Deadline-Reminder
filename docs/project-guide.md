## 0. How to use this guide

This guide exists so that every part of the Campus Deadline Reminder System can be explained and
defended out loud, including the parts written quickly and the patterns copied before they were
fully understood. It is written against the actual repository. Every claim is anchored to a real
file path, a real function name or a real code excerpt, and every performance figure comes from
`scripts/loadtest.py` rather than from an estimate.

### What is in it

| Section | Subject | Read it when |
| --- | --- | --- |
| 1 | Executive summary, three spoken pitches, resume bullets | First, and again before every interview |
| 2 | Architecture, data flow, trade-offs, failure modes | To answer "why did you build it this way" |
| 3 | Every technology, taught from zero to advanced | To fill gaps in the stack itself |
| 4 | Code walkthrough, file by file | To defend any line someone points at |
| 5 | Schema, indexes, queries, transactions | To answer "which indexes and why" |
| 6 | Build, run, test, deploy, CI | To answer "how do I run this" |
| 7 | 99 questions with model answers, follow-up chains, STAR stories | The night before |
| 8 | Scaling and future work, framed as answers | To answer "how does this reach 100,000 users" |
| 9 | Glossary and a one-page cheat sheet | Thirty minutes before |
| 10 | Seven-day and one-day study plans | To decide what to read next |

### How to read it

Section 3 is a reference, not a novel. Each technology chapter is split into **Beginner**,
**Intermediate** and **Advanced**, so a first pass can skim the first level across every chapter
and a second pass can go deep only where the gaps are.

Sections 4 and 5 are meant to be read with the repository open beside them. The file paths are
exact.

Section 7 is the one to rehearse out loud. Reading an answer silently and saying it under pressure
are different skills, and only the second one is tested.

### Two honest notes about this document

The guide states several limitations of the project plainly, because an interviewer will find
them anyway and the only question is whether they hear them from you first. At-least-once
delivery, no session revocation, local-disk backups and a single VM are all real constraints with
real reasons.

The guide also flags one documentation bug it found: the `README.md` testing section still quotes
278 backend tests, 35 frontend tests and nineteen properties, while the suite today has 331
backend test functions across 33 files, 55 frontend tests and 20 properties. The numbers in this
guide are the counted ones.

## 1. Executive summary

### What the project is

The Campus Deadline Reminder System stores college deadlines and emails the right students
7 days and 1 day before each one. An admin adds a deadline for a cohort, for example third-year
CSE, and the system creates one queued reminder row per eligible student per offset. Background
workers pick those rows up when they come due and send the mail.

The part that makes it more than a CRUD application is the scheduler. There is no Celery, no
Redis and no message broker. PostgreSQL is both the data store and the job queue. Workers take
exclusive, time-limited ownership of reminder rows with a single
`UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED)` statement, so a worker that is
killed mid-send loses nothing: its rows become claimable again once the lease lapses, and
another worker finishes the job.

### The 30-second pitch

Say this when someone asks "tell me about a project".

> It is a campus deadline reminder service. Exam form, fee and placement dates get scattered
> across notices and WhatsApp groups, so students miss them. An admin enters a deadline once and
> the system emails every student in that branch and year, 7 days and 1 day before.
>
> The interesting part is that I built the job scheduler myself instead of using Celery.
> PostgreSQL is the queue. Workers claim due reminders with `FOR UPDATE SKIP LOCKED` under a
> time-limited lease, so several workers share one queue without ever sending the same reminder
> twice, and a worker that dies mid-send does not lose its work. I load-tested it with three
> workers against ten thousand reminders and killed one of them partway through: zero lost, zero
> duplicated.

### The 2-minute pitch

Add this after the 30-second version.

> The data model is built around two decisions that are easy to get wrong.
>
> First, a deadline carries a `version`. If an admin moves a date, the version goes up, every
> unsent reminder from the old version is cancelled, and fresh ones are created. A worker re-reads
> the version immediately before it calls the mail provider, so a reminder for a date that no
> longer exists is never delivered. Editing just the title does not bump the version, because
> re-mailing a thousand students over a typo correction is a bug, not a feature.
>
> Second, I store the admission year, which is the batch year a student joined in, rather than
> their year of study. Year of study goes stale every July when the academic session rolls over.
> Converting at the query boundary means there is no annual promotion job and nothing silently
> targets the wrong students. That conversion is one tested function, and Hypothesis found a real
> bug in my test strategy around the July boundary, which I can talk about.
>
> Reliability comes from three mechanisms. A lease, so a crashed worker's rows are reclaimed
> after it expires. A separate `failure_count` from `attempts`, so crash reclaims do not burn the
> retry budget, with retries at 1, 5 and 30 minutes before the row is marked failed. And a
> conditional terminal write, so an unsubscribe that commits while a send is in flight wins the
> row rather than being overwritten.
>
> Delivery is at-least-once, not exactly-once. If the process dies between a successful provider
> call and the commit that records it, one email can go twice. The provider has no idempotency
> key, so no ordering of my code removes that window. It is documented in the README rather than
> hidden.

### The 5-minute pitch

Add this if they keep asking.

> On the stack: Python 3.12 with FastAPI for the API, SQLAlchemy 2 in async mode, Alembic for
> migrations, PostgreSQL 16, and React 18 with TypeScript and Vite on the front end. It runs as
> four containers on one Azure VM: Postgres, the API, the worker, and nginx serving the built
> bundle. Caddy sits in front and handles TLS with automatic Let's Encrypt certificates.
>
> One architectural choice shapes a lot of the rest: everything is served from a single origin.
> nginx serves the React bundle and reverse-proxies `/api/*` to the API, so the browser only
> ever talks to one host. That removes CORS from the system completely, and it means the session
> JWT can live in an httpOnly, Secure, SameSite=Strict cookie that JavaScript cannot read. There
> is no token in localStorage, and because the cookie is SameSite=Strict on one origin, no CSRF
> token library either. There is a test that fails the build if CORS middleware is ever added.
>
> On correctness: the suite is 331 backend test functions and 55 frontend tests. Twenty of those
> are property-based tests written with Hypothesis, which means instead of asserting on examples I
> assert on a rule, and the library searches for a counterexample. For instance, one property says
> that for every deadline and every offset the computed send time is exactly 09:00 India time on
> the right calendar day, and that the Python helper and the equivalent SQL expression agree for
> every input, since that rule is expressed in both languages and could drift.
>
> Integration tests run against real PostgreSQL in Docker, never SQLite, because `FOR UPDATE SKIP
> LOCKED` does not exist in SQLite and substituting it would leave the entire concurrency design
> untested. There are also tests that police the repository itself: one asserts no dependency
> outside the approved list, one asserts every bind mount in the Compose files resolves to a path
> that exists, one asserts the migrated schema matches the ORM metadata so the two cannot drift.
>
> The honest limitations are at-least-once delivery, no session revocation, so a stolen cookie
> stays valid until it expires, and local-disk-only backups on a single VM. Each of those has a
> known fix and a reason it is not in version one.

### The problem it solves

Deadline information at an Indian engineering college arrives through notice boards, department
WhatsApp groups and word of mouth. A student who mutes a group or misses a notice misses an exam
form window. The cost of missing one is high and the cost of a reminder is near zero, which is
exactly the shape of problem a small scheduled-notification service fits.

The users are an administrator who manages deadlines, and students who sign up with their email,
branch and year of study, see their upcoming deadlines, and can unsubscribe.

### Why the implementation is non-trivial

A naive version of this is a cron job that queries deadlines and sends mail. That version fails
in four ways this one handles.

- **Concurrency.** Two workers must not send the same reminder. Solved with row-level locking and
  `SKIP LOCKED` in `worker/claim.py`, in a single statement with no select-then-update window.
- **Crash recovery.** A worker killed mid-send must not lose its work. Solved with a lease:
  `claimed_until` is set on claim, and an expired lease makes the row claimable again.
- **Change propagation.** A moved deadline must not keep mailing the old date. Solved with
  `deadline_version` on each reminder and a pre-send gate in `worker/send.py:evaluate_gate`.
- **Bounded retries.** A failing mail provider must not spin forever. Solved with
  `failure_count` separate from `attempts`, retries at 1, 5 and 30 minutes, then a terminal
  `failed` status.

Each of those is a question an interviewer can drill into, and each has code behind it rather
than a description.

### Measured results

These numbers come from `scripts/loadtest.py` run against real PostgreSQL with a fake mail
sender. Quote them exactly and do not round them up.

| Scenario | Seeded | Sent | Lost | Duplicated | Elapsed | Throughput |
| --- | --- | --- | --- | --- | --- | --- |
| 3 workers, clean run | 1,000 | 1,000 | 0 | 0 | 6.44s | 155/s |
| 3 workers, one killed mid-run | 1,000 | 1,000 | 0 | 0 | 28.71s | 35/s |
| 3 workers, larger batch | 10,000 | 10,000 | 0 | 0 | 104.78s | 95/s |

The killed-worker run is slower for a reason worth stating: its claimed rows only become
reclaimable once the lease lapses, so the wait is the recovery mechanism working rather than
overhead.

### Resume-ready description

Six technologies, no padding, every number measured.

> **Campus Deadline Reminder System** · React, TypeScript, Python, FastAPI, PostgreSQL, Docker
>
> - Built a PostgreSQL-backed job queue with concurrent workers using `FOR UPDATE SKIP LOCKED`,
>   lease-based crash recovery and a bounded retry schedule, with no broker or scheduler library.
> - Delivered 10,000 reminders across 3 workers with one killed mid-run: 0 lost, 0 duplicated.
> - Verified with 331 backend tests including 20 Hypothesis property tests, plus integration tests
>   against real PostgreSQL; CI runs ruff, mypy strict, the full suite and the load test as a gate.
> - Deployed to a single VM behind Caddy with automatic TLS, serving the API and the React bundle
>   from one origin with an httpOnly SameSite=Strict session cookie and no CORS.

The phrase doing the work is "0 lost, 0 duplicated", because it is a measured number most
candidates cannot produce for a project of this kind.

### Project facts at a glance

| Fact | Value |
| --- | --- |
| HTTP endpoints | 17 (16 router routes plus `/api/health`) |
| Database tables | 7 |
| Alembic migrations | 2 |
| Backend test functions | 331 across 33 test files |
| Frontend tests | 55 |
| Hypothesis properties | 20 |
| Runtime Python dependencies | 12, all exact-pinned |
| Runtime JavaScript dependencies | 3 (`react`, `react-dom`, `react-router-dom`) |
| Containers in production | 5 (postgres, api, worker, web, caddy) |
| Worker replicas in production | 1 (3 is the load-tested figure) |
| Live URL | https://campus-deadlines.duckdns.org |

## 2. Architecture

The system does one thing: it stores college deadlines and emails the right students 7 days and 1 day before each one. The architecture follows from two constraints. The data is small, and the delivery must not drop a message. A dropped reminder is the only failure a student notices, so the design spends its complexity budget on delivery and nowhere else.

There are five long-running processes and one external dependency: Caddy, nginx, the FastAPI application, one or more queue workers, PostgreSQL, and Brevo, a transactional email provider reached over HTTPS. **Transactional email** means one message sent to one recipient in response to an event, as opposed to a bulk campaign. There is no Redis, no Celery, no Kafka and no SQS. PostgreSQL is both the data store and the job queue.

### 2.1 Component diagram

```text
                      +------------------------+
                      |        browser         |
                      |  React 18 SPA, Vite    |
                      |  one origin only       |
                      +-----------+------------+
                                  |
                                  |  HTTPS 443  (campus-deadlines.duckdns.org)
                                  v
         +--------------------------------------------------+
         |  caddy                                           |
         |  image: campus-deadline-reminder-caddy           |
         |  the ONLY container publishing 80 and 443        |
         |  TLS termination, Let's Encrypt, HSTS, CSP       |
         |  GET /healthz on :80 answers 200 "ok"            |
         |  volumes: caddy_data (certs), caddy_config       |
         +---------------------------+----------------------+
                                     |
                                     |  HTTP, compose network, upstream `web:80`
                                     v
         +--------------------------------------------------+
         |  web   (nginx:1.27-alpine)                        |
         |  serves /usr/share/nginx/html  (the Vite bundle)  |
         |  location /api/  ->  proxy_pass http://api:8000   |
         |  published on 127.0.0.1:8080 only                 |
         +------------------+-------------------------------+
                            |
                            |  /api/*
                            v
   +-------------------------------+        +--------------------------------+
   |  api                          |        |  worker  x N replicas          |
   |  uvicorn api.main:app :8000   |        |  python -m worker.loop         |
   |  never publishes a port       |        |  claim -> gate -> send -> log  |
   |  writes deadlines + fan-out   |        |  holds no state but a flag     |
   +---------------+---------------+        +-----+--------------------+-----+
                   |                              |                    |
                   | psycopg3 (async)             | psycopg3 (async)   | HTTPS
                   v                              v                    v
   +----------------------------------------------------+   +----------------------+
   |  postgres:16                                       |   |  Brevo               |
   |  published on 127.0.0.1:5432 only                  |   |  POST /v3/smtp/email |
   |  volume: postgres_data -> /var/lib/postgresql/data |   |  api.brevo.com       |
   |                                                    |   +----------+-----------+
   |  THE data store AND THE job queue. No broker.      |              |
   |  tables: users, deadlines, reminders,              |              v
   |          delivery_logs, verification_tokens,       |   +----------------------+
   |          password_reset_tokens, rate_limit_events  |   |   student inbox      |
   +----------------------------------------------------+   +----------------------+
```

The `migrate` service is absent from that picture because it is not long-running. It is a one-shot container that runs `alembic upgrade head` and exits, and the other Python services wait for it to exit zero.

### 2.2 Request lifecycle

Two paths matter. The write path runs when an admin creates a deadline. The send path runs on a timer, with no request behind it at all.

```text
WRITE PATH  (synchronous, one HTTP request, one transaction)

browser          caddy        nginx          api                      postgres
   |               |            |              |                          |
   |  POST /api/deadlines       |              |                          |
   |-------------->|            |              |                          |
   |               |  proxy     |              |                          |
   |               |----------->|              |                          |
   |               |            | proxy_pass   |                          |
   |               |            |------------->|                          |
   |               |            |              | require_admin (cookie)   |
   |               |            |              |------------------------->| SELECT users
   |               |            |              | create_deadline          |
   |               |            |              |------------------------->| INSERT deadlines
   |               |            |              | fan_out_deadline         |
   |               |            |              |------------------------->| INSERT..SELECT (7)
   |               |            |              |------------------------->| INSERT..SELECT (1)
   |               |            |              | get_session commits      |
   |               |            |              |------------------------->| COMMIT
   |  201 + DeadlineResponse    |<-------------|                          |
   |<--------------|<-----------|              |                          |

SEND PATH  (asynchronous, no request, one transaction per reminder)

worker                         postgres                 Brevo        inbox
   |                              |                        |            |
   | claim_batch                  |                        |            |
   |----------------------------->| UPDATE..FOR UPDATE     |            |
   |                              | SKIP LOCKED RETURNING  |            |
   |<-----------------------------|                        |            |
   | COMMIT (ownership is real)   |                        |            |
   |----------------------------->|                        |            |
   |   -- per reminder, new transaction --                 |            |
   | read_context                 |                        |            |
   |----------------------------->| SELECT r JOIN d JOIN u |            |
   | evaluate_gate (pure)         |                        |            |
   | send_reminder_email          |                        |            |
   |------------------------------------------------------>| POST       |
   |                              |                        |----------->|
   |<------------------------------------------------------| 201        |
   | UPDATE reminders SET 'sent'  |                        |            |
   |----------------------------->| AND status='claimed'   |            |
   | INSERT delivery_logs         |                        |            |
   |----------------------------->|                        |            |
   | COMMIT                       |                        |            |
   |----------------------------->|                        |            |
```

The gap between the Brevo response and the commit is the entire correctness story of this system. Section 2.8 states exactly how wide it is and why it cannot be closed here.

### 2.3 Trace A: an admin creates a deadline

An admin submits the form at `/admin/deadlines`. The browser issues `POST /api/deadlines` with a JSON body and the session cookie, through `web/src/api/client.ts`, which is the only module in the frontend that knows an API URL.

Caddy accepts the TLS connection and proxies to `web:80`, adding `X-Forwarded-Proto`, `X-Forwarded-For` and `Host`. nginx matches `location /api/` in `infra/nginx.conf` and forwards to `http://api:8000/api/deadlines`.

FastAPI resolves dependencies before the handler body runs. `api/deps.py:get_session` opens one `AsyncSession` for the request. `api/deps.py:get_current_user` reads the `session` cookie, verifies the JWT with `api/security.py:decode_session_token`, and loads the `users` row. `api/deps.py:require_admin` rejects anything other than `role = 'admin'` with 403. The React app also hides admin routes, but that is navigation, not security. The server check is the one that counts.

`api/routers/deadlines.py:create_deadline` then runs:

```python
at = now_utc()
_require_future(payload.due_at, at)
target_admission_year = (
    admission_year_from_study_year(payload.study_year, at)
    if payload.study_year is not None
    else None
)
deadline = Deadline(..., version=1, status="active")
session.add(deadline)
await session.flush()
await fan_out_deadline(
    session,
    deadline_id=deadline.id,
    version=deadline.version,
    due_at=deadline.due_at,
    branch=deadline.branch,
    target_admission_year=deadline.target_admission_year,
    now=at,
)
```

Three things happen in that order for reasons.

`_require_future` rejects a past `due_at` with 422. A deadline in the past produces no reminders at all, and a deadline with no reminders is indistinguishable from a broken fan-out. That is the exact bug the system exists not to have, so it is refused at the boundary.

`admission_year_from_study_year` converts the admin's "3rd year" into a batch year once, at creation, and the result is frozen in `deadlines.target_admission_year`. The API and the UI speak study year. The database stores admission year. Section 2.4 explains why.

`session.flush()` sends the `INSERT` so that `deadline.id` exists, without committing. The fan-out then runs inside the same transaction as the insert, so a deadline without its reminders never becomes visible to anybody.

`api/fanout.py:fan_out_deadline` loops over `DAYS_BEFORE`, which is `(7, 1)` in `api/constants.py`. The loop is over two integers, not over students. For each offset it computes `api/timeutil.py:send_at_utc(due_at, days_before)`, which takes the IST calendar date of the deadline, subtracts the offset in days, pins the clock to 09:00 IST, and converts back to UTC. An offset whose computed `send_at` is not strictly in the future is skipped entirely, so no row is created that could never fire. For each surviving offset it executes `FAN_OUT_SQL`:

```sql
INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before,
                       send_at, next_attempt_at, status, attempts, failure_count)
SELECT CAST(:deadline_id AS bigint), u.id, CAST(:version AS integer),
       CAST(:days_before AS smallint), CAST(:send_at AS timestamptz),
       CAST(:send_at AS timestamptz), 'pending', 0, 0
  FROM users u
 WHERE u.role = 'student' AND u.subscribed AND u.email_verified
   AND (CAST(:branch AS varchar(8)) IS NULL OR u.branch = CAST(:branch AS varchar(8)))
   AND (CAST(:target_admission_year AS smallint) IS NULL
        OR u.admission_year = CAST(:target_admission_year AS smallint))
ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO NOTHING
```

The rows the request writes are therefore exactly these. One row in `deadlines` with `version = 1` and `status = 'active'`. Up to two rows in `reminders` per matching student, one for `days_before = 7` and one for `days_before = 1`, each with `status = 'pending'`, `attempts = 0`, `failure_count = 0`, and `next_attempt_at` equal to `send_at`. Nothing else. No row goes into `delivery_logs` at write time, because nothing has been attempted yet.

`fan_out_deadline` returns the rows inserted, summed across offsets through `api/db.py:execute_rowcount`. `session.refresh(deadline)` reloads the server defaults, and `_to_response` converts `target_admission_year` back to a study year for the response body. The commit happens in `api/deps.py:get_session` after the handler returns, so an exception anywhere above rolls back the deadline and its reminders together.

The partial index `users_cohort_idx` covers the `WHERE` clause of that statement exactly. It is declared in `api/models.py` as an index on `(branch, admission_year)` with `postgresql_where=text("subscribed AND email_verified AND role = 'student'")`, so admins and unverified or unsubscribed students are not in the index at all.

### 2.4 Trace B: a reminder reaches an inbox

No request triggers this. `worker/loop.py:Worker.run_forever` is a loop. Each pass calls `Worker.claim_and_process_once`, and sleeps `POLL_INTERVAL_SECONDS` only when the last pass claimed nothing.

**Step 1, claim.** `claim_and_process_once` opens a session and calls `worker/claim.py:claim_batch` with `CLAIM_BATCH_SIZE` and `LEASE_SECONDS`. That function runs one statement:

```sql
UPDATE reminders
   SET status = 'claimed',
       claimed_until = now() + make_interval(secs => CAST(:lease_seconds AS double precision)),
       attempts = attempts + 1,
       updated_at = now()
 WHERE id IN (
       SELECT id FROM reminders
        WHERE (status = 'pending' AND next_attempt_at <= now())
           OR (status = 'claimed' AND claimed_until < now())
        ORDER BY send_at
        LIMIT CAST(:batch_size AS integer)
        FOR UPDATE SKIP LOCKED
       )
RETURNING id, deadline_id, user_id, deadline_version, days_before,
          send_at, next_attempt_at, attempts, failure_count, claimed_until
```

`FOR UPDATE SKIP LOCKED` tells PostgreSQL to take row locks on the selected rows and to pass over any row another transaction already has locked, rather than waiting for it. That is what lets replicas run the identical statement at the same time and come away with disjoint batches. There is no select-then-update path anywhere in the repository. Two workers reading the same rows and then writing them is precisely the race this removes.

The predicate has two branches and no mention of terminal statuses. A row is claimable while it is `pending` with a due `next_attempt_at`, or `claimed` with a lapsed `claimed_until`. `sent`, `failed` and `cancelled` fall outside both branches, so they need no exclusion clause. The second branch is the crash-recovery mechanism, stated as data rather than as a background sweeper process.

`claim_batch` sorts the returned batch by `(send_at, id)` in Python. The `ORDER BY` inside the subquery decides which rows get claimed, the oldest due first. `UPDATE ... RETURNING` makes no promise about the order the rows come back in, so the sort is redone on the result. A backlog then drains in the order it accumulated.

`claim_and_process_once` commits immediately after the claim. Ownership is not real until that transaction lands.

**Step 2, per-reminder transaction.** The loop then opens a fresh session for each claimed reminder and calls `worker/send.py:process_reminder` inside it. One transaction per reminder, so a single bad row cannot poison a whole batch. The `try/except` around it rolls back and logs `"reminder %s raised; leaving it to the lease"`, which leaves the row `claimed` with a live lease and lets the lease expiry reclaim it.

**Step 3, the pre-send gate.** `process_reminder` first calls `read_context`, one `SELECT` joining `reminders` to `deadlines` and `users`, which re-reads the reminder's status, the reminder's `deadline_version`, the parent deadline's `version` and `status`, the title, description, `due_at`, cohort columns, and the student's email, name and `subscribed` flag. It then calls the pure function `evaluate_gate`:

```python
if reminder_status != "claimed":
    return GateDecision.SKIP
if reminder_version != deadline_version:
    return GateDecision.CANCEL
if deadline_status != "active":
    return GateDecision.CANCEL
return GateDecision.SEND
```

`SKIP` leaves the row alone, because somebody else owns it or a cancellation already took it. `CANCEL` runs `_MARK_CANCELLED_SQL` and supersedes the row, because its deadline moved or was cancelled. `SEND` is returned only when the reminder is still claimed, its version matches its parent exactly, and the parent is active. The function is total over every combination of its four inputs, and Property 8 in `tests/test_property_08_pre_send_gate.py` asserts that with Hypothesis.

**Step 4, the send.** `process_reminder` computes the audience string, mints a fresh unsubscribe token with `api/security.py:create_unsubscribe_token(reminder.user_id, secret=settings.unsubscribe_secret)`, and calls `api/notifications.py:send_reminder_email`. That renders `reminder.html` and `reminder.txt` from `api/mailer/templates/` through Jinja2 with `StrictUndefined`, formats every timestamp in IST with the `ist` filter, builds the subject as `Reminder: {title} is due {phrase}` where the phrase is `tomorrow` or `in 7 days`, and calls `Mailer.send`.

In production that is `api/mailer/brevo.py:BrevoMailer.send`, which POSTs to `https://api.brevo.com/v3/smtp/email` with the `api-key` header and a JSON body carrying `sender`, `to`, `subject`, `htmlContent` and `textContent`, under an `httpx.AsyncClient` with `MAILER_TIMEOUT_SECONDS` as its timeout. An `httpx.HTTPError` or any status code at or above 400 raises `SendFailed`, with the response body truncated to 500 characters so it can be stored and read later.

**Step 5, the terminal write.** On success two statements run. `_MARK_SENT_SQL` sets `status = 'sent'`, clears `claimed_until`, and carries `AND status = 'claimed'` in its `WHERE` clause. That condition is the point. If an unsubscribe or a cancellation committed while the provider call was in flight, that writer already moved the row to `cancelled`, and this update matches zero rows rather than overwriting it. Then `_LOG_SQL` inserts the `delivery_logs` row:

```sql
INSERT INTO delivery_logs (reminder_id, attempted_at, result, error_message)
VALUES (CAST(:reminder_id AS bigint), CAST(:attempted_at AS timestamptz),
        :result, :error_message)
```

with `result = 'sent'` and `error_message = NULL`. The log row is written even when the conditional status update matched nothing, because the message really was delivered and the record has to say so. `delivery_logs` is append-only and has no `updated_at` column by design, and `tests/test_schema.py::test_append_only_tables_have_created_at_only` enforces that.

`Worker.claim_and_process_once` commits the transaction, logs `reminder %s -> %s` with the outcome, and moves to the next reminder in the batch.

**On failure.** `SendFailed` is caught. `failure_count` is incremented and `retry_delay` looks up `RETRY_INTERVALS_MINUTES`, which is `(1, 5, 30)` minutes. `_SCHEDULE_RETRY_SQL` returns the row to `pending` with `next_attempt_at` moved forward, so the claim query picks it up again at the right time. Once `failure_count` reaches `MAX_SEND_FAILURES`, which is 3, `_MARK_FAILED_SQL` makes the row terminally `failed`. Either way a `delivery_logs` row with `result = 'failed'` and the truncated provider message is written, which is what `GET /api/reminders?status=failed` shows an admin.

### 2.5 Why this architecture

Every choice below was made against an alternative. The trade-off is stated, not hidden.

#### PostgreSQL as the queue, not Redis, Celery, Kafka or SQS

The alternatives were Redis with a list or stream, Celery with a Redis or RabbitMQ broker, Kafka, and Amazon SQS.

Redis as a broker means two durability stories. A reminder would exist as a row in PostgreSQL and as a message in Redis, and Redis with default persistence can lose the last second of writes while PostgreSQL's write-ahead log does not. Reconciling the two after a crash is more code than the claim query. Celery adds the same split plus a large dependency and its own result backend. Kafka is a log for high-volume streams needing replay and consumer groups, and one broker wants more memory than this VM has in total. SQS is managed and durable, but it is at-least-once with a visibility timeout, the same guarantee the lease already gives, and it would put the queue outside the database so a deadline and its reminders could no longer be written in one transaction.

What PostgreSQL gives instead is one transaction boundary. The deadline row and its reminder rows commit together or not at all. The claim, the status change and the delivery log commit together or not at all. There is one thing to back up, one thing to monitor and one connection string.

The cost is honest. Polling is not push, so a reminder can sit up to `POLL_INTERVAL_SECONDS` past its due time, five seconds by default. Every claim writes, so the queue produces dead tuples that `VACUUM` has to reclaim, and the `reminders` table carries write amplification a broker would not. The measured ceiling is 155 reminders a second with three workers on a laptop. A broker would go faster. For a few hundred reminders a day it does not need to.

#### The database as the only stateful component

The alternative is state spread across processes: an in-memory rate limiter in the API, an in-memory scheduler in the worker, a session store, a cache.

Everything that would have been in-process memory is a table instead. Rate limiting is `rate_limit_events`, counted in a window by `api/ratelimit.py` and pruned by the worker every 120 idle polls. Verification and reset tokens are rows, stored as SHA-256 hashes so a leaked dump yields no usable links. The queue is `reminders`. The audit trail is `delivery_logs`.

The benefit is that any process can be killed at any moment and restarted with no warm-up and no lost state. `worker/loop.py:Worker` says so in its own docstring: it "owns no state beyond its shutdown flag". The API is the same. That is what makes `restart: always` a complete recovery strategy rather than a hope.

The cost is a database round trip on paths that could have been memory. Rate limiting costs a `SELECT count(*)` and an `INSERT` per login attempt. At this traffic level that is cheaper than the failure mode it removes, which is a rate limiter that resets every deploy.

#### A single origin behind nginx, not CORS

The alternative is the common arrangement: the SPA on one origin, the API on another, and `CORSMiddleware` with an allowlist.

nginx serves the built bundle from `/usr/share/nginx/html` and reverse-proxies `/api/*` to `http://api:8000` from the same origin. The browser therefore never makes a cross-origin request, so there is nothing for CORS to allow. `api/main.py` registers no CORS middleware at all, and its module docstring records that as deliberate.

Three things fall out of this. The session cookie can be `SameSite=Strict`, because the API is same-site with the page. No CSRF token library is needed, since `SameSite=Strict` means the browser will not attach the cookie to a request initiated from another site. There is no allowlist to misconfigure, and no `allow_origins=["*"]` waiting to be pasted in during a late-night debugging session.

The cost is that the frontend cannot be served from a CDN on a different hostname without reopening the question, and local development needs the Vite dev server to proxy `/api` to port 8000 to keep the URL shape identical. `web/vite.config.ts` does that.

This is enforced rather than documented, by `tests/test_single_origin.py` and by a CI step that sends an `Origin: https://elsewhere.example` header at a running container. Section 6.6 lists what each asserts.

#### An httpOnly, SameSite=Strict cookie, not a bearer token in localStorage

The alternative is a JWT in `localStorage` and an `Authorization: Bearer` header, which is what most tutorials show.

`api/routers/auth.py:_set_session_cookie` sets the session with `httponly=True`, `secure=settings.cookie_secure`, `samesite="strict"`, `path="/"` and `max_age=settings.session_ttl_seconds`. A token in `localStorage` is readable by any JavaScript that runs on the page, so one cross-site scripting hole exports every session. An `httpOnly` cookie is not readable by JavaScript at all, so the same hole lets an attacker act as the user in that tab but not walk away with the credential.

The cost is that the frontend cannot read its own identity from the token. That is why `GET /api/auth/me` exists. The React app has no other way to learn its role, and `web/src/session.tsx` calls it on load. The second cost is that cookies ride along automatically, which is the CSRF exposure, closed here by `SameSite=Strict` and the single origin rather than by a token library.

One variable drives both lifetimes. `SESSION_TTL_SECONDS` sets the JWT `exp` in `api/security.py:create_session_token` and the cookie `Max-Age` in the same call site, so the two cannot drift. Property 17 in `tests/test_property_17_config.py` asserts that.

#### Storing admission_year, not year of study

The alternative is a `year_of_study` column holding 1 to 4.

A year of study is wrong for part of every year. Every July the Indian academic session rolls over and every row in that column becomes stale at once. Fixing it means an annual promotion job, which means a cron entry that has to run, succeed, and not run twice.

`admission_year` is the batch year and never changes. `api/timeutil.py:study_year_from_admission_year` and `admission_year_from_study_year` convert at the API boundary, using `academic_year_start`, which treats July onwards as the session that starts that calendar year. There is no promotion job, and nothing breaks at the rollover.

A deadline's cohort is frozen the same way. `create_deadline` converts the admin's study year to `target_admission_year` once and stores that, so "3rd year" keeps meaning the same students after the session turns.

The cost is a conversion at every boundary and a value in the database that nobody speaks out loud. Property 1 in `tests/test_property_01_year_conversion.py` asserts the round trip for every instant and every study year from 1 to 4. Hypothesis earned its place on this one: it shrank to `2026-07-01 00:00 UTC` and `2027-06-30 19:00 UTC` and showed that an academic session window defined in UTC straddles the July boundary in IST, because 19:00 UTC on 30 June is already 1 July in India.

#### Versioned deadlines, not mutating reminders in place

The alternative is to `UPDATE` the existing reminder rows when a deadline's date changes.

`deadlines.version` starts at 1. `api/routers/deadlines.py:replace_deadline` bumps it only when `due_at`, `branch` or the cohort year changed. A title or description edit changes neither the version nor the reminders, because re-mailing a student over a corrected typo is a bug.

When the version does change, three things happen in one transaction: the version increments, `cancel_unsent_for_deadline(below_version=new_version)` moves every unsent reminder of a prior version to `cancelled`, and `fan_out_deadline` inserts a fresh set at the new version. Already-sent rows are left untouched as a delivery record.

Mutating in place cannot do that safely. A worker may be holding a claim on the row at that instant, having already read the old `send_at` and already called the provider. With versions, the worker's pre-send gate re-reads the parent version, sees a mismatch, and returns `CANCEL` instead of sending. The reminder's version is the fact that tells the worker its work is stale.

The cost is extra rows. A deadline edited three times leaves three generations of reminder rows, most of them `cancelled`. At this data volume that is cheap, and it doubles as an audit trail of what was scheduled when.

#### Set-based fan-out, not a Python loop

The alternative is `for student in students: session.add(Reminder(...))`.

`fan_out_deadline` runs one `INSERT ... SELECT` per `days_before` value, so two statements per deadline regardless of cohort size. A Python loop over 5,000 students would be 5,000 round trips, each with its own parse, plan and network latency. The set-based version does the same work inside the database with the cohort predicate pushed into the `WHERE` clause and served by `users_cohort_idx`.

Idempotence comes free. `ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO NOTHING` against the unique index `reminders_identity_key` makes a re-run after a partial failure safe. Property 6 asserts that re-running the fan-out inserts nothing the second time.

The cost is that the eligibility rule now exists in SQL as well as Python, and the send-time rule exists twice: once in `api/timeutil.py:send_at_utc` for the deadline direction, and once as the `SEND_AT_SQL` expression in `api/fanout.py` for the backfill direction, where many deadlines are processed in one statement. Duplicated logic can diverge, so Property 2 asserts the Python and SQL forms agree for every generated input.

The backfill direction has one deliberate asymmetry. `BACKFILL_SQL` uses `ON CONFLICT ... DO UPDATE ... WHERE reminders.status = 'cancelled'` rather than `DO NOTHING`, because unsubscribing cancels a student's queued reminders and those rows keep occupying the unique key. A plain `DO NOTHING` made re-subscribing a silent no-op. That was a real bug, found by a property test, and it is the reason the clause looks the way it does.

#### One VM, not managed services

The alternative is RDS or Azure Database for PostgreSQL, a container service, a managed queue and a load balancer.

The deployment is one Azure B2ts_v2: 2 vCPU, 1 GiB of RAM, a 2 GB swap file, Ubuntu 22.04, East Asia, serving `https://campus-deadlines.duckdns.org`. Five containers share that gibibyte. Managed PostgreSQL alone would cost more per month than the whole VM, for a database whose working set is a few thousand rows.

What a single VM buys beyond price is that the entire system is reproducible from the committed Compose files. `make deploy` is the only supported update path, and it is `git pull`, build, migrate, restart. There is no console state, no clicked-together configuration, and nothing in the running system that is not in the repository.

The costs are real and should be stated plainly in an interview. There is no redundancy: the VM is a single point of failure for everything. Backups are local disk only, so they protect against a bad migration or a mistaken `DELETE`, not against losing the VM. Vertical scaling stops at whatever the hypervisor will sell. Memory is tight enough that every service needs a cap, which Section 6.4 covers.

### 2.6 Where state lives

Four places hold state. Everything else is replaceable at any moment.

- **`postgres_data`**, a named Docker volume mounted at `/var/lib/postgresql/data`. Every row the system owns lives here: users, deadlines, the reminder queue, delivery logs, verification and reset token hashes, and rate-limit events. Losing this volume loses the product. It is the only thing `infra/backup.sh` dumps.
- **`caddy_data`**, mounted at `/data`, holding the Let's Encrypt certificates, the ACME account key and the JSON access log. Losing it means re-issuing certificates, and Let's Encrypt rate-limits that, which is why the volume is declared and why the comment in `infra/docker-compose.prod.yml` says so. `caddy_config` sits beside it for Caddy's own autosave configuration.
- **The session cookie in the browser.** The server keeps no session table, so the cookie is the session. The consequence is stated under Section 8: there is no revocation.
- **`./backups`**, a bind mount into the postgres container at `/backups`, plus the gzipped dumps on the VM's disk. `.gitkeep` keeps the directory in git while `.gitignore` excludes the dumps, and `tests/test_compose_paths.py` asserts both.

Nothing else holds state. The `api` container holds a connection pool and nothing else. A `worker` container holds its shutdown flag and a poll counter. The `web` container holds a static bundle baked into the image at build time. The `migrate` container exits. Caddy's certificates are the one exception to "any container can be destroyed", and even they are re-obtainable at the cost of a rate-limit slot.

That property is what makes the recovery story short. For four of the five long-running services, recovery is "start it again".

### 2.7 How the components talk

Everything inside the stack talks over the Compose network `campus-deadline-reminder_default`, created by the project name `campus-deadline-reminder` declared at the top of both compose files. Service names are the hostnames. Caddy dials `web:80`, nginx dials `api:8000`, and the API and workers dial `postgres:5432`.

Name resolution goes through Docker's embedded DNS server at **127.0.0.11**. Docker puts that address in each container's `/etc/resolv.conf` and resolves service names from its own records, forwarding anything else to the host's resolvers. The address is a loopback address inside the container's network namespace, so it is not reachable from anywhere else.

`infra/nginx.conf` has to name that resolver explicitly:

```nginx
location /api/ {
    resolver 127.0.0.11 valid=10s ipv6=off;
    set $api_upstream http://api:8000;
    proxy_pass $api_upstream$request_uri;
    proxy_http_version 1.1;
    ...
}
```

Three deliberate details are in those three lines.

nginx resolves a **literal** upstream in `proxy_pass` once, at startup, and caches the address for the life of the worker process. Docker assigns a new IP when a container is recreated, so `docker compose up -d api` after a code change left nginx proxying to an address nothing was listening on, and every request returned 502 until nginx was restarted too. Putting the upstream in a variable defers resolution to request time. `valid=10s` caps how long an answer is cached. `ipv6=off` stops nginx asking for an AAAA record that Docker's DNS will not usefully answer.

nginx does not append the location's URI to the target when `proxy_pass` contains a variable, which is a documented behavioural difference and not a bug. `$request_uri` is therefore appended explicitly, which preserves the `/api` prefix the FastAPI routers expect. Every router declares its own prefix, for example `APIRouter(prefix="/api/deadlines")`, and Property 16 asserts that every registered route is `/api`-prefixed.

The proxy timeouts are set above the mailer timeout: `proxy_connect_timeout 5s`, `proxy_send_timeout 30s`, `proxy_read_timeout 30s`. An admin action that triggers a fan-out must not be cut off mid-transaction.

`X-Forwarded-For` is set with `$proxy_add_x_forwarded_for`, and `api/deps.py:client_ip` reads only the left-most entry. That is safe only because the API is never exposed except behind this proxy, and the comment in `deps.py` says exactly that.

Caddy re-resolves `web` through Docker's DNS on each dial, so recreating the web container does not need Caddy restarted either. `tests/test_deployment.py::test_nginx_resolves_the_api_at_request_time` asserts the nginx half, and smoke-test check 18 in the README verifies it against the live site.

Only two paths leave the host: the browser talking to Caddy over TLS on 443, and a worker talking to `https://api.brevo.com/v3/smtp/email` outbound.

### 2.8 Failure modes

| Failure | Detection path | Recovery path |
| --- | --- | --- |
| Worker crash, including `SIGKILL` | The reminder stays `status = 'claimed'` with `claimed_until` in the past. Compose reports the container restarting. `make prod-logs SERVICE=worker` shows the gap. | No operator action. The second branch of `CLAIM_SQL` in `worker/claim.py`, `status = 'claimed' AND claimed_until < now()`, reclaims the row once the lease lapses. `restart: always` brings the container back. Measured: 1,000 reminders, 3 workers, one `SIGKILL`ed mid-run, 1,000 sent, 0 lost, 0 duplicated, 28.71s, 35/s. The slower rate is the 6-second lease being waited out, which is the mechanism working. Covered by `tests/test_worker_concurrency.py::test_a_killed_worker_releases_its_reminder_after_the_lease_lapses`. |
| Mailer outage or provider rejection | `BrevoMailer.send` raises `SendFailed` on any `httpx.HTTPError` or any status at or above 400. A `delivery_logs` row with `result = 'failed'` and the truncated provider message is written. `GET /api/reminders?status=failed` is the admin view, defaulting to failures. | `process_reminder` returns the row to `pending` with `next_attempt_at` at 1, then 5, then 30 minutes out, from `RETRY_INTERVALS_MINUTES`. The third failure is terminal and the row becomes `failed`. A terminally failed reminder needs a human: there is no automatic re-queue, and that is a deliberate limit rather than an oversight. |
| Database restart | `pool_pre_ping=True` in `api/db.py:create_engine` costs one round trip per checkout and discards connections the restart killed. The worker's `run_forever` catches the exception, logs `"claim cycle failed; backing off"`, and sleeps `POLL_INTERVAL_SECONDS`. The compose healthcheck `pg_isready -U ... -d ...` runs every 3s with 20 retries. | Automatic. Claims in flight were never committed, so they roll back and the rows stay `pending`. Committed claims keep their lease and are reclaimed when it lapses. `restart: always` plus `depends_on: postgres: condition: service_healthy` handles ordering on a cold start. |
| Caddy certificate failure | `infra/deploy.sh` step 6 polls `https://$SITE_DOMAIN/api/health` for 90 seconds and exits non-zero with a pointer to `logs caddy --tail 50`. The container healthcheck probes `http://127.0.0.1:80/healthz` with `--max-redirect=0`, so it reports on the Caddy process rather than on a redirect chain. | Fix the cause, which on a first deploy is almost always DNS not yet resolving to the VM, then re-run `make deploy`. `caddy_data` preserves the ACME account key across restarts. The commented `acme_ca` staging line in `infra/Caddyfile` exists for testing against Let's Encrypt's staging CA, because the production CA rate-limits five failures per account per hostname per hour. The old certificate keeps serving while renewal retries, so an expiring certificate is not an outage until it actually expires. |
| VM reboot | Nothing reports it. The site is simply down until Docker comes back, and `make prod-ps` is how you look. | `restart: always` on postgres, api, worker, web and caddy. `migrate` carries `restart: "no"` so it does not re-run on boot. `postgres_data` and `caddy_data` survive, so the stack comes back with its data and its certificate. The swap file is in `/etc/fstab`, so it survives too. |
| Disk full | `pg_isready` keeps succeeding while writes start failing, so the first symptom is usually a 500 from the API. There is no disk monitor. This is the weakest spot in the operational story. | Three things bound growth already: `infra/backup.sh` prunes dumps older than 14 days, Caddy's access log rolls at 10 MiB keeping 5 files, and `log_min_duration_statement=1000` keeps the Postgres log to slow queries only. Recovery is manual: delete dumps, `docker image prune`, `VACUUM`. Section 8 lists a disk check as the first thing to add. |
| A deadline edited mid-send | The worker's gate catches it. `read_context` re-reads the parent's `version` and `status` inside the send transaction, and `evaluate_gate` returns `CANCEL` on a version mismatch or a cancelled parent. | The reminder is marked `cancelled` and never sent. If the edit commits after the gate passed but while the provider call is in flight, `_MARK_SENT_SQL`'s `AND status = 'claimed'` means the cancellation keeps the row and the status update matches nothing. The email still goes out, because it has already left, and the `delivery_logs` row still records it. Property 9 asserts across interleavings of edits, cancellations and worker cycles that no message in the outbox corresponds to a stale version. `tests/test_worker_concurrency.py::test_an_unsubscribe_committed_mid_send_wins_the_row` covers the unsubscribe form of the same race. |

Two configuration guards sit in front of this table, both failing at startup rather than at runtime. `api/config.py:validate_worker_config` refuses to start the worker when `LEASE_SECONDS < 3 * MAILER_TIMEOUT_SECONDS`, because a lease that expires mid-send lets a second worker claim the same reminder and manufactures the exact duplicate the design works to avoid. `validate_runtime_config` refuses to start either service without `DATABASE_URL`, `JWT_SECRET` and `UNSUBSCRIBE_SECRET`, and under `ENVIRONMENT=production` it additionally refuses `MAILER_BACKEND=fake`, `COOKIE_SECURE=false` and a plain-HTTP `APP_BASE_URL`. The fake mailer check is the one that matters most: a fake mailer in production looks exactly like a working system that delivers nothing, which is the worst possible failure for a reminder service.

### 2.9 The consistency model

**Delivery is at-least-once.** Every reminder is delivered one or more times. It is never silently dropped, and it is not guaranteed to arrive exactly once.

The exact window is this. `worker/send.py:process_reminder` awaits `send_reminder_email`, which returns only after Brevo has accepted the message. The worker then executes `_MARK_SENT_SQL` and the `delivery_logs` insert, and `worker/loop.py:claim_and_process_once` commits. If the worker process dies after Brevo accepted the message and before that commit lands, the database still shows the row as `claimed` with a live lease and holds no delivery log. When the lease lapses, the second branch of the claim query reclaims the row. The gate re-reads it, finds it `claimed` with a matching version and an active parent, returns `SEND`, and the student gets the same email twice.

The window is bounded by one network round trip plus two statements plus one commit. It is small. It is not zero.

No ordering of this code removes it. The two systems that must agree are PostgreSQL and Brevo, and there is no transaction spanning both. Committing the status before the send turns the duplicate into a loss, which is strictly worse for a reminder service: a student who gets two emails is mildly annoyed, a student who gets none misses a fee deadline. Writing an intent row before the send and reconciling after still leaves a window, just moved. The two real fixes are both out of scope here. One is a provider-side idempotency key, where the worker generates a deterministic key per reminder and the provider refuses a repeat. Brevo's transactional endpoint does not offer one. The other is two-phase commit across a database and an HTTP API, which is not a thing anybody should build for this.

What the design does instead is narrow the window and never widen it. The pre-send gate re-reads state inside the send transaction, immediately before the provider call, so the stale-version and cancelled-parent cases are caught as late as possible. The terminal write is conditional on `status = 'claimed'`, so a concurrent cancellation wins rather than being overwritten. The lease is validated at startup to be at least three times the mailer timeout, so a send cannot outlive its own claim. Each reminder gets its own transaction, so one failure cannot roll back a batch.

One measurement caveat belongs in an honest answer. `scripts/loadtest.py` defines **duplicated** as reminders with more than one successful `delivery_logs` row. A duplicate produced inside the crash window described above writes no log on the first attempt, because the crash happened before that insert committed. The harness would therefore report it as a clean send. The reported figures stand as measured: 1,000 sent, 0 lost, 0 duplicated in the clean run at 6.44s and 155/s; 1,000 sent, 0 lost, 0 duplicated in the `SIGKILL` run at 28.71s and 35/s; 10,000 sent, 0 lost, 0 duplicated in the larger run at 104.78s and 95/s. They say that no reminder was lost and that no row was logged as sent twice. They do not prove the crash window is unreachable, because the window is provably reachable by construction, and the README records it under "Known limits" rather than claiming otherwise.

Three other consistency properties are worth naming.

**The claim is exclusive per row.** `FOR UPDATE SKIP LOCKED` gives exclusive ownership under PostgreSQL's default READ COMMITTED isolation, so no two workers hold the same row at once. `tests/test_worker_concurrency.py::test_two_replicas_never_claim_the_same_row` asserts it directly, and Property 7 asserts the claim query returns exactly the reference predicate.

**Fan-out is idempotent, not transactional across requests.** Running it twice inserts nothing the second time, because of the unique index and `ON CONFLICT`. That is what makes a retried admin request safe.

**Reads are eventually consistent with the queue, by seconds.** A student loading `/deadlines` sees deadline rows, not reminder rows, so nothing user-visible depends on the queue's position.


## 3. Tech stack, from basics to advanced

Every version below is the one pinned in `pyproject.toml` or `web/package.json`. Nothing here floats on a range, and two tests (`tests/test_dependency_policy.py`) fail the build if a package appears that is not on the approved list or is pinned loosely.

| Layer | Technology | Pinned version | Where the pin lives |
| --- | --- | --- | --- |
| Language | Python | `requires-python = "==3.12.*"` | `pyproject.toml` |
| Web framework | FastAPI | `fastapi==0.169.0` | `pyproject.toml` |
| ASGI server | Uvicorn | `uvicorn[standard]==0.58.0` | `pyproject.toml` |
| Validation | Pydantic | `pydantic==2.14.4` | `pyproject.toml` |
| Configuration | pydantic-settings | `pydantic-settings==2.16.4` | `pyproject.toml` |
| ORM and SQL toolkit | SQLAlchemy | `sqlalchemy[asyncio]==2.1.10` | `pyproject.toml` |
| Migrations | Alembic | `alembic==1.20.1` | `pyproject.toml` |
| Database driver | psycopg | `psycopg[binary]==3.3.11` | `pyproject.toml` |
| Database | PostgreSQL | `image: postgres:16` | `infra/docker-compose.yml` |
| Password hashing | bcrypt | `bcrypt==5.1.0` | `pyproject.toml` |
| Tokens | PyJWT | `pyjwt==2.15.1` | `pyproject.toml` |
| Templating | Jinja2 | `jinja2==3.1.6` | `pyproject.toml` |
| HTTP client | httpx | `httpx==0.29.0` | `pyproject.toml` |
| Package manager | uv | `ghcr.io/astral-sh/uv:0.14.0` | `infra/Dockerfile.api` |
| UI library | React | `"react": "18.3.1"` | `web/package.json` |
| Typed JavaScript | TypeScript | `"typescript": "7.1.2"` | `web/package.json` |
| Frontend build | Vite | `"vite": "8.4.6"` | `web/package.json` |
| Routing | react-router-dom | `"react-router-dom": "7.18.8"` | `web/package.json` |
| Frontend tests | Vitest | `"vitest": "5.1.2"` | `web/package.json` |
| Backend tests | pytest | `pytest==9.2.0` | `pyproject.toml` |
| Async test plugin | pytest-asyncio | `pytest-asyncio==1.5.0` | `pyproject.toml` |
| Property testing | Hypothesis | `hypothesis==6.179.0` | `pyproject.toml` |
| Linter and formatter | ruff | `ruff==0.17.8` | `pyproject.toml` |
| Type checker | mypy | `mypy==2.5.0` | `pyproject.toml` |
| Static serving and proxy | nginx | `nginx:1.27-alpine` | `infra/Dockerfile.web` |
| TLS terminator | Caddy | `caddy:2.8-alpine` | `infra/Dockerfile.caddy` |

### 3.1 Python 3.12

**What it is**. Python is a general-purpose programming language that runs source code through an interpreter instead of compiling it to a machine-specific binary. It trades raw execution speed for short, readable code and a very large standard library, which is why it dominates server-side glue work. This project pins `requires-python = "==3.12.*"` in `pyproject.toml`, so every machine, container and CI runner executes the same minor version.

**Mental model**. One CPython process runs exactly one thread of Python bytecode at any instant. Asynchronous code does not add threads. It interleaves many waiting operations onto that one thread, so the interpreter is busy whenever anything is runnable and idle only when everything is genuinely waiting on the network or the disk.

**Beginner**. You write functions with `def`, group them into modules (one `.py` file) and packages (a directory with `__init__.py`, as in `api/` and `worker/`). A coroutine function is declared `async def`, and calling it returns a coroutine object that does nothing until something awaits it. `await` means "suspend here until this finishes, and let other work run in the meantime". The worker's entry point is `worker/loop.py`, run as `uv run python -m worker.loop`, which executes the module as a script through its `if __name__ == "__main__":` block.

**Intermediate**. The event loop is the scheduler for coroutines. `asyncio.run(run())` creates a loop, runs the coroutine until it returns, then closes the loop. Inside the loop, every `await` on I/O registers interest with the operating system and yields control. The loop keeps a queue of callbacks that are ready to run and a selector that asks the kernel which sockets have become readable or writable. Type hints such as `def retry_delay(failure_count: int) -> timedelta | None:` are annotations; the interpreter stores them and otherwise ignores them. They exist for human readers and for mypy. Python 3.10 and later accept the `X | None` union syntax directly, so no `typing.Optional` and no `from __future__ import annotations` is needed anywhere in this repository.

**Advanced**. The Global Interpreter Lock (GIL) is a mutex inside CPython that protects interpreter state, including every object's reference count. Only the thread holding it may execute bytecode. The consequence worth stating precisely: threads give no speed-up for pure-Python CPU work, but they do help for I/O, because the GIL is released around blocking system calls. C extensions may also release it. Python 3.12 added per-interpreter GILs through PEP 684, which matters for embedding and sub-interpreters, not for a single `asyncio.run` process like this one.

Two interpreter-level facts shape the code here. First, any blocking call inside a coroutine stalls the whole loop, since there is nothing to preempt it. `bcrypt.checkpw` at cost 12 blocks for roughly a quarter of a second and runs inside the login handler, which is an accepted cost at this traffic level and a real answer to give rather than hide. Second, signal handling is platform-specific. `loop.add_signal_handler` is implemented only on Unix, so `worker/loop.py` installs it inside a `contextlib.suppress(NotImplementedError, AttributeError)` and falls back to `signal.signal` on Windows.

**In this project**. `worker/loop.py` carries both the event-loop policy decision and the signal plumbing:

```python
def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if sys.platform == "win32":
        # psycopg's async mode cannot drive the default ProactorEventLoop.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        return 0
```

Windows defaults to the `ProactorEventLoop`, which is built on I/O completion ports. psycopg's async mode needs a selector-based loop, so the policy is swapped before the loop exists. The same three lines appear in `tests/conftest.py`, because the test suite drives the same driver.

Graceful shutdown uses a flag rather than cancellation, in `worker/loop.py`:

```python
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, AttributeError):
            loop.add_signal_handler(sig, worker.request_stop)
        if sys.platform == "win32":
            signal.signal(sig, handle_signal)
```

`Worker.request_stop` sets `self._stopping = True`, and `run_forever` checks that flag between polls. A reminder already in flight finishes and commits. Cancelling the task mid-send would abort an HTTP request to Brevo after the mail had possibly left, which is exactly the case where a row must still be written.

**Not used, and why that matters**. No threads, no `multiprocessing`, and no `loop.run_in_executor`. Scaling is horizontal instead: `docker compose up -d --scale worker=3` starts more processes, and `FOR UPDATE SKIP LOCKED` keeps them off each other's rows. That choice means the GIL never enters the scaling story, and it means a CPU-bound hash inside a request handler is a known, bounded cost rather than something hidden behind a thread pool. The worker also does not run reminders concurrently with `asyncio.gather`; each reminder gets its own sequential transaction, so one bad row cannot poison a batch.

**Interview questions**

1. **What is the GIL, and does it make Python useless for concurrency?** The GIL is a lock inside CPython that lets only one thread run Python bytecode at a time, mainly to keep reference counting safe. It kills parallel speed-up for CPU-bound pure-Python code, but it does not affect I/O concurrency, because the lock is released around blocking system calls, and async code does not use threads at all. In this project almost all the time is spent waiting on PostgreSQL and on Brevo, so one thread with an event loop is the right shape, and extra capacity comes from running more worker processes.
2. **If async does not add threads, what actually makes it faster?** Nothing runs faster. More things run at once while waiting. When the worker awaits an HTTP POST to Brevo, the loop is free to run another callback instead of sitting blocked in `recv`. The win is on waiting, not on computation.
3. **What happens if you call a blocking function inside a coroutine?** The whole event loop stops until it returns, because the loop is just a function calling callbacks on one thread and there is nothing to preempt it. We do this deliberately in one place, bcrypt hashing during login, and we accept that it holds the loop for a fraction of a second. If login volume grew, the fix would be a thread executor for hashing, not a rewrite.
4. **Why is there a `WindowsSelectorEventLoopPolicy` line in a project deployed on Linux?** Because development happens on Windows and CI and production are Linux. psycopg's async implementation cannot drive the Proactor loop that Windows uses by default, so the policy is switched to a selector loop in `worker/loop.py` and `tests/conftest.py`. On Linux the branch never executes.
5. **Why pin `==3.12.*` instead of `>=3.12`?** So that the container, CI and my laptop are never running different interpreters. The pin is also matched by `.python-version` and by `uv python install 3.12` in the workflow, and `target-version = "py312"` in ruff's configuration, so the linter enforces the same language level the interpreter provides.

### 3.2 FastAPI 0.169.0

**What it is**. FastAPI is a Python web framework for building HTTP APIs. It takes the type annotations you already wrote on a function and uses them to parse the request, validate it, generate an OpenAPI schema and serialise the response. It exists to remove the hand-written "read the JSON, check the fields, return 422" layer that every API otherwise grows.

**Mental model**. A FastAPI endpoint is a plain Python function whose parameters declare what it needs. The framework reads those declarations, builds the values, and calls the function. The function never touches the raw request unless it asks for it.

**Beginner**. You create an app, register path operations with decorators such as `@router.post("")`, and return a Pydantic model or a dict. Routes are grouped into an `APIRouter` with a prefix, and `app.include_router` mounts them. `api/routers/deadlines.py` opens with `router = APIRouter(prefix="/api/deadlines", tags=["deadlines"])`, so every path in that module lives under `/api/deadlines` and appears under one heading in the generated documentation.

**Intermediate**. ASGI is the Asynchronous Server Gateway Interface, the contract between a Python web application and the server that runs it. An ASGI application is a callable that receives a `scope` dictionary describing the connection plus two functions, `receive` and `send`, for streaming messages. Uvicorn speaks HTTP and calls the app through that interface. FastAPI is built on Starlette, which implements the routing and middleware side of ASGI; FastAPI adds the validation and schema layer.

Dependency injection is the second pillar. A dependency is a callable wrapped in `Depends`. FastAPI resolves it before the endpoint runs, caches the result for the duration of that request, and supports `yield` dependencies that behave like context managers: the code after the `yield` runs when the response is finished. `response_model` declares the outgoing shape and filters anything not in it.

**Advanced**. Three internals get probed in interviews.

- **Dependency caching and the dependency graph.** Within one request, the same dependency callable is resolved once and reused. That is why `api/deps.py` can declare `require_admin(user: CurrentUserDep)` and have `get_current_user` run once even though several dependencies want the user.
- **`yield` dependencies and transaction boundaries.** The code after `yield` runs after the endpoint returns but before the response is sent for non-streaming responses. `get_session` relies on that: the commit happens after the handler finishes, so an exception raised inside the handler rolls the transaction back.
- **Sync versus async endpoints.** A path operation declared `def` instead of `async def` is run in a thread pool by Starlette, to protect the loop from blocking code. Every endpoint here is `async def`, because every one of them awaits the database.

A fourth detail matters for correctness: an unhandled exception that is not an `HTTPException` becomes a 500. Domain code in this repository raises `ValueError` for invalid input, so `create_app` registers a handler that maps it to 422.

**In this project**. `api/main.py` builds the application and owns the startup and shutdown sequence:

```python
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    validate_runtime_config(settings)

    engine = create_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    if not hasattr(app.state, "mailer"):
        app.state.mailer = build_mailer(settings)

    try:
        yield
    finally:
        await engine.dispose()
```

The engine and the session factory live on `app.state`, not in a module-level global, so tests can build a second app against a test engine without touching the first. `create_app(settings=..., mailer=...)` accepts injected collaborators for exactly that reason, and `tests/conftest.py` uses it:

```python
    instance = create_app(settings=test_settings, mailer=mailer)
    instance.state.engine = engine
    instance.state.session_factory = factory
```

The `ValueError` handler is five lines and removes a whole class of 500s:

```python
    @app.exception_handler(ValueError)
    async def value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        """Surface domain validation errors as 422 rather than 500."""
        return JSONResponse(status_code=422, content={"detail": str(exc)})
```

`api/timeutil.py` raises `ValueError` when a study year is out of range or a datetime is naive, and `api/security.py` raises `PasswordPolicyError`, which subclasses `ValueError`. Both arrive at the client as 422 with a readable message.

Dependencies are declared once as annotated aliases in `api/deps.py` and reused by name:

```python
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
SessionFactoryDep = Annotated["async_sessionmaker[AsyncSession]", Depends(get_session_factory)]
```

An endpoint then reads as `async def create_deadline(payload: DeadlineCreate, _admin: AdminDep, session: SessionDep)`. The admin check is a parameter, which means it cannot be forgotten in the body of the function or skipped by an early return.

The documentation URLs are moved deliberately in `create_app`: `docs_url="/api/docs"`, `openapi_url="/api/openapi.json"`, `redoc_url=None`, `swagger_ui_oauth2_redirect_url=None`. nginx proxies `/api/*` and nothing else, so a `/redoc` route outside that prefix would 404 behind the proxy and look like a bug.

**Not used, and why that matters**. No CORS middleware. The module docstring states the reason: nginx serves the bundle and proxies `/api/*` from the same origin, so a cross-origin request never happens, and adding `CORSMiddleware` would only create a way to weaken that. The CI `stack` job asserts the absence by sending an `Origin` header and checking that no `access-control-*` header comes back. There is also no `BackgroundTasks` for fan-out: reminders are created inside the same transaction as the deadline, so a deadline without its reminders never exists. And no `OAuth2PasswordBearer`, because the session is a cookie, not an `Authorization` header.

**Interview questions**

1. **What is ASGI and why does FastAPI need it?** ASGI is the async successor to WSGI. The server hands the application a scope dictionary plus `receive` and `send` callables, and the application can await things while handling a request. WSGI is synchronous by definition, so a framework built on it cannot await a database call without a thread. FastAPI needs ASGI because its endpoints are coroutines; Uvicorn is the ASGI server that runs them.
2. **How does dependency injection actually work here, and what does it buy you?** A dependency is a callable wrapped in `Depends`, declared as a function parameter. FastAPI resolves the graph before calling the endpoint and caches each dependency once per request. It buys me one place to express "this endpoint needs a transaction" and "this endpoint needs an admin". `AdminDep` is a parameter on every privileged route, so the check runs before the body of the function exists, not somewhere inside it.
3. **Why is the session a `yield` dependency rather than a context manager inside each handler?** Because the commit has to happen after the handler returns. `get_session` yields the session, then commits on the way out and rolls back if the handler raised. Writing that in every endpoint would be the same eight lines repeated, and one forgotten rollback would leak a transaction.
4. **What does `response_model` do that a return annotation does not?** It controls serialisation and filtering. FastAPI validates the returned object against the model and drops anything not declared, and the same model goes into the OpenAPI schema. That is how `MeResponse` guarantees that a `password_hash` can never leave the API even if someone returns a whole `User`.
5. **Why map `ValueError` to 422 globally instead of catching it per endpoint?** Because the domain helpers in `api/timeutil.py` and `api/security.py` are pure functions used from many routers, and they signal bad input the Python way, by raising `ValueError`. A single handler in `create_app` turns all of those into 422 with the message intact. Without it, a naive datetime reaching `send_at_utc` would be a 500, which tells the caller nothing.
6. **Why move the docs to `/api/docs`?** Because nginx only proxies `/api/`. Anything FastAPI registers outside that prefix is unreachable in the deployed stack, so leaving `/docs` and `/redoc` in place would advertise URLs that return the React app's 404 page.

### 3.3 Pydantic 2.14.4 and pydantic-settings 2.16.4

**What it is**. Pydantic turns a class with type annotations into a validator. You declare the shape you expect, it checks incoming data against that shape, coerces where coercion is safe, and raises a structured error listing every field that failed. pydantic-settings is the companion library that fills such a model from environment variables and `.env` files.

**Mental model**. A Pydantic model is a parser, not a container. Data that reaches the inside of the model has already been proven to satisfy every declared constraint, so code after that point does not re-check anything.

**Beginner**. `class DeadlineCreate(_Base)` with `title: Title` and `due_at: datetime` is enough for FastAPI to reject a request missing a title or carrying a non-date string, with a 422 listing the offending field. Constraints live in `Annotated` aliases at the top of `api/schemas.py`:

```python
StudyYear = Annotated[int, Field(ge=STUDY_YEAR_MIN, le=STUDY_YEAR_MAX)]
Name = Annotated[str, Field(min_length=1, max_length=120)]
Title = Annotated[str, Field(min_length=1, max_length=200)]
Description = Annotated[str, Field(max_length=2000)]
```

**Intermediate**. Two validator kinds cover most needs. `@field_validator("x", mode="before")` runs on the raw input before type coercion, which is where you fix up a string that is not yet the right type. `@model_validator(mode="after")` runs once the whole model has validated, receives the model instance, and may mutate and return it. Model-wide behaviour is configured with `model_config = ConfigDict(...)`; this project uses `extra="forbid"` so an unexpected JSON key is an error rather than silently ignored, and `str_strip_whitespace=True` so a title of spaces fails the `min_length=1` check.

**Advanced**. Pydantic 2 compiles each model into a validation plan executed by `pydantic-core`, a Rust library built on the `serde`-adjacent ecosystem and exposed through PyO3 bindings. The Python class is a thin wrapper; the per-field loop runs in compiled code, which is why Pydantic 2 is roughly an order of magnitude faster than Pydantic 1 on the same models. Practical consequences: validation errors come back as a list of dictionaries with `loc`, `msg` and `type`, and the `loc` tuple is a path into the input, which the frontend relies on. `web/src/api/client.ts` walks it:

```ts
    for (const item of this.detail) {
      // loc is like ["body", "email"]; the last string element names the field.
      const field = [...item.loc].reverse().find((part) => typeof part === 'string');
      if (typeof field === 'string' && field !== 'body') {
        errors[field] = item.msg;
      }
    }
```

A second internal worth knowing: a `ValueError` raised inside a validator is collected by Pydantic and reported as a validation error for that field, which is why `api/schemas.py` deliberately converts its own exception type:

```python
def _validate_email(value: str) -> str:
    try:
        return normalise_email(value)
    except EmailFormatError as exc:
        raise ValueError(str(exc)) from exc
```

For pydantic-settings, the advanced detail is source precedence and complex-type decoding. Values are taken from the process environment first, then the `.env` file, then field defaults. Fields whose annotation is a collection are treated as "complex" and parsed as JSON by default, which breaks a comma-separated list. The `NoDecode` marker switches that off.

**In this project**. `api/config.py` is the clearest example of both validator modes solving a real operational problem. A committed `.env` skeleton has blank values, and a blank string is not the same as an absent variable, so a blank `ENVIRONMENT=` would reach a `Literal` validator and stop the application from booting:

```python
    @field_validator(*_BLANK_DEFAULTS, mode="before")
    @classmethod
    def _blank_means_default(cls, value: Any, info: Any) -> Any:
        """Treat an empty environment variable as absent."""
        if isinstance(value, str) and not value.strip():
            return cls.model_fields[info.field_name].default
        return value
```

`_BLANK_DEFAULTS` is an explicit tuple of field names, not a blanket rule, and the comments record why `postgres_password` is excluded: blank there means "not set", which the DSN assembly checks for.

The allowlist field shows the `NoDecode` case:

```python
    allowed_email_domains: Annotated[tuple[str, ...], NoDecode] = ()
```

with a `mode="before"` validator splitting on commas. Without `NoDecode`, pydantic-settings would try to JSON-decode `"a,b"` and fail before the validator ran.

The DSN is assembled by a model validator, because it depends on five other fields:

```python
    @model_validator(mode="after")
    def _assemble_database_url(self) -> "Settings":
        if self.database_url.strip() or not self.postgres_password:
            return self

        user = quote(self.postgres_user, safe="")
        password = quote(self.postgres_password, safe="")
        self.database_url = (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )
        return self
```

`urllib.parse.quote(..., safe="")` percent-encodes every reserved character. A password containing `@` would otherwise make the URL parser read everything after the first `@` as the host, and the failure would surface as authentication against a host that does not exist. Compose cannot percent-encode, which is why the assembly happens in Python and `infra/docker-compose.yml` passes the components.

Cross-field rules that are not really validation live as plain functions and properties beside the model: `lease_is_safe` returns `self.lease_seconds >= 3 * self.mailer_timeout_seconds`, and `validate_worker_config` raises `ConfigError` with a message naming the value to set. `validate_runtime_config` collects every missing secret in one pass and reports them together, plus production-only rules such as refusing `MAILER_BACKEND=fake`.

**Not used, and why that matters**. `EmailStr` is not used, because it requires the `email-validator` package, which is not on the approved dependency list. `api/validators.py` hand-rolls a conservative regular expression instead and says so in its docstring: the goal is to reject typos and obvious junk, and the authoritative proof that an address works is that its verification email arrives. Nothing uses `SecretStr` either; secrets are plain strings that are never logged, and the discipline is enforced by review rather than by a wrapper type. Validation is also kept out of time-dependent territory: the schemas never convert a study year to an admission year, because that conversion depends on the current instant and belongs in the router.

**Interview questions**

1. **What changed between Pydantic 1 and 2, and why does it matter here?** The validation core moved to Rust as `pydantic-core`, and models are compiled into a validation plan rather than interpreted field by field. Practically it is much faster, the error objects are structured with a `loc` path, and the validator decorators were renamed with explicit `mode="before"` and `mode="after"`. The `loc` path is what the frontend uses to put an error message next to the right input.
2. **When do you use `field_validator` versus `model_validator`?** `field_validator` when the rule concerns one field, and `mode="before"` when you have to fix the raw value before type coercion, like turning a blank environment variable into the default. `model_validator(mode="after")` when the rule needs several fields at once, like assembling the DSN out of five settings, because by then all of them have been validated.
3. **Why is `extra="forbid"` set on request models?** So a client that misspells a field finds out. With the default, `{"titel": "x"}` would silently create a deadline with no title and pass validation on the missing-field default. Forbidding extras turns a typo into a 422 that names the key.
4. **Why does the password end up percent-encoded in Python rather than in the compose file?** Because Compose has no encoding function. It interpolates strings. If someone sets a password with an `@` or a `/`, the resulting DSN is parsed wrongly and the error points at a host that does not exist. Doing it in `_assemble_database_url` means there is one source of truth, `POSTGRES_PASSWORD`, and one place that encodes it, and Alembic reads the same `Settings` object so migrations cannot disagree with the application.
5. **Why treat an empty string as unset?** Because `.env.example` ships with every variable present and empty, and people copy it. If a blank `ENVIRONMENT=` reaches the `Literal["development", "production"]` validator, the process cannot boot and the message is about a literal mismatch, not about a skeleton file. `_BLANK_DEFAULTS` lists the fields where blank means "use the documented default", and leaves out the one field where blank is meaningful.

### 3.4 SQLAlchemy 2.1.10, async

**What it is**. SQLAlchemy is two libraries stacked. Core is a SQL expression language: Python objects that compile to SQL text for a specific dialect, plus a connection and pool layer. The ORM sits on top and maps rows to Python objects, tracking changes so you can modify an object and have it written back. The `[asyncio]` extra pulls in greenlet, which the async engine needs.

**Mental model**. The ORM is a unit of work. A session is a workspace holding objects you have loaded or added; nothing reaches the database until a flush, and nothing is durable until a commit.

**Beginner**. Models subclass a `DeclarativeBase`, and each column is a `mapped_column` with a `Mapped[...]` annotation that mypy understands:

```python
class Base(DeclarativeBase):
    """Declarative base for every model."""


def _pk() -> Mapped[int]:
    """bigint identity primary key. No UUIDs: nothing here is client-generated."""
    return mapped_column(BigInteger, Identity(always=False), primary_key=True)
```

`_pk()` is called in every model as `id: Mapped[int] = _pk()`, so the primary key policy is written once. Queries use `select()`: `await session.scalar(select(User).where(User.id == claims.user_id))`.

**Intermediate**. The session keeps an identity map, a dictionary from primary key to the loaded object, so loading the same row twice inside one session returns the same Python object and the ORM can tell whether it changed. `flush()` emits the pending INSERT and UPDATE statements without ending the transaction, which is how `api/routers/deadlines.py` gets a generated `deadline.id` before fan-out. `commit()` flushes and then commits.

Connections come from a pool. The default `QueuePool` keeps five connections and allows ten more as overflow, which is what `infra/docker-compose.prod.yml` refers to when it sets `max_connections=20` on PostgreSQL. `pool_pre_ping=True` issues a cheap round trip on checkout to detect a connection the server has closed.

**Advanced**. Three internals matter.

- **The greenlet bridge.** SQLAlchemy's ORM internals are synchronous code with deep call stacks. Rewriting them as coroutines would mean `await` on every internal call. Instead, the async engine runs that synchronous code inside a greenlet, a lightweight coroutine with its own stack. When the driver needs to wait on the network, the greenlet switches back out to the event loop and the awaited result is fed back in. This is why the `[asyncio]` extra pulls greenlet and why the `pyproject.toml` comment says so explicitly. The practical rule it produces: no lazy attribute load may happen outside an awaited call, because there is no greenlet context to suspend into, and SQLAlchemy raises `MissingGreenlet` instead of silently blocking.
- **`expire_on_commit` and `autoflush`.** By default, committing expires every object in the session, so the next attribute access triggers a fresh SELECT. Under async that turns an innocent attribute read after commit into a lazy load with no greenlet, so the factory sets both off: `async_sessionmaker(engine, expire_on_commit=False, autoflush=False)`. Turning autoflush off makes the write points explicit, which matters in a codebase where raw SQL and ORM objects share a transaction and ordering is part of the correctness argument.
- **Core versus ORM, chosen per statement.** The ORM is used where a row is an entity with a lifecycle, such as `Deadline` and `User`. Raw `text()` SQL is used where the statement is the algorithm, such as the claim query and fan-out. Mixing them in one transaction is safe because both go through the same connection.

**In this project**. `api/db.py` is deliberately small:

```python
def create_engine(database_url: str, *, echo: bool = False) -> AsyncEngine:
    """Build the async engine.

    ``pool_pre_ping`` costs one round trip per checkout and buys immunity to
    connections killed by a Postgres restart, which happens routinely in local
    Docker use.
    """
    return create_async_engine(
        database_url,
        echo=echo,
        pool_pre_ping=True,
    )
```

`execute_rowcount` exists because of a typing gap, and the comment records it:

```python
async def execute_rowcount(
    session: AsyncSession,
    statement: Executable,
    params: Mapping[str, Any] | None = None,
) -> int:
    """Execute a DML statement and return the number of rows it affected.

    ``rowcount`` lives on ``CursorResult``, which ``AsyncSession.execute`` is not
    typed to return; this keeps the cast in one place instead of at every call.
    """
    result = await session.execute(statement, params)
    return cast(CursorResult[Any], result).rowcount or 0
```

Every fan-out and cancellation path reports how many rows it touched through this one function, so the `cast` appears once in the codebase rather than at twenty call sites, and mypy stays strict everywhere else.

The request-scoped session in `api/deps.py` owns the transaction boundary:

```python
async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, committed on success and rolled back on error."""
    factory = request.app.state.session_factory
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
```

`api/routers/deadlines.py` then relies on flush-before-commit semantics to put the deadline and its reminders in one transaction:

```python
    session.add(deadline)
    await session.flush()

    # Same transaction as the insert: a deadline without its reminders never exists.
    await fan_out_deadline(
        session,
        deadline_id=deadline.id,
        version=deadline.version,
        due_at=deadline.due_at,
        branch=deadline.branch,
        target_admission_year=deadline.target_admission_year,
        now=at,
    )
```

The test suite uses a connection-level trick worth knowing. `tests/conftest.py` opens a connection, begins a transaction on it, binds a session to that connection, and rolls the outer transaction back afterwards, so each test starts from a migrated but empty schema without recreating it:

```python
    async with engine.connect() as connection:
        transaction = await connection.begin()
        factory = create_session_factory(engine)
        async with factory(bind=connection) as session:
            try:
                yield session
            finally:
                await session.close()
                await transaction.rollback()
```

**Not used, and why that matters**. There is not a single `relationship()` in `api/models.py`. Foreign keys are declared, but no ORM navigation is mapped, so no attribute access can trigger a hidden query and there is no N+1 risk and no lazy-load surprise under async. Where a join is needed, it is written as SQL, as in `worker/send.py`'s `_CONTEXT_SQL`, which reads the reminder, its deadline and its user in one statement. `metadata.create_all` is never called at runtime; the models module says so in its docstring, and migrations are the only path to a schema. There is no `async_scoped_session`, because sessions are created per request and per reminder rather than looked up from ambient state.

**Interview questions**

1. **What is the greenlet bridge and why does async SQLAlchemy need it?** SQLAlchemy's internals are a large body of synchronous code. Rather than rewriting all of it as coroutines, the async engine runs it inside a greenlet, which has its own stack and can be suspended. When the driver hits the network, the greenlet switches back to the event loop, and the result is passed back in when the await completes. That is why `sqlalchemy[asyncio]` installs greenlet, and why an accidental lazy load outside an await raises `MissingGreenlet` rather than blocking.
2. **What is the identity map and what does it protect you from?** It is the session's dictionary of primary key to loaded object. Within one session, loading the same row twice gives you the same object, so two parts of a handler cannot hold divergent copies of the same row, and the unit of work knows exactly which attributes changed when it flushes.
3. **Why `expire_on_commit=False`?** Because the default expires every loaded object at commit, and the next attribute read becomes a fresh SELECT. In async code that read happens outside the greenlet that could have suspended for it, so it either raises or forces an awkward refresh. Turning it off means an object stays readable after commit, which is what the response serialisation needs.
4. **Why write the claim and fan-out queries as raw SQL instead of using the ORM?** Because those statements are the design. `UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED) RETURNING ...` and `INSERT ... SELECT ... ON CONFLICT DO UPDATE ... WHERE status = 'cancelled'` express the concurrency and idempotence guarantees directly. Expressing them through the ORM would add a translation layer between me and the thing an interviewer wants me to defend, and would not change a single row of output.
5. **What does `pool_pre_ping` cost and why keep it?** One tiny round trip when a connection is checked out of the pool. In exchange, a connection that PostgreSQL closed while the container restarted is detected and replaced instead of raising on the first real statement. Local Docker use restarts PostgreSQL often enough that this paid for itself immediately.
6. **How do the tests get isolation without recreating the schema per test?** The `db` fixture opens a connection, starts a transaction, binds the session to that connection, and rolls back at the end. Every write a test makes is inside that outer transaction, so rollback restores an empty schema. Tests that need several real connections to see the same rows, like the concurrency tests, use `truncated_db` instead, which commits and truncates around the test.

### 3.5 Alembic 1.20.1

**What it is**. Alembic is the migration tool that ships with SQLAlchemy. A migration is a versioned, ordered script that changes the database schema, so a schema can be brought from any past state to the current one by running the scripts in order. It exists because a running system cannot simply be given a new `CREATE TABLE`; it needs a repeatable, reviewable path from the schema it has to the schema the code expects.

**Mental model**. The database remembers one string, the current revision id, in a table called `alembic_version`. Each migration file names its own id and the id it follows. Upgrading means walking that linked list forward and running the `upgrade()` functions in order.

**Beginner**. Each file in `migrations/versions/` declares four module-level variables and two functions. `migrations/versions/0002_password_reset_tokens.py` begins:

```python
revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
```

`upgrade()` applies the change with the `op` API (`op.create_table`, `op.create_index`), and `downgrade()` reverses it. `alembic upgrade head` walks from whatever the database currently records to the newest revision.

**Intermediate**. `alembic.ini` points at the script directory and configures logging, and `migrations/env.py` is the hook that actually connects. Running migrations is a deliberate step in this system, not something the API does at startup: `infra/docker-compose.yml` has a dedicated `migrate` service with `command: ["alembic", "upgrade", "head"]` and `restart: "no"`, and both the API and the worker declare `migrate: condition: service_completed_successfully` as a dependency. That ordering is what makes a deploy safe: the schema is in place before any process that uses it starts.

**Advanced**. Three points get probed.

- **Autogenerate is a draft, not an answer.** `alembic revision --autogenerate` diffs the ORM metadata against a live database and writes a candidate migration. It reliably detects tables and columns, and it is unreliable for exactly the constructs this schema is built from: partial indexes with `postgresql_where`, expression indexes over `lower(email)`, named `CHECK` constraints whose body is generated from Python constants, and server defaults. In this repository both migrations are hand-written, and the comment in `0001_initial_schema.py` states the contract instead: "Mirrors api/models.py. An integration test compares the migrated schema against the ORM metadata, so the two cannot drift apart silently." The test is the safety net that autogenerate would pretend to be.
- **Migrations run synchronously.** `migrations/env.py` builds a regular synchronous engine through `engine_from_config(..., poclass=pool.NullPool)` and connects with psycopg3 in sync mode. There is no event loop in the migration process, which removes a whole category of plumbing from a script that runs once per deploy.
- **The DSN comes from `Settings`, not from the environment.** The docstring records the bug that motivated it: reading `DATABASE_URL` directly here was how the migration step could disagree with the running application.

```python
def _database_url() -> str:
    """The same DSN the application uses.

    Read through Settings rather than straight from the environment, so the
    assembly from POSTGRES_* components and the percent-encoding of the password
    happen in exactly one place. Reading DATABASE_URL directly here was how the
    migration step could disagree with the running application.
    """
    settings = Settings()
    url = settings.database_url.strip()
```

**In this project**. There are exactly two revisions. `0001` creates users, deadlines, reminders, delivery_logs, verification_tokens and rate_limit_events. `0002` adds `password_reset_tokens` as a separate table rather than a `kind` column on `verification_tokens`, and the docstring explains the reasoning in terms of blast radius: "a reset token can change a credential, so it is a higher-privilege secret and lives a twenty-fourth as long."

The DDL imports the same constants the models and the schemas use, so the `CHECK` constraint text cannot drift from the Python `Literal`:

```python
        sa.CheckConstraint(sql_in_check("role", USER_ROLES), name="users_role_check"),
        sa.CheckConstraint(sql_in_check("branch", BRANCHES), name="users_branch_check"),
```

`sql_in_check` lives in `api/constants.py` and renders `role IN ('student', 'admin')`. Adding a branch is a one-line edit to `BRANCHES` plus a one-line migration that regenerates the `CHECK`.

`alembic.ini` deliberately contains no URL:

```text
[alembic]
script_location = migrations
prepend_sys_path = .
# The database URL is read from the DATABASE_URL environment variable in
# migrations/env.py. It is deliberately absent here: no credential in any
# committed file.
```

Tests apply migrations once per session rather than mocking them, in `tests/conftest.py`:

```python
    result = subprocess.run(
        ["uv", "run", "alembic", "upgrade", "head"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
```

The arguments are a fixed list with no shell, and a non-zero exit fails the fixture with both streams attached, so "is PostgreSQL running?" is answered in the failure message.

**Not used, and why that matters**. Autogenerate is not trusted, for the reasons above. There is no `create_all` fallback for tests, so the suite exercises the same DDL that production runs; if a migration is wrong, every integration test fails rather than passing against a schema no deployment has. Multiple heads and branch labels are unused, because a single-developer project with a linear history has no reason to fork the revision graph. The `downgrade()` functions exist but the operational rollback path in the README is restoring a database dump, because a downgrade that drops a table destroys data that the dump still has.

**Interview questions**

1. **Why not let the API run migrations at startup?** Because three API replicas starting at once would each try to migrate, and because a failed migration would then look like a failed deploy of the application. A separate `migrate` service runs once, exits, and the API and worker declare `service_completed_successfully` on it. CI asserts the exit code is zero.
2. **Why are your migrations hand-written?** Autogenerate is good at tables and columns and weak at exactly what this schema relies on: partial indexes, an expression index on `lower(email)`, named check constraints built from Python constants, and server defaults. I write the DDL and let an integration test compare the migrated schema against the ORM metadata, so drift fails the build instead of being silently generated away.
3. **How do you know `api/models.py` and the migrations agree?** A test asserts it. The models module and the first migration both import the same constants from `api/constants.py`, so the `CHECK` bodies are generated from one source, and the schema comparison test catches anything structural.
4. **Why does `env.py` go through `Settings` instead of reading `DATABASE_URL`?** Because the DSN is assembled and percent-encoded inside `Settings`. If migrations read the raw environment variable, they would connect with a different URL than the application whenever the password needed encoding, which is a failure that looks like a credentials problem and is not.
5. **What is your rollback story?** Restore the most recent dump from `backups/`, then redeploy the previous image tag. `downgrade()` exists for completeness, but dropping a table to undo a deploy throws away rows a dump already holds, so the documented path is the dump.

### 3.6 PostgreSQL 16

**What it is**. PostgreSQL is a relational database server. It stores tables on disk, answers SQL, and guarantees that concurrent transactions do not corrupt each other. In this system it does two jobs: it is the store of record for students, deadlines and reminders, and it is the job queue the workers pull from.

**Mental model**. Every row has a visibility range. A write does not overwrite a row; it writes a new version and marks the old one dead for transactions that start later. Readers never block writers and writers never block readers, and the only real contention is two writers reaching for the same row.

**Beginner**. Tables, columns, primary keys and foreign keys. A transaction is a group of statements that either all take effect or none do, bounded by `BEGIN` and `COMMIT`. An index is a secondary structure that lets the server find rows matching a predicate without reading the whole table. `timestamptz` is a timestamp stored as a UTC instant; `timestamp` without the zone is a wall-clock reading with no instant attached, which is why every time column in this schema is `DateTime(timezone=True)`.

**Intermediate**. MVCC stands for Multi-Version Concurrency Control. Each row version carries `xmin` and `xmax`, the transaction ids that created and deleted it, and a snapshot decides which versions a given transaction can see. Dead versions are reclaimed later by `VACUUM`. Row locks are what serialise two writers: `SELECT ... FOR UPDATE` takes an exclusive row lock, and a second transaction asking for the same row waits. `SKIP LOCKED` changes "wait" to "pretend the row is not there", which is exactly what a queue consumer wants.

Isolation levels control what a transaction may observe. PostgreSQL's default is `READ COMMITTED`: each statement sees rows committed before that statement began, so two statements in one transaction can see different data. `REPEATABLE READ` pins one snapshot for the whole transaction, and `SERIALIZABLE` adds predicate tracking and aborts transactions that would produce a non-serialisable outcome.

**Advanced**. Four areas get probed, and all four are load-bearing here.

- **`FOR UPDATE SKIP LOCKED` under `READ COMMITTED`.** When a `SELECT ... FOR UPDATE` finds a row that a concurrent transaction has locked, the default behaviour is to block and then re-evaluate the predicate against the newest version, a step called an EvalPlanQual recheck. `SKIP LOCKED` removes both the wait and the recheck by skipping the row entirely. Two workers running the same claim query therefore get disjoint batches with no retries and no deadlock, which is the whole concurrency design.
- **Partial and expression indexes.** A partial index carries a `WHERE` clause and indexes only matching rows, so it stays small and the planner may use it only for queries whose predicate implies the index's. An expression index indexes the result of a function rather than a column, which is how case-insensitive uniqueness is achieved here without the `citext` extension.
- **Query planning.** The planner estimates row counts from statistics collected by `ANALYZE` and chooses between sequential scan, index scan and bitmap heap scan on cost. `effective_cache_size` and `random_page_cost` are advisory inputs to that cost model; `infra/docker-compose.prod.yml` sets `effective_cache_size=256MB` and `random_page_cost=1.1` precisely to keep index scans preferred on a small, SSD-backed, memory-starved box.
- **`timestamptz` versus `timestamp`.** `timestamptz` is stored as microseconds from an epoch in UTC and converted on input and output using the session time zone. `AT TIME ZONE 'Asia/Kolkata'` applied to a `timestamptz` yields a naive local reading, and applied to a naive value yields an instant. Both directions appear in `SEND_AT_SQL`.

**In this project**. The claim query in `worker/claim.py` is the single most important statement in the system:

```sql
    UPDATE reminders
       SET status = 'claimed',
           claimed_until = now() + make_interval(secs => CAST(:lease_seconds AS double precision)),
           attempts = attempts + 1,
           updated_at = now()
     WHERE id IN (
           SELECT id FROM reminders
            WHERE (status = 'pending' AND next_attempt_at <= now())
               OR (status = 'claimed' AND claimed_until < now())
            ORDER BY send_at
            LIMIT CAST(:batch_size AS integer)
            FOR UPDATE SKIP LOCKED
           )
    RETURNING id, deadline_id, user_id, deadline_version, days_before,
              send_at, next_attempt_at, attempts, failure_count, claimed_until
```

One statement claims a batch, stamps a lease, increments the attempt counter and returns the rows, in one round trip. The module docstring states the alternative that was rejected: "There is deliberately no select-then-update path anywhere: two workers reading the same rows and then writing them is precisely the race `SKIP LOCKED` removes." It also notes that terminal statuses need no mention in the predicate, because `sent`, `failed` and `cancelled` fall outside both branches.

The indexes in `api/models.py` are built to match the two branches of that predicate exactly:

```python
        Index(
            "reminders_due_idx",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "reminders_lease_idx",
            "claimed_until",
            postgresql_where=text("status = 'claimed'"),
        ),
```

Most reminder rows end up terminal, so both indexes stay small forever. The fan-out predicate gets the same treatment on `users`, and the comment says what it excludes: "admins and unverified or unsubscribed students are excluded from the index entirely."

```python
        Index(
            "users_cohort_idx",
            "branch",
            "admission_year",
            postgresql_where=text("subscribed AND email_verified AND role = 'student'"),
        ),
```

Case-insensitive uniqueness is an expression index, with the reason in the comment:

```python
        # Case-insensitive uniqueness without the citext extension.
        Index("users_email_lower_key", func.lower(text("email")), unique=True),
```

`api/routers/auth.py` queries through the same expression so the index is usable: `select(User).where(func.lower(User.email) == payload.email)`.

Constraints encode the invariants that the application must not be able to violate, including the role split:

```python
        CheckConstraint(
            "(role = 'student' AND branch IS NOT NULL AND admission_year IS NOT NULL)"
            " OR (role = 'admin' AND branch IS NULL AND admission_year IS NULL)",
            name="users_role_cohort_check",
        ),
```

`Identity(always=False)` generates the primary key with PostgreSQL's identity column rather than a bare sequence default, and `_pk()`'s docstring records the other decision: "No UUIDs: nothing here is client-generated."

The time arithmetic lives in SQL as well as Python, because the backfill direction processes many deadlines in one statement. `api/fanout.py` builds it from constants only:

```python
SEND_AT_SQL = (
    f"((date_trunc('day', (d.due_at AT TIME ZONE '{IST_ZONE_NAME}') "
    f"- make_interval(days => CAST(:days_before AS integer))) "
    f"+ interval '{SEND_HOUR_IST} hours') AT TIME ZONE '{IST_ZONE_NAME}')"
)
```

The first `AT TIME ZONE` converts the stored instant to an IST wall clock, `date_trunc('day', ...)` drops the time, the interval arithmetic moves back the right number of days and pins 09:00, and the second `AT TIME ZONE` converts back to an instant. Property 2 asserts this agrees with `api/timeutil.send_at_utc` for every generated input.

`ON CONFLICT` turns the inserts into idempotent operations, and the backfill's variant does something more precise, reviving only cancelled rows:

```sql
    ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO UPDATE
       SET status = 'pending',
           next_attempt_at = EXCLUDED.next_attempt_at,
           claimed_until = NULL,
           updated_at = now()
     WHERE reminders.status = 'cancelled'
```

That `WHERE` on the conflict action is the fix for a real bug Hypothesis found: unsubscribing cancels queued reminders, those rows keep occupying the unique key, and a plain `DO NOTHING` made re-subscribing a silent no-op.

**Not used, and why that matters**. No `LISTEN`/`NOTIFY`: the workers poll on `POLL_INTERVAL_SECONDS`, which is simpler to reason about and survives a dropped connection without a resubscription path. No advisory locks: row locks with `SKIP LOCKED` already give per-row ownership, and an advisory lock would add a second locking scheme with its own lifetime. No PostgreSQL `ENUM` types; the README explains that `ALTER TYPE` on an enum is awkward and a `CHECK` migration is one line. No `SERIALIZABLE` isolation, because the claim query's correctness comes from the row lock, not from the isolation level, and serialisation failures would mean retry loops in the worker. No stored procedures or triggers; `updated_at` is maintained by SQLAlchemy's `onupdate` and by explicit `updated_at = now()` in the raw statements, so all behaviour is readable in the application code.

**Interview questions**

1. **Explain MVCC in one minute.** Every row version carries the transaction ids that created and deleted it, and every transaction works from a snapshot that decides which versions it can see. An update writes a new version instead of overwriting, so readers never block writers and writers never block readers. The cost is dead row versions, which `VACUUM` reclaims, and that is why a queue table with heavy churn needs its indexes kept small.
2. **Why `FOR UPDATE SKIP LOCKED` and not `SELECT` then `UPDATE`?** Because two workers would read the same ids and then both write them. With `SKIP LOCKED` inside a single `UPDATE ... RETURNING`, the lock is taken as the rows are selected and any row another worker already holds is skipped rather than waited for, so two workers get disjoint batches in one round trip with no retry and no deadlock.
3. **Your claim query has `ORDER BY send_at` inside the subquery but you also sort in Python. Why both?** The `ORDER BY` decides which rows get claimed, the oldest due first. `UPDATE ... RETURNING` makes no promise about the order rows come back in, so `claim_batch` sorts the returned batch by `(send_at, id)` to process a backlog in the order it accumulated.
4. **What does a partial index buy you here?** Size and selectivity. The vast majority of reminders end up `sent`, `failed` or `cancelled`, and none of those are in `reminders_due_idx` or `reminders_lease_idx` at all. The indexes stay proportional to the work outstanding rather than to history, and the planner can use them precisely because each one's `WHERE` matches a branch of the claim predicate.
5. **Why is every timestamp `timestamptz`?** Because a reminder has to fire at a specific instant, and a naive timestamp is a wall-clock reading with no instant attached. Storing UTC instants and converting at the edges means the database never needs to know about IST, and `_require_aware` in `api/timeutil.py` rejects a naive datetime at the boundary so one can never be stored by accident.
6. **What is the isolation level, and does the design depend on it?** `READ COMMITTED`, the default. The design does not lean on the isolation level for the queue. Ownership comes from the row lock taken by `FOR UPDATE SKIP LOCKED` plus the lease column, and the terminal writes are conditional on `status = 'claimed'`, so a cancellation that commits mid-send wins the row rather than being overwritten.

### 3.7 psycopg 3.3.11

**What it is**. psycopg is the driver that speaks PostgreSQL's wire protocol from Python. SQLAlchemy builds the SQL and manages sessions; psycopg is what actually opens the socket, sends the statement, and decodes the rows. Version 3 is a rewrite of the long-standing psycopg2 with native async support.

**Mental model**. The driver is the only component that touches the network. Everything above it is string building and bookkeeping.

**Beginner**. The DSN chooses the driver: `postgresql+psycopg://user:password@host:5432/db` tells SQLAlchemy to use the psycopg3 dialect. The `[binary]` extra installs `psycopg-binary`, a wheel with the C implementation bundled, so no `libpq` development headers or compiler are needed at install time. `scripts/check_arm64_wheels.py` and the `arm64` CI job exist to prove that wheel exists for the deployment architecture.

**Intermediate**. psycopg3 offers both a synchronous and an async implementation of the same API. That duality is why this project needs exactly one driver for two very different code paths: `migrations/env.py` connects synchronously with no event loop, and `api/db.py` connects through `create_async_engine` with the same DSN. The docstring at the top of `api/db.py` states it plainly: "The DSN is the same one Alembic uses; psycopg3 serves both the sync migration path and the async application path."

**Advanced**. The detail interviewers reach for is parameter binding. psycopg3 binds parameters server-side using the extended query protocol: the statement text and the parameter values travel as separate fields, and the server never parses the values as SQL. psycopg2 interpolated escaped literals client-side instead. Server-side binding is why every `:param` in this codebase is injection-proof by construction, and it is also why a parameter that appears only inside a `NULL` test needs a type. PostgreSQL cannot infer the type of an unused parameter, so `api/fanout.py` casts explicitly and records the reason:

```python
# Wildcard positions are compared as `CAST(:param AS type) IS NULL`, so Postgres
# can infer a type for a parameter that appears only in a NULL test.
_BRANCH_PARAM = "CAST(:branch AS varchar(8))"
_TARGET_YEAR_PARAM = "CAST(:target_admission_year AS smallint)"
```

A second advanced point is the platform constraint already met in 3.1: psycopg's async mode uses a selector-based wait, so it cannot run on Windows' default Proactor loop. The third is adaptation. psycopg3 maps Python types to PostgreSQL types through registered adapters, which is how an aware `datetime` becomes a `timestamptz` parameter with no manual formatting anywhere in the codebase.

**In this project**. Every raw statement passes values as named parameters and never through string formatting. `worker/claim.py` binds two:

```python
    result = await session.execute(
        CLAIM_SQL, {"batch_size": batch_size, "lease_seconds": float(lease_seconds)}
    )
```

The one place SQL text is built with f-strings is `SEND_AT_SQL` in `api/fanout.py`, and the comment is explicit about what goes in: "Interpolated constants only; never user input." The interpolated values are `IST_ZONE_NAME` and `SEND_HOUR_IST` from `api/constants.py`. The same rule governs `sql_in_check` in `api/constants.py`, whose docstring says "Values here are module-level constants, never user input."

`tests/conftest.py` refuses to run against anything else:

```python
    # Requirement 23.2: never substitute SQLite.
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError(
            f"{TEST_DATABASE_URL_ENV} must be a postgresql+psycopg DSN; got {url!r}. "
            "FOR UPDATE SKIP LOCKED does not exist outside PostgreSQL."
        )
```

**Not used, and why that matters**. No psycopg2, because it has no async support and would force either a thread pool or a second driver. No `asyncpg`, which is faster on raw throughput but speaks its own protocol layer and has no synchronous mode, so Alembic would need a different driver and the DSN would differ between the application and migrations. The connection pool is SQLAlchemy's, not psycopg's `ConnectionPool`, so there is one pool with one set of settings. And the `psycopg[c]` extra, which compiles against local `libpq`, is avoided in favour of `[binary]` because the deployment target builds its own images on an ARM64 VM with no compiler toolchain in the image.

**Interview questions**

1. **Why psycopg3 and not asyncpg?** Because I need the same driver in two modes. The application is async and migrations are synchronous, and psycopg3 does both from one DSN, so `migrations/env.py` and `api/db.py` cannot disagree about how to connect. asyncpg would be faster per query, but at a few hundred statements a day that is not the constraint, and it would mean two drivers and two DSN formats.
2. **How are your raw SQL statements safe from injection?** Values are bound as parameters, so the statement text and the values are sent as separate fields of the extended query protocol and the server never parses a value as SQL. The only interpolation into SQL text anywhere is module-level constants in `SEND_AT_SQL` and `sql_in_check`, both documented as constants only.
3. **Why do some parameters have explicit casts?** Because a parameter that only appears in a `CAST(:branch AS varchar(8)) IS NULL` test gives the planner nothing to infer a type from, and PostgreSQL refuses to guess. The cast names the type, which also documents the column the wildcard corresponds to.
4. **What is `psycopg[binary]` and why not build from source?** It is a prebuilt wheel with the libpq machinery included, so installing needs no compiler and no PostgreSQL headers. The deployment is an ARM64 VM that builds its own images, and a CI job runs `scripts/check_arm64_wheels.py` to prove every runtime dependency has an ARM64 wheel before a deploy discovers otherwise.

### 3.8 uv 0.14.0

**What it is**. uv is a Python package manager and resolver written in Rust. It replaces the combination of pip, pip-tools and virtualenv with one tool that resolves dependencies, writes a lock file, and creates the environment. It exists because the pip-era workflow could install a different set of versions on two machines from the same `requirements.txt`.

**Mental model**. `pyproject.toml` declares intent, `uv.lock` records the exact resolution, and `uv sync` makes the environment match the lock file exactly.

**Beginner**. `uv run pytest -q` runs a command inside the project environment, creating it first if needed. `uv sync` installs from the lock file. `uv run python -m worker.loop` is how the worker is started locally, as the docstring in `worker/loop.py` states.

**Intermediate**. Dependencies live in two places in `pyproject.toml`. Runtime dependencies are the `project.dependencies` array, and development tools are in `[dependency-groups] dev`, which is not installed in the production image. Every entry is an exact pin, `==`, not a range. The lock file records the resolved version, the source registry, and a hash for every wheel of every transitive dependency, pinned to `requires-python = "==3.12.*"`.

**Advanced**. The resolver is the part worth understanding. uv builds the full dependency graph and picks a single version per package that satisfies every constraint, failing loudly if no such assignment exists rather than installing a last-writer-wins approximation. `uv.lock` then makes that resolution reproducible: `uv sync --frozen` installs from the lock without re-resolving, and fails if the lock disagrees with `pyproject.toml`. That flag is the enforcement point in CI:

```yaml
      - name: Install dependencies
        # --frozen fails if uv.lock is out of date with pyproject.toml, so a
        # manifest edited without re-locking cannot pass.
        run: uv sync --frozen --all-groups
```

The second advanced point is Docker layer caching. `infra/Dockerfile.api` installs dependencies before copying the source, so editing a Python file does not invalidate the dependency layer:

```text
# Dependency layer: changes only when the manifests change.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-install-project --no-dev
```

`--no-install-project` installs the dependencies without the project itself, which is what makes that layer stable. The source is copied afterwards and a second `uv sync --frozen --no-dev` installs the project.

**In this project**. uv's version is pinned in three places and they agree: the image copies the binary from a tagged image (`COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/`), every CI job installs `version: "0.14.0"` through `astral-sh/setup-uv@v5`, and the comment in the Dockerfile says why: "uv is pinned so the image build cannot drift onto a new resolver."

The runtime image deliberately does not use `uv run` as its entry point:

```text
# The venv is on PATH so entry points are invoked directly. `uv run` would
# re-sync at container start and pull the dev group back in.
ENV PATH="/app/.venv/bin:${PATH}"
```

`tests/test_dependency_policy.py` reads `pyproject.toml` with `tomllib` and asserts three things mechanically: every package is on the approved list, every version is an exact pin, and a set of forbidden packages is absent with a stated reason for each, for example `"passlib": "unmaintained and breaks against bcrypt 4.x; use bcrypt directly"`.

**Not used, and why that matters**. No `requirements.txt`, no Poetry, no Pipenv, and no bare `pip install` anywhere in the build. A `requirements.txt` without hashes cannot guarantee two machines get the same transitive tree, which is the failure this project cannot afford given that a wrong `greenlet` or `psycopg-binary` build breaks the async path at runtime rather than at install time. There is no `uv pip install` in any Dockerfile either; every environment comes from `uv sync --frozen`, so the lock file is the only source of truth.

**Interview questions**

1. **What does the lock file give you that pinned versions in `pyproject.toml` do not?** The transitive tree. My direct dependencies are pinned exactly, but `fastapi` pulls `starlette` and `sqlalchemy` pulls `greenlet`, and without a lock those float. `uv.lock` records a resolved version and a hash for every package in the graph, and `uv sync --frozen` fails rather than silently re-resolving.
2. **Why is uv's own version pinned?** Because the resolver is part of the build. A new uv could resolve a different, still-valid graph, and I would be debugging an image that differs from the one I tested. The Dockerfile copies the binary from the `0.14.0` image and CI installs the same version.
3. **Why does the image install dependencies before copying the code?** Docker caches layers by their inputs. Dependencies change rarely and the source changes constantly, so installing first with `--no-install-project` keeps the slow layer cached across every code edit. Reversing the two would reinstall everything on every build.
4. **What stops a dependency being added casually?** `tests/test_dependency_policy.py`. It parses `pyproject.toml` and `web/package.json`, checks every package against an approved list, requires exact pins, and names forbidden packages with the reason each was ruled out. Adding `axios` or `passlib` fails the build, which makes the policy mechanical rather than a matter of my discipline.

### 3.9 bcrypt 5.1.0

**What it is**. bcrypt is a password hashing function. A password must never be stored in a form that can be read back, so the server stores a one-way hash and compares hashes at login. bcrypt is designed to be deliberately slow and memory-touching, so that an attacker holding a stolen database cannot test billions of guesses a second.

**Mental model**. The stored string is not just a hash. It carries the algorithm, the cost and the salt, so verification needs nothing else to reproduce the comparison.

**Beginner**. `bcrypt.gensalt(rounds=cost)` generates a salt that embeds the cost, `bcrypt.hashpw` produces the hash, and `bcrypt.checkpw` verifies a candidate against it. A stored value looks like `$2b$12$<22 chars of salt><31 chars of hash>`. `api/security.py` wraps all three in two functions:

```python
def hash_password(password: str, *, cost: int) -> str:
    """Validate then bcrypt-hash a password. Never logs or stores the plaintext."""
    validate_password(password)
    digest = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=cost))
    return digest.decode("ascii")
```

**Intermediate**. The cost factor is a base-2 logarithm of the number of key-setup iterations, so cost 12 is twice the work of cost 11. The salt is per-password and random, which defeats rainbow tables and means two students with the same password get different hashes. `verify_password` returns `False` on a malformed hash instead of raising, so a corrupted row produces a failed login rather than a 500:

```python
def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time password check. Returns False on any malformed hash."""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False
```

**Advanced**. Two internals matter and both are visible in the code.

The first is the 72-byte truncation. bcrypt's key schedule consumes at most 72 bytes of the password and silently ignores the rest. A system that accepts a 100-character password is therefore authenticating on a prefix, and two different long passwords sharing a 72-byte prefix are the same credential. The limit is in bytes, not characters, so the check must be performed on the UTF-8 encoding:

```python
def validate_password(password: str) -> None:
    """Enforce the length policy in the units that matter.

    bcrypt silently truncates input beyond 72 bytes, so a longer password would
    validate and then authenticate on only its first 72 bytes. The byte ceiling
    is therefore measured on the UTF-8 encoding, not the character count: a
    40-character Devanagari password is well over the limit.
    """
    if len(password) < PASSWORD_MIN_CHARS:
        raise PasswordPolicyError(f"Password must be at least {PASSWORD_MIN_CHARS} characters.")
    encoded_length = len(password.encode("utf-8"))
    if encoded_length > PASSWORD_MAX_BYTES:
        raise PasswordPolicyError(
            f"Password must be at most {PASSWORD_MAX_BYTES} bytes when UTF-8 encoded; "
            f"this one is {encoded_length}. Accented or non-Latin characters take "
            f"more than one byte each."
        )
```

Note the asymmetry: the minimum is 10 characters, because that is what a user understands, and the maximum is 72 bytes, because that is what bcrypt understands. Devanagari code points take three bytes each in UTF-8, so a 40-character Hindi password is 120 bytes and is rejected with a message that explains why. `tests/strategies.py` generates exactly that case:

```python
    st.text(
        alphabet=st.characters(min_codepoint=0x0900, max_codepoint=0x097F),
        min_size=10,
        max_size=40,
    ),
```

The second internal is comparison timing. `checkpw` compares the recomputed hash against the stored one in constant time, so the duration of a failed login does not leak how much of the hash matched. The login endpoint adds its own anti-oracle behaviour at a different layer: `api/routers/auth.py` returns one message, `"Email or password is incorrect."`, for both an unknown address and a wrong password.

**In this project**. The cost is configuration, not a constant: `bcrypt_cost: int = Field(default=12, ge=4, le=16)` in `api/config.py`. Production runs 12, and tests and CI run 4 (`BCRYPT_COST: "4"` in `.github/workflows/ci.yml`), because 331 backend test functions each hashing at cost 12 would add minutes of pure key stretching to every run. The bounds stop both mistakes: below 4 is not a defence, and above 16 would make a login take seconds.

**Not used, and why that matters**. passlib is not used, and `tests/test_dependency_policy.py` forbids it by name: "unmaintained and breaks against bcrypt 4.x; use bcrypt directly". The module docstring in `api/security.py` repeats it. Argon2 is not used either, since it would add a dependency that is not on the approved list to replace a primitive that is still considered sound at cost 12. Nothing silently truncates the password to 72 bytes, which is the alternative to rejecting it, and which would make two different passwords the same credential without telling the student.

**Interview questions**

1. **What is the 72-byte problem and how do you handle it?** bcrypt only consumes the first 72 bytes of the password, and it does so silently. If I accepted longer input, a student with a long passphrase would be authenticating on a prefix, and two passphrases sharing that prefix would be interchangeable. `validate_password` measures `len(password.encode("utf-8"))` and rejects anything over 72 bytes with a message that explains why non-Latin characters count for more than one.
2. **Why is the minimum in characters and the maximum in bytes?** Because the two limits come from different places. Ten characters is a usability rule I chose, and a user counts characters. Seventy-two bytes is bcrypt's hard limit, and bcrypt counts bytes. Mixing the units would either reject valid passwords or accept truncated ones.
3. **What does the cost factor actually control, and why 12?** It is a base-2 exponent on the number of key-setup rounds, so each increment doubles the work. Twelve is roughly a quarter of a second on the deployment VM, which is tolerable for a login and expensive for an attacker testing a stolen table. Tests run at 4 because the suite hashes hundreds of times and the cost is not what they are testing.
4. **Why not passlib, which everyone uses?** It is effectively unmaintained and its bcrypt backend breaks against bcrypt 4.x and later, which means an install can fail for reasons that have nothing to do with my code. The bcrypt package gives me three functions I actually need, so I call them directly and a dependency test forbids passlib by name.

### 3.10 PyJWT 2.15.1

**What it is**. A JSON Web Token is a signed, self-describing credential: a JSON payload plus a signature, encoded as three dot-separated base64url segments. PyJWT encodes and verifies them. The point of a JWT is that the server can trust the contents without looking anything up, because it can verify its own signature.

**Mental model**. A JWT is a sealed note the server writes to itself. Anyone can read it. Only the holder of the secret can produce or alter one.

**Beginner**. `jwt.encode(payload, secret, algorithm="HS256")` returns the token string, `jwt.decode(token, secret, algorithms=["HS256"])` verifies it and returns the payload, raising if the signature is wrong or the token has expired. The three segments are header, payload and signature; the payload is base64, not encryption, so nothing secret may go in it.

**Intermediate**. Claims are the payload fields. The registered ones used here are `sub` (subject, the user id as a string), `exp` (expiry, a Unix timestamp) and `iat` (issued at). `role` is a private claim. HS256 is HMAC with SHA-256: one shared secret both signs and verifies, which suits a single application that issues and consumes its own tokens. RS256 would use a private and a public key, which matters when a different service must verify tokens it cannot issue.

**Advanced**. Three points get probed.

- **The algorithm confusion attack.** Early JWT libraries would read the `alg` field out of the token's own header and verify accordingly, so an attacker could set `alg: none` or downgrade RS256 to HS256 using the public key as the HMAC secret. PyJWT requires the caller to pass an `algorithms` allowlist, and anything else is rejected. `api/security.py` passes a one-element list built from a module constant.
- **Required claims.** A token missing `exp` would otherwise verify forever. `options={"require": ["exp", "sub"]}` makes their absence an error rather than a default.
- **Revocation.** A JWT is valid until it expires, because verification consults nothing but the secret. That is the cost of statelessness and it is recorded honestly in the README under known limits: there is no session table and no revocation list, so a stolen cookie stays valid until `SESSION_TTL_SECONDS` elapses, and a password reset does not sign other sessions out.

**In this project**. Issuing and decoding live in `api/security.py`, and the TTL is shared with the cookie:

```python
def create_session_token(
    *, user_id: int, role: str, secret: str, ttl_seconds: int, now: datetime | None = None
) -> str:
    """Issue a session JWT whose lifetime matches the cookie Max-Age exactly."""
    issued_at = now or datetime.now(tz=UTC)
    expires_at = issued_at + timedelta(seconds=ttl_seconds)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=_JWT_ALGORITHM)
```

`session_ttl_seconds` in `api/config.py` carries the comment "Drives both the JWT `exp` and the cookie `Max-Age`, so they cannot drift." A cookie that outlives its token produces a browser that thinks it is signed in and an API that disagrees.

Decoding converts library exceptions into one domain exception and re-validates the claims it reads:

```python
        payload = jwt.decode(
            token,
            secret,
            algorithms=[_JWT_ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("Session has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("Session token is invalid.") from exc
```

`role` is checked with `isinstance(role, str)` before use, because a signed token is proof of origin and not proof of shape.

The token is never read by JavaScript. `api/routers/auth.py` sets it as an httpOnly cookie with `secure=settings.cookie_secure`, `samesite="strict"` and `max_age=settings.session_ttl_seconds`. `api/deps.py` reads it back out of `request.cookies` and then loads the user row:

```python
    user = await session.scalar(select(User).where(User.id == claims.user_id))
    if user is None:
        # The account was removed while a valid cookie was still in circulation.
        raise _UNAUTHENTICATED
```

The role in the token is not trusted for authorisation on its own; `require_admin` checks `user.role` from the database row, so a role change takes effect on the next request rather than on the next login.

There is a second, separate token mechanism in the same module that is deliberately not a JWT. Unsubscribe links are HMAC-SHA256 over a user id, with no expiry:

```python
def create_unsubscribe_token(user_id: int, *, secret: str) -> str:
    """Sign a user id into a self-describing, non-expiring unsubscribe token."""
    payload = _b64url_encode(str(user_id).encode("ascii"))
    return f"{payload}.{_unsubscribe_signature(payload, secret)}"
```

Verification uses `hmac.compare_digest`, which is constant-time, and rejects a bare user id with no signature. Verification and password reset tokens are a third mechanism: `secrets.token_urlsafe(32)` random values stored only as a SHA-256 hash, so a leaked backup yields no usable links.

**Not used, and why that matters**. python-jose is forbidden by name in the dependency policy test, with the reason "use PyJWT". No refresh tokens and no server-side session store, which is the stated limit above. No RS256, because one application issues and verifies its own tokens and a second key would add key management for no benefit. And no JWT for unsubscribe links, because a JWT with no `exp` is an unusual shape and a 200-byte token in a mail footer is worse than a 60-byte one.

**Interview questions**

1. **Why HS256 and not RS256?** One service signs and one service verifies, and they are the same process. A shared secret is the simplest thing that works. RS256 earns its keep when something must verify tokens without being able to mint them, which is not the case here.
2. **What is algorithm confusion and how does PyJWT prevent it?** Some libraries read the algorithm from the token's own header, so an attacker could set it to `none` or swap RS256 for HS256 and sign with the public key. PyJWT makes the caller pass an allowlist; I pass `algorithms=[_JWT_ALGORITHM]`, so a token claiming anything else is rejected before the signature is even checked.
3. **Can you revoke a session?** Not in version 1, and that is in the README under known limits. Logout clears the browser's copy of the cookie, but the token stays valid until `exp`. Fixing it properly needs either a server-side session table or a per-user token epoch checked on every request, and both change the stateless property that makes the current design simple.
4. **If the token contains the role, why does `require_admin` read the database?** Because the token is a snapshot from login time. Reading `user.role` from the row means a demoted admin loses access on the next request instead of whenever their week-long token expires. The token's role claim is a convenience, and the row is the authority.
5. **Why are unsubscribe tokens HMAC rather than JWT, and why do they never expire?** They are clicked from an inbox with no session, so the token has to identify the student on its own, and the payload is a single user id. An unsubscribe link that stops working is the one failure mode that is never acceptable in a reminder email, so there is no expiry. The cost is recorded honestly: rotating `UNSUBSCRIBE_SECRET` invalidates every link ever mailed, so rotation needs a dual-secret window.

### 3.11 Jinja2 3.1.6

**What it is**. Jinja2 is a template engine: text files with placeholders and small control structures that get filled in with Python values. It exists so that the shape of a document lives in a file that looks like the document, instead of being assembled by string concatenation in code.

**Mental model**. A template is a function from a context dictionary to a string, compiled once and rendered many times.

**Beginner**. `{{ name }}` inserts a value, `{% if description %}` and `{% endif %}` wrap conditional sections. `api/notifications.py` renders a pair of templates for every message:

```python
def render(template: str, **context: Any) -> tuple[str, str]:
    """Render the HTML and text bodies of a template pair."""
    html = _env.get_template(f"{template}.html").render(**context)
    text = _env.get_template(f"{template}.txt").render(**context)
    return html, text
```

Each message has both an HTML and a plain-text body, because some mail clients show the text part and spam filters look for it.

**Intermediate**. Template inheritance keeps the shared chrome in one file. `api/mailer/templates/base.html` defines named blocks:

```text
          <h1 style="margin:0 0 16px;font-size:20px;">{% block heading %}Campus Deadlines{% endblock %}</h1>
          {% block content %}{% endblock %}
```

and `reminder.html` fills them in:

```text
{% extends "base.html" %}
{% block title %}{{ title }} is due {{ when_phrase }}{% endblock %}
{% block heading %}{{ title }}{% endblock %}
```

A block that a child does not override keeps the parent's content, which is how `verification.html` and `reminder.html` share a footer while `reminder.html` replaces it to add the unsubscribe link.

**Advanced**. Three settings in the environment carry weight:

```python
_env = Environment(
    loader=PackageLoader("api.mailer", "templates"),
    autoescape=select_autoescape(["html"]),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
```

- **Autoescaping** replaces `<`, `>`, `&`, `"` and `'` with HTML entities in every interpolated value. `select_autoescape(["html"])` enables it for `.html` templates and leaves `.txt` alone, which is correct: escaping an apostrophe in a plain-text mail would render as `&#39;`. A deadline title is admin-supplied text that goes straight into the HTML body, so without autoescaping a title containing a tag would be injected into every recipient's mail.
- **`StrictUndefined`** makes a missing context variable raise at render time instead of rendering as an empty string. A reminder email missing its unsubscribe URL would otherwise ship a dead link; with `StrictUndefined` it fails the send, which is logged in `delivery_logs` and retried.
- **`PackageLoader`** reads templates from the installed package rather than a filesystem path, so the Docker image needs no separate template directory and no working-directory assumption.

Custom filters are registered on the environment, which is how a UTC instant becomes an IST wall clock inside a template:

```python
_env.filters["ist"] = format_ist
```

**In this project**. `api/notifications.py` is the only module that knows what each message says. It renders four template pairs: `reminder`, `verification`, `password_reset` and `signup_notice`. The reminder body states the audience and the offset, and the footer carries the unsubscribe link built from `app_base_url` and the HMAC token. Links are assembled with `base_url.rstrip('/')` so a trailing slash in configuration cannot produce a double slash.

`format_ist` is applied in Python rather than in the template for subject lines, and the docstring states the boundary: "Templates render every timestamp in IST, because the recipient reads them in India; the database and the API stay in UTC."

**Not used, and why that matters**. Jinja2 renders no HTML page for the browser. The frontend is a React bundle served as static files, so templating exists only for email. There is no sandboxed environment, because every template is a file in the repository and no user ever supplies template source. No `autoescape=True` blanket setting either, because that would escape the plain-text bodies as well.

**Interview questions**

1. **What is autoescaping and what would break without it?** Jinja replaces HTML-significant characters in interpolated values with entities. Deadline titles and descriptions come from an admin and go straight into the HTML body of every reminder, so without escaping a title containing markup would be rendered as markup in a few hundred inboxes. `select_autoescape(["html"])` turns it on for HTML templates only, because escaping in the text part would show up as literal entity codes.
2. **Why `StrictUndefined`?** Because the default renders a missing variable as an empty string, and the worst version of that is a reminder email with an empty unsubscribe link. With `StrictUndefined` the render raises, the send is recorded as failed in `delivery_logs`, and the retry schedule picks it up, so the bug is visible instead of silently mailed out.
3. **Why does every message have a text body as well as HTML?** Some clients and some filters prefer plain text, and a multipart message with both is the normal shape of transactional email. `render` returns the pair, so a template that exists in only one format fails at render rather than silently sending an empty alternative.
4. **Why is the IST conversion a filter rather than something the template computes?** Templates should not do arithmetic. `format_ist` lives in `api/notifications.py`, takes the UTC instant the database stores and returns the IST string, and is registered once as the `ist` filter. The rule that the database and API stay in UTC while only the rendered message is IST stays visible in one place.

### 3.12 httpx 0.29.0

**What it is**. httpx is an HTTP client for Python with both synchronous and asynchronous APIs. The worker needs to call Brevo's REST API from inside an event loop without blocking it, and the standard library's `urllib` is synchronous only.

**Mental model**. An `AsyncClient` is a connection pool with a timeout policy. You configure it once and make requests through it.

**Beginner**. `async with httpx.AsyncClient(timeout=...) as client:` opens the client, `await client.post(url, json=payload, headers=headers)` sends a request, and `response.status_code` and `response.text` read the result. httpx does not raise on a 4xx or 5xx unless you ask it to with `raise_for_status()`, so the code checks the status itself.

**Intermediate**. Timeouts are the setting that matters most in a worker. `timeout=10.0` applies to connect, read, write and pool acquisition together; httpx also accepts a `Timeout` object to set them separately. Without a timeout, a provider that accepts the connection and never answers holds the coroutine forever, and in this system that would hold a claimed reminder past its lease and set up a duplicate delivery. That is why `MAILER_TIMEOUT_SECONDS` is both a client setting and an input to `lease_is_safe`.

**Advanced**. Two internals are worth knowing. First, httpx builds on `httpcore` and separates the transport from the client, which is what makes testing without a network possible: `httpx.MockTransport` takes a function from request to response and plugs in where the socket would be. Second, `httpx.HTTPError` is the base class for both transport failures and protocol errors, so catching it covers connect timeouts, read timeouts and DNS failures in one branch, while an HTTP error status is a successful exchange and must be handled separately.

`api/mailer/brevo.py` does exactly that split:

```python
        try:
            async with self._client_factory() as client:
                response = await client.post(BREVO_ENDPOINT, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            # Transport failures are retryable; the worker reschedules them.
            raise SendFailed(f"Brevo request failed: {exc!r}") from exc

        if response.status_code >= 400:
            # Brevo returns a JSON body with `code` and `message` on error. The
            # body is truncated: it lands in delivery_logs, which an admin reads.
            detail = response.text[:500]
            raise SendFailed(
                f"Brevo rejected the message with HTTP {response.status_code}: {detail}"
            )
```

Both paths raise the same domain exception, `SendFailed`, so `worker/send.py` has one failure branch and the retry policy does not need to know what HTTP is.

**In this project**. The client is created through an injectable factory rather than directly, and the comment states why:

```python
        # Overridden in tests with a MockTransport, so no test ever needs a real
        # API key or network access.
        self._client_factory: Callable[[], httpx.AsyncClient] = self._default_client

    def _default_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout)
```

httpx also serves a second, unrelated role in the test suite. `tests/conftest.py` drives the FastAPI application in-process through `ASGITransport`, so API tests exercise the real routing, dependencies and validation without binding a port:

```python
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http
```

**Not used, and why that matters**. No `requests`, which is synchronous and would block the event loop on every send. No retry library: `tenacity` and `backoff` are both forbidden by name in the dependency policy test, with the reason "the retry schedule is hand-rolled in the database". That is the important design point. A retry held in memory by a client library disappears when the worker is killed, whereas a retry expressed as `next_attempt_at` and `failure_count` on the reminder row survives a crash and is visible to every replica. There is also no shared long-lived client: each send opens and closes its own, which costs one TLS handshake per mail and keeps the mailer free of lifecycle state, at a volume of a few hundred messages a day.

**Interview questions**

1. **Why httpx rather than requests?** Because the call happens inside a coroutine. `requests` is synchronous, so a ten-second provider stall would block the whole worker loop including its ability to poll or shut down. httpx gives the same ergonomics with `await`.
2. **What happens if Brevo accepts the connection and never responds?** The client's timeout fires, httpx raises an `HTTPError`, the mailer converts it to `SendFailed`, and the worker schedules a retry with an incremented `failure_count`. The timeout also constrains the lease: `validate_worker_config` refuses to start if `LEASE_SECONDS` is less than three times `MAILER_TIMEOUT_SECONDS`, because a lease that expires mid-send lets a second worker claim the same reminder.
3. **How do you test the mail path without a network or an API key?** The client is built through `self._client_factory`, which tests replace with one returning an `AsyncClient` wired to a `MockTransport`. That exercises the real payload shape, the real headers and the real status handling, with the socket replaced.
4. **Why no retry library?** Because a retry that lives in the client process is lost when the process dies, and this worker is designed to be killed. The schedule lives in the database as `next_attempt_at` and `failure_count` on the reminder row, so any replica can pick the work up and the state is queryable. `retry_delay` in `worker/send.py` is four lines and reads the intervals from `api/constants.py`.

### 3.13 React 18.3.1

**What it is**. React is a JavaScript library for building user interfaces out of functions that return markup. Instead of writing code that finds an element and changes it, you write a function that describes what the screen should look like for a given state, and React works out which DOM changes are needed. `web/package.json` pins `"react": "18.3.1"` and `"react-dom": "18.3.1"`.

**Mental model**. The UI is a function of state. You change state; React re-runs the function and reconciles the result against what is on screen.

**Beginner**. A component is a function returning JSX, an XML-like syntax that compiles to function calls. `useState` holds a value that persists across renders and triggers a re-render when set. `useEffect` runs code after render, typically to fetch data. `web/src/session.tsx` uses both to load the signed-in user once at mount.

**Intermediate**. Reconciliation is the diff. React builds a tree of elements from the render output, compares it with the previous tree, and applies the minimum set of DOM operations. Keys identify list items across renders so that reordering does not recreate nodes. Context solves prop drilling: a provider publishes a value and any descendant reads it with `useContext`, which is how session state reaches `Nav`, the guards and every page without being threaded through props.

`useCallback` and `useMemo` cache a function or a value between renders so that dependent effects and consumers do not see a new identity on every render. In `SessionProvider` that is not an optimisation, it is a correctness requirement: `refresh` is in the dependency array of the effect that calls it, so an uncached `refresh` would be a new function every render and the effect would fetch in an infinite loop.

**Advanced**. StrictMode double-invocation is the detail interviewers probe. In development, `<StrictMode>` renders each component twice and, in React 18, mounts, unmounts and remounts each component once, running every effect twice. The purpose is to surface effects that are not idempotent and cleanups that are missing, because React 18's concurrent features may legitimately mount a component more than once. It happens in development only; production builds render once.

`web/src/main.tsx` opts in:

```tsx
createRoot(container).render(
  <StrictMode>
    <BrowserRouter>
      <SessionProvider>
        <App />
      </SessionProvider>
    </BrowserRouter>
  </StrictMode>,
);
```

That means `GET /api/auth/me` is issued twice in development. It is safe because the request is idempotent and the effect only sets state, so the second response overwrites the first with the same value. An effect that incremented a counter or posted a form would be a bug that StrictMode exposes on the first page load rather than in production.

The second advanced point is why `createRoot` is used rather than the legacy `ReactDOM.render`: the root API is what enables concurrent rendering and automatic batching of state updates, so two `setState` calls in one async callback cause one re-render.

**In this project**. `web/src/session.tsx` is the only stateful container in the application. The JWT is in an httpOnly cookie that JavaScript cannot read, so the app learns who it is by asking the server:

```tsx
  const refresh = useCallback(async () => {
    try {
      const me = await fetchMe();
      setUser(me);
      setStatus('authenticated');
    } catch (error) {
      if (error instanceof UnauthorizedError) {
        setUser(null);
        setStatus('anonymous');
        return;
      }
```

The context value is memoised so consumers do not re-render on unrelated parents:

```tsx
  const value = useMemo<SessionValue>(
    () => ({ status, user, refresh, signOut, patchUser }),
    [status, user, refresh, signOut, patchUser],
  );
```

`useSession` throws when the context is `undefined`, which turns "used outside a provider" from a confusing null-access error into a named one. The status is a three-state union, `'loading' | 'authenticated' | 'anonymous'`, so a component can render a spinner rather than guessing from `user === null`.

**Not used, and why that matters**. No Redux, no Zustand and no React Query; all three are forbidden by name in `tests/test_dependency_policy.py` with the reasons "component state is sufficient" and "a typed fetch wrapper is sufficient". The application has one piece of shared state, the session, and pages hold their own form and list state. No `React.memo`, no `useReducer` and no UI kit either. Adding a cache layer would mean reasoning about invalidation after every mutation, where today a page refetches after a write and the code reads top to bottom.

**Interview questions**

1. **What is reconciliation?** React renders a tree of plain objects describing the UI, compares it against the previous tree, and applies only the DOM operations needed to make them match. Keys let it match list items across renders so reordering moves nodes instead of recreating them.
2. **Why does your app fetch `/api/auth/me` twice in development?** Because StrictMode mounts each component, unmounts it and mounts it again, running effects twice, to surface effects that are not safe to run more than once. The request is a GET and the effect only sets state, so it is harmless. In a production build it happens once.
3. **Why is `refresh` wrapped in `useCallback`?** Because it is in the dependency array of the effect that calls it. Without the cache it would be a new function identity on every render, the effect would see a changed dependency, and the app would fetch in a loop.
4. **Why context rather than a state library?** There is exactly one piece of shared state: who is signed in. Context with a provider and a typed `useSession` hook covers it in eighty lines, and a store would add a dependency, a middleware story and a cache invalidation question for the same result.
5. **Why does the session have three states instead of just a nullable user?** Because "not loaded yet" and "not signed in" need different UI. With a nullable user, a guard cannot tell them apart and flashes the login page before the first response arrives. The `'loading'` state is what lets `RequireAuth` render "Checking your session…" instead.

### 3.14 TypeScript 7.1.2

**What it is**. TypeScript is JavaScript with a static type system layered on top. You annotate values, and the compiler checks the program before it runs, then erases the annotations to produce plain JavaScript. It exists because JavaScript's errors otherwise surface in the browser, in front of a user.

**Mental model**. Types are a compile-time proof. Nothing survives to runtime, so a type cannot validate data that arrives over the network. Only a runtime check can do that.

**Beginner**. `const x: number = 1` annotates a variable; `function f(a: string): void` annotates a function. Interfaces describe object shapes, as in `web/src/api/types.ts`, which mirrors `api/schemas.py` field for field. The `npm run typecheck` script runs `tsc --noEmit`, so the compiler checks and emits nothing; Vite does the actual transpilation.

**Intermediate**. TypeScript is structurally typed. Two types are compatible when their members are compatible, regardless of their declared names, which is the opposite of Java's nominal typing. A discriminated union is a union of object types sharing a literal field that tells them apart, so a check on that field narrows the type in the branch. The session status is a simpler version, a union of string literals:

```ts
export type SessionStatus = 'loading' | 'authenticated' | 'anonymous';
```

Comparing `status === 'loading'` narrows nothing structurally but does make an unhandled case a compile error wherever exhaustiveness is checked.

Union types also encode nullability honestly. `branch: Branch | null` in the `Me` interface carries the comment "Null for admins, who belong to no cohort", and the compiler then requires every consumer to handle both.

**Advanced**. Strict mode is not one flag. `web/tsconfig.json` turns on `strict` plus five further checks, and the comment states the rule: "Strict mode is on, and `any` is not permitted anywhere."

```text
    "strict": true,
    "noUncheckedIndexedAccess": true,
    "noImplicitOverride": true,
    "noFallthroughCasesInSwitch": true,
    "noUnusedLocals": true,
    "noUnusedParameters": true,
    "exactOptionalPropertyTypes": true,
```

Two of those are worth explaining. `noUncheckedIndexedAccess` makes `array[i]` have type `T | undefined`, because an index may be out of bounds; that is why `web/src/lib/datetime.ts` destructures with defaults: `const [datePart = '', timePart = '00:00'] = localValue.split('T');`. `exactOptionalPropertyTypes` distinguishes a property that is absent from one explicitly set to `undefined`, which matters for a request body where an absent field means "do not change" and `undefined` would be serialised away.

The deepest point is the boundary problem. Type erasure means `await response.json()` returns whatever the server sent, and an annotation on it is an assertion, not a check. `web/src/api/client.ts` acknowledges this by typing the parsed body as `unknown` and narrowing with a real runtime predicate before trusting it:

```ts
function isFieldErrorList(value: unknown): value is FieldError[] {
  return (
    Array.isArray(value) &&
    value.every(
      (item) => typeof item === 'object' && item !== null && 'msg' in item && 'loc' in item,
    )
  );
}
```

`value is FieldError[]` is a type predicate: the compiler narrows the argument in every branch where the function returned true. The success path does use a cast, `(await response.json()) as TResponse`, which is a deliberate, documented trust boundary with our own API rather than an accident.

**In this project**. `web/src/api/types.ts` derives types from runtime constants so the two cannot drift:

```ts
export const BRANCHES = ['CSE', 'ECE', 'ME', 'CE', 'EE', 'IT'] as const;
export type Branch = (typeof BRANCHES)[number];
```

`as const` freezes the array into a tuple of literal types, and the indexed access produces the union of its members. The same array populates the branch dropdown, so adding a branch updates both the type and the UI from one edit. These six values match `BRANCHES` in `api/constants.py`, which also generates the database `CHECK`.

**Not used, and why that matters**. `any` appears nowhere, and `noUnusedLocals` plus `noUnusedParameters` mean dead code does not accumulate quietly. There is no code generation from the OpenAPI schema; `types.ts` is hand-written and its docstring says it mirrors `api/schemas.py`. That is a deliberate trade: a generator would guarantee agreement but add a build step and a dependency, and the API surface here is small enough that a mismatch shows up in the first frontend test that calls the endpoint.

**Interview questions**

1. **What does structural typing mean in practice?** A value is assignable if its shape fits, not if it was declared with the right name. So a test can build a `Me` object literal and pass it where the real API response goes, with no class or constructor involved, and the compiler checks the fields rather than the pedigree.
2. **Does TypeScript validate the API response?** No, and this is the point I would make most firmly. Types are erased at compile time, so `as TResponse` on a parsed body is an assertion about data the server controls. That is why error bodies go through `readDetail` and a real `isFieldErrorList` predicate, and why Pydantic validates on the server where it actually runs.
3. **What is `noUncheckedIndexedAccess` and why turn it on?** It makes indexing give `T | undefined`, because the index may not exist. It forced the destructuring defaults in `istLocalInputToUtcIso`, where splitting a `datetime-local` string could in principle yield fewer parts than expected. Without it that would be a runtime `undefined` inside a template string.
4. **Why `as const` on the branches array?** Without it, TypeScript infers `string[]` and the derived type would be `string`, which accepts anything. With it, the array is a readonly tuple of literals and `Branch` is the union of exactly those six values, so a typo in a form value is a compile error.

### 3.15 Vite 8.4.6

**What it is**. Vite is the build tool for the frontend. In development it serves source files to the browser over native ES modules so a save is reflected almost immediately, and for production it bundles everything into a handful of hashed files. It exists because a bundler that rebuilds the whole application on every keystroke gets slow as the application grows.

**Mental model**. Two different engines for two different jobs. Development is unbundled and transformed on request; production is bundled and optimised once.

**Beginner**. `npm run dev` starts the dev server on port 5173, `npm run build` writes `dist/`, and `npm run preview` serves that output. `web/package.json` wires them: `"build": "tsc --noEmit && vite build"`, so a type error fails the build before any bundling happens.

**Intermediate**. In development the browser requests each module and Vite transforms it on demand, using esbuild, a bundler written in Go, for TypeScript and JSX stripping. esbuild is fast and does not type-check, which is why type checking is a separate `tsc --noEmit` step. For production Vite uses Rollup, which does the tree shaking, code splitting and asset hashing. The hashed filenames are what let `infra/nginx.conf` cache `/assets/` for a year with `Cache-Control: public, immutable` while refusing to cache `index.html` at all.

**Advanced**. The dev proxy is the configuration decision worth defending. The production topology is a single origin: nginx serves the bundle and proxies `/api/*` to the API. If development used a different origin, every request would be cross-origin, which would mean CORS, and the httpOnly `SameSite=Strict` cookie would not be sent. The proxy makes the URL shape identical in both environments:

```ts
  server: {
    port: 5173,
    proxy: {
      // Matches the `api` service in infra/docker-compose.yml. Overriding this
      // would need @types/node for process.env, which is not on the approved
      // dependency list, so the target is a constant.
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: false,
      },
    },
  },
```

`changeOrigin: false` keeps the original `Host` header, matching what nginx sends in production. The comment also records a dependency consequence: making the target configurable would need `@types/node` for `process.env`, which is not approved, so it is a constant.

The second advanced point is that one config file serves two tools. The file imports `defineConfig` from `vitest/config` rather than from `vite`, and the comment explains: "Vitest's defineConfig is Vite's plus the `test` field, so one file configures both without pulling in extra typings." The `test` block sets `environment: 'jsdom'`, `globals: true` and the setup file. `sourcemap: true` is on for the production build so a stack trace from a deployed bundle is readable.

**In this project**. `infra/Dockerfile.web` runs the build in a Node stage and copies only the output into nginx:

```text
FROM nginx:1.27-alpine AS runtime

COPY infra/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
```

The final image contains static files and no Node runtime, which removes the entire JavaScript toolchain from the production attack surface.

**Not used, and why that matters**. No environment variables in the bundle, so there is no `import.meta.env.VITE_API_URL` and no risk of a build-time secret ending up in a file the browser downloads. The API path is relative, `/api/...`, which works in development through the proxy and in production through nginx with nothing injected. No webpack and no custom Rollup plugins; the only plugin is `@vitejs/plugin-react`.

**Interview questions**

1. **Why does development use esbuild and production use Rollup?** Different goals. In development the job is to transform one file as fast as possible on request, and esbuild in Go does that in milliseconds without type checking. For production the job is tree shaking, splitting and hashing across the whole graph, which is what Rollup is good at. Type checking is a separate `tsc --noEmit` step so neither bundler has to do it.
2. **What does the dev proxy actually solve?** It makes the API live at `/api` in development just as it does in production. Without it the browser would be calling a second origin, which means CORS and a session cookie that `SameSite=Strict` would not send. With it, there is one URL shape and no CORS anywhere in the system.
3. **How does the hashed asset naming interact with caching?** Rollup writes `assets/index-<hash>.js`, so a new build produces a new filename. nginx can then cache `/assets/` for a year as immutable, and must not cache `index.html`, which is the one file that references the current hashes. That pairing is in `infra/nginx.conf`, and getting it backwards serves stale asset references after a deploy.
4. **Why is `tsc --noEmit` part of the build script and not just CI?** Because esbuild strips types without checking them, so `vite build` alone would happily bundle a type error. Chaining `tsc --noEmit && vite build` means a local build fails for the same reason CI would.

### 3.16 react-router-dom 7.18.8

**What it is**. A single-page application serves one HTML file and changes what is on screen without a full page load. react-router-dom maps the browser's URL to the component that should be rendered, and keeps the address bar, the back button and bookmarks working.

**Mental model**. The URL is state. The router reads it, picks a matching route, and renders that element; navigating is a state change, not a request to the server.

**Beginner**. `BrowserRouter` wraps the app and uses the HTML5 history API. `Routes` holds a list of `Route` elements, each with a `path` and an `element`. `Link` renders an anchor that navigates without reloading, and `Navigate` performs a redirect during render.

**Intermediate**. A path segment prefixed with a colon is a parameter: `/verify/:token` matches `/verify/abc` and `useParams()` returns `{ token: 'abc' }`. `useNavigate` navigates from an event handler, and `replace: true` replaces the current history entry instead of pushing, so a redirect does not leave a dead entry behind the back button. `useLocation` reads the current path, which the guards pass along as redirect state.

**Advanced**. Two points matter here. First, client routing needs a server that cooperates: a browser asking for `/verify/abc` directly must receive `index.html`, because no such file exists. `infra/nginx.conf` does that with `try_files $uri $uri/ /index.html;` and the comment names the reason: "`/verify/:token` and `/unsubscribe/:token` are React routes reached from an email, so unknown paths must return index.html rather than 404."

Second, a route guard is a component that renders either its children or a redirect. `web/src/components/Guards.tsx` has three, and each handles the loading state first:

```tsx
export function RequireAdmin({ children }: { children: ReactNode }): JSX.Element {
  const { status, user } = useSession();
  const location = useLocation();

  if (status === 'loading') {
    return <Loading label="Checking your session…" />;
  }
  if (status === 'anonymous') {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  if (user?.role !== 'admin') {
    // A signed-in student lands back on their own page rather than /login,
    // which would wrongly imply their session had expired.
    return <Navigate to="/deadlines" replace />;
  }
  return <>{children}</>;
}
```

The ordering is the design: without the `'loading'` branch, the first render of every protected page would redirect to `/login` before `GET /api/auth/me` had answered.

**In this project**. `web/src/App.tsx` declares the whole route table in one place, wrapping protected elements in guards and leaving the email-reached routes public:

```tsx
        {/* Reached from an inbox, so these are public: the token is the proof. */}
        <Route path="/verify/:token" element={<VerifyPage />} />
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/reset-password/:token" element={<ResetPasswordPage />} />
        <Route path="/unsubscribe/:token" element={<UnsubscribePage />} />
```

A `path="*"` route renders a 404 page, and `HomeRedirect` sends an admin to `/admin/deadlines` and a student to `/deadlines`. The guards' own file docstring states the boundary plainly: "These exist for navigation only. Every endpoint enforces the same rules server-side, independently; a guard here is a convenience, not a security boundary."

**Not used, and why that matters**. No data loaders, no `createBrowserRouter` data APIs and no lazy route splitting. Pages fetch in a `useEffect` and hold their own state, which keeps data flow in one place per page; loaders would move it into the route configuration and add a second place to look. Nothing is code-split, because the whole bundle is small and one request is faster than two on a slow connection.

**Interview questions**

1. **Why does nginx need to know about your routes?** Because the routes do not exist as files. A student clicking `/verify/<token>` in an email makes a real HTTP request, and without `try_files ... /index.html` nginx answers 404 and the app never boots. The server returns the shell and the router takes it from there.
2. **Are your route guards security?** No, and the file says so. They stop a student navigating into an admin page and seeing a broken screen. The server rejects the same requests independently through `require_admin`, and the backend property test covers it. Bypassing a guard in the browser gains nothing because the API still says 403.
3. **Why does a guard render a loading state rather than redirecting immediately?** Because the session is unknown until `GET /api/auth/me` answers. Redirecting on the unknown state would bounce every signed-in user to the login page on first load, then back again, which looks exactly like a broken session.
4. **Why does a non-admin get sent to `/deadlines` and not `/login`?** Because they are signed in. Sending them to the login page would tell them their session had expired, which is false and sends them to re-enter a password they do not need.

### 3.17 Vitest 5.1.2 with Testing Library

**What it is**. Vitest is a test runner that shares Vite's transform pipeline, so tests run through the same TypeScript and JSX handling as the application. Testing Library renders components into a simulated DOM and provides queries that find elements the way a user would, by visible text or accessible role.

**Mental model**. Test what a student sees on screen, not what the component does internally.

**Beginner**. `npm test` runs `vitest run` once and exits, which is what CI needs. Tests use `describe`, `it` and `expect`, available as globals because `globals: true` is set in `web/vite.config.ts`. `render(<Component />)` mounts the component and `screen.getByText(...)` finds a node.

**Intermediate**. jsdom is a JavaScript implementation of DOM and HTML APIs running in Node, so there is no browser and no window to open. It is configured with `environment: 'jsdom'` and pinned at `"jsdom": "29.1.1"`. Queries come in three families: `getBy` throws if nothing matches, `queryBy` returns null, and `findBy` returns a promise that retries until the element appears, which is what asynchronous data loading needs. `web/vitest.setup.ts` registers the jest-dom matchers and cleans up after each test:

```ts
import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

afterEach(() => {
  cleanup();
});
```

**Advanced**. The useful discipline is what gets mocked and what does not. These tests mock the API client module and nothing else, so the router, the session provider, the guards and the real components all run:

```tsx
vi.mock('../api/client', () => ({
  fetchMe: vi.fn(),
  listDeadlines: vi.fn(),
  setSubscription: vi.fn(),
  logout: vi.fn(),
  ApiError: class ApiError extends Error {},
  UnauthorizedError: class UnauthorizedError extends Error {},
}));
```

`vi.mocked(fetchMe)` gives a typed handle to the mock, so `mockResolvedValue(student)` is type-checked against the real signature. Components are rendered inside `MemoryRouter`, a router that keeps history in memory and accepts `initialEntries={[path]}`, which is how `Guards.test.tsx` renders the app at `/admin/deadlines` as a student and asserts the redirect.

The second advanced point is what the assertions check. `src/routes/DeadlinesPage.test.tsx` renders a deadline with `due_at: '2027-01-10T11:30:00Z'` and asserts the IST rendering a student would read, with the arithmetic stated in a comment: "2027-01-10T11:30:00Z is 17:00 IST on 10 January." That is a user-visible assertion. It would still pass if the component were rewritten, and it fails if the time zone handling breaks.

**In this project**. The suite is 55 frontend tests across six files, covering the date helpers in isolation (`src/lib/datetime.test.ts`), the guards, the signup form, the password reset flow and the deadline list. The date tests pin behaviour that has nothing to do with the test machine:

```ts
  it('does not depend on the machine time zone', () => {
    // Formatting is pinned to Asia/Kolkata, so the same input always yields the
    // same output wherever the test runs.
    expect(formatIstDate('2027-06-15T18:29:00Z')).toBe('15 Jun 2027');
    expect(formatIstDate('2027-06-15T18:31:00Z')).toBe('16 Jun 2027');
  });
```

**Not used, and why that matters**. `@testing-library/user-event` is forbidden by name in the dependency policy, with the reason "fireEvent ships inside @testing-library/react". There is no Playwright or Cypress end-to-end layer; the equivalent coverage comes from the CI `stack` job, which starts the real Docker stack and curls the single origin to prove the bundle and the API share it. No snapshot tests either, because a snapshot asserts the markup rather than what the user can read, and it goes stale on every styling change.

**Interview questions**

1. **Why query by visible text instead of by test id?** Because the assertion should fail when the student's experience breaks, and pass when the implementation changes. Querying for the IST date string tests the thing that matters. A test id would keep passing with the wrong date on screen.
2. **What is jsdom and what can it not do?** It implements the DOM and HTML APIs in Node, so components can mount and events can fire with no browser. It cannot do layout, so anything about pixels, scrolling or real CSS is out of scope, which is part of why styling is plain CSS and is not under test.
3. **Why mock the API client module and nothing else?** Because that is the only boundary that would reach the network. Everything above it, routing, the session context, the guards and the rendering, is exactly the code I want exercised. Mocking the components or the router would leave the integration between them untested.
4. **What covers the parts these tests cannot?** The CI `stack` job builds the real images, starts the compose stack, and checks that `http://localhost:8080/` serves the bundle and `/api/health` answers through the same origin with no CORS headers. That is the one assertion a jsdom test cannot make.

### 3.18 pytest 9.2.0 with pytest-asyncio 1.5.0

**What it is**. pytest runs Python tests. A test is a function whose name starts with `test_`, and an assertion is the plain `assert` statement. pytest-asyncio is the plugin that lets a test be a coroutine, which is required here because almost everything in the application is `async def`.

**Mental model**. A fixture is a named resource with a lifetime. Tests declare the resources they need as parameters, and pytest builds and tears them down in dependency order.

**Beginner**. `uv run pytest -q` runs the suite. A fixture is a function decorated with `@pytest.fixture`; requesting it by parameter name gives its value. `tests/factories.py` holds helpers such as `make_student` and `make_deadline` so each test states only what is relevant to it.

**Intermediate**. Configuration lives in `pyproject.toml` under `[tool.pytest.ini_options]`. `asyncio_mode = "auto"` means every `async def` test is treated as an async test without a decorator. `filterwarnings = ["error"]` turns warnings into failures, so a deprecation in a dependency is a build failure rather than noise. Markers are declared rather than invented: `integration` for anything needing a live PostgreSQL and `slow` for multi-second reliability tests.

Markers are also applied automatically, which removes a class of human error:

```python
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> Iterator[None] | None:
    """Mark every test that touches a database fixture as `integration`."""
    database_fixtures = {"db", "engine", "raw_connection", "truncated_db", "migrated_database"}
    for item in items:
        if database_fixtures & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.integration)
```

**Advanced**. Event loop scope is the detail that bites every async test suite, and the configuration records the reasoning:

```text
asyncio_mode = "auto"
# One event loop for the whole session: the engine and connection pool are
# session-scoped, and a function-scoped loop cannot borrow them.
asyncio_default_fixture_loop_scope = "session"
asyncio_default_test_loop_scope = "session"
```

The engine and its pool hold connections bound to the loop that created them. With the default function-scoped loop, each test would get a new loop while the pool still held sockets registered with the old one, which fails in ways that look like driver bugs. Setting both scopes to `session` means one loop, one engine, one pool for the whole run.

The second advanced point is environment isolation. The `isolated_app_env` autouse fixture deletes a list of application variables and switches off the dotenv source, because two sources otherwise leak into configuration tests: the developer's shell and the `.env` file the Docker stack uses. It also calls `get_settings.cache_clear()`, since `get_settings` is wrapped in `lru_cache`.

**In this project**. Fixtures are layered by cost: `database_url` and `migrated_database` are session-scoped, `engine` is session-scoped, and the per-test `db`, `truncated_db`, `app` and `client` fixtures build on them. Two session styles exist for a reason, stated in their docstrings: `db` rolls everything back and is fast, while `truncated_db` commits, "for tests that need several real connections to see the same rows, such as the concurrency and lease tests."

**Not used, and why that matters**. No mocked database and no SQLite. `tests/conftest.py` refuses a non-PostgreSQL DSN outright, because `FOR UPDATE SKIP LOCKED` does not exist elsewhere and the entire concurrency design would go untested. No `unittest.mock` patching of application internals either; the seams are constructor arguments, `create_app(settings=..., mailer=...)` and the mailer's client factory, so tests swap implementations instead of monkeypatching modules.

**Interview questions**

1. **Why is the event loop session-scoped?** Because the engine and its connection pool are session-scoped, and pooled connections belong to the loop that opened them. A fresh loop per test would try to use sockets registered with a dead loop. One loop for the whole session keeps the pool valid.
2. **Why no SQLite for speed?** Because the behaviour under test does not exist in SQLite. `FOR UPDATE SKIP LOCKED`, partial indexes, `ON CONFLICT DO UPDATE ... WHERE`, and `timestamptz` arithmetic are all PostgreSQL. A green suite on SQLite would prove nothing about the queue, so the conftest raises if the DSN is not `postgresql+psycopg://`.
3. **How do tests stay isolated without recreating the schema?** The `db` fixture wraps each test in a transaction on a dedicated connection and rolls it back. Tests that need cross-connection visibility use `truncated_db`, which truncates before and after. Migrations run once per session.
4. **Why `filterwarnings = ["error"]`?** Because a deprecation warning is a future break, and in a suite this size warnings scroll past unread. Turning them into failures means I deal with them when they appear, in the version of the library where they are still just warnings.

### 3.19 Hypothesis 6.179.0

**What it is**. Hypothesis is a property-based testing library. Instead of writing examples, you state a property that should hold for every input, and the library generates inputs trying to falsify it. When it finds a failure it shrinks the input to the smallest example that still fails.

**Mental model**. An example test asks "does this case work?". A property test asks "is this statement true?", and the library spends its budget trying to prove it is not.

**Beginner**. `@given(study_year=study_years, at=utc_datetimes)` injects generated values into a test. A strategy is a generator description: `st.integers(min_value=1, max_value=4)`, `st.sampled_from(BRANCHES)`, `st.datetimes(...)`. `tests/strategies.py` holds every strategy the suite uses, so the generated domain stays consistent across properties.

**Intermediate**. Strategies compose. `.map` transforms a drawn value, `st.one_of` unions strategies, and `@st.composite` builds a record by drawing its parts. The window strategy shows why composition has to be done carefully:

```python
#: Aware UTC datetimes inside a single academic session. The window must be
#: expressed in IST and then converted: a UTC-defined window leaks across the
#: boundary, because 30 June 19:00 UTC is already 1 July in IST.
utc_datetimes_within_one_session = st.datetimes(
    min_value=datetime(2026, 7, 1, 0, 0, 0),
    max_value=datetime(2027, 6, 30, 23, 59, 59),
).map(lambda value: value.replace(tzinfo=IST).astimezone(UTC))
```

Shrinking is the feature that makes failures usable. After finding any failing input, Hypothesis repeatedly simplifies it, smaller integers, shorter lists, earlier dates, while the test still fails, and reports the minimal case.

**Advanced**. Two operational problems appear when properties touch a database.

The first is the per-example deadline. Hypothesis fails an example that takes longer than 200 milliseconds by default, and a round trip to PostgreSQL plus a truncate blows that routinely. `tests/conftest.py` registers profiles instead of disabling checks per test:

```python
settings.register_profile(
    "project",
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
```

The second is database reuse. Hypothesis runs many examples inside one test function, so a function-scoped fixture is created once and shared by every example. That is what `HealthCheck.function_scoped_fixture` warns about, and the warning is legitimate: rows written by example 1 are still there for example 2. The database-backed properties deal with it by truncating inside the test body, so each example starts clean:

```python
    session = truncated_db
    await session.execute(TRUNCATE_ALL)
    await session.commit()
```

A `fast` profile with 25 examples exists for iteration, selected with `HYPOTHESIS_PROFILE=fast`.

**In this project**. Twenty properties are expressed with Hypothesis, covering the time conversion, the cohort predicate against a reference implementation, claim selection, the pre-send gate, the retry state machine, the counters, token signing, and the invariant that no stale version is ever sent. The strongest pattern is a reference implementation in plain Python compared against the real SQL. `tests/test_property_07_claim_selection.py` writes the claim predicate twice:

```python
def is_claimable(row: dict[str, Any], at: datetime) -> bool:
    """Reference implementation of the claim predicate, in plain Python."""
    if row["status"] == "pending":
        return bool(row["next_attempt_at"] <= at)
    if row["status"] == "claimed":
        return row["claimed_until"] is not None and row["claimed_until"] < at
    # sent, failed and cancelled are terminal and fall outside both branches.
    return False
```

The README records what this bought, and it is the answer to give when asked whether property testing is worth the effort. Hypothesis shrank to `a = 2026-07-01 00:00 UTC, b = 2027-06-30 19:00 UTC` and exposed that a "single academic session" window defined in UTC straddles the July boundary in IST. On Property 9 it shrank to `['run_worker', 'move_date']` and showed the assertion itself was wrong: a reminder sent at version 1 stays correct after a later edit moves the deadline to version 2. It also found two real bugs, both now fixed with regression tests: re-subscribing could not restore reminders because `ON CONFLICT DO NOTHING` matched the cancelled rows unsubscribe had left, and the backfill filtered deadlines by cohort but never re-checked the student's own eligibility.

**Not used, and why that matters**. Hypothesis's stateful testing API is not used for the whole system, although the Property 9 sequence shows where it would fit. Generated data never reaches the mail provider; the `FakeMailer` takes a seed so failure injection is reproducible. And properties are not used where a table of examples is clearer, such as the HTTP status codes of the auth endpoints.

**Interview questions**

1. **What does property testing give you that examples do not?** Examples test the cases I thought of. A property states the rule, and Hypothesis spends two hundred attempts trying to break it. On the IST conversion it found a boundary I had reasoned about incorrectly, which no example of mine would have covered, because my examples came from the same wrong reasoning.
2. **What is shrinking and why does it matter?** When a property fails, Hypothesis simplifies the input while keeping the failure, so instead of a random 14-row list with awkward timestamps I get the two-element case that still breaks. On Property 9 the shrunk sequence `['run_worker', 'move_date']` was short enough to read, and reading it showed my assertion was wrong rather than the code.
3. **What is the database reuse problem?** Hypothesis runs many examples inside one test function, so a function-scoped database fixture is set up once and shared. Example two sees example one's rows. The health check warns about it; I suppress the warning knowingly and truncate inside the test body so each example starts from an empty schema.
4. **Why `deadline=None`?** Because the default fails any example taking more than 200 milliseconds, and these examples do real round trips to PostgreSQL plus a truncate. The deadline is a latency check, not a correctness check, so it is off in the project profile rather than suppressed case by case.
5. **How do you avoid a property test that just reimplements the code?** By making the reference implementation obviously correct and structurally different. The claim predicate is twelve lines of Python compared against a `FOR UPDATE SKIP LOCKED` statement, and the IST send time is computed in Python and compared against SQL. If both were written the same way, agreement would prove nothing.

### 3.20 ruff 0.17.8

**What it is**. ruff is a linter and formatter for Python, written in Rust. A linter reports code that is legal but wrong or inconsistent; a formatter rewrites layout so nobody argues about it. ruff replaces flake8, isort and black with one tool fast enough to run on every save.

**Mental model**. One binary, one configuration block, one pass over the syntax tree.

**Beginner**. `uv run ruff check .` reports problems and `uv run ruff format --check .` verifies formatting without rewriting. Both run in CI as separate steps, so a formatting failure is distinguishable from a lint failure.

**Intermediate**. The configuration is six lines in `pyproject.toml`:

```text
[tool.ruff]
line-length = 100
target-version = "py312"
# Spec documents contain illustrative Python in fenced blocks; they are prose, not source.
extend-exclude = [".kiro", "web", "migrations/versions"]

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B", "ASYNC", "RUF"]
```

Each selected code is a rule family: `E` and `F` are pycodestyle and Pyflakes, `I` is import sorting, `UP` is pyupgrade, which rewrites old syntax to modern equivalents, `B` is flake8-bugbear, which catches likely bugs rather than style, `ASYNC` is async-specific checks, and `RUF` is ruff's own rules.

**Advanced**. `ASYNC` is the family that earns its place in this codebase. It flags blocking calls inside async functions, such as `time.sleep` where `asyncio.sleep` was meant, and that is a defect that would otherwise stall the worker's event loop silently. `B` catches mutable default arguments and loop variables captured in closures, both of which are easy to write and hard to see.

The exclusions are deliberate rather than convenient. `migrations/versions` is excluded because Alembic's generated DDL has long literal lines whose readability does not improve under a formatter, and `.kiro` holds specification documents with illustrative Python in fenced blocks, which is prose and not source.

**In this project**. ruff runs in three places and they agree: `make test` runs `ruff check .`, the CI backend job runs `ruff check .` and `ruff format --check .` as separate steps, and the same version is pinned in the dev dependency group so a local run cannot differ from CI.

**Not used, and why that matters**. No black, no isort, no flake8 and no pylint, so there is one tool and no chance of two formatters disagreeing. Security linting with bandit is not in place; the equivalent coverage here comes from targeted tests, such as the dependency policy test and the compose path test, rather than a generic rule set.

**Interview questions**

1. **Why one tool instead of black plus isort plus flake8?** Because three tools mean three configurations that can disagree about line length and import order, and a slow pre-commit step. ruff does all three, and `select` makes explicit which rule families are on.
2. **Which rule family has actually caught something?** `ASYNC`. In an event-loop codebase a stray blocking call is a real defect and looks completely normal in review. `B` is the other one worth having, since it catches mutable default arguments and closure capture in loops.
3. **Why exclude the migration versions directory?** Because that file is generated DDL with long literal arguments, and reformatting it would create a diff on every migration without making it more readable. The schema it creates is checked by a test, which is a stronger guarantee than its formatting.
4. **Why is `ruff format --check` a separate CI step from `ruff check`?** So the failure message says which one failed. A formatting diff and a lint error need different fixes, and collapsing them into one step hides that.

### 3.21 mypy 2.5.0, strict

**What it is**. mypy is a static type checker for Python. It reads the type annotations and reports calls that cannot be correct, such as passing `None` where an `int` is required, without running the program. Python does not enforce annotations at runtime, so mypy is what makes them mean something.

**Mental model**. Annotations are claims. mypy is the thing that checks the claims are consistent with each other.

**Beginner**. `uv run mypy` checks the files listed in the configuration. An error names the file, the line and the mismatch, for example assigning `str | None` to a `str`.

**Intermediate**. The configuration enables strict mode over three packages:

```text
[tool.mypy]
python_version = "3.12"
strict = true
warn_unreachable = true
files = ["api", "worker", "tests"]
exclude = ["^web/", "^migrations/versions/"]
```

`strict` is a bundle: every function must be annotated, implicit `Optional` is off, untyped calls are errors, and `Any` cannot silently spread. `warn_unreachable` flags code the type system proves cannot run, which catches a redundant `None` check after a non-optional parameter and, more usefully, a condition that is already impossible.

Tests are included, which is unusual and deliberate: a test that constructs a `Settings` with the wrong argument type should fail type checking rather than at runtime in CI.

**Advanced**. Strict mode makes third-party gaps visible, and the interesting question is what you do about them. This codebase has three accommodations, each narrow and commented.

The first is `execute_rowcount` in `api/db.py`, which confines a single `cast(CursorResult[Any], result)` to one function because `AsyncSession.execute` is not typed to return the class that carries `rowcount`.

The second is Hypothesis, whose `@given` decorator rewrites a function's signature so strict mode cannot follow it:

```text
[[tool.mypy.overrides]]
# Hypothesis's @given rewrites signatures; strict mode cannot follow it.
module = "tests.*"
disallow_untyped_decorators = false
```

The third is a handful of `# type: ignore[arg-type]` comments where a `str` column feeds a Pydantic `Literal` field, as in `api/routers/deadlines.py`'s `_to_response`: `branch=deadline.branch,  # type: ignore[arg-type]`. The database guarantees the value through a `CHECK` constraint, but the ORM column is typed `str | None`, and narrowing it would mean a runtime check that re-validates what the database already enforces. Each ignore names its error code, so it cannot silence anything else.

**In this project**. mypy runs as its own CI step (`uv run mypy`) and in `make test`. The strictness is what makes `Mapped[int]`, `Mapped[str | None]` and the `Annotated` dependency aliases carry information: `AdminDep` is `Annotated[User, Depends(require_admin)]`, so an endpoint that declares it gets a `User` and mypy knows it.

**Not used, and why that matters**. The frontend is excluded, because `tsc --noEmit` checks it. `migrations/versions` is excluded, because Alembic's `op` calls are dynamically typed DDL and annotating them would add nothing. There are no blanket `ignore_missing_imports` settings and no module-wide `disable_error_code`; every accommodation is one line with a stated reason.

**Interview questions**

1. **What does strict mode actually turn on?** Every function must be annotated, implicit `Optional` is off, untyped function calls and untyped decorators are errors, and returning `Any` from a typed function is flagged. The effect is that an unannotated function is a build failure rather than a hole the checker walks around.
2. **Why type-check the tests?** Because tests construct domain objects, and a test that passes a string where an int belongs is a bug in the test that otherwise surfaces as a confusing runtime failure. The only relaxation is `disallow_untyped_decorators` for Hypothesis, which rewrites signatures in a way strict mode cannot follow.
3. **How do you justify a `type: ignore`?** Each one names its error code and sits on a line where the database already enforces the constraint, such as a `str` column feeding a `Literal` field guaranteed by a `CHECK`. The alternative is a runtime check that re-validates what PostgreSQL has already guaranteed, which costs code and buys nothing.
4. **mypy and Pydantic both deal with types. Do they overlap?** No, they work at different times. mypy checks my code against itself before it runs. Pydantic checks data from outside at runtime. A request body cannot be validated by mypy, and a wrong argument in my own code cannot be caught by Pydantic.

### 3.22 Docker and Docker Compose

**What it is**. Docker packages an application together with its dependencies into an image, and runs that image as a container: an isolated process with its own filesystem and network namespace. Compose describes a set of containers and the relationships between them in one YAML file, so a multi-service system starts with one command.

**Mental model**. An image is a stack of read-only layers plus a command. A container is that stack with a writable layer on top and a process running inside it. Anything not written to a volume disappears when the container does.

**Beginner**. `docker compose up -d --build` builds and starts the stack in the background. `infra/docker-compose.yml` declares five services: `postgres`, `migrate`, `api`, `worker` and `web`. The API and the worker run the same image and differ only in their command.

**Intermediate**. Layers are cached by their inputs, which is why `infra/Dockerfile.api` copies the manifests and installs dependencies before copying the source. The web image is a multi-stage build: a `node:22-slim` stage runs `npm ci` and `npm run build`, and the runtime stage copies only `/app/dist` into `nginx:1.27-alpine`, so the final image has no Node and no `node_modules`.

Healthchecks let Compose express readiness rather than just start order. PostgreSQL declares `pg_isready`, and the dependent services wait on it:

```yaml
    depends_on:
      postgres:
        condition: service_healthy
      migrate:
        condition: service_completed_successfully
```

`service_completed_successfully` is what makes migrations a precondition: the API cannot start until `alembic upgrade head` has exited zero.

**Advanced**. Three operational details in this repository came from real failures.

- **Project directory resolution.** Compose sets its project directory to the parent of the first `-f` file, so `-f infra/docker-compose.yml` makes it look for `infra/.env` when interpolating `${VAR}`, and the required variables are reported as missing even though `.env` is in the repository root. Every invocation therefore passes `--project-directory` and `--env-file`, as the `Makefile` records: "`--project-directory` and `--env-file` are required, not cosmetic." Build contexts resolve from the project directory too, which is why every service declares `context: .` with a comment explaining that `".."` pointed one level above the repository.
- **Bind mounts create what is missing.** Docker creates a missing bind-mount source as an empty directory, so a path typo produces a directory where a file was expected and an error that complains about directories. `infra/docker-compose.prod.yml` mounts `./infra/Caddyfile:/etc/caddy/Caddyfile:ro` and says so, and `tests/test_compose_paths.py` asserts every mounted path and build context exists on disk.
- **Image tag sharing.** `migrate`, `api` and `worker` all declare `image: campus-deadline-reminder-app`, with the reason in a comment: "separate tags let one go stale while the others are rebuilt, which is exactly how migration 0002 went missing once."

**In this project**. Scaling is a flag rather than a configuration change, because `SKIP LOCKED` makes workers interchangeable:

```yaml
  # Scale with: docker compose -f infra/docker-compose.yml up -d --scale worker=3
  worker:
```

Ports are bound to loopback in development, `"127.0.0.1:5432:5432"` and `"127.0.0.1:8080:80"`, with the comment "on a public VM the database must never be reachable from outside the host." In production only Caddy holds public ports. The application image drops privileges with `useradd --create-home --uid 10001 appuser` and `USER appuser`, and every production service carries a memory limit summing to 752M under a 1 GiB VM, because "an OOM-killed sshd is an unreachable VM."

**Not used, and why that matters**. No Kubernetes, no Swarm and no registry; the VM builds its own images natively, which is also why the `arm64` CI job exists. No bind mount of source code into the API container in development, so the running container always matches a built image rather than whatever is on disk. The production overlay keeps the base file unchanged, so local development runs the same nginx configuration that is tested.

**Interview questions**

1. **Why do all your compose commands pass `--project-directory`?** Because Compose takes the project directory from the parent of the first `-f` file. With the compose files in `infra/`, it looks for `infra/.env` and reports `SITE_DOMAIN` as missing even though `.env` is at the root. The flag also fixes build-context resolution, and a CI step asserts that the invocation without it still fails, so the flags are not left in by accident.
2. **Why is migration a separate service?** So it runs exactly once and the application waits for it. `restart: "no"` plus `service_completed_successfully` means a failed migration stops the deploy instead of starting an API against an old schema, and CI checks the migrate container's exit code.
3. **Why do the API and worker share one image?** They share all their code; only the command differs. One tag means they cannot drift, which has bitten me before when a stale tag left a migration out of one of them.
4. **What happens to the database if you run `docker compose down`?** Nothing, unless `-v` is passed. The data lives in the `postgres_data` named volume, which outlives the container. The `down -v` in CI is deliberate because that data is disposable; the `make down` target omits it and says "keeping the data volume".

### 3.23 nginx 1.27

**What it is**. nginx is a web server and reverse proxy. Here it does two jobs at once: it serves the compiled React files as static content, and it forwards requests beginning with `/api/` to the API container. Doing both from one server is what gives the browser a single origin.

**Mental model**. One `server` block, several `location` blocks. The most specific matching location wins, and each decides whether to read a file from disk or hand the request to an upstream.

**Beginner**. `root /usr/share/nginx/html;` points at the copied `dist/` output. `location /` serves files, `location /api/` proxies. `try_files $uri $uri/ /index.html;` tries the requested path as a file, then as a directory, then falls back to the SPA shell.

**Intermediate**. Caching policy is split by file type. `/assets/` carries hashed filenames so it is cached for a year as immutable, while `index.html` is `no-store, must-revalidate`, because it is the file that names the current hashes. Proxy headers are set explicitly, including `X-Forwarded-For`, which the API's rate limiter reads. Response headers add basic hardening: `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, and `server_tokens off` so the version is not advertised.

**Advanced**. The resolver and variable-upstream trick is the configuration detail most worth being able to explain:

```nginx
    location /api/ {
        resolver 127.0.0.11 valid=10s ipv6=off;
        set $api_upstream http://api:8000;
        proxy_pass $api_upstream$request_uri;
        proxy_http_version 1.1;
```

With a literal `proxy_pass http://api:8000;`, nginx resolves the name `api` once at startup and caches the address for the life of the process. Recreating the API container gives it a new address on the compose network, and every request 502s until nginx is restarted as well. Putting the upstream in a variable defers resolution to request time, and `resolver 127.0.0.11` points at Docker's embedded DNS with a ten-second cache.

That fix has a consequence that must be handled in the same block. When `proxy_pass` contains a variable, nginx no longer appends the matched location's remaining URI, so the path would arrive stripped. `$request_uri` is added explicitly to preserve the full original path, including the `/api` prefix the API expects, and the comment in the file states exactly that.

Timeouts are chosen against the application's behaviour rather than copied: `proxy_read_timeout 30s` is "longer than the mailer timeout, so an admin action that triggers a fan-out is never cut off mid-transaction."

**In this project**. The single-origin property is the reason CORS does not exist anywhere in the system, and the file's opening comment makes the chain explicit: one origin means the session cookie can be httpOnly, Secure and `SameSite=Strict`, and no CSRF token library is needed. The CI `stack` job proves it by curling the bundle and the health endpoint from the same port and asserting no `access-control-*` header comes back.

**Not used, and why that matters**. nginx does not terminate TLS; Caddy does, and nginx listens on plain port 80 inside the compose network. No `limit_req` rate limiting at the proxy, because rate limiting is in the database where it survives restarts and is keyed per account as well as per IP. No `upstream` block with health checks, since there is one API container and Docker's DNS plus request-time resolution covers recreation.

**Interview questions**

1. **Why is the upstream in a variable?** Because a literal upstream is resolved once at startup and cached forever. Recreating the `api` container changes its IP and every request 502s until nginx restarts too. A variable upstream plus `resolver 127.0.0.11 valid=10s` re-resolves through Docker's DNS, so the proxy recovers on its own.
2. **What breaks when you do that, and how do you fix it?** nginx stops appending the location's remaining URI when `proxy_pass` contains a variable, so `/api/health` would arrive as `/health` or worse. Appending `$request_uri` passes the original path through unchanged, prefix included.
3. **Why serve the bundle and proxy the API from the same server?** Because it removes cross-origin requests from the system. One origin means no CORS configuration to get wrong, and it means the session cookie can be `SameSite=Strict`, which is the strongest CSRF defence available without a token library.
4. **Why does `try_files` fall back to `index.html`?** Because `/verify/<token>` and `/unsubscribe/<token>` are routes inside the React app, not files on disk, and they are opened straight from an email. Without the fallback nginx would answer 404 and the student would never reach the page the link was for.

### 3.24 Caddy 2.8

**What it is**. Caddy is a web server whose distinguishing feature is automatic HTTPS. Given a domain name, it obtains a TLS certificate from Let's Encrypt, installs it, serves HTTPS, and renews before expiry with no cron job and no certbot hook. In this stack it sits in front of nginx as the only container holding public ports.

**Mental model**. A Caddyfile is a list of site blocks. A block whose address is a domain name gets a certificate automatically; a block addressed `http://` stays plain HTTP deliberately.

**Beginner**. `infra/Caddyfile` has a global options block setting the ACME contact email, a plain-HTTP block on port 80, and the site block for `{$SITE_DOMAIN}`. `{$VAR}` reads an environment variable, which Compose supplies from `.env` and fails fast if unset.

**Intermediate**. The site block does three things: compresses responses (`encode zstd gzip`), reverse-proxies everything to `web:80` with forwarded headers, and sets security headers including HSTS and a Content-Security-Policy restricted to `'self'`. The HSTS comment notes a real constraint: drop `preload` unless you intend to submit the domain, because on a DuckDNS subdomain the parent owns the policy.

ACME HTTP-01 is the challenge type in play. To prove control of a domain, Caddy serves a token at `/.well-known/acme-challenge/<token>` on port 80, and the certificate authority fetches it. That is why port 80 must stay reachable even on an HTTPS-only site.

**Advanced**. The `/healthz` block is the part with the best story behind it, and the comment in the file is the evidence:

```text
http://:80 {
	handle /healthz {
		respond "ok" 200
	}
```

The container healthcheck previously requested `http://127.0.0.1:80/`, which Caddy answers with its automatic HTTP-to-HTTPS redirect. wget followed the 308 to `https://{$SITE_DOMAIN}/`, that handshake carried no usable SNI, and the probe died with a TLS alert while the site itself served perfectly, reaching `FailingStreak` 300 against a healthy container. The probe was grading the redirect chain, not liveness. The fix is a route that answers on `:80` for any `Host`, needs no upstream, no disk and no TLS, plus `--max-redirect=0` in the probe so a future redirect fails loudly instead of being followed.

Two more details in the same block are worth defending. Taking over `:80` does not break certificate issuance, because Caddy answers the ACME challenge ahead of any user-defined handler; the comment even cites the mechanism, `caddyhttp/server.go` calling `tlsApp.HandleHTTPChallenge()` before the primary handler chain. And the redirect is written as `redir https://{$SITE_DOMAIN}{uri} 308` rather than `permanent`, because the Caddyfile's `permanent` means 301, and a 301 allows a client to rewrite a POST as a GET when following it, so an `http://` POST to `/api/*` would arrive as a GET and fail far from its cause. 308 keeps the permanent cache semantics and requires the method and body to be preserved.

**In this project**. Caddy runs from `infra/Dockerfile.caddy`, which is the stock `caddy:2.8-alpine` plus GNU wget, because BusyBox wget has no `--max-redirect` option and exits 1 with "unrecognized option", which is indistinguishable from a failing probe. `tests/test_healthchecks.py` enforces that pairing. Certificates live in the `caddy_data` volume, and the compose comment notes that losing it means re-issuing, which Let's Encrypt rate-limits. The CI `prod-stack` job starts the real overlay with `SITE_DOMAIN=localhost` so Caddy signs with its internal CA and never touches ACME, then asserts that `/healthz` answers 200 with no redirect and that `/` still returns 308.

**Not used, and why that matters**. Caddy does not serve the static files or proxy `/api` itself, even though it could. nginx keeps that job so local development runs the same configuration that production runs, and the TLS layer can be added or removed without touching it. The ACME staging CA line is present but commented out, with the reason recorded: Let's Encrypt rate-limits five failures per account per hostname per hour, which is easy to hit while DNS propagates.

**Interview questions**

1. **How does automatic TLS actually work?** On first start, Caddy asks Let's Encrypt for a certificate for `SITE_DOMAIN`, proves control by serving a token under `/.well-known/acme-challenge/` on port 80, receives the certificate, and renews it well before expiry. The account key and certificates live in a volume, so a restart does not re-issue.
2. **Your health block takes over port 80. Does that break renewal?** No. Caddy handles the ACME HTTP-01 challenge before any user-defined handler runs, so my `handle` blocks cannot shadow it. The comment in the Caddyfile cites the call in Caddy's source, because this is exactly the kind of claim I would want evidence for.
3. **Why 308 and not `permanent`?** `permanent` in the Caddyfile is 301, and a client following a 301 is allowed to turn a POST into a GET. An `http://` POST to `/api/auth/login` would then arrive as a GET and fail in a way that points nowhere near the redirect. 308 is permanent and requires the method and body to be preserved.
4. **Why did a healthy container report unhealthy for 300 checks?** The probe asked for `/` on port 80, got the HTTPS redirect, followed it into a TLS handshake with no usable SNI, and failed. It was measuring the redirect chain rather than whether Caddy was accepting connections. Now the probe hits `/healthz`, which is exempt from the redirect, with `--max-redirect=0` so the mistake cannot recur silently, and CI starts the production overlay and waits for every healthcheck to pass.

### 3.25 GitHub Actions

**What it is**. GitHub Actions runs commands on GitHub's machines when something happens in the repository. A workflow file describes jobs, each job runs on a fresh virtual machine, and a failing job marks the commit red. It exists so that "the tests pass" is a fact about the repository rather than a claim about one laptop.

**Mental model**. Each job is a clean machine. Anything it needs, it installs; anything it leaves behind is discarded.

**Beginner**. `.github/workflows/ci.yml` triggers on `push` and `pull_request`. A job lists `steps`, each either a shell `run` or a reusable `uses` action such as `actions/checkout@v4`. Jobs run in parallel unless one declares a dependency.

**Intermediate**. Service containers are the feature that makes real integration testing possible. A job can declare auxiliary containers that start before the steps and are reachable on `localhost`:

```yaml
    services:
      postgres:
        image: postgres:16
        env:
          POSTGRES_USER: campus
          POSTGRES_PASSWORD: campus
          POSTGRES_DB: campus_test
        ports:
          - 5432:5432
        options: >-
          --health-cmd "pg_isready -U campus -d campus_test"
```

The health options matter: without them the first step can run before PostgreSQL accepts connections. The comment above the block states the policy this enables: "SQLite is never substituted: FOR UPDATE SKIP LOCKED does not exist there, and the whole concurrency design would go untested."

Concurrency control cancels superseded runs of the same branch, and `env` at the workflow level sets the Python and Node versions once.

**Advanced**. The interesting part of this workflow is which failures it was written to catch, because several jobs exist because something reached production once.

- **`backend`** runs ruff, ruff format, mypy, migrations, pytest, and then the load harness as a gate: `uv run python -m scripts.loadtest --reminders 1000 --workers 3`, which exits non-zero if any reminder was lost or duplicated. A concurrency bug therefore fails the build rather than being reasoned about.
- **`arm64`** proves every runtime dependency has an ARM64 wheel and builds both images for `linux/arm64` under QEMU, because the deployment target is an ARM64 VM that builds natively.
- **`compose-config`** renders the merged compose configuration with a fully populated `.env` and greps the output for any remaining `${`, because an earlier job wrote `.env` from `.env.example` where every value is empty and "a required variable could not be told apart from a missing one". It also asserts that the invocation without `--project-directory` still fails, so the flags are revisited deliberately rather than left in place by accident.
- **`stack`** builds and starts the real stack, then polls restart counts rather than container state, with the reasoning spelled out: services carry `restart: unless-stopped`, so a crash loop oscillates between restarting and running and is never observed as exited.
- **`prod-stack`** starts the production overlay and waits for every container declaring a healthcheck to report healthy inside its own configured budget, comparing the discovered set against `caddy postgres web` so that deleting a healthcheck fails the build instead of quietly leaving a service unwatched.

**In this project**. Secrets in CI are deliberately fake and labelled as such, for example `JWT_SECRET: ci-only-jwt-secret-not-a-real-credential` and `BCRYPT_COST: "4"`. Lock files are enforced on both sides: `uv sync --frozen --all-groups` fails if `uv.lock` is out of date, and `npm ci` fails if `package-lock.json` disagrees with `package.json`.

**Not used, and why that matters**. There is no deployment job. `infra/deploy.sh` is run on the VM by hand through `make deploy`, which does pull, build, migrate and restart in order. For a single-VM project with one operator, an automated deploy would add credentials in CI and a path to production that nobody is watching. No matrix build either, because exactly one Python version and one Node version are supported.

**Interview questions**

1. **How do you run integration tests in CI without a database?** With a service container. The job declares `postgres:16` with health options, the runner starts it before the steps, and the tests connect over `localhost:5432` using `TEST_DATABASE_URL`. It is the same major version as production, which matters because the design depends on PostgreSQL-specific behaviour.
2. **How does CI catch a concurrency regression?** The load harness is a gate. It seeds a thousand reminders, runs three workers, and exits non-zero if anything was lost or delivered twice, so a broken claim query fails the build. The README reports the measured numbers it produces, including a run where one worker is killed mid-flight.
3. **Why does a job poll restart counts instead of container status?** Because the services use `restart: unless-stopped`. A container crash-looping oscillates between restarting and running, so polling for `exited` never sees the failure and polling at the wrong moment reports a healthy `running`. A restart count of one or more is unambiguous.
4. **Why is there a job just to validate the compose configuration?** Because two deployment failures were invisible otherwise. One was `required variable SITE_DOMAIN is missing a value`, caused by Compose's project directory resolution, and the other was a bind mount to a path that did not exist, which Docker helpfully created as an empty directory. `config` resolves interpolation but not the filesystem, so a test checks the paths as well.

### 3.26 Brevo transactional API

**What it is**. Brevo is a transactional email provider. Delivering mail yourself means running an SMTP server, managing SPF, DKIM and DMARC records, and building a reputation that stops mailbox providers filing your mail as spam. A transactional API replaces all of that with one authenticated HTTPS request per message.

**Mental model**. Sending is a POST. The provider accepts responsibility for delivery, and the only thing the application learns synchronously is whether the message was accepted.

**Beginner**. One endpoint, `https://api.brevo.com/v3/smtp/email`, authenticated with an `api-key` header, taking a JSON body with the sender, the recipients, the subject and both bodies:

```python
        payload = {
            "sender": {"email": self._from_email, "name": self._from_name},
            "to": [{"email": to}],
            "subject": subject,
            "htmlContent": html,
            "textContent": text,
        }
```

**Intermediate**. The choice of provider has a practical reason recorded in the module docstring: "Brevo's free tier verifies a *sender address* rather than requiring a verified domain, so it can actually deliver to arbitrary classmate addresses without owning a domain." For a student project with no domain to prove ownership of, that is the difference between a working demo and a sandbox that only mails itself. The free tier allows 300 sends a day, which the README names as the first thing that breaks at scale.

**Advanced**. The provider is contained behind a one-method interface so it is replaceable, and `api/mailer/base.py` keeps provider types out of the signature:

```python
@runtime_checkable
class Mailer(Protocol):
    """Anything that can deliver one message."""

    async def send(self, *, to: str, subject: str, html: str, text: str) -> None:
        """Deliver a message, or raise :class:`SendFailed`."""
        ...
```

A `Protocol` is structural: `BrevoMailer` and `FakeMailer` satisfy it without inheriting from it. `build_mailer` in `api/main.py` imports the Brevo module inside the branch that needs it, so the provider client is referenced in exactly two places, its own module and that one line.

The reliability consequence worth stating precisely is that Brevo has no idempotency key. The worker can therefore guarantee at-least-once delivery and no more. `worker/send.py` says so in its docstring: "A crash between a successful provider call and the commit that records it duplicates exactly one email, and no amount of ordering here removes that." What the code does instead is narrow the window from both sides. The pre-send gate re-reads the reminder and its parent deadline immediately before the call, and the terminal write is conditional:

```sql
    UPDATE reminders
       SET status = 'sent', claimed_until = NULL, updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
```

If an unsubscribe or a cancellation commits while the provider call is in flight, that `AND status = 'claimed'` means the row keeps the newer status and the send is still logged, because the message really did leave.

Error handling splits transport failures from rejections, both raising `SendFailed`, and truncates the body to 500 characters because it lands in `delivery_logs`, which an admin reads in the failed-reminders view.

**In this project**. Production refuses to start with the fake mailer, which is checked in `validate_runtime_config`: "the fake mailer discards every message. In production that looks exactly like a working system that delivers nothing, which is the worst possible failure for a reminder service." Every test and the load harness use `FakeMailer`, which records an outbox, fails at a configurable rate, and can delay each send so the lease-safety and crash-recovery tests can hold a send open.

**Not used, and why that matters**. No SMTP backend, no SES, and no webhook ingestion for bounces or opens. Delivery feedback would need a public endpoint, signature verification and a table, and the admin's actual question, "which reminders failed", is already answered by `delivery_logs`. No batching either: Brevo accepts multiple recipients per request, but one row per recipient keeps the delivery log one-to-one with reminders, and a partial failure inside a batch would be impossible to attribute.

**Interview questions**

1. **Why Brevo rather than SES or plain SMTP?** Because its free tier verifies a sender address instead of requiring a verified domain, and I do not own a domain the college would recognise. SES would need domain verification and a sandbox exit request. Plain SMTP would mean running a mail server and fighting spam filtering, which is a project of its own.
2. **Is delivery exactly-once?** No, it is at-least-once, and I would not claim otherwise. If the process dies between Brevo accepting the message and my commit recording it, the reminder is reclaimed after its lease and sent again. The provider has no idempotency key, so closing that window would need provider support or two-phase commit. The pre-send gate and the conditional update narrow it to a single message in a single crash.
3. **What stops a mid-send unsubscribe being overwritten?** The terminal write carries `AND status = 'claimed'`. If the unsubscribe committed first, the row is already `cancelled` and the update matches nothing, so the newer intent wins. The delivery log row is still written, because the message was genuinely sent.
4. **How do you test the mail path?** Through the `Mailer` protocol. Tests inject `FakeMailer`, which records an outbox and can be told to fail every time, to fail at a probability with a fixed seed, or to delay each send so the lease and crash tests can hold one open. The Brevo client itself is tested against an httpx `MockTransport`, so the payload, headers and status handling are exercised with no network and no API key.
5. **What breaks first if the user base grows tenfold?** The provider. Brevo's free tier allows 300 messages a day, and a few hundred students with two reminders per deadline reach that quickly. The next bottleneck is the single claim query, since every worker serialises on the same partial index. Neither is the database running out of room.

## 4. Code walkthrough

This section goes module by module in dependency order. Each entry gives the purpose, the key functions with their inputs and outputs, the dependencies, the decisions, and the points that are hard to defend without having thought about them.

Five terms recur, so they are defined once here.

- **MVCC**, multi-version concurrency control, is how PostgreSQL avoids blocking. An update writes a new version of the row rather than overwriting it, so each transaction sees the version current when its snapshot was taken. Readers never block writers.
- **A lease** is a time-limited claim on a row. A worker sets `claimed_until` to a future instant and owns the row until then. If the worker dies, nobody has to detect it: the lease lapses and the row becomes claimable again.
- **Flush** means sending a session's pending SQL to the database without ending the transaction. After a flush a generated primary key is readable and later SQL in the same transaction can see the rows. Nothing is durable until commit.
- **An identity map** is SQLAlchemy's per-session dictionary from primary key to Python object, so two queries for the same row hand back the same object.
- **A partial index** covers only the rows satisfying a `WHERE` clause. **An expression index** indexes the result of a function applied to a column. Both are explained from zero in Section 5.

### api/constants.py

**Purpose.** One module holds every domain constant. The Pydantic schemas, the SQLAlchemy models and the Alembic `CHECK` constraints all import from it, so the API and the database cannot disagree about which branches or statuses are legal.

**Key functions.** `sql_value_list(values: tuple[str, ...]) -> str` renders a tuple as quoted SQL literals. `sql_in_check(column: str, values: tuple[str, ...]) -> str` returns a `CHECK` body such as `role IN ('student', 'admin')`.

**Dependencies.** Only `typing`. It imports nothing from the project, which is what lets everything else import it without a cycle.

**Design decisions.** Each enumeration is declared twice, as a tuple for SQL generation and as a `Literal` for static typing. A new branch is then one edit here plus a migration that regenerates the constraint.

**Subtle points.** String interpolation into SQL is normally a defect, and the docstring pre-empts the objection: these inputs are module constants in this repository's own source, never request data. Two constants must agree with each other:

```python
#: Minutes to wait after the 1st, 2nd and 3rd failed send.
RETRY_INTERVALS_MINUTES: Final[tuple[int, ...]] = (1, 5, 30)

#: failure_count at which a reminder becomes terminally 'failed'.
MAX_SEND_FAILURES: Final[int] = 3
```

`worker.send.retry_delay` indexes the tuple with `failure_count - 1`, guarded by `failure_count >= MAX_SEND_FAILURES`. Shortening the tuple without lowering the constant produces an index error. `PASSWORD_MAX_BYTES` is 72 and its unit is bytes, not characters, because that is the unit bcrypt truncates in.

### api/timeutil.py

**Purpose.** Pure time and cohort arithmetic. Two rules live here and nowhere else: the database stores `admission_year` while the API speaks `study_year`, and a reminder fires at 09:00 IST on a calendar date rather than at the deadline's own clock time.

**Key functions.** `now_utc() -> datetime` returns an aware UTC instant. `academic_year_start(at) -> int` returns the year the Indian session began. `admission_year_from_study_year(study_year, at) -> int` and `study_year_from_admission_year(admission_year, at) -> int` convert between the two, raising `ValueError` outside the bounds. `send_at_utc(due_at, days_before) -> datetime` returns the UTC instant of 09:00 IST on the offset date.

**Dependencies.** `datetime`, `zoneinfo`, `api.constants`. No I/O, so every function is deterministic given its arguments.

**Design decisions.** `IST = ZoneInfo(IST_ZONE_NAME)` resolves the zone through the tz database rather than hard-coding `+05:30`; a hard-coded offset is a claim about politics rather than about time. Storing the batch year instead of the year of study removes the need for an annual promotion job that rewrites every student row.

**Subtle points.** `send_at_utc` converts to IST before taking the date:

```python
    due_ist = _require_aware(due_at, "due_at").astimezone(IST)
    send_date = due_ist.date() - timedelta(days=days_before)
    send_ist = datetime.combine(send_date, time(hour=SEND_HOUR_IST), tzinfo=IST)
    return send_ist.astimezone(UTC)
```

A deadline at 2027-01-11T02:00:00Z is 07:30 IST on 11 January. Taking `.date()` from the UTC value would give 11 January in UTC terms and schedule every deadline falling between 18:30 and 23:59 UTC a day late. Subtracting days from a `date` rather than a `datetime` also avoids any question of what adding 24 hours means across a zone transition.

`study_year_from_admission_year` deliberately does not clamp. `DeadlinesPage.tsx` relies on the unclamped 5 to tell an alumnus their batch has finished.

### api/security.py

**Purpose.** Three independent credential mechanisms: bcrypt passwords, JWT sessions, and two kinds of emailed token.

**Key functions.** `validate_password(password) -> None` raises `PasswordPolicyError`. `hash_password(password, *, cost) -> str` validates then returns a bcrypt digest. `verify_password(password, password_hash) -> bool` returns `False` on a malformed hash. `create_session_token(*, user_id, role, secret, ttl_seconds, now=None) -> str` and `decode_session_token(token, *, secret) -> SessionClaims`. `create_unsubscribe_token(user_id, *, secret) -> str` and `verify_unsubscribe_token(token, *, secret) -> int`. `generate_verification_token()` and `generate_password_reset_token()` each return `(raw, hash)`.

**Dependencies.** `bcrypt` and PyJWT directly, plus `hashlib`, `hmac`, `secrets`, `base64`. The docstring names what was rejected: not passlib, which breaks against bcrypt 4.x, and not python-jose.

**Design decisions.** Verification and reset tokens have identical implementations and separate functions, "so the two can never be used interchangeably. A reset token can change a credential; a confirmation link cannot."

**Subtle points.** The password policy is measured in two units in one function:

```python
    if len(password) < PASSWORD_MIN_CHARS:
        raise PasswordPolicyError(f"Password must be at least {PASSWORD_MIN_CHARS} characters.")
    encoded_length = len(password.encode("utf-8"))
    if encoded_length > PASSWORD_MAX_BYTES:
```

The minimum is characters because that is what a user counts; the maximum is bytes because that is what bcrypt counts. bcrypt truncates past 72 bytes silently, so a 40-character Devanagari password would authenticate on any string sharing its first 72 bytes. Rejecting is honest; truncating weakens the credential without saying so.

The unsubscribe token never expires, which is defensible because its only power is to stop mail. Its verification uses `hmac.compare_digest`, a constant-time comparison; `==` on a signature leaks timing that lets an attacker recover a valid signature byte by byte. `decode_session_token` passes `options={"require": ["exp", "sub"]}`, without which a token carrying no `exp` would decode happily and never expire.

### api/config.py

**Purpose.** Every secret and tunable read from the environment through one Pydantic settings class, with two validators that fail fast on configuration that would produce a broken or dangerous system.

**Key functions.** `Settings` reads the environment and an optional `.env`. `_blank_means_default` turns `""` into a field's default for a named list of fields. `_split_domains` parses a comma-separated allowlist. `_assemble_database_url` builds the DSN. `lease_is_safe` is true when `lease_seconds >= 3 * mailer_timeout_seconds`. `validate_worker_config(settings)` and `validate_runtime_config(settings)` raise `ConfigError`. `get_settings()` is an `lru_cache(maxsize=1)` singleton.

**Dependencies.** `pydantic`, `pydantic_settings`, `urllib.parse.quote`. Nothing from the project, so the API and the worker both import it at startup.

**Design decisions.** `POSTGRES_PASSWORD` is the single source of truth and `DATABASE_URL` is derived, so the password is not maintained in two places. `ENVIRONMENT` defaults to `development` because a fresh clone must boot, and the comment refuses to guess: "nothing infers it from the presence of a domain or a certificate, because guessing wrong in either direction is worse than being told."

**Subtle points.** `_BLANK_DEFAULTS` exists because `.env.example` ships with every value empty, and `ENVIRONMENT=` would otherwise reach the `Literal` validator as `""` and stop the app booting. `POSTGRES_PASSWORD` is excluded on purpose: blank there means "not set", a state the assembly tests for. `allowed_email_domains` is annotated `NoDecode` because pydantic-settings would otherwise JSON-decode the raw value and reject both `""` and `a,b` before the validator ran. The production check worth quoting:

```python
        if settings.mailer_backend == "fake":
            raise ConfigError(
                "ENVIRONMENT=production refuses MAILER_BACKEND=fake: the fake "
                "mailer discards every message. ..."
```

A reminder service on the fake mailer looks like a working system and delivers nothing. There is no error and no complaint until a student misses a deadline, so refusing to boot is the only failure mode that surfaces the problem when it is introduced.

### api/db.py

**Purpose.** Build the async engine and session factory, and hold the one cast that `AsyncSession.execute` forces on anyone who needs a row count.

**Key functions.** `create_engine(database_url, *, echo=False) -> AsyncEngine`. `create_session_factory(engine) -> async_sessionmaker[AsyncSession]`. `execute_rowcount(session, statement, params=None) -> int`. `session_scope(factory)` yields a session, commits on success, rolls back on exception.

**Dependencies.** SQLAlchemy's async extension, psycopg3 through the `postgresql+psycopg` scheme.

**Design decisions.** `pool_pre_ping=True` costs one round trip per checkout and buys immunity to connections killed by a Postgres restart, which happens routinely in local Docker use. `expire_on_commit=False` keeps ORM objects usable after commit, which the routers need to build responses. `autoflush=False` means every flush in this codebase is an explicit `await session.flush()`, so the ordering of "change an object, then run raw SQL that must see it" is visible in the source.

**Subtle points.** The cast is walked line by line at the end of this section.

```python
    result = await session.execute(statement, params)
    return cast(CursorResult[Any], result).rowcount or 0
```

### api/models.py

**Purpose.** SQLAlchemy 2.x declarative models for all seven tables, carrying the same constraints and indexes the migrations create. An integration test compares the two, so drift fails the build.

**Key functions.** Three column helpers and seven model classes.

```python
def _pk() -> Mapped[int]:
    """bigint identity primary key. No UUIDs: nothing here is client-generated."""
    return mapped_column(BigInteger, Identity(always=False), primary_key=True)
```

`_created_at()` is a non-null `timestamptz` defaulting to `now()`; `_updated_at()` adds `onupdate=func.now()`, which fires on ORM updates only.

**Dependencies.** SQLAlchemy's declarative API and `api.constants`. Nothing calls `metadata.create_all` at runtime; migrations are the only path to a schema.

**Design decisions.** `bigint` identity keys rather than UUIDs, because nothing is client-generated. `timestamptz` everywhere, so no stored instant is ambiguous about its zone. The role split is enforced by `users_role_cohort_check` in the database, not only in the application.

**Subtle points.** `attempts` counts claims, including reclaims after a crash; `failure_count` counts failed sends only and is what exhausts the retry budget. A worker killed three times mid-send raises `attempts` to 3 and leaves `failure_count` at 0, so the reminder still gets its full three send attempts. `users_email_lower_key` is an expression index rather than a unique constraint, giving case-insensitive uniqueness without the `citext` extension a managed Postgres may not allow. `DeliveryLog` and `RateLimitEvent` have no `updated_at`, both docstrings saying "by design": a log row that can be modified is not a log.

### api/schemas.py

**Purpose.** The request and response contract. The API speaks `study_year`; the database stores `admission_year`; conversion happens in routers because it depends on the current instant, which a schema does not know.

**Key functions.** `_validate_email(value) -> str` delegates to `normalise_email` and re-raises as `ValueError`, which is what Pydantic understands. `_require_utc(value) -> datetime` rejects naive datetimes and normalises aware ones to UTC.

**Dependencies.** `pydantic`, `api.constants` for the `Literal` types, `api.validators` for the email check.

**Design decisions.** `_Base` sets `extra="forbid"`, so a client sending `studyYear` where the server expects `study_year` gets a 422 rather than a silently ignored field. `DeadlineUpdate` requires every mutable field, and the docstring explains the missing PATCH: "A missing field is a 422 rather than a silent no-op."

**Subtle points.** Consent is required and `False` is rejected:

```python
    @field_validator("consent")
    @classmethod
    def _consent_must_be_given(cls, value: bool) -> bool:
        if not value:
            raise ValueError("You must agree to receive deadline reminders to sign up.")
        return value
```

A default of `True` would make consent implicit, which is the one thing consent is not. `MeResponse.study_year` is `int | None` rather than the bounded `StudyYear`, because the value may exceed 4 for alumni and the bounded type could not describe an account the database holds.

### api/validators.py

**Purpose.** Email format checking written here rather than taken from a dependency.

**Key functions.** `normalise_email(raw) -> str` trims, length-checks, pattern-checks and lower-cases, raising `EmailFormatError`. `email_domain(address) -> str`. `is_domain_allowed(address, allowed_domains) -> bool`.

**Dependencies.** `re` only.

**Design decisions.** The docstring names the constraint and the right goal: `EmailStr` needs `email-validator`, which is not on the approved dependency list, and "the authoritative proof that an address works is that its verification email arrives."

**Subtle points.** The local part is length-checked separately, because 64 and 254 are different limits and a long local part with a short domain passes the overall check. Subdomain matching requires the dot:

```python
    return any(domain == entry or domain.endswith(f".{entry}") for entry in allowed_domains)
```

Testing `domain.endswith(entry)` would admit `evilcollege.edu` against an allowlist of `college.edu`. The `f".{entry}"` makes it a subdomain test rather than a suffix test. An empty allowlist returns `True`, the documented "any valid address" default.

### api/deps.py

**Purpose.** FastAPI dependencies: the per-request session, the settings, the current user, and role enforcement.

**Key functions.** `get_settings_dep(request) -> Settings`. `get_session_factory(request)` returns the raw factory for work that must commit outside the request transaction. `get_session(request)` yields one session per request. `client_ip(request) -> str`. `get_current_user(request, session, settings) -> User` raises 401. `require_admin(user)` and `require_student(user)` raise 403.

**Dependencies.** FastAPI, SQLAlchemy, `api.security`, `api.models`, `api.config`.

**Design decisions.** The session dependency owns the request's transaction boundary:

```python
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
```

A handler that raises, including an `HTTPException`, discards everything it wrote. That is what makes "a deadline without its reminders never exists" true: the insert and the fan-out share one transaction.

**Subtle points.** `client_ip` trusts a header, which is normally wrong, and the docstring bounds the claim: only the left-most entry, and only because the API container is never published except behind this repository's own nginx. If it were published, a client could forge the header and defeat every per-IP limit. `_UNAUTHENTICATED` is one shared exception for three paths (no cookie, bad token, missing user), so a client cannot distinguish them. The React guards duplicate `require_admin` for navigation only; the module docstring says plainly that "client-side guards are not security."

### api/ratelimit.py

**Purpose.** Rate limiting backed by a table and a windowed count, with no in-memory state to lose on restart and no new dependency.

**Key functions.** Five key builders returning namespaced strings. `_check_and_record(session, *, key, limit, window_seconds, at)` counts in-window events, then raises or inserts. `enforce(session_factory, *, key, limit, window_seconds, now=None)` opens its own session and commits it. `prune(session, *, now=None) -> int` deletes events past the retention window.

**Dependencies.** SQLAlchemy `text()`, `api.constants`, `api.timeutil`.

**Design decisions.** The window slides. Only events with `created_at > window_start` count, so an allowance recovers gradually rather than resetting on a boundary an attacker can straddle.

**Subtle points.** `retry_after_seconds` is computed from the oldest in-window event, which is when capacity actually returns:

```python
            retry_after = max(
                1, int((oldest + timedelta(seconds=window_seconds) - at).total_seconds())
            )
```

The `max(1, ...)` floor stops the header reading `Retry-After: 0`, which tells a client nothing. `RateLimited` is both a frozen dataclass and an exception, so the hint travels with the raise. `prune` is called by the worker rather than the API, because `rate_limit_events` is the only table that grows from traffic alone and the worker already has a polling loop. `enforce` committing outside the caller's transaction is walked line by line at the end of this section.

### api/fanout.py

**Purpose.** Create reminder rows in sets, never row by row. Given a deadline, insert a reminder per matching student; given a student, insert reminders for every matching deadline.

**Key functions.** `fan_out_deadline(session, *, deadline_id, version, due_at, branch, target_admission_year, now=None) -> int` returns rows inserted. `backfill_student(session, *, user_id, branch, admission_year, now=None) -> int` returns rows inserted or revived. `cancel_unsent_for_deadline(session, *, deadline_id, below_version=None) -> int`, `cancel_unsent_for_user(session, *, user_id) -> int` and `cancel_mismatched_for_user(session, *, user_id, branch, admission_year) -> int`.

**Dependencies.** SQLAlchemy `text()`, `api.constants`, `api.db.execute_rowcount`, `api.timeutil`.

**Design decisions.** Eligibility is stated once and reused by both inserts:

```python
#: Eligibility, stated once. role is filtered explicitly rather than inferred
#: from the NULL cohort columns an admin carries.
_ELIGIBLE_STUDENT = "u.role = 'student' AND u.subscribed AND u.email_verified"
```

**Subtle points.** Wildcards are written `CAST(:param AS type) IS NULL OR column = CAST(:param AS type)`, because a parameter appearing only inside `IS NULL` gives Postgres no type to infer and the statement fails to prepare. `fan_out_deadline` skips an offset whose send time has passed, so a deadline three days out gets a 1-day reminder and no 7-day reminder; inserting a past `send_at` would mail "due in 7 days" about something due in three. The IST send-time rule is expressed twice, in Python and in SQL, because the backfill processes many deadlines in one statement, and Property 2 asserts the two agree for every input. `BACKFILL_SQL` is walked clause by clause at the end of this section.

### api/notifications.py

**Purpose.** Composing the four emails. The only module that knows what each message says.

**Key functions.** `format_ist(value, *, with_time=True) -> str`. `render(template, **context) -> tuple[str, str]` returns the HTML and text bodies. `describe_audience(branch, study_year) -> str`. `when_phrase(days_before) -> str`. Four `send_*_email(mailer, *, ...) -> None` coroutines.

**Dependencies.** Jinja2 and `api.timeutil.IST`. It takes a `Mailer` as a parameter and never constructs one, so it depends on no provider.

**Design decisions.** The environment is configured once with settings that each prevent a class of bug:

```python
    autoescape=select_autoescape(["html"]),
    undefined=StrictUndefined,
```

Autoescaping applies to the HTML templates and not the text ones, so a student named `O'Brien` renders correctly in both. `StrictUndefined` turns a missing context variable into an error rather than an empty string, so a template typo fails in development instead of mailing a sentence with a hole in it.

**Subtle points.** Every message renders and sends both bodies; the text alternative is what keeps the mail readable in a client that blocks HTML. `format_ist` ends with `.replace(" 0", " ")`, which strips the leading zero from a 12-hour clock and cannot damage the day or year because it matches a space followed by a zero. `send_signup_notice_email` exists to serve the signup endpoint's single-response contract: it carries a login link and never a verification link, so the HTTP response can stay identical whichever case applied.

### api/mailer/base.py

**Purpose.** The mailer interface: one operation, no provider types in the signature.

**Key functions.** One protocol method.

```python
@runtime_checkable
class Mailer(Protocol):
    """Anything that can deliver one message."""

    async def send(self, *, to: str, subject: str, html: str, text: str) -> None:
        """Deliver a message, or raise :class:`SendFailed`."""
        ...
```

**Dependencies.** `typing` only.

**Design decisions.** A `Protocol` rather than an abstract base class, so an implementation satisfies it structurally without importing it. `FakeMailer` is a `Mailer` because it has the method, not because it inherits anything.

**Subtle points.** Four keyword-only `str` arguments and no provider name anywhere, which is what makes the swap claim real: a new provider is a new module and one line in `build_mailer`. `SendFailed` is the single failure type the worker catches, so translating provider exceptions into it is part of a provider module's job.

### api/mailer/brevo.py

**Purpose.** Post one message per call to Brevo's transactional API.

**Key functions.** `BrevoMailer.__init__(*, api_key, from_email, from_name, timeout_seconds)` raises `ValueError` on an empty required value. `send(*, to, subject, html, text) -> None` raises `SendFailed`.

**Dependencies.** `httpx` and `api.mailer.base`. The provider is referenced only here.

**Design decisions.** The provider choice rests on a concrete constraint: Brevo's free tier verifies a sender address rather than requiring a verified domain, so it can deliver to arbitrary classmate addresses without owning a domain.

**Subtle points.** Two distinct failures become one exception type with different messages:

```python
        except httpx.HTTPError as exc:
            # Transport failures are retryable; the worker reschedules them.
            raise SendFailed(f"Brevo request failed: {exc!r}") from exc

        if response.status_code >= 400:
            detail = response.text[:500]
```

A transport failure means the request may or may not have arrived; a 4xx means it arrived and was rejected. Both are retried, which is the conservative choice: for a reminder service a duplicate is a lesser harm than a missed reminder. The 500-character truncation exists because the string lands in `delivery_logs.error_message`, which an admin reads in a table. `_client_factory` is an instance attribute that tests replace with a `MockTransport`, so no test needs an API key or network access.

### api/mailer/fake.py

**Purpose.** The in-memory mailer used by every automated test and the load harness. It never touches the network.

**Key functions.** `__post_init__` validates `failure_rate` and seeds a private generator. `send(*, to, subject, html, text)` records or raises. `recipients() -> list[str]` and `clear() -> None`.

**Dependencies.** `asyncio`, `random`, `dataclasses`, `api.mailer.base.SendFailed`.

**Design decisions.** The failure rate is configurable so the retry and give-up paths are exercised deterministically at the ends of the range:

```python
        if self.failure_rate >= 1.0 or (
            self.failure_rate > 0.0 and self._random.random() < self.failure_rate
        ):
            raise SendFailed(f"FakeMailer: simulated provider failure for {to}")
```

The `>= 1.0` branch is checked before drawing a number, so a rate of exactly 1.0 fails every time rather than almost every time. Relying on a strict float comparison for a test that must never flake is a poor trade.

**Subtle points.** `delay_seconds` looks like noise and is load-bearing: holding a send open is how the lease-safety test arranges for a lease to lapse mid-flight. `seed` makes the probabilistic middle reproducible, and `self._random` is a private instance generator so two mailers do not perturb each other. `attempts` counts every call including failures while `outbox` records only successes, which is what lets a test assert "three attempts, one delivery".

### api/main.py

**Purpose.** The ASGI application: mailer selection, lifespan, router registration, one exception handler.

**Key functions.** `build_mailer(settings) -> Mailer`. `lifespan(app)` validates configuration, builds the engine and factory, disposes the engine. `create_app(settings=None, mailer=None) -> FastAPI` builds the app, optionally with injected test doubles.

**Dependencies.** FastAPI, `api.config`, `api.db`, `api.mailer`, every router.

**Design decisions.** No CORS middleware, and the docstring explains it: nginx serves the bundle and proxies `/api/*` from one origin, so cross-origin requests never occur, and "Adding CORS here would only create a way to weaken that." The Brevo import is deferred inside its branch, so a fake-mailer deployment never imports the HTTP client.

**Subtle points.** Two documentation routes are disabled and two moved:

```python
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
```

nginx proxies only `/api/`, so a route registered at `/redoc` would return `index.html` and render the React not-found page. Disabling them makes the absence deliberate. The `ValueError` handler returns 422 rather than 500, because domain validators raise `ValueError` about input the client can fix. `lifespan` reads `getattr(app.state, "settings", None) or get_settings()`, which is what lets `create_app` inject test settings before the lifespan runs.

### api/cli.py

**Purpose.** The only way an administrator account comes into existence.

**Key functions.** `seed_admin() -> int` reads `ADMIN_EMAIL`, `ADMIN_PASSWORD` and `ADMIN_NAME`, validates, inserts, and returns an exit code. `main(argv=None) -> int` is an argparse wrapper with one subcommand.

**Dependencies.** `argparse`, `asyncio`, `api.config`, `api.db`, `api.models`, `api.security`, `api.validators`.

**Design decisions.** The docstring states the security property: "There is deliberately no API endpoint that creates an administrator, so nobody can register themselves as one." Escalation through HTTP is impossible because the surface has no door.

**Subtle points.** It is idempotent and reports rather than failing:

```python
            existing = await session.scalar(select(User).where(func.lower(User.email) == email))
            if existing is not None:
                print(f"No action taken: an account already exists for {email}.")
                return 0
```

Exit 0 matters because the deploy script runs this every deployment. The lookup uses `func.lower(User.email)`, matching the expression index exactly so Postgres can use `users_email_lower_key` rather than scanning. The admin is created `subscribed=False` and `email_verified=True`, the second because there is nothing to verify when the account was seeded out of band. Every validation failure returns 2, so a deploy script can distinguish "misconfigured" from "worked".

### api/routers/auth.py

**Purpose.** Login, logout, and the session identity endpoint.

**Key functions.** `_set_session_cookie(response, token, *, settings)`. `to_me_response(user) -> MeResponse`, shared with the students router. `login(payload, response, session, factory, settings, ip)`, `logout(response, settings)` and `me(user)`.

**Dependencies.** `api.deps`, `api.ratelimit`, `api.security`, `api.timeutil`, `api.schemas`.

**Design decisions.** Four cookie attributes together remove a class of attack:

```python
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
```

`httponly` means an XSS flaw cannot read the token. `samesite="strict"` means the browser does not attach the cookie to cross-site requests, which is CSRF protection without a token library. `max_age` and the JWT `exp` come from one setting, so they cannot drift.

**Subtle points.** One message covers both failure cases, "so the endpoint is not an oracle for which addresses are registered". The rate limit runs before the password check and is keyed `login:{email}:{ip}`, so a shared campus NAT does not lock out a building for one person's typos while a single attacker still cannot grind one account. `GET /api/auth/me` exists because the cookie is `httpOnly` and the React app has no other way to learn its own role. The unverified-login block returns 403, which the login page keys off to show its inbox footnote. `logout` is honest about its limits: there is no revocation list, so a stolen token stays valid until it expires.

### api/routers/students.py

**Purpose.** Signup and self-service profile edits.

**Key functions.** `create_student(payload, request, session, factory, settings, ip) -> MessageResponse` always answers 202 with one string. `update_me(payload, user, session) -> MeResponse` applies a patch and repairs the reminder queue.

**Dependencies.** `api.fanout`, `api.notifications`, `api.ratelimit`, `api.security`, `api.timeutil`, `api.validators`, plus `to_me_response` and `issue_and_send` from sibling routers.

**Design decisions.** The three signup outcomes are indistinguishable from outside:

```python
    if existing is not None:
        # Same response either way; the email differs.
        if existing.email_verified:
            await send_signup_notice_email(...)
        else:
            await issue_and_send(session, user=existing, settings=settings, mailer=mailer)
        return MessageResponse(message=_SIGNUP_ACCEPTED)
```

A new address gets a verification link, an unverified one gets a fresh link, a verified one gets a login notice. All three return the same 202 and the same string.

**Subtle points.** `hash_password` runs before the existence check, so bcrypt's few hundred milliseconds apply to both branches and the response time does not reveal which case occurred. `await session.flush()` after `session.add(user)` is required because `issue_and_send` inserts a token row carrying `user.id`, which the identity column only supplies once the insert reaches the database. `update_me` cancels mismatched reminders and then backfills, in the request's own transaction, and `cohort_changed` is set only when a value actually differs, so re-submitting the same branch does no queue work.

### api/routers/verification.py

**Purpose.** Email verification, and the backfill that follows it.

**Key functions.** `issue_and_send(session, *, user, settings, mailer) -> None` creates a token row and emails the link. `verify(payload, session) -> MessageResponse` consumes a token. `resend(payload, request, session, factory, settings)` always answers 202.

**Dependencies.** `api.fanout.backfill_student`, `api.notifications`, `api.ratelimit`, `api.security`, `api.timeutil`.

**Design decisions.** Verifying runs the backfill, so a student who confirms a week after signing up still gets reminders for every upcoming deadline. Without it, the only reminders they would ever receive are for deadlines created after the click.

**Subtle points.** `verify` distinguishes invalid, used and expired, which is the opposite of the policy everywhere else, and the docstring justifies the asymmetry: the holder already has the token, so naming which it is leaks nothing and tells them what to do next. There is no address to enumerate. The backfill is guarded three ways:

```python
    if not already_verified and user.branch is not None and user.admission_year is not None:
        if user.subscribed:
```

`not already_verified` makes a repeat verification cheap, the null checks reflect that an admin has no cohort, and `subscribed` respects a student who opted out before verifying. `record.used_at = at` and the flush precede the backfill, because raw SQL in the same transaction does not see pending ORM changes.

### api/routers/password_reset.py

**Purpose.** Request and confirm a password reset. Two public endpoints, neither revealing whether an address is registered.

**Key functions.** `request_reset(payload, request, session, factory, settings, ip)` answers 202. `confirm_reset(payload, session, settings)` consumes the token and sets the password.

**Dependencies.** `api.fanout.backfill_student`, `api.notifications`, `api.ratelimit`, `api.security`, `api.db.execute_rowcount`.

**Design decisions.** Two limits apply in a deliberate order:

```python
        # The IP limit is checked first so that probing many addresses from one
        # machine is capped even when each address is only tried once.
        await enforce(factory, key=password_reset_ip_key(ip), ...)
        await enforce(factory, key=password_reset_email_key(payload.email), ...)
```

A per-address limit alone is useless against enumeration, because the attacker uses each address once. The per-IP limit of 5 per hour caps the breadth of a probe; the per-address limit of 3 caps mailbox flooding against one victim.

**Subtle points.** Completing a reset voids every other outstanding token for that user with one `UPDATE password_reset_tokens SET used_at = ... WHERE user_id = ... AND used_at IS NULL`. If an attacker requested a reset and the owner then reset their own password, the attacker's unexpired token dies with it. A successful reset also marks the address verified, because receiving the link proves control of the inbox, which is what a verification link proves. No session is established, and the docstring argues for it: email is forwarded, shared and left open on shared machines, so possession of the link must not be possession of the session.

### api/routers/deadlines.py

**Purpose.** Deadline CRUD, with version semantics that decide when students get re-mailed.

**Key functions.** `_to_response(deadline)`, `_get_or_404(session, deadline_id)`, `_require_future(due_at, at)`, `create_deadline(payload, _admin, session)` returning 201, `replace_deadline(deadline_id, payload, _admin, session)`, `cancel_deadline(deadline_id, _admin, session)` and `list_deadlines(user, session, deadline_status=None, date_from=None, date_to=None)`.

**Dependencies.** `api.fanout`, `api.deps`, `api.models`, `api.schemas`, `api.timeutil`.

**Design decisions.** A change to `due_at`, branch or cohort year bumps `version`, cancels unsent reminders of prior versions and fans out fresh ones. A title or description change does neither, because "Re-mailing a student because someone fixed a typo is a bug, not a feature."

**Subtle points.** The change test compares the converted cohort value, not the submitted one:

```python
    cohort_or_date_changed = (
        payload.due_at != deadline.due_at
        or payload.branch != deadline.branch
        or target_admission_year != deadline.target_admission_year
    )
```

An admin re-submitting "year 3" after the academic year rolled over is submitting a different cohort. Comparing study years would miss it; comparing admission years catches it. Cancel runs before fan-out, restricted by `below_version=deadline.version`, which makes it correct for a reason that does not depend on the ordering. `_require_future` is enforced on both write paths because "A deadline that creates no reminders is indistinguishable from a broken fan-out, which is the exact bug this system exists not to have." Cancellation is final: replace returns 409 on a cancelled deadline and the row is never deleted.

### api/routers/reminders.py

**Purpose.** The admin view of reminder delivery, defaulting to failures.

**Key functions.** One handler, `list_reminders(_admin, session, reminder_status="failed") -> list[ReminderResponse]`, over one SQL statement.

**Dependencies.** `api.constants`, `api.deps.AdminDep`, `api.schemas.ReminderResponse`.

**Design decisions.** Each row carries the student's name and address, because "the admin's actual job on a failed reminder is to check the address or contact the student, and a count alone makes that impossible."

**Subtle points.** The latest attempt per reminder comes from a lateral join:

```sql
      LEFT JOIN LATERAL (
           SELECT attempted_at, error_message
             FROM delivery_logs
            WHERE reminder_id = r.id
            ORDER BY attempted_at DESC
            LIMIT 1
      ) l ON true
     ORDER BY l.attempted_at DESC NULLS LAST, r.id DESC
```

A `LATERAL` subquery may reference columns from tables to its left, so `WHERE reminder_id = r.id` is legal where it would not be in a plain `FROM` subquery. That turns "the most recent log row per reminder" into one indexed lookup per reminder rather than a window function over the whole table. `ON true` keeps reminders with no log rows, which is every pending reminder, and `NULLS LAST` sorts those after the ones that were tried. `r.id DESC` makes the order total, so two attempts in the same instant do not shuffle between requests. The status is validated against `REMINDER_STATUSES` and bound as a parameter, so a typo is a useful 422 rather than an empty list.

### api/routers/subscription.py

**Purpose.** Unsubscribe from an inbox, and re-subscribe from a session.

**Key functions.** `unsubscribe(payload, session, settings)` is public and token-authenticated. `set_subscription(payload, user, session)` is student-only.

**Dependencies.** `api.fanout`, `api.security.verify_unsubscribe_token`, `api.deps.StudentDep`.

**Design decisions.** Unsubscribe takes a signed token rather than a session because it is clicked from an inbox, and it never expires for the reason given in `api/security.py`.

**Subtle points.** A verified signature for a deleted user returns success:

```python
    if user is None:
        # The signature verified, so the link was ours; the account is simply
        # gone. Nothing to do, and nothing to reveal.
        return MessageResponse(message="You will not receive any more reminder emails.")
```

The promise the message makes is true, and a 404 would confirm that a particular user id has been deleted. Unsubscribing also cancels queued rows, which is what stops the 09:00 mail for a student who unsubscribed at 23:00; the worker reads `reminders`, not `users`. `set_subscription` short-circuits a no-op change, so a double-click does not run a redundant backfill.

### worker/claim.py

**Purpose.** Take exclusive, time-limited ownership of a batch of due reminders in one statement.

**Key functions.** `CLAIM_SQL`, a module-level `text()`. `ClaimedReminder`, a frozen slotted dataclass whose ten fields mirror the `RETURNING` list. `claim_batch(session, *, batch_size: int, lease_seconds: int) -> list[ClaimedReminder]` executes it, builds the dataclasses, sorts them and returns them. The caller must commit.

**Dependencies.** SQLAlchemy `text()` and `AsyncSession`. Nothing else: no settings, no mailer, no models.

**Design decisions.** The docstring rules out the obvious alternative in one sentence: "There is deliberately no select-then-update path anywhere: two workers reading the same rows and then writing them is precisely the race `SKIP LOCKED` removes." It also explains an absence that looks like a bug: there is no `AND status NOT IN ('sent', 'failed', 'cancelled')`, because the two positive branches already exclude them and the negative clause would stop the planner matching the partial indexes.

**The claim statement, clause by clause.**

```sql
    UPDATE reminders
       SET status = 'claimed',
           claimed_until = now() + make_interval(secs => CAST(:lease_seconds AS double precision)),
           attempts = attempts + 1,
           updated_at = now()
     WHERE id IN (
           SELECT id FROM reminders
            WHERE (status = 'pending' AND next_attempt_at <= now())
               OR (status = 'claimed' AND claimed_until < now())
            ORDER BY send_at
            LIMIT CAST(:batch_size AS integer)
            FOR UPDATE SKIP LOCKED
           )
    RETURNING id, deadline_id, user_id, deadline_version, days_before,
              send_at, next_attempt_at, attempts, failure_count, claimed_until
```

`UPDATE reminders` is an update, not a select, because the claim has to be a write to be visible to other workers.

`SET status = 'claimed'` moves the row out of the `pending` branch of the predicate, so no other worker's subquery selects it while this one holds it.

`claimed_until = now() + make_interval(secs => ...)` sets the lease expiry. `now()` is the transaction's start time in Postgres and is stable for the whole transaction, so every row in a batch gets the same expiry. `make_interval` is used rather than concatenating `interval '300 seconds'`, because building SQL text from a configured value is the shape of an injection even when the value is an integer. The cast to `double precision` is required by `make_interval`'s parameter type and because a bare parameter has nothing to infer from.

`attempts = attempts + 1` increments in SQL, reading and writing in one statement. Reading into Python and writing back would be a lost-update race.

`updated_at = now()` is maintained explicitly because this bypasses the ORM, and the `onupdate` in `api/models.py` only fires on ORM updates.

`WHERE id IN (SELECT ...)` is the structure that makes `SKIP LOCKED` usable at all. `FOR UPDATE` cannot be attached to an `UPDATE`, so the selection happens in a subquery that locks what it selects and the outer statement writes exactly those ids.

`(status = 'pending' AND next_attempt_at <= now())` is the first claimable branch: the scheduled time has arrived. It reads `next_attempt_at` rather than `send_at` because a retry moves `next_attempt_at` forward while `send_at` stays as the original schedule. This branch matches `reminders_due_idx`.

`OR (status = 'claimed' AND claimed_until < now())` is the second branch, and the entire crash-recovery mechanism. A worker killed mid-send leaves a `claimed` row with a past `claimed_until`, and the next poll by any worker picks it up. There is no heartbeat, no worker registry and no liveness detection. This branch matches `reminders_lease_idx`.

`ORDER BY send_at` decides which rows are claimed when more are due than the batch allows, so a backlog drains in the order it accumulated rather than starving its oldest entries.

`LIMIT CAST(:batch_size AS integer)` bounds the batch. Batch size trades round trips against the window in which one worker holds rows it has not yet sent.

`FOR UPDATE SKIP LOCKED` is the line the whole design rests on. `FOR UPDATE` takes a row-level exclusive lock on each selected row. `SKIP LOCKED` tells Postgres to ignore rows another transaction has already locked rather than waiting for them. Without it, a second worker would block until the first committed and would then find the rows no longer matching, having wasted the wait. With it, the second worker steps past the locked rows and claims the next ones down the ordering. Ten replicas polling at once produce ten disjoint batches with no coordination, no queue server and no advisory locks.

`RETURNING` hands the claimed rows back in the same round trip, so there is no follow-up select. The ten columns are exactly the fields of `ClaimedReminder`, constructed as `ClaimedReminder(**row)`.

**Subtle points.** The caller must commit, because "ownership is not established until the transaction lands": until then the locks are held but no other transaction can see the status change. The in-Python sort is not redundant with the `ORDER BY`:

```python
    claimed = [ClaimedReminder(**row) for row in result.mappings()]
    claimed.sort(key=lambda reminder: (reminder.send_at, reminder.id))
```

The docstring draws the distinction precisely: the `ORDER BY` decides which rows are claimed, while `UPDATE ... RETURNING` promises nothing about the order rows come back in. Two questions, two mechanisms. The `id` tie-break gives a stable order for reminders sharing a `send_at`, which is every reminder for one deadline and offset.

### worker/send.py

**Purpose.** Send one claimed reminder and record exactly one `delivery_logs` row per attempt that reached the mailer.

**Key functions.** `evaluate_gate(*, reminder_status, reminder_version, deadline_version, deadline_status) -> GateDecision` is pure and total. `retry_delay(failure_count) -> timedelta | None`. `read_context(session, reminder_id) -> SendContext | None`. `_log_attempt(session, *, reminder_id, attempted_at, result, error_message)`. `process_reminder(session, *, reminder, mailer, settings) -> Outcome` is the whole send path for one row.

**Dependencies.** `api.config`, `api.constants`, `api.db.execute_rowcount`, `api.mailer.base`, `api.notifications`, `api.security`, `api.timeutil`, `worker.claim.ClaimedReminder`.

**Design decisions.** The docstring names the two mechanisms that carry the guarantees, then states the limit honestly:

```python
Delivery is at-least-once. A crash between a successful provider call and the
commit that records it duplicates exactly one email, and no amount of ordering
here removes that: the provider has no idempotency key.
```

Exactly-once delivery across a network boundary with no idempotency key on the far side is not available. The system chooses at-least-once, bounds the duplicate to one email per crash, and says so.

**`evaluate_gate` over its full truth table.**

```python
    if reminder_status != "claimed":
        return GateDecision.SKIP
    if reminder_version != deadline_version:
        return GateDecision.CANCEL
    if deadline_status != "active":
        return GateDecision.CANCEL
    return GateDecision.SEND
```

| reminder_status | version match | deadline_status | decision | why |
| --- | --- | --- | --- | --- |
| not `claimed` | any | any | SKIP | someone else owns or ended the row |
| `claimed` | no | any | CANCEL | the reminder describes a superseded deadline |
| `claimed` | yes | not `active` | CANCEL | the deadline was cancelled after the claim |
| `claimed` | yes | `active` | SEND | still correct to send |

The first row covers several real situations with one answer. The row may be `cancelled`, because an unsubscribe or deadline cancellation committed after the claim. It may be `pending`, because the lease lapsed and another worker rescheduled it. It may be `sent`, because another worker claimed it after the lapse, sent it and committed. In all of those this worker no longer owns the row, and writing anything would be writing to a row somebody else is responsible for.

The second row is the version check. A reminder stores the `deadline_version` it was created for; if the parent is higher, the date or audience has moved and this row is stale, so CANCEL supersedes it rather than mailing a date that no longer holds.

The third row catches a deadline cancelled after the claim. The cancellation statement in `api/fanout.py` touches `pending` and `claimed` rows, so in most orderings the first check fires first. This one exists because not every ordering is under this code's control, and a gate that is total over its inputs can be reasoned about without a timeline.

The fourth row is the only path to a send. SEND requires three positive conditions and every other input combination lands on SKIP or CANCEL. Because the function takes four scalars and performs no I/O, the property test enumerates its entire input space, which is the payoff of separating the decision from the reading of the data.

**`retry_delay` and the off-by-one.**

```python
    if failure_count >= MAX_SEND_FAILURES:
        return None
    return timedelta(minutes=RETRY_INTERVALS_MINUTES[failure_count - 1])
```

The docstring states the convention: `failure_count` is the count after incrementing for the failure just observed, so the first failure looks up the first interval. 1 gives index 0 and one minute; 2 gives index 1 and five; 3 hits the guard and ends the row. That guard is also what keeps the index inside the three-element tuple.

**The pre-send context read.** `_CONTEXT_SQL` joins the reminder to its deadline and its user and returns twelve columns in one row, mapped straight into a frozen dataclass by `SendContext(**row)`. The two version columns are aliased apart:

```sql
    SELECT r.status           AS reminder_status,
           r.deadline_version AS reminder_version,
           d.version          AS deadline_version,
           d.status           AS deadline_status,
```

`r.deadline_version` is "the version this reminder was created for" and `d.version` is "the version the deadline is at now". Both would otherwise be called `deadline_version`, and the aliases are what let the gate take four unambiguous arguments. The joins are inner, so a reminder whose deadline or user row is gone returns no row and `process_reminder` reports `Outcome.VANISHED`. The read happens inside the send transaction, immediately before the mailer call, so under MVCC it sees every commit that preceded this transaction's snapshot. Anything committing after it is handled by the conditional write instead.

**Why `_MARK_SENT_SQL` carries `AND status = 'claimed'`.**

```sql
    UPDATE reminders
       SET status = 'sent', claimed_until = NULL, updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
```

The gate read the status a moment ago and found `claimed`. The provider call then took hundreds of milliseconds, possibly seconds. In that window another transaction can commit a change to this row: an unsubscribe, a deadline cancellation, or another worker that claimed it after the lease lapsed. The gate cannot see any of that, because its snapshot predates those commits.

The `AND status = 'claimed'` makes the write conditional on the row still being in the state the decision was based on. This is compare-and-set in SQL. Postgres re-reads the row at write time under the write's own visibility rules, so a concurrent committed change makes this `UPDATE` match nothing.

**What happens when it affects zero rows.** Nothing is written, `execute_rowcount` returns 0, and the return value is discarded. Then this runs regardless:

```python
    await execute_rowcount(session, _MARK_SENT_SQL, {"reminder_id": reminder.id})
    await _log_attempt(
        session,
        reminder_id=reminder.id,
        attempted_at=attempted_at,
        result="sent",
        error_message=None,
    )
    return Outcome.SENT
```

So the reminder keeps whatever status the concurrent transaction gave it, usually `cancelled`, and a `delivery_logs` row recording a successful send is written anyway. That combination looks contradictory and is exactly right. The email left the building, so an admin reading the delivery log must see it, because the student received it and may ask. The reminder's status reflects the student's current intent, which is "no more email". Overwriting `cancelled` with `sent` would lose the intent; suppressing the log would lose the fact.

The same guard is on all four terminal writes. On the retry and failure paths it additionally prevents a double increment: if another worker has taken the row, this worker's `failure_count = failure_count + 1` must not apply.

**Subtle points.** The failure branch increments from the claim's value to choose a branch, while the SQL does its own increment for the record:

```python
    except SendFailed as exc:
        failure_count = reminder.failure_count + 1
        delay = retry_delay(failure_count)
```

`attempted_at = now_utc()` is captured before the mailer call and used for both the log row and the retry time, so the interval is measured from when the attempt started rather than when it timed out. `str(exc)[:1000]` keeps a long provider error out of a column an admin reads in a table. `Outcome` has six members where `GateDecision` has three, because the gate decides whether to send and the outcome records what happened, including `VANISHED`, `RETRY_SCHEDULED` and `FAILED`.

### worker/loop.py

**Purpose.** The worker entry point: poll, claim, send, record, shut down cleanly.

**Key functions.** `Worker.__init__(*, session_factory, mailer, settings)`. `request_stop()`. `_runtime_deadline() -> float | None`. `claim_and_process_once() -> list[Outcome]`. `_maybe_prune()`. `run_forever()`. `run() -> int` and `main() -> int`.

**Dependencies.** `api.config`, `api.db`, `api.main.build_mailer`, `api.ratelimit.prune`, `worker.claim`, `worker.send`.

**Design decisions.** Scaling is by replica count, and the docstring says what makes that safe: `SKIP LOCKED` keeps replicas off each other's rows. There is no leader election, no partitioning and no shard key.

**The transaction structure.** This is the most important part of the file:

```python
        async with self._session_factory() as session:
            claimed = await claim_batch(...)
            # Ownership is not real until this commits.
            await session.commit()

        outcomes: list[Outcome] = []
        for reminder in claimed:
            async with self._session_factory() as session:
                try:
                    outcome = await process_reminder(...)
                    await session.commit()
                except Exception:
                    await session.rollback()
                    # The lease lapses and another worker retries it.
                    logger.exception("reminder %s raised; leaving it to the lease", reminder.id)
                    continue
```

One transaction claims and commits, releasing the row locks and publishing the `claimed` status. Then each reminder gets its own transaction, because "one transaction per reminder, so a single bad row cannot poison a whole batch." Holding one transaction across ten provider calls would roll back nine delivery-log rows for messages that were actually delivered, and would hold write locks for ten network round trips.

An unexpected exception rolls back that reminder and leaves the row `claimed` with a lease that will lapse. Nothing is marked failed and no retry is scheduled, because the lease is the recovery mechanism for every unhandled case. The `continue` also skips `outcomes.append`, so a batch where every reminder raised returns an empty list and the loop sleeps, which is the right back-off for a systemic failure.

**Subtle points.** The idle sleep is conditional:

```python
            if not outcomes:
                # Nothing due: wait before asking again.
                await asyncio.sleep(self._settings.poll_interval_seconds)
```

When a batch produced outcomes the loop claims again immediately, so a backlog of 10,000 reminders drains at the speed of the database and the mailer rather than one batch per poll interval. `_maybe_prune` uses an inverted modulus test, `if self._polls % PRUNE_EVERY_N_POLLS: return`, so the early return fires on 119 polls out of 120.

`validate_worker_config` runs before the engine is built, because a lease shorter than three mailer timeouts can expire mid-send and let a second worker send a second copy. The configuration that manufactures duplicates is refused at boot rather than diagnosed from the logs later. Signal handling installs `loop.add_signal_handler` under `contextlib.suppress(NotImplementedError, AttributeError)` with a `signal.signal` fallback on Windows, and both paths only set a flag, so a `SIGTERM` from `docker compose down` lets the current reminder finish and commit.

`WORKER_EXIT_AFTER_SECONDS` looks like test scaffolding in production code, and the comment earns it: the crash-recovery test spawns a real worker and kills it, and an interrupted test run would otherwise leave that child polling the test database and consuming other tests' reminders. `main` sets `WindowsSelectorEventLoopPolicy` because psycopg's async mode cannot drive the default `ProactorEventLoop`.

### web/src/main.tsx

**Purpose.** Mount the React application.

**Key functions.** None exported; the module runs top to bottom at load.

```tsx
const container = document.getElementById('root');
if (container === null) {
  throw new Error('No #root element in index.html');
}

createRoot(container).render(
  <StrictMode>
    <BrowserRouter>
      <SessionProvider>
        <App />
      </SessionProvider>
    </BrowserRouter>
  </StrictMode>,
);
```

**Dependencies.** `react`, `react-dom/client`, `react-router-dom`, plus `App`, `SessionProvider` and the stylesheet.

**Design decisions.** `BrowserRouter` wraps `SessionProvider` because the guards inside the session-dependent tree call `useLocation` and render `Navigate`, which need a router above them.

**Subtle points.** The null check turns React 18's non-null container requirement into an error that names `index.html`. `StrictMode` double-invokes effects in development, which is why `VerifyPage.tsx` guards its mount effect with a ref.

### web/src/App.tsx

**Purpose.** The navigation header and the route table.

**Key functions.** `Nav()` renders links by status and role, `HomeRedirect()` sends `/` to the right place, `NotFound()` is the catch-all, and `App()` is the shell.

**Dependencies.** `react-router-dom`, the guards, every route page, `useSession`.

**Design decisions.** Protection is declared in the route table rather than inside each page:

```tsx
        <Route
          path="/admin/deadlines"
          element={
            <RequireAdmin>
              <AdminDeadlinesPage />
            </RequireAdmin>
          }
        />
```

Reading the table tells you which pages are protected and how, and a page cannot forget to guard itself because guarding is not its job.

**Subtle points.** `Nav` renders no links while the session is loading, ending its conditional chain in `: null`. Showing "Sign in" during the `/api/auth/me` round trip would flash a signed-out header at a signed-in user on every page load. The four public token routes carry a comment stating the rule: "Reached from an inbox, so these are public: the token is the proof."

### web/src/session.tsx

**Purpose.** Hold the session state the app cannot read from the cookie.

**Key functions.** `SessionProvider({ children })` loads the session at mount. `useSession()` returns `{ status, user, refresh, signOut, patchUser }` or throws.

**Dependencies.** React context and hooks, `./api/client`, `./api/types`.

**Design decisions.** The docstring states the constraint that forces the design: the JWT lives in an httpOnly cookie, "so the app has no way to know who it is except by asking the server." `status` is a three-member union rather than a boolean, because a boolean cannot distinguish "not signed in" from "we have not asked yet", and conflating them produces a login-page flash on every refresh.

**Subtle points.** Two error cases are separated and then treated the same, on purpose:

```tsx
      if (error instanceof UnauthorizedError) {
        setUser(null);
        setStatus('anonymous');
        return;
      }
      // A network or server failure is not the same as being signed out; the
      // pages render their own error state rather than silently redirecting.
```

The comment records that the asymmetry is understood rather than accidental. `patchUser` applies a locally known change without a round trip, which is how the subscription toggle updates immediately. The callbacks are wrapped in `useCallback` and the context value in `useMemo`, so the provider does not re-render its subtree on every parent render. `signOut` clears local state in a `finally`, so a failed logout request still signs the user out locally. `useSession` throws outside a provider, turning a missing-provider mistake into a named error.

### web/src/api/client.ts

**Purpose.** The only module that knows API URLs. Components never call `fetch`.

**Key functions.** `ApiError` with a `fieldErrors` getter, `UnauthorizedError`, the `isFieldErrorList` type guard, `readDetail(response)`, the generic `request<TResponse>(method, path, body?)`, and sixteen thin exported endpoint functions.

**Dependencies.** `./types`. No HTTP library: the browser's `fetch` is enough.

**Design decisions.** Every request carries the cookie and every non-2xx throws:

```ts
  const response = await fetch(path, {
    method,
    credentials: 'same-origin',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
```

`credentials: 'same-origin'` works because nginx serves the bundle and the API from one origin. Throwing means a caller cannot ignore a failure by forgetting to check a status code.

**Subtle points.** The paths are relative, with no base URL and no environment variable, which is single-origin stated in code: the same bundle works on localhost and in production with no build-time substitution. `fieldErrors` flattens FastAPI's envelope with `[...item.loc].reverse().find(...)`; the spread copies first, because `reverse` mutates in place and `detail` sits on a thrown error a caller may read twice. The `field !== 'body'` test drops whole-body errors, which have no input to render beside. `Content-Type` is set only when there is a body, so `logout()` does not claim to send JSON, and the 204 branch returns `undefined` rather than calling `.json()` on an empty body.

### web/src/api/types.ts

**Purpose.** Every request and response shape, mirroring `api/schemas.py`.

**Key functions.** None. Two `as const` arrays and the interfaces.

```ts
export const BRANCHES = ['CSE', 'ECE', 'ME', 'CE', 'EE', 'IT'] as const;
export type Branch = (typeof BRANCHES)[number];
```

**Dependencies.** None.

**Design decisions.** `as const` makes the arrays readonly tuples of literal types and `(typeof BRANCHES)[number]` derives the union from the array, so one declaration serves both the `<select>` options and the type. A branch cannot be in the dropdown and absent from the type.

**Subtle points.** This is the one place where frontend and backend can drift: `BRANCHES` here and in `api/constants.py` are separate declarations with nothing keeping them equal, and the mitigation is that a mismatch produces a 422 from the server's `Literal` rather than a silent wrong value. Timestamps are typed `string`, because they are ISO-8601 UTC on the wire and `lib/datetime.ts` is the only place that constructs a `Date`. `study_year` is `number | null`, matching the server's deliberate refusal to clamp. `DeadlineUpdateRequest` is an alias of `DeadlineCreateRequest`, which encodes that PUT is a full replace.

### web/src/lib/datetime.ts

**Purpose.** All display formatting and all zone conversion for UTC timestamps.

**Key functions.** `formatIstDateTime`, `formatIstDate` and `formatIstWeekday` take an ISO string and return a string. `daysRemaining(isoUtc, now = new Date()) -> number`. `istCalendarDay(instant)` is private. `describeDaysRemaining(isoUtc, now?) -> string`. `istLocalInputToUtcIso(localValue) -> string` and `utcIsoToIstLocalInput(isoUtc) -> string`.

**Dependencies.** `Intl.DateTimeFormat` only. No date library.

**Design decisions.** The three formatters are constructed once at module level, because construction is the expensive part and a 200-row list formats each row twice. Every formatter pins `timeZone: IST_TIME_ZONE`, and the docstring rules out both alternatives: "never the viewer's local zone, which would show a classmate abroad the wrong date, and never a hard-coded +05:30."

**Subtle points.** `daysRemaining` and `istCalendarDay` are walked line by line at the end of this section. `describeDaysRemaining` checks exact matches first and `days > 1` before the fall-through, so it can never produce "in 1 days" or "-3 days ago". `istLocalInputToUtcIso` is the only place that writes an offset literally:

```ts
  const iso = `${year}-${month}-${day}T${hour.padStart(2, '0')}:${minute.padStart(2, '0')}:00+05:30`;
  return new Date(iso).toISOString();
```

A `datetime-local` input gives a wall clock with no offset, and `new Date` reads that in the viewer's zone. An admin in London entering "10 Jan, 17:00" would mean 17:00 GMT, which is 22:30 IST and a different reminder date. The destructuring defaults keep a half-filled input from putting `undefined` in the template. `utcIsoToIstLocalInput` maps hour `'24'` to `'00'`, because `hour12: false` can render midnight as 24 in some runtimes and `datetime-local` rejects `T24:00`.

### web/src/components/Guards.tsx

**Purpose.** Client-side route guards, for navigation only.

**Key functions.** `RequireAuth`, `RequireAdmin` and `RedirectIfSignedIn`, each returning the children or a redirect.

**Dependencies.** `react-router-dom`, `./Feedback`, `../session`.

**Design decisions.** The docstring refuses the security claim outright: every endpoint enforces the same rules server-side and independently, so "bypassing it gains nothing".

**Subtle points.** All three check `loading` first and render `Loading`, so no guard decides on an unknown session. `RequireAuth` records the intended destination and replaces the history entry:

```tsx
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
```

`replace` keeps the guarded URL out of the history stack, so the back button does not bounce between the guard and the login page. `RequireAdmin` sends a signed-in student to `/deadlines` rather than `/login`, because `/login` "would wrongly imply their session had expired."

### web/src/components/Field.tsx

**Purpose.** A labelled input with its validation message, wired for screen readers.

**Key functions.** `Field({ id, label, error, hint, children })` wraps an input passed as children. `fieldAria(id, error?, hint?)` returns `{ id, 'aria-invalid', 'aria-describedby' }` to spread onto that input.

**Dependencies.** React types only.

**Design decisions.** The split exists because the input is `children`, and a component cannot add attributes to a child it receives. The caller spreads `fieldAria('email', errors.email)` onto its own `<input>`, with both sides deriving ids from the same string.

**Subtle points.** `aria-describedby` takes a space-separated list, so an element with both a hint and an error must reference both, and the return distinguishes empty from absent:

```ts
    'aria-describedby': described === '' ? undefined : described,
```

React omits an attribute whose value is `undefined` and renders an empty one for `''`, and `aria-describedby=""` points a screen reader at nothing. The error paragraph carries `role="alert"`, so a message appearing after a failed submit is announced rather than hunted for.

### web/src/components/Feedback.tsx

**Purpose.** Shared loading, error, empty and success states. The docstring sets the rule: "Every networked page uses these; nothing fails silently."

**Key functions.** `Loading({ label })`, `ErrorBanner({ message, onRetry })`, `EmptyState({ children })`, `SuccessBanner({ message })`.

**Dependencies.** React types only.

**Design decisions.** Four states rather than two. A list that returned zero rows is neither an error nor a loading state, and `EmptyState` takes children so each page explains its own empty case; `DeadlinesPage` uses that to separate "nothing for your cohort" from "your batch has finished".

**Subtle points.** The ARIA roles differ by purpose:

```tsx
    <p className="feedback feedback--loading" role="status" aria-live="polite">
```

`role="status"` with `aria-live="polite"` waits for a pause before announcing, while `ErrorBanner` uses `role="alert"`, which interrupts. A progress message that interrupts is noise; an error that waits may never be heard. `onRetry` is optional and the button renders only when supplied, because a retry button for an error retrying cannot fix is worse than none.

### web/src/components/PasswordField.tsx

**Purpose.** A password input with a reveal control, used by every password field in the app.

**Key functions.** One component taking `id?`, `label`, `value`, `onChange`, `error?`, `hint?`, `autoComplete?` and `placeholder?`.

**Dependencies.** React's `useId` and `useState`.

**Design decisions.** The docstring gives the motivation in one sentence: typing a password blind on a phone keyboard is the main reason sign-in fails for a password the user actually knows.

**Subtle points.** Two details are correctness rather than looks:

```tsx
          type={revealed ? 'text' : 'password'}
...
        <button
          // Never `submit`: that is the default for a button inside a form.
          type="button"
```

A bare `<button>` inside a `<form>` defaults to `submit`, so tapping "Show" would submit a half-filled form. Revealing changes only the input's `type`, leaving the value, the caret position and the validation state untouched, so toggling mid-correction does not lose the user's place. `useId` supplies a stable unique id when the caller gives none, so the two unlabelled fields on the reset page do not collide. `aria-pressed={revealed}` tells a screen reader this is a toggle and which way it is set.

### web/src/routes/SignupPage.tsx

**Purpose.** The signup form, with client-side validation mirroring the server's.

**Key functions.** `validateSignup(values) -> Errors`, exported so it can be tested without rendering, and `SignupPage()`.

**Dependencies.** `../api/client`, `../api/types`, the three form components.

**Design decisions.** The duplicated bounds carry a comment that settles authority: "The server remains the authority; this only saves the user a wait."

**Subtle points.** The maximum is measured in bytes in the browser too:

```ts
function byteLength(value: string): number {
  return new TextEncoder().encode(value).length;
}
```

`TextEncoder` produces UTF-8, the same encoding `api/security.py` measures, so the form and the server agree about a Devanagari password rather than disagreeing after a round trip. The success state replaces the form entirely, which removes any possibility of a second submit, and its message is the server's own string so the page cannot imply more than the API confirmed. Server field errors are mapped back onto the inputs through `error.fieldErrors`, with the form-level message as the fallback.

### web/src/routes/LoginPage.tsx

**Purpose.** The sign-in form.

**Key functions.** One component.

**Dependencies.** `../api/client`, the form components, `../session`, `react-router-dom`.

**Design decisions.** It awaits `refresh()` before navigating, so the session context holds the role by the time `HomeRedirect` decides where to send the user. Navigating first would route against a stale session.

**Subtle points.** The 403 case is surfaced specifically:

```tsx
        // 403 means the account exists but its address is unconfirmed - worth
        // saying plainly, because the fix is in the user's inbox.
        setNeedsVerification(error.status === 403);
```

401 stays deliberately vague; 403 means the credentials were right and the address is unconfirmed, which the user can act on, so the page adds a footnote about the 24-hour expiry. `noValidate` turns off browser validation bubbles so the app's messages are the only ones shown, keeping the error text consistent with the server's.

### web/src/routes/DeadlinesPage.tsx

**Purpose.** The student's list of upcoming deadlines, with the subscription toggle.

**Key functions.** `urgencyClass(days)`, `DeadlineCard({ deadline })` and `DeadlinesPage()`.

**Dependencies.** `../api/client`, `../components/Feedback`, `../lib/datetime`, `../session`.

**Design decisions.** `load` is one `useCallback` used by the mount effect, the retry button and the post-re-subscribe reload, so there is no duplicated fetch logic.

**Subtle points.** A 401 during load returns without setting an error, because "The guard handles the redirect; nothing useful to show here." The empty state branches on a value the server deliberately does not clamp:

```tsx
  const pastFinalYear = user?.study_year !== null && (user?.study_year ?? 0) > 4;
```

A fifth-year account matches no cohort, so its list is legitimately empty, and saying so is more useful than "no upcoming deadlines". This works only because `study_year_from_admission_year` returns 5 rather than clamping. Re-subscribing reloads the list because the backfill may have created rows, and the toggle reports its own error separately so a failed toggle does not blank the deadlines.

### web/src/routes/VerifyPage.tsx

**Purpose.** The landing page for a verification link.

**Key functions.** One component over an `Outcome` union of three shapes.

**Dependencies.** `../api/client`, `../components/Feedback`, `react-router-dom`.

**Design decisions.** The token is in the URL, so the page calls the API on mount. There is no button, because the user already expressed intent by clicking the link.

**Subtle points.** The request fires exactly once per mount:

```tsx
  const requested = useRef(false);

  useEffect(() => {
    if (requested.current) {
      return;
    }
    requested.current = true;
```

`StrictMode` double-invokes effects in development, and without the ref the second invocation would consume the single-use token and show "already used" for a link that had just worked. A ref is right because mutating it triggers no re-render and its value survives the remount. The discriminated union makes "confirmed and rejected at once" unrepresentable, and the rejected branch says the thing a user most wants to know: signing up again "creates no second account".

### web/src/routes/ForgotPasswordPage.tsx

**Purpose.** Request a reset link.

**Key functions.** One component.

**Dependencies.** `../api/client`, `../components/Feedback`, `../components/Field`.

**Design decisions.** The confirmation is identical whether or not the address is registered, matching the API, because "this page must not become a way to discover who has an account."

**Subtle points.** The success view states both properties a user needs, a one-hour expiry and single use, and tells them to check spam before requesting another, which is the advice that keeps them from burning their three-per-hour allowance. The 429 branch currently sets the same state as the general `ApiError` branch, which is redundant as written and harmless, since the server's message already explains the wait.

### web/src/routes/ResetPasswordPage.tsx

**Purpose.** Set a new password from an emailed link.

**Key functions.** `validateNewPassword(password, confirmation) -> string | undefined`, exported for testing, and `ResetPasswordPage()`.

**Dependencies.** `../api/client`, `../components/Feedback`, `../components/PasswordField`, `react-router-dom`.

**Design decisions.** On success it routes to sign-in rather than establishing a session, repeating the backend's reasoning: possession of the link must not be possession of the session.

**Subtle points.** The validator checks length, then byte length, then the match, returning the first problem:

```ts
  if (confirmation !== password) {
    return 'The two passwords do not match.';
  }
  return undefined;
```

Checking the match last means a user who mistyped both fields identically is told the real problem, the length, rather than sent to fix a mismatch that is not there. Returning `string | undefined` rather than throwing makes the function trivially testable and usable directly as the field error. The token's emptiness is checked after validation but before the request, so a malformed URL costs no round trip.

### web/src/routes/UnsubscribePage.tsx

**Purpose.** The landing page for the unsubscribe link in every reminder.

**Key functions.** One component over a `Stage` union of four shapes.

**Dependencies.** `../api/client`, `../components/Feedback`, `react-router-dom`.

**Design decisions.** This page asks before acting, where `VerifyPage` acts on mount, and the docstring explains the difference: "mail clients and link scanners prefetch URLs, and a prefetch must not silently stop someone's reminders."

**Subtle points.** The asymmetry between the two token pages is the point to defend. Verifying on prefetch is harmless, because the outcome is the one the user wants and the page reports it. Unsubscribing on prefetch would silently remove something the user did not ask to lose. The endpoint is idempotent either way, so the confirmation step is about intent rather than correctness. The copy promises "including any already queued for tonight", which is literally what `cancel_unsent_for_user` does.

### web/src/routes/AdminDeadlinesPage.tsx

**Purpose.** The admin's create, edit and cancel surface for deadlines.

**Key functions.** `describeAudience(branch, studyYear)`, exported for testing, `audienceOf(deadline)` and `AdminDeadlinesPage()`.

**Dependencies.** `../api/client`, `../api/types`, the shared components, `../lib/datetime`.

**Design decisions.** One form serves create and edit, keyed on `editingId === null`. Two near-identical forms would duplicate the validation and the IST conversion.

**Subtle points.** The audience is previewed in words before submitting:

```tsx
        <p className="admin-form__audience">
          This will remind: <strong>{describeAudience(form.branch, form.studyYear)}</strong>
        </p>
```

Two empty selects mean "Everyone", which is the most consequential thing an admin can do here by accident, and two dropdowns reading "All branches" and "All years" do not say that as clearly as the word does. The edit form pre-fills through `utcIsoToIstLocalInput` and re-submits through `istLocalInputToUtcIso`; if those were not exact inverses, every edit would drift the deadline. `startEdit` fills the year from `study_year_at_creation`, the frozen cohort, because recomputing it against today would change the audience whenever an academic year had rolled over. The post-edit notice names the new version and says that a date or audience change replaces the unsent reminders, which is what the admin needs to know about who got re-mailed.

### web/src/routes/AdminRemindersPage.tsx

**Purpose.** The delivery-failure list.

**Key functions.** `isReminderStatus(value): value is ReminderStatus` and `AdminRemindersPage()`.

**Dependencies.** `../api/client`, `../api/types`, `../components/Feedback`, `../lib/datetime`, `react-router-dom`.

**Design decisions.** The filter lives in the URL through `useSearchParams`, so a view is linkable and survives a refresh. The default is failures, with the API's reasoning: the only list an admin opens unprompted.

**Subtle points.** The parameter is validated through a type guard before use:

```tsx
  const status: ReminderStatus = isReminderStatus(requested) ? requested : 'failed';
```

`?status=nonsense` falls back to failures rather than sending an invalid request, and the guard's return type narrows the string so the rest of the component works with the union. The attempts column renders both counters with correct pluralisation, "2 claims, 1 failure", which is where the distinction between `attempts` and `failure_count` becomes visible to the person who needs it. The address is a `mailto:` link, because writing to the student is the admin's usual next action, and `last_attempted_at === null` renders "never attempted" rather than an empty cell.

### scripts/loadtest.py

**Purpose.** Seed N due reminders, run several workers against the fake mailer, and report sent, lost and duplicate counts.

**Key functions.** `Counts` with `lost` and `clean` properties. `reset(session)`, `seed(session, count) -> int`, `measure(session, seeded) -> Counts`, `run_in_process_workers(...)`, `spawn_worker(...) -> Popen`, `run_with_a_kill(...)`, `report(...)`, `main_async(args) -> int` and `main(argv=None) -> int`.

**Dependencies.** `api.config`, `api.db`, `api.mailer.fake`, `api.security`, `api.timeutil`, `worker.loop.Worker`.

**Design decisions.** The docstring defines its three metrics before reporting them, and `lost` is computed rather than counted:

```python
    @property
    def lost(self) -> int:
        """Anything neither delivered nor deliberately stopped."""
        return self.seeded - self.sent - self.failed - self.cancelled
```

Subtracting the three legitimate endings catches rows in any unexpected state, including rows that vanished, which counting `pending` and `claimed` would miss.

**Subtle points.** It refuses to run against `ENVIRONMENT=production`, because it truncates every table first, and a refusal is better than trusting the operator to notice which shell they are in. The truncate order is restated from the test suite with the reason: `TRUNCATE` locks tables in the order given and `CASCADE` pulls in referencing tables, so two sessions truncating in different orders deadlock. `SEED_COST = 4` is bcrypt's minimum, justified because the harness creates thousands of users and never authenticates; at cost 12 the seeding would dominate the measurement. `--kill-one` spawns real processes and `SIGKILL`s one, because a simulated crash does not test what a real one does, and the child env sets `WORKER_EXIT_AFTER_SECONDS=300` so no orphan outlives the harness. A failure-rate run has a different success criterion: "Failures are the point of that run; only duplicates are a defect."

### scripts/check_arm64_wheels.py

**Purpose.** Verify every pinned runtime dependency resolves to an ARM64 wheel for the deployment target.

**Key functions.** `export_runtime_requirements(destination) -> int` writes the locked runtime set and returns the package count. `resolve_for(platform, requirements) -> tuple[bool, str]`. `_causes(output) -> list[str]`. `main() -> int`.

**Dependencies.** `subprocess`, `tempfile`, `pathlib`, `re`, and the `uv` binary.

**Design decisions.** The resolution runs with source builds disabled:

```python
            # The whole point: refuse to fall back to a source build.
            "--only-binary",
            ":all:",
```

Without it a missing wheel resolves to a source distribution, and the problem only appears later as a slow or failing image build.

**Subtle points.** Two platforms are checked and only one is required. `aarch64-manylinux_2_28` is justified against two concrete glibc versions: `python:3.12-slim` is Debian 12 with glibc 2.36 and the Oracle VM runs Ubuntu 22.04 with glibc 2.35, both above the 2.28 the tag needs. The older `aarch64-manylinux2014` is informational and expected to fail, because greenlet publishes aarch64 wheels for the newer tag only, and it is still reported "because a future move to an older base image would make it the binding constraint." The failure message tells the reader what not to do: a source build needs a compiler in the image and turns a 30-second layer into several minutes on a 2-OCPU VM. `--no-dev --frozen --no-emit-project` restricts the set to the locked runtime dependencies, which is what actually ships.

### scripts/generate_test_env.py

**Purpose.** Produce a fully populated `.env` from `.env.example`, so `docker compose config` can resolve every interpolation and an unresolved one is a real defect.

**Key functions.** `declared_keys() -> list[str]` parses the keys out of `.env.example`. `main() -> int` writes the file to stdout.

**Dependencies.** `pathlib` and `sys`.

**Design decisions.** The docstring names the failure that motivated it: the CI stack job wrote `.env` from `.env.example`, where every value is empty, "so a required variable could not be distinguished from a missing one."

**Subtle points.** `TYPED_VALUES` exists because some variables must be structurally valid rather than merely non-empty: `POSTGRES_PORT=ci-placeholder` fails to parse as an integer and `ENVIRONMENT=ci-placeholder` fails the `Literal` validator. An unrecognised key gets the generic placeholder and a warning on stderr:

```python
        print(
            f"warning: no typed placeholder for {', '.join(unknown)}; "
            f"add one to scripts/generate_test_env.py",
            file=sys.stderr,
        )
```

The warning goes to stderr and the file to stdout, so `> .env` captures only the file. It exits 0 on an unknown key, because the generated file is still usable. The header states that the values are placeholders and never secrets, which is worth having in a file someone may later find and mistake for a leak.

### scripts/smoke_api.py

**Purpose.** An end-to-end check of the API against a live PostgreSQL instance, with no server running.

**Key functions.** `run() -> int` and `main() -> int`, with a local `check(label, actual, expected)` closure.

**Dependencies.** `httpx`'s `ASGITransport` and `AsyncClient`, `api.config`, `api.db`, `api.mailer.fake`, `api.main.create_app`.

**Design decisions.** `ASGITransport` drives the app in-process, so there is no port to bind, no startup race and no server to clean up. The engine and session factory are attached to `app.state` directly, bypassing the lifespan.

**Subtle points.** `check` accumulates into a list instead of asserting, so one broken step does not hide the eight after it. The cookie attributes are inspected on the real header:

```python
            cookie = admin.headers.get("set-cookie", "").lower()
            check("httponly cookie", "httponly" in cookie, True)
            check("samesite strict", "samesite=strict" in cookie, True)
```

That is the only place in the test surface that reads the actual `Set-Cookie`, so it catches a framework change that strips an attribute the application believes it set. The script also asserts two negatives: the signup body carries only a `message` key, which is the enumeration-resistance property, and an admin calling `PATCH /api/students/me` gets 403, which is `require_student` working in the direction people forget to test.

### Code you must be able to justify line by line

Seven excerpts carry more weight per line than anything else in the repository.

#### 1. The claim statement

Walked clause by clause under `worker/claim.py`. The seven points to have ready: `UPDATE` rather than select-then-update, because the claim must be a write; the subquery exists so `FOR UPDATE` can be applied at all; `SKIP LOCKED` is what lets N replicas produce N disjoint batches with no coordination; the two `WHERE` branches cover the due case and the lapsed-lease case and need no mention of terminal statuses; `ORDER BY send_at` decides which rows are claimed while the Python sort decides the processing order; `make_interval(secs => ...)` keeps a configured value out of SQL text; and `attempts = attempts + 1` increments in SQL to avoid a lost update.

#### 2. BACKFILL_SQL

```sql
    INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before,
      send_at, next_attempt_at, status, attempts, failure_count)
    SELECT d.id, u.id, d.version, CAST(:days_before AS smallint),
           s.send_at, s.send_at, 'pending', 0, 0
      FROM deadlines d
     CROSS JOIN LATERAL (SELECT {SEND_AT_SQL} AS send_at) s
      JOIN users u ON u.id = CAST(:user_id AS bigint)
     WHERE u.role = 'student' AND u.subscribed AND u.email_verified
       AND d.status = 'active'
       AND d.due_at > CAST(:now AS timestamptz)
       AND s.send_at > CAST(:now AS timestamptz)
       AND (d.branch IS NULL OR d.branch = CAST(:branch AS varchar(8)))
       AND (d.target_admission_year IS NULL
            OR d.target_admission_year = CAST(:admission_year AS smallint))
    ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO UPDATE
       SET status = 'pending',
           next_attempt_at = EXCLUDED.next_attempt_at,
           claimed_until = NULL,
           updated_at = now()
     WHERE reminders.status = 'cancelled'
```

`INSERT ... SELECT` inserts whatever the select produces, which is zero rows when nothing matches. There is no Python loop over deadlines.

`FROM deadlines d` is the driving table: one student, many deadlines, the mirror image of the fan-out direction.

`CROSS JOIN LATERAL (SELECT ... AS send_at) s` computes the send time once per deadline row and names it. A `LATERAL` subquery may reference columns of tables to its left, so the expression inside can use `d.due_at`, which a plain `FROM` subquery could not. `CROSS JOIN` because it always yields exactly one row per `d`, so there is nothing to join on. Naming the result is what lets the same value appear three times, in `send_at`, in `next_attempt_at` and in the filter, without writing the expression three times. The expression is:

```sql
((date_trunc('day', (d.due_at AT TIME ZONE 'Asia/Kolkata')
- make_interval(days => CAST(:days_before AS integer)))
+ interval '9 hours') AT TIME ZONE 'Asia/Kolkata')
```

The first `AT TIME ZONE 'Asia/Kolkata'` converts a `timestamptz` to a naive local timestamp in IST. `date_trunc('day', ...)` on that gives IST midnight of the deadline's IST date, which is the step that makes this agree with `send_at_utc` taking `.date()` after converting. Subtracting the day interval moves to the target date, adding `interval '9 hours'` pins 09:00, and the outer `AT TIME ZONE` converts back to a `timestamptz`. The operator is spelled the same in both directions and its meaning depends on the input type, which is the most confusing thing about Postgres time handling and worth stating plainly: applied to `timestamptz` it strips the zone, applied to `timestamp` it attaches one.

`JOIN users u ON u.id = CAST(:user_id AS bigint)` joins one row by primary key. It is a join rather than a scalar subquery so the eligibility predicate can be the same string the fan-out uses.

The eligibility clause re-checks the student even though every caller already has, and the docstring defends it: "an invariant worth having is worth enforcing where it cannot be bypassed."

`d.due_at > :now` excludes past deadlines. `s.send_at > :now` additionally excludes a future deadline whose send time has gone, such as one three days away when the 7-day offset is being considered. Both are needed; neither implies the other.

The two cohort clauses implement NULL-means-all from the deadline's side, mirroring the fan-out's NULL-means-all from the parameter side.

`ON CONFLICT (deadline_id, user_id, deadline_version, days_before)` names the columns of `reminders_identity_key`. Postgres requires an inference specification matching a unique index, which is why that index is unique rather than merely helpful.

`DO UPDATE SET status = 'pending', ... WHERE reminders.status = 'cancelled'` is the clause that is hard to justify without the story. Unsubscribing cancels a student's queued reminders, and those rows keep occupying the unique key, so a plain `DO NOTHING` would make re-subscribing a silent no-op and the reminders would never come back. The `WHERE` restricts the revival to exactly those rows. `sent` is left alone so a delivered message is not re-queued. `failed` is left alone because its retry budget is spent. `pending` and `claimed` are left alone because they are already live, and resetting `claimed` to `pending` would snatch a row from a worker mid-send. `reminders.` qualifies the existing row and `EXCLUDED.` the proposed one. `claimed_until = NULL` clears any stale lease on the revived row.

#### 3. `_assemble_database_url` and its percent-encoding

```python
        if self.database_url.strip() or not self.postgres_password:
            return self

        user = quote(self.postgres_user, safe="")
        password = quote(self.postgres_password, safe="")
        self.database_url = (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )
        return self
```

The guard has two arms. `self.database_url.strip()` means an explicit DSN was supplied, so the components are ignored, which is the documented path for an external database. `not self.postgres_password` means there is nothing to assemble from, so the method returns and leaves `database_url` empty; `validate_runtime_config` then produces the real error with a hint naming the component variables. Assembling with an empty password would produce something that looks valid and fails at connect time.

`quote(..., safe="")` percent-encodes the user and the password, and the `safe=""` argument is the load-bearing part. `quote` by default leaves `/` unencoded, and `/` is one of the characters that breaks a DSN. With an empty safe set, every reserved character is encoded.

The docstring explains the failure this prevents, and it is the best part of the method: a password containing `@`, `/`, `:` or `#` would silently corrupt the DSN, the parser would read everything after the first `@` as the host, and the failure "surfaces as an authentication error against a host that does not exist, which is a thoroughly misleading place to start debugging."

The host, port and database name are not encoded. A hostname needing percent-encoding is not a hostname, and the port is already an `int`. The method is a `mode="after"` model validator, so it runs once after all fields are populated and can read several at a time; it mutates `self` because the model is not frozen, and returns `self` as pydantic requires. The last point is in the docstring: "Compose cannot percent-encode, so the assembly happens here rather than in docker-compose.yml."

#### 4. `daysRemaining` and `istCalendarDay`

```ts
export function daysRemaining(isoUtc: string, now: Date = new Date()): number {
  const target = istCalendarDay(new Date(isoUtc));
  const today = istCalendarDay(now);
  const msPerDay = 24 * 60 * 60 * 1000;
  return Math.round((target.getTime() - today.getTime()) / msPerDay);
}

function istCalendarDay(instant: Date): Date {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: IST_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(instant);
  // en-CA yields YYYY-MM-DD, which Date parses as UTC midnight.
  return new Date(`${parts}T00:00:00Z`);
}
```

The answer is counted in calendar dates, not elapsed hours, and the docstring says why: "A deadline at 09:00 tomorrow is '1 day' away even when that is 16 hours off, because students think in dates, not durations." Dividing elapsed milliseconds by 86,400,000 gives 0.67 for that case, which rounds to 1 by luck, and gives 1.25 for a deadline 30 hours out, which should read "tomorrow" only if it lands on tomorrow's IST date.

`istCalendarDay` reduces an instant to the midnight of its IST calendar date. The `en-CA` locale is chosen for its output format, `YYYY-MM-DD`, not for any Canadian connotation. That format is what `Date` parses as ISO, and appending `T00:00:00Z` makes it UTC midnight explicitly. Without the `Z`, a bare `YYYY-MM-DDTHH:mm:ss` string is parsed as local time by the specification, and the viewer's zone would leak back in.

Both dates go through the same reduction, so both are UTC midnights standing for IST dates. Their difference is a whole number of days up to floating-point representation, which `Math.round` absorbs. Subtracting two UTC midnights also sidesteps daylight saving in the viewer's zone entirely, which is why this is not written with `setHours(0,0,0,0)`.

`now` is a defaulted parameter rather than a `new Date()` inside the body, which is what makes the tests deterministic. The function is pure given its two arguments.

#### 5. The resolver and variable upstream in nginx.conf

```nginx
    location /api/ {
        resolver 127.0.0.11 valid=10s ipv6=off;
        set $api_upstream http://api:8000;
        proxy_pass $api_upstream$request_uri;
        proxy_http_version 1.1;
```

`resolver 127.0.0.11` is Docker's embedded DNS server, at a fixed address inside every user-defined bridge network. nginx will not do runtime DNS at all without a resolver configured.

`valid=10s` overrides the TTL in the DNS response and caps how long nginx caches an answer, rather than relying on Docker's TTL, which is an implementation detail.

`ipv6=off` stops nginx asking for an AAAA record. Docker's DNS answers the A query and the AAAA goes unanswered, which adds a resolution timeout to requests in some configurations.

`set $api_upstream http://api:8000;` puts the upstream in a variable, and that is the entire trick. The comment is the justification: "With a literal upstream, nginx resolves `api` once at startup and caches the address for the life of the process, so recreating the api container makes every request 502 until nginx is restarted too. A variable upstream defers resolution to request time."

`proxy_pass $api_upstream$request_uri;` appends the request URI explicitly, and the second half of the comment explains why: "nginx does not append the location's URI when proxy_pass contains a variable, so $request_uri is added explicitly to preserve the /api prefix the API expects." Omitting it sends every request to `/` and every API route 404s. `$request_uri` is the full original URI including the query string, which is what `?status=failed` needs.

`proxy_http_version 1.1` because the default of 1.0 disables upstream keepalive.

Below this, `X-Forwarded-For` is set with `$proxy_add_x_forwarded_for`, which appends the client address to any existing value, and the comment points at the consumer: "The API's rate limiter reads the left-most entry for its per-IP keys."

#### 6. `execute_rowcount` and its cast

```python
async def execute_rowcount(
    session: AsyncSession,
    statement: Executable,
    params: Mapping[str, Any] | None = None,
) -> int:
    """Execute a DML statement and return the number of rows it affected.

    ``rowcount`` lives on ``CursorResult``, which ``AsyncSession.execute`` is not
    typed to return; this keeps the cast in one place instead of at every call.
    """
    result = await session.execute(statement, params)
    return cast(CursorResult[Any], result).rowcount or 0
```

`AsyncSession.execute` is typed to return `Result[Any]`, which has no `rowcount`. For a DML statement the object actually returned at runtime is a `CursorResult`, which does. The type checker cannot know that from the signature, so a cast is needed somewhere, and putting it here puts it in one place rather than at the dozen call sites in `api/fanout.py`, `api/ratelimit.py`, `api/routers/password_reset.py` and `worker/send.py`.

`cast` is a static-typing assertion with no runtime effect; it compiles to the identity function. The cast is therefore a claim this code makes, and it is sound only because every caller passes DML. Passing a `SELECT` would type-check and then behave oddly, since `rowcount` is not meaningful for a select. The function name is the mitigation: "execute and tell me how many rows changed" is not a thing you ask about a select.

`CursorResult[Any]` needs the parameter because `CursorResult` is generic over the row type, and `Any` is honest: the function never looks at the rows.

`or 0` handles `rowcount` being `None`. It does not convert `-1`, which the DB-API specifies when a count is unavailable and which is truthy, so a statement with no count would return `-1` and be added to an `inserted` total. In practice every statement passed here is a plain `INSERT`, `UPDATE` or `DELETE` against PostgreSQL via psycopg3, which always reports a count. Knowing the edge exists is better than claiming it does not.

`params: Mapping[str, Any] | None` passed straight through covers the parameterised and bare cases with one signature, and `Executable` is the common supertype of a `text()` construct and a Core `insert()` or `update()`.

#### 7. `api/ratelimit.py:enforce` committing outside the caller's transaction

```python
    at = now or now_utc()
    async with session_factory() as session:
        try:
            await _check_and_record(
                session, key=key, limit=limit, window_seconds=window_seconds, at=at
            )
        except RateLimited:
            await session.rollback()
            raise
        await session.commit()
```

`enforce` takes a `session_factory`, not a `session`. That is the whole point, and it is the only function in the API that does; every router calling it receives both `SessionDep` for its own work and `SessionFactoryDep` for this.

`async with session_factory() as session` opens a second, independent session with its own connection and its own transaction. It is not nested inside the request's transaction and it is not a savepoint.

The reason is in the docstring, and it is the sentence to have memorised: "A failed login rolls its request transaction back, and an attempt counter that rolled back with it would never accumulate, which is to say, would not limit anything." A wrong password raises `HTTPException(401)`, `get_session` catches it and rolls back, and if the rate-limit insert lived in that transaction it would vanish with the failed attempt. Ten wrong passwords would leave zero rows and the limiter would never fire. The one event the counter most needs to record is the one the request discards.

`except RateLimited: await session.rollback(); raise` rolls back before re-raising. `_check_and_record` does not insert on the rejection path, so there is nothing to undo logically, and the rollback is about releasing the connection cleanly. An already-limited caller adding no row is also what keeps a client hammering a limited endpoint from extending its own penalty indefinitely.

`await session.commit()` sits outside the `try`, so a commit failure propagates rather than being swallowed. If the counter cannot be recorded, the caller should know.

The cost is a second connection per rate-limited request, which is why only four endpoints call it, one of them twice. The correctness argument is that this is the one place in the system where a write must survive the rollback of the request that caused it.

The remaining subtlety is the check-then-insert race. Two concurrent requests can both read a count of 9 against a limit of 10 and both insert, briefly allowing 11 events. Closing that needs a unique constraint and an upsert, or a lock on the key, and neither is worth it here: these limits slow down brute force and enumeration, and the eleventh attempt in a fifteen-minute window is not the one that matters. Knowing the race exists and why it was accepted is better than claiming it does not.

## 5. Data layer

PostgreSQL is both the data store and the job queue. There is no Redis, no Celery and no broker. Everything below is defined in `api/models.py` and created by `migrations/versions/0001_initial_schema.py` and `0002_password_reset_tokens.py`, and an integration test compares the migrated schema against the ORM metadata so the two cannot drift apart silently.

### Entity-relationship diagram

```text
                        +---------------------+
                        |       users         |
                        | id          bigint  |<-------------------+
                        | email       text    |<---------+         |
                        | branch      varchar |          |         |
                        | admission_year      |          |         |
                        | subscribed  bool    |          |         |
                        | email_verified bool |          |         |
                        +---------------------+          |         |
                            ^            ^               |         |
                            |            |               |         |
          verification_tokens.user_id    |    password_reset_tokens.user_id
                            |            |               |         |
            +---------------+            +---------------+         |
            |                                                      |
 +------------------------+   +------------------------------+     |
 | verification_tokens    |   | password_reset_tokens        |     |
 | id            bigint   |   | id              bigint       |     |
 | user_id       bigint FK|   | user_id         bigint FK    |     |
 | token_hash    text  UQ |   | token_hash      text    UQ   |     |
 | expires_at    tstz     |   | expires_at      tstz         |     |
 | used_at       tstz     |   | used_at         tstz         |     |
 +------------------------+   +------------------------------+     |
                                                                   |
 +---------------------+                                           |
 |     deadlines       |                                            |
 | id          bigint  |<------+                                    |
 | due_at      tstz    |       |                                    |
 | branch      varchar |       | reminders.deadline_id              |
 | target_admission_yr |       |                                    |
 | version     integer |       |          reminders.user_id --------+
 | status      varchar |       |
 +---------------------+       |
                               |
                    +------------------------------+
                    |         reminders            |
                    | id               bigint      |<---+
                    | deadline_id      bigint FK   |    |
                    | user_id          bigint FK   |    | delivery_logs.reminder_id
                    | deadline_version integer     |    |
                    | days_before      smallint    |    |
                    | send_at          tstz        |    |
                    | next_attempt_at  tstz        |    |
                    | status           varchar     |    |
                    | attempts         integer     |    |
                    | failure_count    integer     |    |
                    | claimed_until    tstz        |    |
                    +------------------------------+    |
                                                        |
                                      +---------------------------+
                                      |      delivery_logs        |
                                      | id            bigint      |
                                      | reminder_id   bigint FK   |
                                      | attempted_at  tstz        |
                                      | result        varchar     |
                                      | error_message text        |
                                      +---------------------------+

 +--------------------------+
 |   rate_limit_events      |   No foreign key to users on purpose: a key may
 | id          bigint       |   name an IP or an address that has no account,
 | key         text         |   and the rows are pruned independently.
 | created_at  tstz         |
 +--------------------------+
```

Five foreign keys in total, all declared with explicit names: `reminders_deadline_id_fkey`, `reminders_user_id_fkey`, `delivery_logs_reminder_id_fkey`, `verification_tokens_user_id_fkey` and `password_reset_tokens_user_id_fkey`. None carries `ON DELETE CASCADE`. Nothing in the application deletes a user, a deadline or a reminder, so a cascade would only exist to make an accidental manual delete quieter.

`tstz` above is `timestamp with time zone`, written `timestamptz` in Postgres and `DateTime(timezone=True)` in SQLAlchemy.

### users

| Column | Type | Null | Default | Purpose |
| --- | --- | --- | --- | --- |
| id | bigint | no | identity | Primary key. Not client-generated, so no UUID. |
| name | text | no | none | Display name, used in email greetings. |
| email | text | no | none | Stored as given, compared case-insensitively. |
| password_hash | text | no | none | bcrypt digest. The plaintext is never stored or logged. |
| role | varchar(8) | no | none | `student` or `admin`. Fits both values exactly. |
| branch | varchar(8) | yes | none | Cohort branch. NULL for admins. |
| admission_year | smallint | yes | none | Immutable batch year. NULL for admins. |
| subscribed | boolean | no | `true` | Reminder email on or off. Signup is opt-in via `consent`. |
| email_verified | boolean | no | `false` | False until a verification or reset link is used. |
| created_at | timestamptz | no | `now()` | Row creation instant. |
| updated_at | timestamptz | no | `now()` | Maintained by the ORM's `onupdate`. |

`admission_year` is `smallint` because years fit in two bytes and the `CHECK` bounds them to 2000 to 2100. `role` and `branch` are `varchar(8)` rather than `text` as a second, weaker guard beside the `CHECK`: a value longer than any legal one cannot even be attempted.

### deadlines

| Column | Type | Null | Default | Purpose |
| --- | --- | --- | --- | --- |
| id | bigint | no | identity | Primary key. |
| title | text | no | none | Shown in the list and in the email subject. |
| description | text | no | `''` | Optional detail. Non-null with an empty default, so templates never handle NULL. |
| due_at | timestamptz | no | none | The deadline instant, in UTC. |
| branch | varchar(8) | yes | none | Target branch. NULL means all branches. |
| target_admission_year | smallint | yes | none | Target batch. NULL means all years. Frozen at creation. |
| version | integer | no | `1` | Bumped by a date or cohort change. Drives supersession. |
| status | varchar(10) | no | `'active'` | `active` or `cancelled`. Cancellation is final. |
| created_at | timestamptz | no | `now()` | Also the instant the study year was converted against. |
| updated_at | timestamptz | no | `now()` | Maintained by the ORM's `onupdate`. |

`description` being `NOT NULL DEFAULT ''` rather than nullable removes a whole class of template and formatting branch. There is no useful distinction between "no description" and "an empty description".

`created_at` does double duty: `_to_response` computes `study_year_at_creation` by converting `target_admission_year` against `deadline.created_at`, not against today, so the response describes the cohort as the admin chose it.

### reminders

| Column | Type | Null | Default | Purpose |
| --- | --- | --- | --- | --- |
| id | bigint | no | identity | Primary key. |
| deadline_id | bigint | no | none | FK to `deadlines.id`. |
| user_id | bigint | no | none | FK to `users.id`. |
| deadline_version | integer | no | none | The deadline version this row was created for. |
| days_before | smallint | no | none | Offset in days: 7 or 1. |
| send_at | timestamptz | no | none | The original schedule, 09:00 IST on the offset date. Never moves. |
| next_attempt_at | timestamptz | no | none | When the worker may claim it. Starts equal to `send_at`, moves forward on failure. |
| status | varchar(10) | no | `'pending'` | One of five states. |
| attempts | integer | no | `0` | Claims, including reclaims after a crash. |
| failure_count | integer | no | `0` | Failed sends only. Exhausts the retry budget at 3. |
| claimed_until | timestamptz | yes | none | Lease expiry. NULL whenever the row is not claimed. |
| created_at | timestamptz | no | `now()` | Row creation instant. |
| updated_at | timestamptz | no | `now()` | Maintained in SQL by the worker, since it bypasses the ORM. |

Two timestamps rather than one is the key design point. `send_at` is what the reminder means and is used for ordering the queue; `next_attempt_at` is when the row is eligible and is what the claim predicate reads. Collapsing them would make a retried reminder lose its place in the backlog ordering.

Two counters rather than one is the other. A worker killed three times mid-send leaves `attempts` at 3 and `failure_count` at 0, so the reminder still gets its full three send attempts. Counting both in one column would spend the retry budget on crashes the provider never saw.

`claimed_until` is nullable and every terminal write sets it back to `NULL`, so a non-null value means "currently claimed" without a second column.

### delivery_logs

| Column | Type | Null | Default | Purpose |
| --- | --- | --- | --- | --- |
| id | bigint | no | identity | Primary key. |
| reminder_id | bigint | no | none | FK to `reminders.id`. |
| attempted_at | timestamptz | no | none | When the attempt started, captured before the provider call. |
| result | varchar(10) | no | none | `sent` or `failed`. |
| error_message | text | yes | none | Provider error, truncated to 1000 characters. NULL on success. |
| created_at | timestamptz | no | `now()` | When the row was written, which differs from `attempted_at`. |

Append-only, with no `updated_at`. `attempted_at` and `created_at` both exist because they answer different questions: the first is when the send was tried, the second is when the record landed, and a long provider timeout separates them by up to the mailer timeout.

### verification_tokens

| Column | Type | Null | Default | Purpose |
| --- | --- | --- | --- | --- |
| id | bigint | no | identity | Primary key. |
| user_id | bigint | no | none | FK to `users.id`. |
| token_hash | text | no | none | SHA-256 of the raw token. Unique. The raw token is never stored. |
| expires_at | timestamptz | no | none | 24 hours after issue. |
| used_at | timestamptz | yes | none | NULL until consumed, then the consumption instant. |
| created_at | timestamptz | no | `now()` | Issue instant. |

`used_at` as a nullable timestamp rather than a boolean records both the fact and the time with one column.

### password_reset_tokens

| Column | Type | Null | Default | Purpose |
| --- | --- | --- | --- | --- |
| id | bigint | no | identity | Primary key. |
| user_id | bigint | no | none | FK to `users.id`. |
| token_hash | text | no | none | SHA-256 of the raw token. Unique. |
| expires_at | timestamptz | no | none | One hour after issue, a twenty-fourth of the verification window. |
| used_at | timestamptz | yes | none | NULL until consumed. Also set in bulk when any reset completes. |
| created_at | timestamptz | no | `now()` | Issue instant. |

Structurally identical to `verification_tokens`, and deliberately a separate table rather than one table with a `kind` column. The model docstring gives the reason: "the two have different lifetimes and different consequences, and conflating them would invite a confirmation link being accepted where a reset token is expected." A `kind` column makes that mistake a missing `WHERE` clause away; two tables make it a typo in a table name, which does not compile past the first test run.

### rate_limit_events

| Column | Type | Null | Default | Purpose |
| --- | --- | --- | --- | --- |
| id | bigint | no | identity | Primary key. |
| key | text | no | none | Namespaced bucket, e.g. `login:a@b.test:10.0.0.1`. |
| created_at | timestamptz | no | `now()` | Event instant, used by both the window count and the prune. |

The only table with no foreign key. A key may name an IP or an address with no account behind it, so there is nothing to reference. It is also the only table that grows from traffic alone, which is why the worker prunes it.

### Constraints

Every `CHECK` is named, so a violation names itself in the error. Three statuses and two cohort ranges come from `api/constants.py`, so the database and the API cannot disagree.

| Name | Definition | What it prevents |
| --- | --- | --- |
| users_role_check | `role IN ('student', 'admin')` | A third role appearing without a migration, which would be invisible to `require_admin`. |
| users_branch_check | `branch IN ('CSE','ECE','ME','CE','EE','IT')` | A misspelt branch that matches no deadline and silently receives nothing. |
| users_admission_year_check | `admission_year BETWEEN 2000 AND 2100` | A nonsense batch year, which would convert to a nonsense study year. |
| users_role_cohort_check | student implies branch and year present; admin implies both NULL | A half-formed row: a student with no cohort would match no fan-out, and an admin with a cohort would receive student mail. |
| deadlines_status_check | `status IN ('active', 'cancelled')` | An unknown status the claim predicate and the send gate would not recognise. |
| deadlines_branch_check | same branch list | A deadline targeted at a branch no student can have. |
| deadlines_target_admission_year_check | `BETWEEN 2000 AND 2100` | A cohort target outside the range any student row can hold. |
| deadlines_version_check | `version >= 1` | Version 0 or negative, which would break the `deadline_version <` supersession comparison. |
| reminders_status_check | `status IN ('pending','claimed','sent','failed','cancelled')` | A state outside the machine, which the claim predicate would silently ignore for ever. |
| reminders_days_before_check | `days_before >= 0` | A negative offset, which would compute a `send_at` after the deadline. |
| reminders_attempts_check | `attempts >= 0` | A negative claim count, which would mean the counter had been written by something other than the increment. |
| reminders_failure_count_check | `failure_count >= 0` | A negative failure count, which would index `RETRY_INTERVALS_MINUTES` from the wrong end. |
| delivery_logs_result_check | `result IN ('sent', 'failed')` | A third result value, which would make the admin failure list and the duplicate query disagree about what success means. |

Two unique constraints carry names of their own: `verification_tokens_token_hash_key` and `password_reset_tokens_token_hash_key`. Both guarantee that one hash identifies at most one token row, so a lookup by hash can use `scalar()` rather than handling a list.

### Indexes

A **partial index** indexes only the rows satisfying a `WHERE` clause. The index is smaller, so it fits in less memory and is cheaper to update, and rows outside the predicate cost nothing to maintain. The catch is that Postgres uses it only when it can prove the query's predicate implies the index's, which is why the application's `WHERE` clauses are written to match these predicates literally.

An **expression index** indexes the result of a function rather than a column. `lower(email)` is stored in the index, so a query written as `WHERE lower(email) = :value` is an index lookup rather than a scan. The same rule applies: the query has to spell the expression the same way the index does.

| Index | Shape | Query it serves | Why that shape |
| --- | --- | --- | --- |
| reminders_identity_key | unique on `(deadline_id, user_id, deadline_version, days_before)` | The `ON CONFLICT` inference in both insert statements. | Unique rather than plain, because `ON CONFLICT (cols)` requires an inference specification matching a unique index. It also states the grain of the table: one student, one deadline, one version, one offset. |
| reminders_due_idx | partial on `(next_attempt_at) WHERE status = 'pending'` | The first branch of the claim predicate. | `pending` is the only status that branch reads, so claimed, sent, failed and cancelled rows are not in the index at all. In a mature system most rows are `sent`, so the index stays proportional to the backlog rather than to the table. |
| reminders_lease_idx | partial on `(claimed_until) WHERE status = 'claimed'` | The second branch of the claim predicate, which finds lapsed leases. | Only claimed rows have a meaningful `claimed_until`, and in normal operation that set is at most `batch_size × replicas`. The index is therefore tiny and the lapsed-lease scan is close to free. |
| users_cohort_idx | partial, composite on `(branch, admission_year) WHERE subscribed AND email_verified AND role = 'student'` | The fan-out's student selection. | The predicate is the fan-out's eligibility clause verbatim, so admins and unverified or unsubscribed students are excluded from the index entirely. The column order matches the query, which filters on branch and year together. |
| users_email_lower_key | unique expression on `lower(email)` | Login, signup existence check, resend, reset request, `seed-admin`. | Case-insensitive uniqueness without the `citext` extension, which a managed Postgres may not permit. Every one of those queries is written `func.lower(User.email) == payload.email` against an already-lower-cased value, so each is an index lookup. |
| deadlines_due_idx | partial on `(due_at) WHERE status = 'active'` | The student and default admin list queries, and the backfill's deadline scan. | Those queries always carry `status = 'active'`, and cancelled deadlines are read only through the explicit admin filter, which is rare enough not to deserve index space. |
| delivery_logs_reminder_idx | composite on `(reminder_id, attempted_at)` | The `LEFT JOIN LATERAL` in the admin reminder list. | Leading with `reminder_id` makes the lateral subquery a direct lookup, and the trailing `attempted_at` means its `ORDER BY attempted_at DESC LIMIT 1` reads the last index entry for that reminder rather than sorting. |
| rate_limit_lookup_idx | composite on `(key, created_at)` | The window count in `_check_and_record` and the prune. | `key` leads because every lookup is for one bucket, and `created_at` follows because the count is a range over it. One index serves both the equality and the range. |
| verification_tokens_user_idx | on `(user_id)` | Finding a user's tokens. | Plain and non-unique: a user may hold several tokens, since a resend issues a fresh one without invalidating the old. |
| password_reset_tokens_user_idx | on `(user_id)` | The bulk `used_at` write when a reset completes. | Same reasoning. That statement updates every outstanding token for one user, so the index turns it into one lookup. |

### The reminder state machine

```text
                         fan_out_deadline / backfill_student
                                       |
                                       v
     +-------------------------->  pending  <--------------------+
     |                               |                           |
     |                               | claim_batch:              | _SCHEDULE_RETRY_SQL:
     |                               | CLAIM_SQL                 | SendFailed and
     |  BACKFILL_SQL                 v                           | failure_count < 3
     |  DO UPDATE ...            claimed  ----------------------+
     |  WHERE status =             |  |  |
     |  'cancelled'                |  |  |
     |                             |  |  +--> lease lapses, re-claimed as
     |                             |  |        'claimed' by CLAIM_SQL branch 2
     |                             |  |        (attempts + 1, status unchanged)
     |                             |  |
     |          _MARK_SENT_SQL     |  |  _MARK_FAILED_SQL
     |          provider accepted  |  |  SendFailed and failure_count = 3
     |                             v  v
     |                          sent    failed
     |                       (terminal) (terminal)
     |
     |   _MARK_CANCELLED_SQL (gate returns CANCEL)
     |   CANCEL_UNSENT_FOR_DEADLINE_SQL
     +-- CANCEL_UNSENT_FOR_USER_SQL      -->  cancelled
         CANCEL_MISMATCHED_FOR_USER_SQL       (revivable only by BACKFILL_SQL)
```

The transitions and the exact code path that performs each one:

1. Nothing to `pending`. `api/fanout.py:FAN_OUT_SQL`, called by `fan_out_deadline` from `create_deadline` and `replace_deadline`; and `BACKFILL_SQL`, called by `backfill_student` from `verify`, `confirm_reset`, `set_subscription` and `update_me`.
2. `pending` to `claimed`. `worker/claim.py:CLAIM_SQL`, first branch, when `next_attempt_at <= now()`. Sets `claimed_until` and increments `attempts`.
3. `claimed` to `claimed`, by a different worker. `CLAIM_SQL`, second branch, when `claimed_until < now()`. The status does not change; the lease and `attempts` do. This is the only self-transition and the whole of crash recovery.
4. `claimed` to `sent`. `worker/send.py:_MARK_SENT_SQL`, after the provider accepted the message. Conditional on `status = 'claimed'`.
5. `claimed` to `pending`. `_SCHEDULE_RETRY_SQL`, on `SendFailed` with `retry_delay` returning a delay. Increments `failure_count` and pushes `next_attempt_at` out by 1, 5 or 30 minutes.
6. `claimed` to `failed`. `_MARK_FAILED_SQL`, on `SendFailed` with `retry_delay` returning `None`, which is the third failure. Terminal.
7. `claimed` to `cancelled`. `_MARK_CANCELLED_SQL`, when `evaluate_gate` returns CANCEL because the deadline moved or was cancelled.
8. `pending` or `claimed` to `cancelled`. `CANCEL_UNSENT_FOR_DEADLINE_SQL` from `cancel_deadline` and `replace_deadline`; `CANCEL_UNSENT_FOR_USER_SQL` from `unsubscribe` and `set_subscription(false)`; `CANCEL_MISMATCHED_FOR_USER_SQL` from `update_me`.
9. `cancelled` to `pending`. `BACKFILL_SQL`'s `ON CONFLICT ... DO UPDATE ... WHERE reminders.status = 'cancelled'`. The only way out of a terminal state, and it exists solely so re-subscribing restores a student's queue.

`sent` and `failed` are terminal with no exceptions. `cancelled` is terminal except for the revival in transition 9, which is why `TERMINAL_REMINDER_STATUSES` lists all three while `CANCELLABLE_REMINDER_STATUSES` lists only `pending` and `claimed`.

### Normalisation, and what is deliberately denormalised

The schema is in third normal form for the parts that matter. A student's cohort lives once in `users`. A deadline's audience lives once in `deadlines`. A reminder holds foreign keys rather than copies of the title, the address or the due date, which is why changing a student's name changes every future email without touching a reminder row.

Four things are denormalised on purpose.

- **`deadline_version` on `reminders`.** The parent's current version is one join away, so storing it is redundant by the usual test. It is stored because it is not the current version, it is the version this row was created for. The send gate compares the two, and that comparison is the entire mechanism for not mailing a date that has moved. This is a point-in-time snapshot rather than a cached copy.
- **`send_at` alongside `next_attempt_at`.** `send_at` is derivable from `due_at` and `days_before`, through the IST rule. It is stored so the claim can order a backlog by original schedule with an index, and so a retried reminder keeps its place in that order.
- **`target_admission_year` on `deadlines` rather than a study year.** Storing the admission year freezes the audience. Storing a study year would make the audience drift every July, which is the bug this conversion exists to avoid.
- **`attempts` and `failure_count` as counters rather than as `count(*)` over `delivery_logs`.** `failure_count` could be derived, but `attempts` could not: a crashed claim writes no log row at all. Deriving one and storing the other would be worse than storing both, and the claim statement needs to increment `attempts` in the same statement that takes the lock.

`delivery_logs` is append-only history rather than a mutable status, which is the normalisation decision with the most consequence: it is what makes a duplicate delivery detectable after the fact, by grouping successful rows per reminder.

### Every significant query

**The claim.** `worker/claim.py:CLAIM_SQL`, walked clause by clause in Section 4. One statement, one round trip, exclusive ownership of a batch under a lease, with `FOR UPDATE SKIP LOCKED` keeping replicas off each other's rows.

**The fan-out.**

```sql
    INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before,
      send_at, next_attempt_at, status, attempts, failure_count)
    SELECT CAST(:deadline_id AS bigint), u.id, CAST(:version AS integer),
           CAST(:days_before AS smallint), CAST(:send_at AS timestamptz),
           CAST(:send_at AS timestamptz), 'pending', 0, 0
      FROM users u
     WHERE u.role = 'student' AND u.subscribed AND u.email_verified
       AND (CAST(:branch AS varchar(8)) IS NULL OR u.branch = CAST(:branch AS varchar(8)))
       AND (CAST(:target_admission_year AS smallint) IS NULL
            OR u.admission_year = CAST(:target_admission_year AS smallint))
    ON CONFLICT (deadline_id, user_id, deadline_version, days_before) DO NOTHING
```

One statement per `days_before` value, so two for the default offsets. The deadline id, version and send time are constants for the whole statement and are passed as parameters; only `u.id` varies per row. `send_at` is written twice, into `send_at` and `next_attempt_at`, because a fresh reminder is eligible at its scheduled time. The `WHERE` clause is the predicate `users_cohort_idx` was built for. `DO NOTHING` makes the statement idempotent, so a re-run after a partial failure inserts only what is missing. The wildcard pattern tests the parameter rather than the column, which is the opposite direction from the backfill and matches where the NULL lives in each case.

**The backfill.** `api/fanout.py:BACKFILL_SQL`, walked clause by clause in Section 4. One student, every matching active future deadline, with the IST send time computed in SQL through a `CROSS JOIN LATERAL` and cancelled rows revived by a conditional `DO UPDATE`.

**The pre-send context read.** `worker/send.py:_CONTEXT_SQL` joins `reminders` to `deadlines` and `users` and returns twelve columns in one row, aliasing the two version and two status columns apart so the gate can take four unambiguous arguments. It runs inside the send transaction, immediately before the provider call, and both joins are inner, so a missing parent yields no row and the outcome is `VANISHED`.

**The four terminal writes in worker/send.py.** All four target one row by primary key and all four carry `AND status = 'claimed'`.

```sql
    UPDATE reminders
       SET status = 'sent', claimed_until = NULL, updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
```

`_MARK_SENT_SQL` records a delivered message. Zero rows affected means a concurrent transaction won the row, and the `delivery_logs` row is still written because the mail really left.

```sql
    UPDATE reminders
       SET status = 'cancelled', claimed_until = NULL, updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
```

`_MARK_CANCELLED_SQL` supersedes a reminder whose deadline moved or was cancelled. No `delivery_logs` row, because nothing was attempted.

```sql
    UPDATE reminders
       SET status = 'pending',
           claimed_until = NULL,
           failure_count = failure_count + 1,
           next_attempt_at = CAST(:next_attempt_at AS timestamptz),
           updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
```

`_SCHEDULE_RETRY_SQL` returns the row to the queue, and is the only terminal write that moves `next_attempt_at`. The increment happens in SQL, so two workers cannot both read 1 and both write 2.

```sql
    UPDATE reminders
       SET status = 'failed',
           claimed_until = NULL,
           failure_count = failure_count + 1,
           updated_at = now()
     WHERE id = CAST(:reminder_id AS bigint)
       AND status = 'claimed'
```

`_MARK_FAILED_SQL` ends the row after the third failure. `next_attempt_at` is left where it is as a record of when the last attempt was due.

Every one of the four clears `claimed_until`, so no terminal or queued row carries a stale lease.

**The three cancellation statements in api/fanout.py.**

```sql
    UPDATE reminders
       SET status = 'cancelled', claimed_until = NULL, updated_at = now()
     WHERE deadline_id = CAST(:deadline_id AS bigint)
       AND status IN ('pending', 'claimed')
       AND (CAST(:below_version AS integer) IS NULL
            OR deadline_version < CAST(:below_version AS integer))
```

`CANCEL_UNSENT_FOR_DEADLINE_SQL` serves two callers with one statement. Passing `below_version` restricts the cancellation to superseded versions, which is what a date change needs. Omitting it cancels every unsent reminder, which is what cancelling the deadline needs. `status IN ('pending', 'claimed')` leaves `sent` and `failed` alone as a delivery record, and cancelling a `claimed` row is safe because the send gate re-reads the status and the terminal writes are conditional.

```sql
    UPDATE reminders
       SET status = 'cancelled', claimed_until = NULL, updated_at = now()
     WHERE user_id = :user_id
       AND status IN ('pending', 'claimed')
```

`CANCEL_UNSENT_FOR_USER_SQL` is what unsubscribe runs. It covers mail already queued for tonight, not just future deadlines, because the worker reads `reminders` and never re-checks `users.subscribed`.

```sql
    UPDATE reminders r
       SET status = 'cancelled', claimed_until = NULL, updated_at = now()
      FROM deadlines d
     WHERE r.deadline_id = d.id
       AND r.user_id = :user_id
       AND r.status IN ('pending', 'claimed')
       AND NOT (
             (d.branch IS NULL OR d.branch = :branch)
         AND (d.target_admission_year IS NULL OR d.target_admission_year = :admission_year)
       )
```

`CANCEL_MISMATCHED_FOR_USER_SQL` runs after a profile change. `UPDATE ... FROM deadlines d` is Postgres's join-in-an-update, letting the predicate read the parent's cohort. The `NOT (...)` wraps the positive match rule rather than restating it negatively, which is what keeps it exactly the complement of the backfill's cohort clause. Written out by hand as `d.branch IS NOT NULL AND d.branch <> :branch OR ...` it would be easy to get wrong, and NULL handling in a negated comparison is where that sort of rewrite usually breaks. A student keeps reminders that still apply, including every all-branches deadline, and loses only the ones that no longer match.

**The rate-limit count and insert.**

```python
        text(
            "SELECT count(*), min(created_at) FROM rate_limit_events "
            "WHERE key = :key AND created_at > :window_start"
        ),
```

One statement returns both the count and the oldest in-window event, so the decision and the `Retry-After` hint cost one round trip. `created_at >` is strict, which is the sliding window. Both columns are covered by `rate_limit_lookup_idx`. The insert is a single row:

```python
        text("INSERT INTO rate_limit_events (key, created_at) VALUES (:key, :created_at)"),
```

`created_at` is passed explicitly rather than left to the default, so the count and the insert use the same instant, which the tests depend on when they inject a fixed `now`. The prune is `DELETE FROM rate_limit_events WHERE created_at < :cutoff`, which is a range scan over the same index.

**The deadline list built with SQLAlchemy select().**

```python
    statement = select(Deadline)

    if user.role == "student":
        statement = statement.where(
            Deadline.status == "active",
            Deadline.due_at > at,
            (Deadline.branch.is_(None)) | (Deadline.branch == user.branch),
            (Deadline.target_admission_year.is_(None))
            | (Deadline.target_admission_year == user.admission_year),
        )
```

This is the one list query built with the ORM rather than `text()`, because the filters compose. Each `.where()` returns a new statement, so the branches build up a predicate without string concatenation and without a `WHERE 1=1` placeholder.

`.is_(None)` rather than `== None` is required: `== None` produces `= NULL` in some contexts, which is never true, while `.is_(None)` produces `IS NULL`. The `|` operator is SQLAlchemy's `OR`, and the parentheses around each operand are mandatory because Python's `|` binds tighter than `==`.

The student branch always carries `status = 'active'` and a `due_at` range, which is exactly `deadlines_due_idx`. The NULL-or-match pairs implement "NULL means all" from the row's side, so a student sees deadlines targeted at everyone and at their own cohort.

The admin branch applies whichever filters were supplied and then adds a default when none were:

```python
        if deadline_status is None and date_from is None and date_to is None:
            statement = statement.where(Deadline.status == "active", Deadline.due_at > at)
```

Without that, an unfiltered admin request would return the 200 oldest deadlines including cancelled ones, which is not the useful case. Both branches end with `.order_by(Deadline.due_at.asc()).limit(LIST_LIMIT)`, and the docstring states the trade: there is no pagination in version 1, "and an unbounded payload is worse than a truncated one."

### Transaction handling

**One session per request.** `api/deps.py:get_session` opens a session, yields it to the handler, commits if the handler returns and rolls back if it raises. Every ORM change and every raw statement a handler runs shares that transaction, which is what makes a deadline and its reminders atomic, and a cohort change and its queue repair atomic.

**One transaction per reminder in the worker.** `worker/loop.py:claim_and_process_once` uses one session to claim and commit, then a fresh session per reminder. The claim commits immediately so the locks are released and the `claimed` status becomes visible. Each reminder then succeeds or fails on its own, so one bad row cannot roll back the delivery log of nine good ones, and no transaction is held open across more than one provider call.

**The rate limiter's deliberate separate transaction.** `api/ratelimit.py:enforce` takes a factory, opens its own session and commits it, because a counter that rolls back with the failed request it is counting does not count anything. This is the single place in the system where a write must survive the rollback of the request that caused it, and it is the reason `get_session_factory` exists alongside `get_session`.

**Where flush is used versus commit.** `autoflush=False` on the session factory means every flush is explicit, and each one is there for a reason that is visible in the source.

- `students.py:create_student` flushes after `session.add(user)` so `user.id` is populated for the verification token row.
- `verification.py:issue_and_send` flushes after adding the token so the row exists before the email goes out.
- `verification.py:verify` and `password_reset.py:confirm_reset` flush after setting `used_at` and `email_verified`, because `backfill_student` is raw SQL in the same transaction and raw SQL does not see pending ORM changes.
- `deadlines.py:create_deadline` flushes to get `deadline.id` for the fan-out, and `replace_deadline` flushes the version bump before the cancel and fan-out read it.
- `subscription.py` and `students.py:update_me` flush the user change before the cancel and backfill statements.

Nothing in a router calls `commit`. The dependency owns that, which is what keeps the atomicity guarantee in one place rather than spread across eleven handlers. `session.refresh(deadline)` in the deadlines router is the mirror image: after raw SQL has run in the transaction, it re-reads the row so the response carries server-generated values rather than the ORM's stale copy.

### Scaling the data layer

The bottleneck order, in the sequence it would actually be hit.

1. **Mail provider throughput.** Brevo's free tier is the first wall, long before Postgres notices anything. A fan-out for 2,000 students produces 4,000 reminders and the provider is the thing that cannot absorb them in a minute. The fix is a paid tier or a provider with a batch endpoint, and the mailer interface already isolates the change to one module.
2. **Worker concurrency.** The next limit is sends per second, and it is already addressed by replica count. `SKIP LOCKED` means adding replicas needs no coordination, and `claim_batch_size` trades round trips against the window in which one worker holds unsent rows. Past that, sends are I/O-bound on the provider, so the next step is concurrency within a worker rather than more workers.
3. **The `reminders` table growing without bound.** Every send leaves a `sent` row for ever. The partial indexes keep the queue hot path independent of that growth, so reads stay fast, but the table and its unique index do not. The fix is partitioning by `send_at` month, or archiving rows older than a year to a history table. Nothing in the application reads a `sent` reminder except the admin list.
4. **`delivery_logs` growing faster than `reminders`.** It gains a row per attempt, so a failing provider multiplies it. Same fix, and it is a better candidate for archiving because nothing joins to it except the lateral subquery in one admin view.
5. **Connection count.** Each API worker and each worker replica holds its own pool, and the rate limiter adds a second connection per limited request. Postgres defaults to 100 connections, and this is the limit that arrives without warning when replicas are scaled. PgBouncer in transaction mode is the standard answer, and the code is compatible with it because nothing relies on session-level state.
6. **The claim statement itself.** Last, because it is a single indexed statement against a partial index of the backlog. If it ever became the limit, the answer is sharding the queue by a hash of `id` with each worker claiming its own residue, which trades the current zero-coordination property for throughput.

Two things do not need changing at any plausible scale for a single campus. The fan-out is set-based, so a deadline for every student is one statement per offset rather than N inserts. The rate-limit table is pruned by an existing loop, so it is bounded by the retention window rather than by total traffic.

The honest summary is that this data layer is sized for one college. A single Postgres instance with these indexes will serve tens of thousands of students and millions of reminder rows. The first thing to break will be the email provider, not the database, and the design puts the replaceable part behind one interface for exactly that reason.

## 6. Build, run, test and deploy

### 6.1 From a clean machine to a running stack

Prerequisites, with the versions the repository actually pins:

- **Docker** with the Compose v2 plugin. `docker compose version` must work; `docker-compose` the standalone binary is not used anywhere.
- **Python 3.12**, pinned by `.python-version` holding `3.12` and by `requires-python = "==3.12.*"` in `pyproject.toml`. `tests/test_dependency_policy.py::test_python_is_pinned_to_3_12` asserts it.
- **uv 0.14.0**, the package manager. The version is pinned in `infra/Dockerfile.api` as `ghcr.io/astral-sh/uv:0.14.0` and in every CI job, so the resolver cannot drift between a developer's machine, CI and the image.
- **Node 22** for the frontend. `infra/Dockerfile.web` builds from `node:22-slim` and CI sets `NODE_VERSION: "22"`. Docker alone runs the stack; uv and Node are for tests and for developing outside containers.

The sequence:

```bash
git clone <your-repository-url> campus-deadline-reminder
cd campus-deadline-reminder

uv sync --all-groups          # backend, including the dev group
cd web && npm ci && cd ..     # frontend, exactly what package-lock.json pins

cp .env.example .env          # then fill it in, see below
docker compose -f infra/docker-compose.yml up -d --build
```

`uv sync` reads `pyproject.toml` and `uv.lock` and builds `.venv`. `--all-groups` adds the dev group, which is `hypothesis`, `mypy`, `pytest`, `pytest-asyncio` and `ruff`. In the image the equivalent step is `uv sync --frozen --no-dev`, where `--frozen` fails if the lock file disagrees with the manifest.

`npm ci` installs exactly what `web/package-lock.json` pins and fails if the lock file and `package.json` disagree. `npm install` is the wrong command here: it is allowed to update the lock file, which is how a build starts differing from CI.

**What must be filled in `.env`.** Every value in `.env.example` is empty on purpose, so no credential is ever committed. For local development exactly one value is required:

- `POSTGRES_PASSWORD`. The DSN is assembled from it by `api/config.py:_assemble_database_url`, so there is no connection string to keep in sync.

The two secrets are required before anything starts, including locally, because `validate_runtime_config` refuses to boot without them:

- `JWT_SECRET`, generated with `python -c "import secrets;print(secrets.token_urlsafe(48))"`.
- `UNSUBSCRIBE_SECRET`, generated the same way. Rotating it later invalidates every unsubscribe link ever mailed, so treat it as permanent.

For plain-HTTP local use set `COOKIE_SECURE=false`, since a `Secure` cookie is not sent over HTTP. For production additionally set `ENVIRONMENT=production`, `MAILER_BACKEND=brevo`, `BREVO_API_KEY`, `MAIL_FROM_EMAIL` as a verified Brevo sender, an HTTPS `APP_BASE_URL`, `SITE_DOMAIN` and `ACME_EMAIL`. `infra/deploy.sh` refuses to deploy if any of those is blank.

**Migrations.** They are not run by the application. `api/models.py` never calls `metadata.create_all`, and `tests/test_deployment.py::test_migrations_never_run_from_application_startup` asserts it. The `migrate` service runs `alembic upgrade head` and exits, and `api` and `worker` both wait on `migrate: condition: service_completed_successfully`. Running `docker compose up -d` is therefore enough; migrations have already landed by the time the API accepts a request. By hand it is `make prod-migrate`, or outside Docker:

```bash
docker compose -f infra/docker-compose.yml up -d postgres
export POSTGRES_PASSWORD=campus POSTGRES_HOST=localhost
uv run alembic upgrade head
```

`alembic.ini` deliberately carries no `sqlalchemy.url`. `migrations/env.py` builds the DSN through `Settings()`, so the migration step and the running application cannot disagree about which database they mean.

**Seeding the admin.** There is no endpoint that creates an administrator, so nobody can register themselves as one. The account exists only through the CLI:

```bash
docker compose -f infra/docker-compose.yml run --rm api python -m api.cli seed-admin
```

or `make seed-admin` on the VM. It reads `ADMIN_EMAIL`, `ADMIN_PASSWORD` and `ADMIN_NAME`, normalises the address, hashes the password at `BCRYPT_COST`, and inserts a row with `role = 'admin'`, `subscribed = False` and `email_verified = True`. Re-running it is safe: it prints "No action taken" if an account already exists for that address. The app is then on `http://localhost:8080`.

### 6.2 Environment variables

Every variable declared in `.env.example`, in the order the file declares them. `tests/test_env_example.py::test_every_setting_appears_in_env_example` asserts the file is complete against `api/config.py`, and `test_every_value_in_env_example_is_empty` asserts no value is ever committed.

| Variable | Purpose | Default | Secret |
| --- | --- | --- | --- |
| `POSTGRES_USER` | Database role. One component of the assembled DSN. | `campus` | No |
| `POSTGRES_PASSWORD` | The only database secret. Percent-encoded into the DSN. | none, required | **Yes** |
| `POSTGRES_DB` | Database name. | `campus` | No |
| `POSTGRES_HOST` | Database hostname. The compose service name inside the network. | `postgres` | No |
| `POSTGRES_PORT` | Database port. | `5432` | No |
| `DATABASE_URL` | Full DSN override, for pointing at a database this stack does not manage. Setting it ignores the five components above. | assembled, empty | **Yes** when set |
| `JWT_SECRET` | HS256 signing key for the session cookie JWT. | none, required | **Yes** |
| `UNSUBSCRIBE_SECRET` | HMAC-SHA256 key for unsubscribe tokens. Rotating it breaks every link ever mailed. | none, required | **Yes** |
| `SESSION_TTL_SECONDS` | Session lifetime. Drives both the JWT `exp` and the cookie `Max-Age`. | `604800` (7 days) | No |
| `BCRYPT_COST` | bcrypt cost factor, bounded 4 to 16. Tests use 4. | `12` | No |
| `COOKIE_SECURE` | Controls the `Secure` cookie flag. False only for plain-HTTP local work. | `true` | No |
| `ALLOWED_EMAIL_DOMAINS` | Comma-separated signup allowlist. Empty accepts any valid address. | empty | No |
| `CLAIM_BATCH_SIZE` | Reminders claimed per statement. | `10` | No |
| `POLL_INTERVAL_SECONDS` | Wait between empty polls. | `5.0` | No |
| `LEASE_SECONDS` | Claim lifetime. Must be at least 3 x `MAILER_TIMEOUT_SECONDS`. | `300` | No |
| `MAILER_TIMEOUT_SECONDS` | Per-send HTTP timeout against the provider. | `10.0` | No |
| `MAILER_BACKEND` | `brevo` or `fake`. Production refuses `fake`. | `fake` | No |
| `BREVO_API_KEY` | Brevo transactional API key. Required when the backend is `brevo`. | empty | **Yes** |
| `MAIL_FROM_EMAIL` | Sender address. Must be a verified Brevo sender. | empty | No |
| `MAIL_FROM_NAME` | Sender display name. | `Campus Deadlines` | No |
| `FAKE_MAILER_FAILURE_RATE` | Failure probability 0.0 to 1.0 for the fake mailer. | `0.0` | No |
| `FAKE_MAILER_DELAY_SECONDS` | Artificial per-send delay. Used only by the crash-recovery and lease-safety tests. | `0.0` | No |
| `APP_BASE_URL` | Public origin used to build verification and unsubscribe links in emails. | `http://localhost:8080` | No |
| `ENVIRONMENT` | `development` or `production`. Production tightens the startup checks. | `development` | No |
| `SITE_DOMAIN` | Domain Caddy obtains a certificate for. Production only. | none | No |
| `ACME_EMAIL` | Address Let's Encrypt sends expiry warnings to. Production only. | none | No |
| `ADMIN_EMAIL` | Admin address. Read only by `seed-admin`. | none | No |
| `ADMIN_PASSWORD` | Admin password. Read only by `seed-admin`. | none | **Yes** |
| `ADMIN_NAME` | Admin display name. Read only by `seed-admin`. | `Administrator` | No |

One detail in that table is worth defending. An empty value means "use the documented default", not "fail to parse". `api/config.py` lists the affected fields in `_BLANK_DEFAULTS` and a `mode="before"` validator substitutes the field default for a blank string. That exists because `ENVIRONMENT` was once added as a `Literal["development", "production"]` with a correct default but without being in that list, so `ENVIRONMENT=` reached the validator as `""` and every Python service exited at startup with a `ValidationError`. `POSTGRES_PASSWORD` is excluded on purpose: blank there is a meaningful state the DSN assembly checks for.

### 6.3 The build

Three Dockerfiles, each with a job.

**`infra/Dockerfile.api`** builds one image for both Python entry points. The API and the worker are the same code with a different `command`, so building them twice would be two chances to be out of step.

```dockerfile
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-install-project --no-dev
COPY alembic.ini ./
COPY migrations ./migrations
COPY api ./api
COPY worker ./worker
COPY scripts ./scripts
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:${PATH}"
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser
EXPOSE 8000
```

The manifests are copied before the source, so the dependency layer is cached and only re-resolves when `pyproject.toml` or `uv.lock` change. `--frozen` makes a manifest edited without re-locking fail the build. The virtualenv goes on `PATH` so entry points run directly; `uv run` would re-sync at container start and pull the dev group back in, turning a 200 MB image into a slower and larger one. The image drops to UID 10001 before running, because nothing in it needs root.

**`infra/Dockerfile.web`** is a two-stage build. Stage one is `node:22-slim`: copy `web/package.json` and `web/package-lock.json`, run `npm ci`, copy the rest of `web/`, run `npm run build`, which is `tsc --noEmit && vite build` and so fails on a type error rather than shipping one. Stage two is `nginx:1.27-alpine`: copy `infra/nginx.conf` to `/etc/nginx/conf.d/default.conf` and the built `dist` from stage one to `/usr/share/nginx/html`. Node, the TypeScript compiler and `node_modules` do not exist in the runtime image. What ships is static files and nginx.

Its `HEALTHCHECK` carries two deliberate details:

```dockerfile
HEALTHCHECK --interval=10s --timeout=3s --retries=5 --start-period=10s \
    CMD wget --quiet --tries=1 --spider --max-redirect=0 http://127.0.0.1:80/ || exit 1
```

`127.0.0.1` rather than `localhost`, because in that image `localhost` resolves to `::1` first while nginx binds `0.0.0.0:80` only, so the probe got connection refused against the IPv6 loopback while the server was healthy. `--max-redirect=0` because a probe must grade the server it is pointed at, not a redirect chain. nginx serves `/` directly today, so the flag changes nothing now; it means that if `/` is ever put behind a redirect, the probe fails loudly.

**`infra/Dockerfile.caddy`** exists for one reason: GNU wget.

```dockerfile
FROM caddy:2.8-alpine
RUN apk add --no-cache wget \
    && wget --version | head -1 \
    && wget --max-redirect=0 --help > /dev/null
```

The stock `caddy:2.8-alpine` ships BusyBox wget, which has no `--max-redirect` option at all. Given one, it exits 1 with "unrecognized option". A Docker healthcheck reads exit 1 as unhealthy, so the probe would fail for a reason that has nothing to do with Caddy. GNU wget is 428 KiB and makes `--max-redirect=0` mean what it says. The package is deliberately unpinned, because Alpine drops superseded versions from its index and `wget=1.24.5-r0` would become a broken build on some random future day. The capability check in the same `RUN` is the guarantee that matters, and it fails the build rather than the deploy. `infra/Dockerfile.web` installs GNU wget for the same reason, and `tests/test_healthchecks.py` asserts both.

That arrangement comes from a real incident. The Caddy healthcheck used to probe `http://127.0.0.1:80/`, which Caddy answers with its HTTP-to-HTTPS redirect. wget followed the 308 to the public domain, that handshake carried no usable SNI, and the probe died with a TLS alert while the site served correctly. `FailingStreak` reached 300 against a healthy container.

### 6.4 Compose topology

Two files. `infra/docker-compose.yml` is the complete local stack. `infra/docker-compose.prod.yml` layers Caddy, production settings and PostgreSQL tuning on top without editing the base, so local development and the tested nginx configuration stay exactly as they are. Both declare `name: campus-deadline-reminder`.

Base file services: `postgres`, `migrate`, `api`, `worker` and `web`. The production overlay adds `caddy` and overrides the rest.

**One image tag across three services.** `api`, `worker` and `migrate` all declare `image: campus-deadline-reminder-app` with the same build context and the same `infra/Dockerfile.api`. They are the same code. Separate per-service tags let one go stale while the others were rebuilt, and that is exactly how migration `0002_password_reset_tokens.py` went missing once: the `migrate` container ran an older image that did not contain the revision, so `alembic upgrade head` could not locate revision `0002` while the API image had it. One tag makes that unrepresentable, and `tests/test_deployment.py::test_the_python_services_share_one_image_tag` asserts it.

**Build contexts are `.`, not `..`.** Every build block reads:

```yaml
build:
  context: .
  dockerfile: infra/Dockerfile.api
```

That is relative to the **project directory**, which every invocation sets to the repository root with `--project-directory`. `context: ..` pointed one level above the repository and the build could not find `infra/Dockerfile.api`. The same rule bit the Caddyfile mount: `./Caddyfile` resolved to the repository root where no such file exists, and Docker creates a missing bind-mount source as an empty directory, so the error complained about directories rather than saying the file was not there. The mount is `./infra/Caddyfile:/etc/caddy/Caddyfile:ro`, and `tests/test_compose_paths.py` resolves every relative path in both compose files on disk, because `docker compose config` resolves interpolation and not the filesystem.

**Ordering through `depends_on` conditions.** `migrate` waits for `postgres: condition: service_healthy`. `api` and `worker` wait for both `postgres: condition: service_healthy` and `migrate: condition: service_completed_successfully`. The first condition means the healthcheck passed, not merely that the container started. The second means the container exited with code zero. Together they give a cold start the only safe order: database up, schema current, then application. `migrate` carries `restart: "no"` so a completed container is not restarted into a loop.

**Healthchecks.** Three services declare one. `postgres` runs `pg_isready -U ${POSTGRES_USER:-campus} -d ${POSTGRES_DB:-campus}` every 3s, 3s timeout, 20 retries. `web` and `caddy` run the GNU wget probes described above. The CI `prod-stack` job reads which services declare a healthcheck from the running containers and fails if the set is not exactly `caddy postgres web`, so deleting a healthcheck shrinks the set and fails the build instead of quietly leaving a service unwatched.

**Loopback-only port publishing.** `postgres` publishes `127.0.0.1:5432:5432`. `web` publishes `127.0.0.1:8080:80`. `api` declares `expose: ["8000"]`, which publishes nothing at all and only documents the port inside the network. In production `caddy` is the only service with `ports: ["80:80", "443:443"]`. On a public VM the database must not be reachable from outside the host, and the API must be reachable only through nginx. Four tests in `tests/test_deployment.py` assert each half of that: `test_the_database_port_is_bound_to_loopback`, `test_the_web_port_is_bound_to_loopback`, `test_the_api_port_is_never_published` and `test_only_caddy_publishes_public_ports`. Smoke-test check 3 verifies it from outside with `nc -zv $SITE_DOMAIN 5432`.

**Memory limits.** The production overlay caps every service: postgres 280M, api 200M with `cpus: "1.0"`, worker 144M with `cpus: "0.5"`, web 64M, caddy 64M. The total is 752M against 1 GiB, and the gap is deliberate: the kernel, `sshd` and `dockerd` need headroom, and an OOM-killed `sshd` is an unreachable VM. `test_the_memory_limits_fit_in_one_gibibyte` asserts the sum stays under 800M, and `test_every_production_service_has_a_memory_limit` asserts none is missing.

The overlay also tunes PostgreSQL for the box rather than for a dedicated database server: `shared_buffers=128MB` at 12.5% of RAM instead of the usual 25%, `effective_cache_size=256MB`, `work_mem=4MB`, `maintenance_work_mem=32MB`, `max_connections=20`, `random_page_cost=1.1`, `checkpoint_completion_target=0.9`, `wal_compression=on` and `log_min_duration_statement=1000`.

**Worker replicas.** The base file declares `deploy: replicas: 3` for local work and load tests. The production overlay sets `replicas: 1`. Three is the tested figure, not the deployed one. A few hundred reminders a day needs one worker, and a single replica makes the logs readable and the lease behaviour easy to reason about. `test_production_runs_a_single_worker_replica` keeps the two from being confused.

### 6.5 Makefile targets and the deploy script

The `Makefile` builds three command prefixes once and reuses them:

```bash
ROOT  := $(shell pwd)
BASE  := docker compose --project-directory $(ROOT) --env-file $(ROOT)/.env
DEV   := $(BASE) -f $(ROOT)/infra/docker-compose.yml
PROD  := $(DEV) -f $(ROOT)/infra/docker-compose.prod.yml
```

`--project-directory` and `--env-file` are on every invocation, in the Makefile, in `infra/deploy.sh` and in `infra/backup.sh`, and they are load-bearing twice over.

Compose sets its project directory to the parent of the **first** `-f` file. With `-f infra/docker-compose.yml` that is `infra/`, so Compose looks for `infra/.env` when resolving `${VAR}` interpolation and reports `required variable SITE_DOMAIN is missing a value` even though `.env` sits in the repository root. `env_file:` entries resolve relative to the compose file and work either way, which is why local development never hit this and the first real deploy did. Second, with the project directory pinned to the root, the `context: .` build contexts and the `./infra/Caddyfile` mount resolve from the root as intended.

`tests/test_deployment.py::test_every_compose_invocation_sets_the_project_directory` asserts the flags are present in all three files, and a CI step checks that the invocation **without** them still fails, so dropping them later would be a deliberate decision.

The targets:

| Target | What it does |
| --- | --- |
| `make help` | Prints the self-documenting target list. |
| `make up` | `up -d --build` on the base file. The local stack. |
| `make down` | `down` on the base file, keeping `postgres_data`. |
| `make test` | `ruff check .`, `mypy`, `pytest` against `campus_test`, then `cd web && npm test`. |
| `make loadtest` | `scripts.loadtest --reminders 1000 --workers 3` against the test database. |
| `make arm64-check` | `scripts.check_arm64_wheels`, verifying every pinned runtime dependency resolves to an `aarch64-manylinux_2_28` wheel. |
| `make deploy` | Runs `./infra/deploy.sh`. The only supported update path. |
| `make prod-ps` | Container status for the merged production configuration. |
| `make prod-logs SERVICE=worker` | Follows production logs for one service. |
| `make prod-migrate` | `rm -sf migrate` then `up --exit-code-from migrate migrate`. |
| `make seed-admin` | `run --rm api python -m api.cli seed-admin`. |
| `make backup` | Runs `./infra/backup.sh`. |
| `make restore DUMP=...` | Stops api and worker, replays a gzipped dump, starts them again. Pauses 5 seconds first. |
| `make prod-config` | `config --quiet` on the merged production configuration. |

**`infra/deploy.sh`, step by step.** It runs with `set -euo pipefail` and `cd`s to the repository root computed from its own path, so it behaves the same whether invoked as `./infra/deploy.sh` or through `make deploy`.

1. Refuse to run if `.env` is missing, naming `.env.example` as the fix.
2. **Credential preflight.** For each of `POSTGRES_PASSWORD`, `JWT_SECRET`, `UNSUBSCRIBE_SECRET`, `BREVO_API_KEY`, `MAIL_FROM_EMAIL`, `APP_BASE_URL`, `SITE_DOMAIN` and `ACME_EMAIL`, read the value out of `.env` and collect the blanks. If any are blank, print all of them at once and exit 1 before touching anything. `DATABASE_URL` is absent from that list on purpose: it is assembled from the components, and requiring it here would reintroduce the second source of truth the assembly exists to remove.
3. `git pull --ff-only`. Fast-forward only, so a deploy never creates a merge commit on the VM.
4. `build`, reported as "Building images for $(uname -m)". Images are built natively on the box, which is why rollback is a `git checkout` away.
5. `up -d postgres`, then poll `pg_isready` up to 40 times at 2-second intervals. Compose's own healthcheck already gates the dependents; this loop exists so a database failure is reported by this script rather than as a confusing dependency error further down.
6. **Database credential check.** One `psql -c 'SELECT 1'` with `PGPASSWORD` set from `.env`, before migrations. On failure it prints a four-line diagnosis instead of a ninety-line SQLAlchemy traceback, because the cause is almost always the same: Postgres reads `POSTGRES_PASSWORD` only when it initialises an empty data directory, so on every later start the password stored in the volume wins and changing `.env` has no effect. The script prints both ways out, the `ALTER USER` that keeps the data and the `down -v` that discards it, with the destructive one clearly labelled.
7. `rm -sf migrate`, then `up --exit-code-from migrate migrate`. The container is recreated every deploy, because a completed container from a previous run makes Compose treat `service_completed_successfully` as unmet, and a stale image is how migration `0002` once went missing.
8. `up -d --remove-orphans`, then `ps`.
9. Poll `https://$SITE_DOMAIN/api/health` thirty times at 3-second intervals. Success exits 0. Failure prints a warning naming certificate issuance as the usual first-deploy cause and the exact `logs caddy --tail 50` command, then exits 1.

`test_the_deploy_script_runs_pull_build_migrate_restart_in_order` asserts the order, and `test_the_deploy_script_checks_credentials_before_migrating` asserts that the preflight precedes the migration step. The order matters because migrations must land before the new API and worker start, and the worker must not run old code against a new schema.

### 6.6 Tests

The suite is **331 backend test functions across 33 files**, **55 frontend tests**, and **20 Hypothesis-checked correctness properties**. It is organised in layers, and each layer answers a different question.

**Unit tests** cover the pure helpers with concrete cases: `api/timeutil.py`, `api/security.py`, `api/validators.py`, `api/constants.py` and the gate and retry functions in `worker/send.py`. They are fast, need no database, and pin the examples that matter, including the ones Hypothesis found.

**Property tests** cover the universally-quantified behaviour. **A property test states a rule that must hold for every input, and the framework generates inputs trying to break it.** Hypothesis also shrinks a failure to the smallest input that still fails, which is what makes the output readable. The twenty properties live in `tests/test_property_01_*.py` through `tests/test_property_20_*.py`:

1. Study-year and admission-year conversion round trips.
2. `send_at` is 09:00 IST on the right IST calendar day, and the SQL expression agrees with the Python one.
3. UTC storage and IST presentation round trip through Postgres, the API and a rendered email.
4. No reminder is ever created with a send time in the past.
5. Cohort matching equals a reference Python predicate, across all four wildcard combinations.
6. Fan-out is idempotent.
7. Claim selection equals its reference predicate, respecting the `send_at` order and the batch bound.
8. The pre-send gate is total over its inputs and conservative.
9. No stale-version reminder is ever sent, across interleavings of edits, cancellations and worker cycles.
10. Retries land at 1, 5 and 30 minutes, the third failure is terminal, and nothing reopens it.
11. `attempts` counts claims including reclaims, `failure_count` counts failed sends only, and `delivery_logs` gets one row per attempt.
12. Cancellation maps exactly the unsent statuses.
13. Unsubscribe tokens round trip, resist tampering, and never expire.
14. Unverified students receive only verification mail.
15. List endpoints are ordered and bounded.
16. Every route is `/api`-prefixed, and admin-only routes reject a student session with 403 and no state change.
17. Worker startup succeeds exactly when `LEASE_SECONDS >= 3 x MAILER_TIMEOUT_SECONDS`, and one variable drives both session lifetimes.
18. Password bounds are measured in characters for the minimum and UTF-8 bytes for the maximum.
19. Rate-limit windows count correctly and expire correctly.
20. Reset tokens are hashed, bounded to one hour, and single-use.

The Hypothesis profile is registered in `tests/conftest.py`: `max_examples=200` with no per-example deadline, because database-backed properties round-trip to Postgres and blow the default 200 ms budget. `HYPOTHESIS_PROFILE=fast` drops to 25 examples for iteration.

Two real bugs came out of this layer, both fixed with regression tests. Re-subscribing could not restore reminders, because `ON CONFLICT DO NOTHING` matched the cancelled rows the unsubscribe had left behind. The backfill filtered deadlines by cohort but never re-checked the student's own eligibility, so an unverified address could acquire queued reminders.

**Integration tests** run against a real PostgreSQL 16 instance through the session-scoped engine in `tests/conftest.py` and `TEST_DATABASE_URL`. They cover the API surface end to end through `httpx.AsyncClient` over an ASGI transport, the fan-out and backfill SQL, the cancellation statements, the rate limiter, and the migrated schema.

**Concurrency and crash recovery** live in `tests/test_worker_concurrency.py`, marked `slow`, and are the suite's headline claims:

- `test_three_replicas_deliver_one_thousand_reminders_without_duplicates` seeds 1,000 due reminders with one statement, runs three replicas each with its own session factory, and asserts exactly 1,000 outcomes, all `SENT`, with no reminder carrying more than one successful `delivery_logs` row.
- `test_two_replicas_never_claim_the_same_row` asserts the `SKIP LOCKED` guarantee directly.
- `test_a_killed_worker_releases_its_reminder_after_the_lease_lapses` spawns a real worker process and `SIGKILL`s it, then asserts the survivors reclaim its rows once the lease expires.
- `test_a_slow_send_inside_the_lease_is_not_reclaimed` uses `FAKE_MAILER_DELAY_SECONDS` to hold a send open and asserts nobody steals a live claim.
- `test_an_unsubscribe_committed_mid_send_wins_the_row` asserts the conditional terminal write.
- `test_a_failing_send_does_not_lose_the_reminder` asserts the retry path keeps the row.

The spawned worker carries `WORKER_EXIT_AFTER_SECONDS` from `worker/loop.py`, a safety valve unset in normal operation, so an interrupted test cannot leave a child polling the test database forever.

**Frontend tests** are Vitest with Testing Library in a jsdom environment, configured in the `test` block of `web/vite.config.ts`. They cover the route components, the route guards in `components/Guards.tsx`, the `PasswordField` reveal toggle, and the datetime helpers in `lib/datetime.ts`. They assert rendered behaviour, not implementation: what a user sees after a failed submit, whether a guard redirects, whether a reveal toggle submits the form by accident.

**Meta-tests police the repository itself.** These are the unusual layer and the one worth explaining in an interview, because each exists because something broke:

- `tests/test_dependency_policy.py` pins the dependency sets to exactly the approved lists, requires every version to be an exact pin, requires both lock files to be committed, forbids the named forbidden packages, asserts Python is 3.12 and React is on the 18 line, asserts the test database is Postgres and that SQLite is never referenced, and greps every committed file for anything that looks like a real credential.
- `tests/test_compose_paths.py` resolves every relative path in both compose files on disk: build contexts, Dockerfiles, `env_file` entries and bind-mount sources. It asserts the Caddyfile mount points at `infra/`, that no path escapes the repository, and that `backups/` is committed while dumps are ignored.
- `tests/test_healthchecks.py` parses the healthchecks out of both compose files **and** the `HEALTHCHECK` lines in the Dockerfiles, so the rule cannot be dodged by moving a probe from one to the other. Every HTTP probe must use the `127.0.0.1` literal, must refuse redirects, and must not reach a resolvable hostname. It also asserts the Caddy probe targets `/healthz`, that the route exists in the Caddyfile, that the HTTPS redirect uses 308 rather than 301 so a POST keeps its method and body, and that the probe has a start period.
- `tests/test_env_example.py` asserts `.env.example` is a usable configuration on its own: `Settings` constructs from it with no overrides, the resulting configuration is not production, every setting tolerates an empty string, every setting appears in the file, every value in the file is empty, and no `.env` is tracked by git.
- `tests/test_schema.py` reads `information_schema` and `pg_indexes` rather than trusting the ORM, so a migration that diverges from `api/models.py` fails here. It asserts every timestamp column is `timestamptz`, every primary key is a bigint identity, no UUID columns exist, the append-only tables have `created_at` and no `updated_at`, the partial indexes exist with their predicates, the CHECK constraints reject invalid values, email uniqueness is case-insensitive, and the migrated schema matches the ORM metadata.
- `tests/test_readme.py` asserts the required README sections exist, that the at-least-once caveat and the exact phrase "duplicates exactly one email" are present, that the unsubscribe-secret rotation warning and the absence of session revocation are documented, that every setting is documented, and that the measured numbers are filled in. A weak check by nature, and it stops operational facts from quietly disappearing from the document somebody reads before deploying.
- `tests/test_single_origin.py` asserts the CORS absence described in Section 2.5, plus the nginx proxy, the SPA fallback, the `index.html` no-cache rule, the forwarded client IP, and that Vite proxies `/api` in development.
- `tests/test_deployment.py` is the largest meta-test file: loopback-only publishing, Caddy's headers and health route, the shared image tag, the project-directory flags, the build contexts, the deploy script's order and preflight, the load harness refusing production, the single production worker replica, the Postgres tuning, every memory limit and their sum, the production configuration guards, and that every base image has ARM64 support.

**SQLite is never substituted.** `FOR UPDATE SKIP LOCKED` does not exist in SQLite. Without it, the claim query would need a different implementation for tests, and every concurrency assertion would be vacuous: a single-writer database cannot demonstrate that two workers do not claim the same row. The whole reliability argument of this project lives in behaviour SQLite cannot express. `tests/conftest.py` says so in its docstring, `tests/test_dependency_policy.py::test_sqlite_is_never_referenced` asserts no reference to it exists anywhere, and `test_the_test_database_is_postgres` asserts the test DSN. The price is that the suite needs a live PostgreSQL, locally and in CI. That price is correct.

### 6.7 Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request, with `concurrency` cancelling a superseded run of the same branch. Six jobs, each proving something different.

- **`backend`** installs uv 0.14.0, syncs with `--frozen --all-groups`, then runs `ruff check`, `ruff format --check`, `mypy`, `alembic upgrade head`, `pytest -q`, and finally the load harness at 1,000 reminders with 3 workers. It proves the backend lints, type-checks under `strict = true`, migrates cleanly, passes every test, and loses or duplicates nothing under concurrency. The harness exits non-zero on any loss or duplicate, so it is a gate and not a report.
- **`frontend`** runs `npm ci`, `npm run typecheck`, `npm test` and `npm run build` in `web/`. It proves the bundle compiles and the components behave.
- **`arm64`** runs `check_arm64_wheels`, then builds `infra/Dockerfile.api` and `infra/Dockerfile.web` for `linux/arm64` under QEMU. It proves the images build on ARM64 without waiting for a deploy to find out. The job comment still describes an Oracle Cloud ARM64 target, which is now the documented alternative rather than the live deployment; the live VM is x86_64 Azure. The job is still worth keeping, and the comment is worth correcting.
- **`compose-config`** generates a fully populated `.env` with `scripts/generate_test_env.py`, resolves both the development and the merged production configuration, greps the rendered output for any surviving `${`, runs `tests/test_compose_paths.py`, and checks that the invocation without `--project-directory` still fails. Two deployment failures were previously invisible here because the old job wrote `.env` from `.env.example`, where every value is empty, so a required variable could not be told apart from a missing one.
- **`stack`** builds and starts the base stack, waits for `http://localhost:8080/api/health` through nginx, and asserts that the bundle and the proxy share one origin with no `Access-Control-*` headers. Its wait loop polls `RestartCount` rather than container state, because these services carry `restart: unless-stopped` and a crash loop oscillates between restarting and running without ever being observed as exited. On failure it dumps the api, worker and migrate logs instead of timing out silently.
- **`prod-stack`** starts the real production overlay with `SITE_DOMAIN=localhost`, so Caddy signs with its internal CA and CI never touches ACME or its rate limits. It waits for every container declaring a healthcheck to report healthy within that container's own configured budget, computed from the inspected spec in nanoseconds. It then asserts `migrate` exited 0, that `/healthz` answers `ok` with no redirect, and that `/` still returns 308. This job exists because the production overlay had never been started by CI, which is how a healthcheck reached `FailingStreak` 300 in production without anything going red. Nothing ever looked.

The **Postgres service container** in the `backend` job is `postgres:16` with `POSTGRES_DB: campus_test`, published on 5432, and a `--health-cmd pg_isready` option set so GitHub Actions waits for it before running steps. The job's `DATABASE_URL` and `TEST_DATABASE_URL` both point at it, `MAILER_BACKEND` is `fake` and `BCRYPT_COST` is 4. Its own comment states the reason: integration tests run against real PostgreSQL, SQLite is never substituted, `FOR UPDATE SKIP LOCKED` does not exist there, and the whole concurrency design would go untested.

### 6.8 Deploying to the VM, backups, and restore

The target is an Azure B2ts_v2, 2 vCPU and 1 GiB of RAM, Ubuntu 22.04 LTS x64, in East Asia, serving `https://campus-deadlines.duckdns.org`. One-time setup: create the VM with SSH key authentication and inbound 22, 80 and 443 in the network security group; add a 2 GB swap file persisted in `/etc/fstab` with `vm.swappiness=10`; install Docker CE with the Compose plugin; point a DuckDNS subdomain at the public IP and confirm it with `dig +short` before any certificate request, because a request against a name that does not resolve burns a Let's Encrypt rate-limit slot. The Azure image ships no blocking host firewall rules, so the NSG is the only layer to open and `ufw` stays disabled.

The swap file is not optional at 1 GiB. Docker builds and `npm ci` both peak above a gibibyte, and an out-of-memory kill during a build is destructive. With swap in place `npm run build` takes about 3 seconds on this VM, which is why images are built on the box and no registry is involved.

Then: clone, `cp .env.example .env`, fill in the production values, `make deploy`, and `make seed-admin` once. Every later update is `make deploy` again. Rollback is `git checkout <previous-commit>` and `make deploy`, because the images are built from the working tree. Migrations do not roll back automatically. Each one has a `downgrade`, but running it is a deliberate act, and the safe order after a bad deploy is to roll the code back first, confirm the old code runs against the new schema, and only downgrade if it does not.

**`infra/backup.sh`** is a nightly `pg_dump`, installed as cron at 03:00:

```bash
0 3 * * * cd /home/ubuntu/campus-deadline-reminder && ./infra/backup.sh >> backups/backup.log 2>&1
```

It uses the same `--project-directory` and `--env-file` flags as the deploy script, reads the user and database out of `.env`, and writes `backups/campus-YYYY-MM-DD-HHMM.sql.gz` through `pg_dump --clean --if-exists | gzip -9`. `--clean --if-exists` is what lets the dump be restored over an existing database. It then deletes the dump if it is zero length, because a zero-length dump is worse than none: it looks like a backup. Finally it prunes dumps older than `RETAIN_DAYS`, which is 14, and prints the count.

The restore path is `make restore DUMP=backups/campus-....sql.gz`. It refuses without the variable, refuses if the file does not exist, prints that this overwrites the live database and sleeps 5 seconds, stops `api` and `worker`, pipes the gunzipped dump into `psql` inside the postgres container, and starts the two services again. Stopping the application first matters: a worker claiming rows during a restore would write into a half-replaced schema.

The limitation is stated rather than glossed. This is local disk only. On a single free-tier VM there is nowhere else to put it, so it protects against a bad migration or a mistaken `DELETE`, not against losing the VM. Copying a dump off the box with `scp` is a manual habit, and the right first upgrade once the data matters.


## 7. Interview preparation

This section is the spoken version of the project. Every answer below is one I can defend by opening a file in this repository. The numbers are the measured ones from the README and nothing else: three workers sent 1,000 reminders in 6.44s at 155/s with 0 lost and 0 duplicated; the same run with one worker `SIGKILL`ed mid-flight still delivered all 1,000 with 0 lost and 0 duplicated, in 28.71s at 35/s; 10,000 reminders took 104.78s at 95/s with 0 lost and 0 duplicated. The repository carries 331 backend test functions across 33 files, 55 frontend tests, 20 correctness properties checked with Hypothesis, and clean `ruff` and `mypy --strict` runs. The API exposes 17 HTTP endpoints over 7 tables and 2 Alembic migrations.

### 7.1 Basic questions

**Q.** What does this project do?

**A.** It stores college deadlines and emails the right students 7 days and 1 day before each one. An admin creates a deadline for a cohort, like CSE third year, and the system immediately creates one reminder row per matching student per offset. Workers pick those rows up when they come due and send the email. The problem it solves is that exam form dates, fee dates and placement dates are scattered across notice boards and WhatsApp groups, so students miss them.

**Q.** What is the stack?

**A.** React 18 with TypeScript on the front end, built by Vite. FastAPI with SQLAlchemy 2 and Pydantic on the back end, Python 3.12. PostgreSQL 16 for both the data and the job queue. Alembic for migrations, Docker Compose for the stack, nginx to serve the bundle and proxy the API, Caddy to terminate TLS. It runs on one Azure VM.

**Q.** Why PostgreSQL as the queue instead of Redis, Celery or RabbitMQ?

**A.** The reminders already live in Postgres, and the claim needs to be transactional with the state change that records the send. If the queue were a separate system I would have two stores to keep consistent and a new failure mode where a job exists in one and not the other. Postgres gives me `FOR UPDATE SKIP LOCKED`, which is a real queue primitive, so I get worker safety without running a broker. At the volume this system handles, a broker would be a second thing to deploy, monitor and back up for no gain.

**Q.** What is a job queue?

**A.** It is a list of work that someone else will do later. A producer writes a task, a consumer reads it, does the work, and marks it done. The point is to decouple timing from the request that created the work. Here the producer is the API creating reminder rows and the consumer is the worker, and the "later" is literally scheduled: a reminder row carries the instant it becomes eligible to send.

**Q.** What is a database migration?

**A.** It is a versioned script that changes the schema, checked into the repository next to the code that depends on it. I use Alembic, and there are two migrations: the initial schema with six tables and a later one adding `password_reset_tokens`. Nothing calls `metadata.create_all` at runtime, so migrations are the only way a schema comes into existence, and an integration test compares the migrated schema against the ORM metadata so the two cannot drift apart silently.

**Q.** What is a JWT?

**A.** It is a signed token carrying claims as JSON. Mine carries the user id in `sub`, the role, an issued-at and an expiry, signed HS256 with a server secret. The server does not need to look the session up anywhere, it just verifies the signature and reads the claims. The cost of that is the subject of a later question: there is no way to revoke one before it expires.

**Q.** Where do you put the JWT, and why?

**A.** In an httpOnly, `Secure`, `SameSite=Strict` cookie named `session`, set in `api/routers/auth.py`. JavaScript cannot read it, so a cross-site scripting bug cannot steal the session. `SameSite=Strict` means the browser will not attach it to a request initiated by another site, which is what removes the need for CSRF tokens here.

**Q.** If JavaScript cannot read the cookie, how does the React app know who is signed in?

**A.** That is exactly why `GET /api/auth/me` exists. The app calls it on load, and the server reads the cookie and answers with the user's name, role, branch, year of study, subscription state and verification state. The front end has no other way to learn its own role.

**Q.** How does a reminder actually get sent?

**A.** The worker polls. Each cycle it runs one `UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED)` that flips a batch of due rows to `claimed` and stamps a lease on them. Then, for each claimed row in its own transaction, it re-reads the row and its deadline, decides whether the send is still valid, calls the mailer, and writes the terminal status plus one `delivery_logs` entry. That is `worker/claim.py`, `worker/send.py` and `worker/loop.py`.

**Q.** When does a reminder fire?

**A.** At 09:00 IST on the day 7 or 1 days before the deadline's IST calendar date. Not at the deadline's own clock time. A deadline due at 23:59 and one due at 10:00 on the same date produce reminders at the same instant, because a student reads mail in the morning and the deadline's time of day is irrelevant to when they should be told. The computation happens in IST and the result is stored as UTC.

**Q.** Where is time stored, UTC or IST?

**A.** Every timestamp column is `timestamptz` and every value stored is UTC. IST appears in exactly two places: the send-time rule in `api/timeutil.py` and `api/fanout.py`, and the email templates, which render IST because the recipient is in India. Naive datetimes are rejected at the boundary by `_require_aware`.

**Q.** What are the tables?

**A.** Seven. `users`, `deadlines`, `reminders`, `delivery_logs`, `verification_tokens`, `password_reset_tokens` and `rate_limit_events`. `reminders` is the queue, `delivery_logs` is the append-only record of every send attempt, and `rate_limit_events` is the rate limiter's storage.

**Q.** What is fan-out here?

**A.** Turning one deadline into many reminders. When an admin creates a deadline for CSE third year, the system inserts one reminder per matching student per offset, so a 200-student cohort with two offsets becomes 400 rows. It happens in the same transaction as the deadline insert, so a deadline without its reminders never exists.

**Q.** What is `SKIP LOCKED` in one sentence?

**A.** It tells Postgres that if a row the query wants is already locked by another transaction, skip past it instead of waiting, which is how several workers can read from the same table without claiming each other's rows and without queueing behind each other.

**Q.** What happens if a worker dies holding reminders?

**A.** Each claim carries `claimed_until`, a lease. The claim query's second branch picks up rows that are `claimed` with a lapsed lease, so once the lease expires another worker takes them. I tested that by `SIGKILL`ing one of three workers mid-run: all 1,000 reminders still went out, 0 lost and 0 duplicated, in 28.71s instead of 6.44s. The extra time is the lease wait, which is the recovery mechanism doing its job.

**Q.** What happens when an email send fails?

**A.** The reminder goes back to `pending` with `next_attempt_at` pushed out 1 minute, then 5, then 30. The third failure is terminal and the row becomes `failed`, where an admin can see it on the reminders page with the provider's error message attached. Those intervals are in `api/constants.py` as `RETRY_INTERVALS_MINUTES` and `MAX_SEND_FAILURES`.

**Q.** How do you stop a student getting mail they did not ask for?

**A.** Three things. A student cannot receive anything but verification mail until they confirm their address, enforced inside the fan-out SQL rather than only in the caller. Every reminder email carries an unsubscribe link signed with HMAC, which needs no session because it is clicked from an inbox. Unsubscribing both flips `subscribed` and cancels the reminders already queued, so it stops tonight's mail and not just future deadlines.

**Q.** How do you test it?

**A.** Three layers. Unit tests for the pure helpers like the time and cohort conversion. Property tests with Hypothesis for the things that should hold for all inputs, 20 properties in total. Integration tests against real PostgreSQL, never SQLite, because `FOR UPDATE SKIP LOCKED` does not exist in SQLite and the entire concurrency design would go untested. On top of that a load harness that fails CI if anything was lost or duplicated. That comes to 331 backend test functions across 33 files and 55 frontend tests.

**Q.** How is it deployed?

**A.** One Azure VM with 1 GiB of RAM and a 2 GB swap file, running five containers: Postgres, the API, one worker, nginx and Caddy. Caddy holds ports 80 and 443, terminates TLS with a Let's Encrypt certificate it renews itself, and forwards to nginx. `infra/deploy.sh` is the only supported update path, because the order matters: pull, build, start the database, check the credentials, migrate, then restart the application.

**Q.** How do you run it locally?

**A.** `cp .env.example .env`, fill in the values, then `docker compose -f infra/docker-compose.yml up -d --build` and seed the admin with the CLI. For development I run the API and worker outside Docker with `uv` against the Postgres container. `MAILER_BACKEND=fake` means nothing leaves the machine, and the fake mailer can be given a failure rate and a delay, which is how the retry and lease tests drive it.

### 7.2 Intermediate questions

**Q.** Why does `users` store `admission_year` and not year of study?

**A.** Because a batch year is a fact and a year of study is a derived value that goes stale. If I stored "3rd year", then every July the whole table is wrong until something updates it, and that something is an annual promotion job that has to run exactly once, on time, against every row, in the right timezone. Storing 2024 means the row never needs touching. The API and the UI still speak years of study, and `api/timeutil.py` converts at the boundary.

**Q.** What exactly breaks every July if you store the year of study instead?

**A.** Everything that reads the cohort. On 1 July the real third years become fourth years, but the stored value still says 3, so a deadline for third years mails the wrong batch. If the promotion job runs late, every student is a year behind for as long as it is late. If it runs twice, everyone jumps two years. If it runs against a UTC clock, it fires at 05:30 IST on 1 July or at 18:30 IST on 30 June depending on which way you get it wrong, and the data is briefly inconsistent with what the college thinks the date is. None of those failure modes exists if the stored column is the admission year, because the conversion is a pure function of the current instant.

**Q.** A deadline stores `target_admission_year`, not a study year. Why?

**A.** Same reason, one level up. An admin creates "exam form for 3rd year" in March, and `api/routers/deadlines.py` converts that to `target_admission_year` at creation time and freezes it. The deadline keeps targeting the same human beings as the session rolls over. If I stored 3, a deadline created in June and due in August would silently change which students it means on 1 July.

**Q.** Why do reminders carry `deadline_version`?

**A.** Because deadlines move. When an admin changes the due date, the branch or the cohort year, `version` increments, every unsent reminder below the new version is cancelled, and fresh reminders are fanned out at the new version. The version on the reminder row is what lets the worker tell "this reminder was created for the state the deadline is in now" from "this reminder is a leftover from the old date". The pre-send gate compares the two and refuses to send a mismatch.

**Q.** Does editing the title bump the version?

**A.** No, and that is deliberate. `replace_deadline` only sets `cohort_or_date_changed` when `due_at`, `branch` or the resolved `target_admission_year` changes. Re-mailing 200 students because someone fixed a typo in a title is a bug, not a feature.

**Q.** Explain the unique index `(deadline_id, user_id, deadline_version, days_before)`.

**A.** It is the identity of a reminder: one student, one deadline, one version of that deadline, one offset. Those four together may appear once. It does two jobs. It makes it structurally impossible to create the same reminder twice, so no bug in the fan-out path can double-mail somebody. And it is what `ON CONFLICT` keys on, which is what makes the fan-out and the backfill idempotent, so re-running either after a partial failure is safe and does nothing on the rows that already exist.

**Q.** Why is `deadline_version` part of that key rather than just `(deadline_id, user_id, days_before)`?

**A.** Because a date change has to be able to create a second, different reminder for the same student and offset. Without the version in the key, the new fan-out would collide with the cancelled old row and do nothing, and the student would never hear about the new date. With it, the old row stays as a record at version 1 and the new row is inserted at version 2.

**Q.** Why are `attempts` and `failure_count` two columns?

**A.** They count different things. `attempts` counts claims, including a reclaim after a crash, and it is incremented inside the claim statement itself. `failure_count` counts send attempts that actually failed, and it is what exhausts the retry budget of three. If I conflated them, two worker crashes would consume a reminder's retries without a single email having been attempted, and a perfectly deliverable reminder would be marked `failed`. The separation is what makes crash recovery free of charge against the retry policy.

**Q.** What is the difference between `send_at` and `next_attempt_at`?

**A.** `send_at` is the schedule: 09:00 IST on the day N days before the deadline. It never changes, and the claim query orders by it so a backlog drains oldest first. `next_attempt_at` is the eligibility clock: it starts equal to `send_at` and moves forward on every failure, by 1, 5 and then 30 minutes. The claim predicate reads `next_attempt_at`, and the ordering reads `send_at`. Keeping them apart means a retried reminder does not lose its place in the queue's logical order and the original intended time is still visible for debugging.

**Q.** Why is the fan-out set-based instead of a Python loop over students?

**A.** A loop would be one `INSERT` round trip per student per offset, so 400 round trips for a 200-student cohort, each with its own network latency and its own statement parse, all inside one transaction that is open the whole time. The set-based version is `INSERT INTO reminders ... SELECT ... FROM users WHERE <cohort predicate>`, one statement per offset, two statements total. The database does the join it is built to do, the rows never leave it, and the transaction is short. It also puts the eligibility rule in one place that cannot be bypassed, instead of in the application code that happens to be looping.

**Q.** Does the set-based version make anything harder?

**A.** Yes, and I would say so in an interview. The cohort rule now exists twice, once in Python for the deadline direction and once in SQL for the backfill direction, where many deadlines are processed in one statement. Two expressions of one rule can disagree. I deal with that by asserting them against each other with Hypothesis rather than by trusting that I wrote them the same, which is Property 2 and Property 5. The SQL is also harder to read than a loop and harder to step through in a debugger.

**Q.** Why is the password limit 72 bytes rather than 72 characters?

**A.** Because that is bcrypt's actual limit, and it is measured in bytes. bcrypt silently truncates anything past 72 bytes, so a longer password would be accepted at signup and then authenticate on only its first 72 bytes, which is a silent weakening nobody would ever notice. A 40-character Devanagari password is well over 72 bytes in UTF-8 while being well under 72 characters, so a character check would let it through. `api/security.py` measures `len(password.encode("utf-8"))` and rejects with a message that says why, and Property 18 generates Devanagari text specifically to exercise that mismatch.

**Q.** Why reject rather than truncate?

**A.** Truncating means the system and the user disagree about what the password is. The user believes they chose 90 characters of entropy and actually chose 72 bytes of it. Rejecting is visible, and the error message explains that accented and non-Latin characters take more than one byte, so the user can act on it.

**Q.** Why an httpOnly cookie rather than a token in `localStorage`?

**A.** Anything in `localStorage` is readable by any script that runs on the page, so one XSS bug is a stolen session. An httpOnly cookie is not reachable from JavaScript at all, so the same bug cannot exfiltrate it. The usual argument for `localStorage` is that you need it for cross-origin API calls, and that argument does not apply here because there is no cross-origin call: nginx serves the bundle and the API from one origin. So I get the stronger storage with none of the cost that usually comes with it.

**Q.** Cookies bring CSRF. How do you handle that?

**A.** `SameSite=Strict`, which tells the browser not to attach the cookie to any request initiated from another site, including a form post or an image tag. Combined with the single origin, that closes the cross-site request path without a CSRF token library. It costs one real thing: a link from an external site into the app arrives without the cookie, so the first navigation looks signed out. For this application, where people arrive by typing the address or from an email link that lands on a public page, that is acceptable.

**Q.** Why is there no CORS middleware at all?

**A.** Because nothing ever makes a cross-origin request. nginx serves the React bundle and reverse-proxies `/api/*` on the same origin, so the browser sees one origin and the browser never sends a preflight. Registering `CORSMiddleware` would add a configuration knob whose only possible effect is to weaken that. `tests/test_single_origin.py` asserts the middleware is not registered, that the strings `CORSMiddleware` and `allow_origins` appear nowhere under `api/`, and that no `Access-Control-*` header comes back, so nobody can "fix" a future problem by pasting in a permissive CORS block.

**Q.** How does local development work without CORS, when Vite runs on its own port?

**A.** Vite's dev server proxies `/api` to the API, so the browser still talks to one origin in development too. The proxy target is a constant in `vite.config.ts` rather than read from the environment, which keeps `@types/node` out of the dependency list.

**Q.** Why is the database password percent-encoded in `api/config.py`?

**A.** Because the DSN is a URL, and a password containing `@`, `/`, `:` or `#` changes how that URL parses. A password with an `@` in it makes the parser read everything after the first `@` as the host, so the application tries to authenticate against a host that does not exist and reports an authentication failure that points nowhere near the real cause. `quote(self.postgres_password, safe="")` escapes it. The encoding happens in Python because Compose cannot percent-encode, so the compose file passes the components and the assembly happens in one place.

**Q.** Why assemble the DSN at all instead of just setting `DATABASE_URL`?

**A.** Because `POSTGRES_PASSWORD` and a hand-written `DATABASE_URL` are two sources of truth for one secret, and on the first real deploy they diverged and Postgres authentication failed. Now `POSTGRES_PASSWORD` is the only database secret anyone sets, the DSN is built from the components, and Alembic reads the same assembly. `DATABASE_URL` stays as an override for pointing at an external database, which is the one case where the components are not the truth.

**Q.** How does the rate limiter store state, and why there?

**A.** In a table, `rate_limit_events`, one row per attempt with a key and a timestamp. A check counts rows for that key inside the window. I chose a table over in-process memory because the API can have more than one process and gets restarted on every deploy, and in-memory counters lose their state both times. It also avoids adding Redis for one small feature. The cost is a couple of queries per limited endpoint and rows to clean up, which the worker does as part of its existing poll loop.

**Q.** Why does the admin reminders list show student email addresses?

**A.** Because the admin's job on a failed reminder is to check whether the address is wrong or contact the student another way, and a count alone makes that impossible. It is the only endpoint that exposes student contact details, it is admin-only and enforced server-side in `api/deps.py`, and it is recorded in the README's known limits rather than left implicit.

**Q.** Why is `branch` a CHECK constraint and not a PostgreSQL enum?

**A.** Adding a value to an enum means `ALTER TYPE`, which has awkward transactional behaviour, and removing one is worse. A CHECK constraint is a one-line migration that drops and recreates the constraint. The list lives in `api/constants.py` and both the ORM models and the migration DDL read it from there, so the API and the database cannot disagree about which branches are legal.

### 7.3 Advanced questions

**Q.** Walk through exactly what `FOR UPDATE SKIP LOCKED` does in your claim query.

**A.** The statement is one `UPDATE` whose `WHERE id IN (...)` wraps a `SELECT ... FOR UPDATE SKIP LOCKED`:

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
        FOR UPDATE SKIP LOCKED
       )
RETURNING id, deadline_id, user_id, deadline_version, days_before,
          send_at, next_attempt_at, attempts, failure_count, claimed_until;
```

The inner select scans in `send_at` order, and for each candidate row it tries to take a row-level exclusive lock. `FOR UPDATE` is what takes the lock. `SKIP LOCKED` changes what happens when the lock is already held by another transaction: instead of blocking until that transaction ends, the executor skips the row and moves on, so it keeps scanning until it has filled the `LIMIT` from rows nobody else holds. Those locks are held until my transaction commits, and the outer `UPDATE` then writes the status, the lease, the attempt counter and the timestamp on exactly those rows. The net effect is that three workers running the same statement at the same moment get three disjoint batches in one round trip each, and none of them waits on the others.

**Q.** What does `SKIP LOCKED` not protect against?

**A.** Four things, and I think naming them is more useful than praising the primitive. First, it protects a row for the duration of a transaction, and my claim transaction commits immediately. After that the row is unlocked and the only thing protecting it is the status and the lease, which is policy, not locking. Second, it says nothing about delivery. The duplicate this system can still produce happens after the provider accepted the message and before the commit that records it, and no lock anywhere in the database prevents that. Third, it gives no fairness or FIFO guarantee across workers. The `ORDER BY` decides which rows are candidates, but a worker that skips a locked row has already moved past it, so the global order of processing is approximate. Fourth, it does not protect against logical staleness: a row can be perfectly claimable and still be the wrong thing to send because the deadline moved. That is what the pre-send gate is for.

**Q.** How does MVCC relate to this?

**A.** Postgres keeps multiple versions of a row and decides visibility per transaction, so a reader never blocks a writer and a writer never blocks a reader. That is the thing that makes a naive queue wrong: a plain `SELECT` of due reminders will happily return rows another worker is in the middle of claiming, because the other worker's uncommitted change is simply invisible. Row-level locking is the opt-in that makes writers see each other. `FOR UPDATE` records the lock so a second writer either waits, or with `SKIP LOCKED` steps over it. Everything else in this system takes the default `READ COMMITTED` isolation, where each statement works against a snapshot taken when the statement starts, and that is why the gate re-read inside the send transaction sees a cancellation committed a moment earlier.

**Q.** Does `READ COMMITTED` create a hazard where a row changed between the snapshot and the lock is claimed anyway?

**A.** `READ COMMITTED` has a documented rule for exactly this case: when a locking statement finds that a row it wants was updated by a transaction that has since committed, it re-evaluates its search condition against the newer version of the row and skips it if the condition no longer holds. So a row another worker has already moved out of `pending` will not be claimed by mine even if my statement's snapshot predates that change. That is a reason the predicate lives inside the locking subquery rather than on the outer `UPDATE`: the condition that gets re-checked is the condition attached to the lock.

**Q.** Why is the claim a single statement, never select-then-update?

**A.** Because select-then-update has a window between the read and the write that nothing closes. Two workers read the same due rows, both believe they own them, and both write. If the update is unconditional, both claim and the email goes twice. If the update is conditional on the status, only one wins, but now I have to check row counts, work out which of my intended rows I actually got, and discard the rest, which is a lot of application logic to re-derive something the database will do for me. The single statement makes ownership, the lease stamp and the attempt increment atomic with each other, costs one round trip instead of two, and holds the locks for microseconds instead of across a network hop. `worker/claim.py` says so in its module docstring, and there is no select-then-update path anywhere in the worker.

**Q.** Why do you sort the claimed batch in Python after the database already ordered it?

**A.** Because the two orders are different things. The `ORDER BY send_at` inside the subquery decides *which* rows get claimed, oldest due first, and that part matters. But `UPDATE ... RETURNING` makes no promise about the order rows come back in, so the list the worker receives is unordered. I sort it by `(send_at, id)` in `claim_batch` so a backlog is processed in the order it accumulated. It is a cheap sort over at most a batch of rows.

**Q.** Describe the pre-send gate.

**A.** Immediately before the mailer call, inside the send transaction, `worker/send.py` re-reads one row that joins the reminder, its deadline and the student, and passes four values to `evaluate_gate`: the reminder's status, the reminder's `deadline_version`, the deadline's current `version`, and the deadline's status. The function is pure and total, and it returns `SEND` only when the reminder is still `claimed`, the versions match exactly, and the deadline is `active`. A reminder that is no longer `claimed` returns `SKIP`, because something else owns or has cancelled it and the right move is to touch nothing. A version mismatch or a cancelled deadline returns `CANCEL`, and the row is marked `cancelled` rather than sent.

**Q.** Why re-read at all? The claim just told you the row was claimable.

**A.** Because time passes between the claim committing and the provider call, and the state the claim observed is not the state at send time. An admin can move a deadline, a student can unsubscribe, or the row's lease can have lapsed and been reclaimed by another worker in that gap. The claim answers "may I work on this", the gate answers "is sending this still the correct action". They are different questions and they need different reads. The cost is one extra query per reminder, which is nothing next to an HTTP call to a mail provider.

**Q.** Why does the success write carry `AND status = 'claimed'`?

**A.** Because an unsubscribe can commit while the provider call is in flight. `cancel_unsent_for_user` updates rows whose status is `pending` or `claimed`, so it can and will take a row this worker is holding. If my terminal write were an unconditional `SET status = 'sent'`, it would overwrite that cancellation and the row would read afterwards as a clean, intended send, with no trace that the student had asked to stop. With `AND status = 'claimed'`, the update matches zero rows and the cancellation stands. The `delivery_logs` row is still written, because the message really did leave and the log is a record of what happened rather than a record of what I meant to happen. `tests/test_worker_concurrency.py` has `test_an_unsubscribe_committed_mid_send_wins_the_row` for this.

**Q.** All four terminal writes carry that condition. Why?

**A.** Marking sent, marking cancelled, scheduling a retry and marking failed all assert `AND status = 'claimed'` for the same reason: the worker may only move a row it still owns. If the lease lapsed and another worker reclaimed the row, this worker's write would be stomping on an owner that has a current lease, which is how you get two workers interleaving state on one reminder. Making every write conditional means a worker that has lost ownership simply writes nothing and its transaction is a no-op.

**Q.** Why is delivery at-least-once and not exactly-once?

**A.** Because the provider call and the database commit are two separate systems and there is no transaction spanning them. Brevo's API has no idempotency key, so I cannot tell it "this is message X, do not send it twice".

**Q.** Describe the precise window that duplicates an email.

**A.** It is the interval between the provider's HTTP response arriving and the send transaction committing. In that window the mail has gone out and the database still says `claimed`. If the worker dies there, the transaction rolls back, the row keeps its old status with a lease that will lapse, another worker claims it, the gate passes because everything about the row is still valid, and the student gets the same reminder twice. Exactly one duplicate per reminder per crash in that window. The same outcome happens without any crash if the provider accepts the message and then the connection times out before the response reaches me, because `SendFailed` is indistinguishable from a message that never left, and the retry path reschedules it. The README states this as a known limit rather than hiding it, and `delivery_logs` is how you detect it: more than one `sent` row for a reminder is the definition of a duplicate that the load harness checks.

**Q.** Why must the lease exceed three mailer timeouts?

**A.** Because a lease that can lapse while a send is in flight manufactures duplicates with no crash required. The first worker is sitting in the HTTP call, the lease expires, the claim query's second branch considers the row reclaimable, a second worker takes it and sends, and now two messages are out. `Settings.lease_is_safe` is `lease_seconds >= 3 * mailer_timeout_seconds`, and `validate_worker_config` raises `ConfigError` at worker startup if it is violated, with the message naming both values and the minimum. Three is the multiplier because one timeout covers the provider call taking the worst case, a second covers a retry inside a single attempt, and the third leaves room for the commit and for the worker being descheduled on a small VM. The defaults are a 300-second lease against a 10-second timeout, which is thirty times over. The load harness drops the lease to 6 seconds on purpose, so the crash-recovery path is observable within a test run; that is why the killed-worker run takes 28.71s rather than 6.44s.

**Q.** Why fail at startup rather than warn?

**A.** Because the failure it prevents is invisible. A short lease does not break anything that a healthy run would notice. It just occasionally sends two emails, and nobody connects that to a configuration value six months later. A startup `ConfigError` is loud, happens in front of whoever changed the value, and names the variable.

**Q.** Explain the partial indexes and when Postgres will actually use them.

**A.** There are three:

```sql
CREATE INDEX ON reminders (next_attempt_at) WHERE status = 'pending';
CREATE INDEX ON reminders (claimed_until)   WHERE status = 'claimed';
CREATE INDEX ON users (branch, admission_year)
  WHERE subscribed AND email_verified AND role = 'student';
```

Each one covers a query this system actually runs. The first two are the claim query's two branches. The third matches the fan-out predicate exactly, so admins and unverified or unsubscribed students are not in the index at all. The planner will use a partial index only if it can prove the query's own predicate implies the index predicate, and that proof is syntactic, not semantic. A query saying `status = 'pending'` matches. A query saying `status <> 'sent'` or `status IN ('pending','claimed')` or `status = $1` with a parameter the planner cannot fold does not match, and you get a sequential scan while the index sits there looking useful. That is why the claim query spells the two branches out as separate equality tests rather than writing something cleverer. The second condition is cost: on a table with a few thousand rows Postgres will often pick a sequential scan anyway because it is genuinely cheaper, so you only see these indexes earn their keep once the table is large and the live portion of it is small.

**Q.** Why partial rather than full indexes?

**A.** Because the overwhelming majority of rows in a queue table are terminal. Once a reminder is `sent`, it is never claimed again, but it stays in the table as the delivery record. A full index on `next_attempt_at` would carry every one of those dead rows, grow without bound, and cost a write on every insert and update that touches the column. The partial index only contains rows in the state the query cares about, so it stays roughly the size of the live backlog no matter how much history accumulates. It also means the index entry is removed when a row goes terminal, which is the cheap kind of maintenance.

**Q.** Explain `ON CONFLICT DO UPDATE ... WHERE reminders.status = 'cancelled'` in the backfill, and why `DO NOTHING` broke re-subscribe.

**A.** Unsubscribing does not delete a student's queued reminders, it sets them to `cancelled`, because they are a record of what was going to be sent. Those rows still occupy the unique key `(deadline_id, user_id, deadline_version, days_before)`. So when the student re-subscribes and the backfill tries to insert their reminders again, every insert conflicts with a cancelled row, and `ON CONFLICT DO NOTHING` skips all of them. The outcome was a re-subscribe that reported success and restored nothing, which is close to the worst possible bug in this system: the student believes reminders are back on and silently gets none. The fix is `DO UPDATE` that sets the row back to `pending`, resets `next_attempt_at` from `EXCLUDED`, and clears `claimed_until`, with `WHERE reminders.status = 'cancelled'` attached. That `WHERE` is the important half. Without it, the same statement would revive `sent` rows and re-mail reminders the student already received, and would yank a `claimed` row out from under a worker mid-send. A conflict row that fails the `WHERE` is left exactly as it was.

**Q.** Why is the rate limiter committed outside the request transaction?

**A.** Because a failed login raises, and raising rolls the request transaction back. If the attempt counter were written in that same session, the rollback would erase it, and the limiter would end up counting only the logins that succeeded, which is precisely backwards from what a brute-force limiter is for. So `api/ratelimit.py` takes the session factory rather than the request session, opens its own session, records the attempt and commits immediately, and `api/deps.py` exposes the raw factory for this purpose with a comment saying why. The trade-off is that the counter is no longer atomic with the request: an attempt that is rejected further down the handler has still consumed allowance, and a crash between the counter commit and the response counts an attempt that never finished. Both errors are in the safe direction, which is over-counting rather than under-counting.

**Q.** Is that rate limiter race-free?

**A.** No, and I would say so plainly. It is a count followed by an insert, with nothing serialising the two, so a burst of concurrent attempts on the same key can all read a count below the limit and all insert, overshooting the allowance by roughly the concurrency. For login throttling on a campus app that is acceptable, because the goal is to make a brute-force attempt slow rather than to enforce an exact number. If it had to be exact I would hold a single counter row per key and take a row lock on it, or do the whole thing as one `INSERT ... SELECT` with a count predicate, and pay the serialisation per key.

**Q.** What is the transaction scope in the worker loop?

**A.** One transaction for the claim, then one transaction per reminder. `claim_and_process_once` opens a session, claims the batch, and commits, because ownership is not real until that commit lands. Then it loops over the claimed rows and opens a fresh session for each one, inside which the gate read, the provider call, the status write and the `delivery_logs` insert all happen, and which commits or rolls back per reminder. One bad row therefore cannot poison the rest of the batch. A row that raises is rolled back and deliberately left alone, with a log line saying it is being left to the lease, so it comes back around rather than being retried immediately by the same process that just failed on it.

**Q.** Why not one transaction for the whole batch?

**A.** Because a batch transaction would hold write locks on every row in it for the duration of every provider call in it, so a slow send blocks the rest, and a failure on the last reminder would roll back the record of the first nine that really were delivered. Rolling back a record of mail that has already gone out is the thing I least want to do, since it is how a duplicate becomes guaranteed rather than unlikely. Per-reminder transactions cost more round trips, a batch of 25 is 26 transactions instead of 1, and on a single small VM that is a trade I will take every time.

**Q.** Whose clock decides whether a lease has expired?

**A.** The database's, and only the database's. `claimed_until` is written as `now() + make_interval(...)` evaluated inside Postgres, and the claim predicate compares `claimed_until < now()`, also inside Postgres. No worker ever sends its own idea of the time into that calculation. That matters because the workers are separate processes and could be separate machines, and a worker with a clock two minutes fast would otherwise declare its colleagues' leases expired and start stealing their rows. The application-side `now_utc()` is used for things that are not ownership decisions, like computing `next_attempt_at` offsets and stamping `attempted_at` on a delivery log.

**Q.** Why polling rather than `LISTEN`/`NOTIFY`?

**A.** Because the work here is scheduled rather than event-driven. A reminder becomes due at 09:00 IST on a particular day, not when somebody inserts it, so there is no event to notify on at the moment it matters. A notification would only help for work that becomes due the instant it is created, which is none of this. Polling every 5 seconds against a partial index costs one cheap query per worker per interval, and the worst-case latency it adds is one poll interval, which is irrelevant for a reminder that was scheduled for 09:00. `LISTEN`/`NOTIFY` would also need a dedicated connection per worker and a fallback poll anyway, because notifications are not delivered to a worker that was not connected when they fired.

### 7.4 System design questions

**Q.** Design a reminder service from scratch. Talk me through it.

**A.** I would start from the delivery guarantee, because every other decision follows from it. Reminders are notifications, so at-least-once with visible duplicates is acceptable and silent loss is not, which means the queue must be durable and the claim must be transactional with the state change that records it. Then the data model: a subject table for the things being reminded about, a recipient table, and a reminder table that is the cross product restricted to a cohort rule, with one row per recipient per subject per offset, carrying a schedule timestamp, an eligibility timestamp, a status, an attempt count and a failure count. Make the natural identity of a reminder a unique index so creation is idempotent and double-mailing is structurally impossible. Workers claim batches with a lease, re-check validity immediately before sending, write a terminal status conditional on still owning the row, and log every attempt to an append-only table. Scale by adding worker replicas, because the claim primitive already keeps them off each other's rows. Keep the provider behind one interface so it can be swapped. That is this system, and I would build it the same way again for this scale.

**Q.** What would you do differently if you built it again?

**A.** Three things. I would put a `provider_message_id` column on the reminder from the start, so a timeout that might have delivered can be reconciled against the provider's own records instead of being guessed at. I would make the list endpoints paginated at the start rather than capping at 200 rows, because retrofitting pagination means changing a response shape the front end already consumes. And I would add structured logging with a correlation id per reminder on day one, because I spent real time correlating worker log lines by reminder id by eye.

**Q.** When would you move off Postgres to Kafka or SQS?

**A.** Not at a row count. The switching signal is when the queue's access pattern starts hurting the rest of the database, and it shows up in one of three concrete ways. First, if claim contention becomes visible, meaning workers are spending more time skipping locked rows than doing work, or lock waits appear in `pg_stat_activity` under normal load. Second, if the write amplification from queue churn starts driving autovacuum behaviour that affects the application tables sharing the instance, since a queue table is the worst case for dead tuples. Third, if I need fan-out to multiple independent consumers of the same event, which is the thing Kafka does and a table genuinely does not: a table gives one logical consumer group, and the moment a second team wants the same stream without coordinating on the same rows, a log is the right shape.

**Q.** What would you do before switching?

**A.** The cheap moves first, because each one buys an order of magnitude. Move the queue table to its own tablespace or its own Postgres instance, so churn stops affecting the application tables. Partition `reminders` by month on `send_at` and detach old partitions instead of deleting rows, which turns vacuum pressure into a `DETACH`. Batch the terminal writes. Add a dedicated connection pool for the worker. Only after all of that would a broker be the smallest remaining change, and by then the number of users would justify someone operating it.

**Q.** Would SQS be a better first step than Kafka?

**A.** For this workload yes, because I need a work queue and not a replayable log. SQS gives visibility timeouts, which are the same idea as my lease, and a dead letter queue, which is a better version of my terminal `failed` status. What it takes away is the thing I rely on most: the claim and the state change would no longer be in one transaction, so I would have to hold the reminder state in Postgres anyway and reconcile it with the queue, and that reconciliation is new work that does not exist today. Kafka would only make sense if reminders became one event stream among several consumers.

**Q.** How would you get exactly-once delivery, and what would it cost?

**A.** Exactly-once end to end is not achievable with a provider that has no idempotency key, so the honest answer has two halves. The half I can do is effectively-once, by making the provider deduplicate: generate a deterministic idempotency key per reminder, something like a hash of the reminder id and the version, send it on the API call, and let the provider drop a repeat. Then a crash in the dangerous window produces a second API call that delivers nothing. That costs a provider that supports the header, which Brevo's transactional endpoint does not, so it means changing providers. The other half is reducing my own ambiguity: record the provider's message id before committing anything else, and reconcile unknown outcomes against the provider's event webhook rather than retrying blind. That costs a webhook endpoint, a table of provider events, and a reconciliation job, which is a meaningful amount of new machinery for a failure that affects at most one email per crash.

**Q.** Why not two-phase commit?

**A.** Because the second participant is an HTTP API that does not implement a prepare phase, so there is nothing to coordinate with. Even against a provider that did, 2PC would put a blocking protocol in the hot path and hand me a new failure mode, which is an in-doubt transaction that needs manual resolution. For a reminder email that is a bad trade. I would take an idempotency key over 2PC every time.

**Q.** Scale this to 100,000 students. What happens?

**A.** The mail provider breaks first, well before the database. A single deadline aimed at the whole college is 100,000 students times two offsets, so 200,000 reminder rows and 200,000 messages, and the free tier allows 300 sends a day. So the first design change is a provider plan with real throughput, and the second is per-account send rate limiting so one deadline cannot consume a day's quota in ten minutes. On my side, the fan-out stays two statements but writes 200,000 rows inside the admin's request transaction, which is no longer acceptable interactively, so fan-out moves to a background job that the request enqueues. The claim query becomes the next limit, since every worker serialises on the same partial index over the same hot range of `send_at`; I would shard the claim by a hash bucket column so each worker scans its own slice, or move to a partitioned table. Then the mailer becomes concurrency-bound rather than database-bound, and the worker needs to send several messages in parallel per claim batch instead of one at a time.

**Q.** What breaks first at each order of magnitude?

**A.** Roughly like this, and I want to be clear these are reasoned estimates rather than measurements, because the only numbers I have measured are 1,000 and 10,000 reminders on one laptop-class machine.

| Scale | What breaks first | What I would do |
| --- | --- | --- |
| 1,000 students | Nothing structural. The measured 10,000-reminder run finished in 104.78s at 95/s | Nothing |
| 10,000 students | The Brevo free tier's 300 sends a day, by a wide margin | Paid provider plan, per-day send budget |
| 100,000 students | Fan-out inside the request transaction, then claim contention on one hot index | Background fan-out, bucketed or partitioned claim |
| 1,000,000 students | The single Postgres instance's write throughput and vacuum load on the queue table | Separate queue instance, partition by month, batch terminal writes |

**Q.** How would you make this multi-region?

**A.** I would push back on the premise first, because this is a reminder service for one college in one timezone and multi-region buys nothing for latency. If the goal is surviving a region failure, the honest design is a warm standby: streaming replication to a second region, the application images already built and ready to start there, and a documented promotion procedure with a measured recovery time. If the goal were genuinely serving many regions, the hard part is the queue, because two active workers in two regions claiming from two writable copies is a correctness problem that `SKIP LOCKED` does not solve across a replication boundary. I would keep a single writer for the queue and run only the read path regionally, or partition reminders by region so each region owns its own rows outright and no row is ever claimable from two places.

**Q.** How would you add SMS or WhatsApp?

**A.** The clean version is a channel dimension rather than a second pipeline. Today a reminder is `(deadline, user, version, days_before)` and its channel is implicitly email. I would add a `channel` column, put it in the unique index so an SMS and an email for the same reminder are two independently tracked rows, and add a per-user channel preference. The worker's claim and lease logic does not change at all, because it does not care what a reminder sends through; `build_mailer` becomes a sender registry keyed by channel, and `api/notifications.py` grows a template per channel. The real work is outside the code: WhatsApp needs an approved Business API account and pre-approved message templates, SMS in India needs DLT registration of the sender id and the template, and both have per-message costs that make the 300-a-day email limit look generous. I would also need a quiet-hours rule, because a 09:00 IST email is fine and a 09:00 SMS to 200 students on a Sunday is a complaint.

**Q.** Would you still store one row per channel per reminder?

**A.** Yes, because the failure modes are independent. An SMS can hard-fail on a bad number while the email delivers, and I want the retry budget, the attempt counts and the delivery log to be per channel. Collapsing them into one row with a bitmask of delivered channels would mean reimplementing the retry state machine per channel inside one row, which is the same work with a worse data model.

**Q.** Explain idempotency keys and where they would go here.

**A.** An idempotency key is a client-chosen identifier for an operation, which the server stores and uses to recognise a repeat so it returns the first result instead of doing the work twice. There are two places they belong in this system. Outbound, on the provider call, a key derived from the reminder id and version would let the provider drop the duplicate my crash window can produce, which is the only real fix for at-least-once delivery. Inbound, on the write endpoints, a client-supplied key on `POST /api/deadlines` would make a retried create safe, so a flaky connection and an impatient admin do not produce two deadlines and two fan-outs. I have neither today. Inbound I partly get for free because the unique index makes the fan-out itself idempotent, so a duplicate deadline creates duplicate deadlines rather than duplicate emails per deadline, which is a visible and fixable mistake rather than a silent one.

**Q.** How would you design the schema if a deadline could have configurable offsets per deadline?

**A.** I would add an `offsets` array or a child table on `deadlines` and have the fan-out iterate it instead of the module-level `DAYS_BEFORE` constant. The unique index already includes `days_before`, so reminders at arbitrary offsets need no model change at all. The part that needs care is editing offsets on an existing deadline: adding one must fan out only the new offset, and removing one must cancel the unsent reminders for that offset without touching the others. That is the same version-and-cancel dance the date change already does, so I would route it through the same version bump rather than inventing a second mechanism.

**Q.** An admin wants to know whether a reminder actually reached a student. How do you answer that?

**A.** Today I can only tell them what the provider accepted, because `delivery_logs` records the outcome of the API call and nothing after it. Accepted is not delivered and delivered is not read. To answer the real question I would consume the provider's webhook events for delivered, bounced, spam-reported and opened, store them against the reminder, and show the latest provider state on the admin reminders page beside the send attempt. That also turns a hard bounce into something actionable: a student whose address hard-bounces should be flagged for re-verification rather than retried on the next deadline forever.

### 7.5 Questions an interviewer would ask after reading the code

**Q.** There is no pagination. Both list endpoints just do `LIMIT 200`. Why?

**A.** I did not build pagination, and it is listed as out of scope in the README rather than presented as a feature. The reasoning at the time was that a college has a few dozen active deadlines and the student view filters to active and future ones, so 200 rows is more than the real data will produce for a long while, and an unbounded response is worse than a truncated one. What I will not claim is that the cap is correct behaviour, because it is not: when the 201st row exists, the API silently drops it and the client cannot tell. The right version is keyset pagination on `(due_at, id)` with a cursor in the response, which is also the shape the admin reminders list wants, since that one is ordered by last attempt time and will cross 200 rows much sooner than the deadlines list will.

**Q.** Why keyset rather than offset pagination?

**A.** Because the admin reminders list is ordered by a timestamp that changes while you page through it. With `OFFSET`, a row whose attempt time moves can appear on two pages or on none. A cursor on the sort key plus the id is stable under concurrent writes and does not get slower as the offset grows.

**Q.** There is no session revocation. A stolen cookie is valid for seven days. Why ship that?

**A.** Because I chose a stateless session and that is the cost of it, and I would rather state the cost than pretend logout does something it does not. `POST /api/auth/logout` clears the browser's copy of the cookie and nothing else. There is no session table and no token epoch, so a token already copied stays valid until `SESSION_TTL_SECONDS` elapses. The same gap means a password reset does not sign other sessions out, which is worse, because a reset is exactly the moment a user expects to be told everything else is now logged out. Both are written down in the README's known limits.

**Q.** How would you fix it?

**A.** The smallest honest fix is a `token_epoch` integer on `users`, included in the JWT and compared on every request. Logout-everywhere, a password reset, and an admin disabling an account all increment it, which invalidates every token issued before. That costs one column and one comparison, and it still needs the user row, which `get_current_user` already loads on every request, so it adds no query. A full server-side session table would also give me per-device revocation and a "sign out other devices" list, which is nicer and more work.

**Q.** Why raw SQL in `text()` blocks instead of the ORM for the hot paths?

**A.** Because the three statements that carry the correctness of this system cannot be expressed in the ORM without fighting it, and I would rather read the SQL than read a query builder's impression of it. The claim is an `UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED) RETURNING`, the fan-out is an `INSERT ... SELECT ... ON CONFLICT DO NOTHING`, and the backfill adds a `CROSS JOIN LATERAL` and a conditional `DO UPDATE`. Those are set operations on the database side, and the whole point of them is that no row is ever loaded into Python. An ORM would either not express them or express them in a way where I could not tell at a glance whether the lock clause survived. The ORM is still used where it earns its place, which is single-row reads and writes: `select(User).where(...)`, `session.add(deadline)`, attribute assignment on an update.

**Q.** Does that not reintroduce SQL injection risk?

**A.** No, because nothing is interpolated. Every value goes in as a bound parameter, and the only strings built with f-strings are module-level constants from `api/constants.py`, like the IST zone name and the send hour, which never touch user input. `api/fanout.py` says exactly that in a comment above `SEND_AT_SQL`. The casts you see, like `CAST(:branch AS varchar(8))`, are there because a parameter that appears only inside a `NULL` test gives Postgres nothing to infer a type from, not for safety.

**Q.** Why is there a `# type: ignore[arg-type]` in `api/routers/deadlines.py`?

**A.** Because the ORM column is typed `str | None` while the Pydantic response field is typed as a `Literal` of the six branch values, and mypy cannot prove the string in the database is one of those six. The database can: there is a CHECK constraint on `deadlines.branch` generated from the same `BRANCHES` tuple the `Literal` is generated from, so the value really is in the set. The suppression is narrow, it names the specific error code rather than blanket-ignoring the line, and it appears on the two conversions where the schema and the model disagree in that one way. The alternative is a `cast()` or a validator that re-checks the value against the tuple at the boundary, which is a runtime check for an invariant the database already enforces. I accepted a typed lie in one place over a redundant check in every response, and that is a defensible call in either direction.

**Q.** `mypy` is strict, yet there are suppressions and a couple of `Any` annotations. Which ones are you not happy with?

**A.** The `rows: Any` in the list endpoints is the one I would change. It exists because `session.scalars` and `result.mappings().all()` return types that do not line up with the response model without more annotation work than I did, and widening to `Any` made the error go away. That is the weakest line of typing in the project, and the right fix is a typed row model rather than a suppression. The `disallow_untyped_decorators = false` override for the test package is different and I would defend it: Hypothesis's `@given` rewrites function signatures and strict mode genuinely cannot follow that, so the override is scoped to `tests.*` and nothing else.

**Q.** Only three frontend test files existed before you added more. Why so thin?

**A.** Because I wrote the front end to the numbered checkpoints in the spec, and the spec's frontend checks were about the two things most likely to be wrong: the signup form's field-level validation and consent gate, and the deadline list rendering a UTC timestamp as the correct IST date. So phase 5 produced `datetime.test.ts`, `SignupPage.test.tsx` and `DeadlinesPage.test.tsx` and nothing else. The later phases added `Guards.test.tsx`, `PasswordField.test.tsx` and `PasswordReset.test.tsx`, which brings it to 55 frontend tests across six files. The honest gap is still there: `AdminDeadlinesPage`, `AdminRemindersPage`, `LoginPage`, `VerifyPage` and `UnsubscribePage` have no component tests at all. They are covered end to end by the PowerShell smoke script and by the API tests behind them, which is not the same thing as a test that would fail when someone breaks the admin form.

**Q.** One VM, no load balancer. Is that not a single point of failure?

**A.** It is, completely, and I would not describe it as anything else. One Azure VM runs Postgres, the API, one worker, nginx and Caddy. If the VM goes, the site goes, and if the disk goes I lose everything since the last nightly dump, which lives on the same disk. I chose it because this is a free-tier student project where the alternative was spending money I do not have on redundancy for a service with a few hundred users. The thing I did do is make the failure bounded and the recovery scripted: `infra/deploy.sh` rebuilds the whole stack from a clean checkout plus a `.env`, so recreating the box is a documented procedure rather than an archaeology exercise. With a budget, the first thing I would buy is managed Postgres with point-in-time recovery and off-box backups, ahead of any load balancer, because losing the data is the one failure that cannot be undone.

**Q.** What does the memory budget look like on that VM?

**A.** 1 GiB of RAM with a 2 GB swap file, and every service carries an explicit memory limit: Postgres 280M, API 200M, worker 144M, web 64M, Caddy 64M, which totals 752M. The sum is deliberately under 1 GiB so the kernel, sshd and dockerd keep headroom, because an OOM-killed sshd is an unreachable VM and that is a much worse outcome than a restarted container. A test asserts the total stays under 800M so nobody raises one limit without thinking about the box. Postgres is tuned for that shape too: `shared_buffers` at 128MB rather than the usual 25% of RAM, because the database does not own the machine.

**Q.** Why DuckDNS and a shared sending subdomain rather than a real domain?

**A.** Cost, and I will say that straight. DuckDNS gives a free subdomain that Let's Encrypt will issue for, which is all Caddy needs to get a certificate and serve HTTPS. Brevo's free tier verifies a single sender address rather than requiring a verified domain, which is what lets me send to arbitrary classmate addresses without owning a domain at all. Both choices have a real cost: on a DuckDNS subdomain I cannot submit the domain for HSTS preloading because the parent owns that policy, which is noted in the Caddyfile, and sending from an unaligned address means no SPF or DKIM alignment on a domain I control, so deliverability depends on the provider's shared reputation and some mail lands in spam. For a reminder service, mail going to spam is a product failure, not a cosmetic one. The fix is about ₹1,000 a year: buy a domain, authenticate it with the provider so DKIM signs with my own key, and publish SPF and a DMARC policy. That is on the list and it is the first thing I would change about the deployment.

**Q.** There is no observability stack. No metrics, no tracing, no dashboards.

**A.** Correct, and I did not build one. What exists is `logging.basicConfig` at INFO with one line per reminder outcome in the worker, Caddy's access log rolling at 10 MiB, Postgres logging statements slower than one second, and container healthchecks. That is enough to answer "is it up" and "what happened to reminder 4,217", and not enough to answer "is it getting slower" or "how many sends failed this week". I left it out because a Prometheus and Grafana pair would not fit in the memory budget next to five other containers on a 1 GiB box, and because the answer to most questions at this size is one SQL query against `delivery_logs`. If I were adding something, I would start with the cheapest useful thing, which is a `/api/metrics` endpoint exposing counts by reminder status and the age of the oldest `pending` reminder, scraped from somewhere off the box. Queue age is the one number that actually predicts failure here, because it goes up before anybody notices that mail has stopped.

**Q.** Why does `scripts/` contain PowerShell smoke scripts?

**A.** Because I develop on Windows and PowerShell is what I had. `smoke_journey.ps1`, `smoke_origin.ps1` and `smoke_reset.ps1` drive the running stack end to end through real HTTP, including reading the real verification token out of the database and clicking the unsubscribe link from a real reminder email, which is a thing the pytest suite does not do because it does not go through nginx. It works and it caught real problems, but it is the least portable thing in the repository: it will not run in CI on Ubuntu, nobody on a Mac can use it, and the Python smoke script `smoke_api.py` only partly overlaps with it. If I were tidying up, I would port all three to Python with `httpx` so they run in the same place as everything else.

**Q.** Your README says 278 backend tests and nineteen properties, but the suite has 331 test functions and 20 properties. Which is right?

**A.** The suite is right and the README's testing section is stale. The counts in that paragraph were written at an earlier phase and the later phases added tests without the number being updated, which is exactly the problem with writing a count into prose. Today it is 331 backend test functions across 33 files, 55 frontend tests and 20 properties. The fix is to stop asserting the number in prose or to assert it in a test, and I would pick the first, because a test that checks its own count is noise.

**Q.** Why bcrypt rather than Argon2?

**A.** Argon2id is the better default today and I would choose it on a greenfield project. I used bcrypt because the approved dependency list for this project is short and `bcrypt` is on it while `argon2-cffi` is not, and `tests/test_dependency_policy.py` enforces that list mechanically. bcrypt at cost 12 is still a reasonable password hash, the 72-byte ceiling is handled explicitly rather than silently, and I use the `bcrypt` package directly rather than `passlib`, which is effectively unmaintained and breaks against bcrypt 4 and later.

**Q.** You hand-rolled the email validation regex. Why not use a library?

**A.** Pydantic's `EmailStr` needs the `email-validator` package, which is not on the approved list, so `api/validators.py` has a deliberately conservative pattern instead. The docstring says what it is for: reject typos and obvious junk, not implement RFC 5322. It will refuse some addresses that are technically legal, like quoted local parts and bracketed IP literals, and I am fine with that because no college issues them. The real proof that an address works is that the verification email arrives, which is enforced separately: an unverified student cannot sign in and cannot acquire a queued reminder.

**Q.** What is the `.kiro/` directory in this repository?

**A.** It is the spec that drove the build: requirements, a design document, a task list, and a steering file. I built this project with an AI coding agent working against that written spec, phase by phase, which is what the phase-numbered commits are. I would rather say that plainly than have someone infer it from the commit messages. What I own is the specification, the sequence of phases, every design decision the spec records, and the diagnosis of all four of the deployment failures in section 7.7, which happened against a live VM and were debugged from logs and `docker inspect` output rather than generated. The way to test that claim in an interview is to ask me why any line in here is the way it is, which is what this whole section is for.

**Q.** The README talks about three workers, but production runs one replica. Is that a contradiction?

**A.** No, and the compose file says so in a comment. Three replicas is the measured load-test topology, which is where the 155/s and the crash-recovery numbers come from. Production runs `replicas: 1`, because a few hundred reminders a day needs one worker, and one worker makes the logs readable and the lease behaviour trivial to reason about. The design is what allows three; the deployment does not need them. If I quoted "three workers in production" I would be inflating it, and the number would be checkable in thirty seconds.

### 7.6 Follow-up chains

These are the ten openings I expect most often, each drilled down two levels past the first answer.

#### Chain 1: Postgres as the job queue

**Q.** Why did you use PostgreSQL as a job queue instead of Redis or Celery?

**A.** Because the work item and its state are the same row. A reminder is already a row in Postgres, and claiming it has to be transactional with the write that records the claim, otherwise I have a job in one system and its state in another and a failure between them. `FOR UPDATE SKIP LOCKED` is a real queue primitive, so I get worker safety without running a broker, and at a few hundred emails a day a broker would be another thing to deploy, monitor and back up for no benefit.

**Q. Follow-up.** What does a broker give you that a table does not?

**A.** Three things. Fan-out to multiple independent consumer groups, which a table genuinely cannot do without each consumer coordinating on the same rows. Throughput far beyond what a single Postgres writer sustains. And the operational conveniences you would otherwise build, like visibility timeouts, dead letter queues and backpressure. I built the first of those myself, which is the lease, and the second, which is the terminal `failed` status.

**Q. Deeper.** So what is your actual switching signal?

**A.** Not a row count. It is when the queue's write pattern starts hurting the rest of the database: lock waits on the claim appearing under normal load, or autovacuum on `reminders` affecting the application tables that share the instance. Before switching I would get an order of magnitude from cheaper moves, which are partitioning `reminders` by month on `send_at`, detaching old partitions instead of deleting rows, and giving the queue its own instance. A broker is the right answer after those stop working, or the moment a second consumer wants the same stream.

#### Chain 2: Stopping two workers sending the same email

**Q.** With three workers polling the same table, how do you stop two of them sending the same email?

**A.** The claim is one statement: an `UPDATE` whose row set comes from a `SELECT ... FOR UPDATE SKIP LOCKED`. The inner select takes a row lock on each candidate and steps over anything another transaction already holds, so three workers running it simultaneously get three disjoint batches. The update stamps `status = 'claimed'` and a lease, and until that transaction commits no other worker can see or take those rows.

**Q. Follow-up.** The transaction commits immediately. What stops a second worker a second later?

**A.** The claim predicate. A row is claimable only while it is `pending` with a due `next_attempt_at`, or `claimed` with a lapsed `claimed_until`. A freshly claimed row is `claimed` with a lease in the future, so it matches neither branch. Terminal statuses do not even need mentioning in the predicate, because `sent`, `failed` and `cancelled` fall outside both branches by construction.

**Q. Deeper.** So the lease is the real mutual exclusion. What happens if it is too short?

**A.** Then the row becomes reclaimable while the first worker is still inside the provider call, a second worker takes it and sends, and the student gets two emails with nobody having crashed. That is why `validate_worker_config` refuses to start a worker unless `LEASE_SECONDS >= 3 * MAILER_TIMEOUT_SECONDS`. It fails at startup with the two values and the minimum in the message, because the alternative failure is invisible: it just occasionally sends twice, and nobody traces that back to a config value months later.

#### Chain 3: Delivery guarantees

**Q.** Is delivery exactly-once?

**A.** No. It is at-least-once, and I would not claim otherwise. There is a window between the provider accepting the message and the commit that records it, and a crash in that window means the row stays claimed, the lease lapses, another worker takes it, and the same email goes out a second time. Exactly one duplicate per reminder per crash in that window.

**Q. Follow-up.** You measured 0 duplicated across all three load runs. How does that square with at-least-once?

**A.** Because the harness kills a worker at a point in the cycle, and the odds of landing precisely in that window are low. 0 duplicated across 1,000, 1,000 with a `SIGKILL`, and 10,000 reminders says the design does not duplicate under ordinary crash timing. It does not say the window is closed. I know it is open because I can read the code and point at the two statements it sits between, and I would rather say that than quote the zero as a guarantee.

**Q. Deeper.** How would you close it?

**A.** Not from my side, because closing it requires the provider to deduplicate. The fix is an idempotency key derived from the reminder id and version, sent on the API call, so a repeat delivers nothing. Brevo's transactional endpoint has no such header, so that means changing provider. Short of that I can narrow the ambiguity by recording the provider's message id before anything else and reconciling unknown outcomes against the provider's webhook events instead of retrying blind, and I can detect duplicates after the fact, because more than one `sent` row in `delivery_logs` for one reminder is exactly what a duplicate looks like.

#### Chain 4: Storing admission year

**Q.** Why does the database store `admission_year` rather than year of study?

**A.** Because a batch year is immutable and a year of study goes stale every July. Storing 2024 means the row never needs updating; storing "3rd year" means every student row is wrong on 1 July until a promotion job fixes it. The API and the UI still speak years of study and `api/timeutil.py` converts at the boundary, so nobody outside the database sees the batch year unless they want to.

**Q. Follow-up.** Deadlines also store a cohort. Same reasoning?

**A.** Yes, with one extra step. The admin says "3rd year", and `create_deadline` converts it to `target_admission_year` at creation time and freezes it. A deadline created in June and due in August would otherwise change which students it means on 1 July, which is the quietest possible bug: nothing errors, the wrong batch gets the mail.

**Q. Deeper.** Does that conversion have an edge case?

**A.** It does, and Hypothesis found it in a test rather than in production. The academic session boundary is a date in IST, so `academic_year_start` resolves the instant into IST before comparing the month. A test strategy built a "single academic session" window in UTC, from 2026-07-01 00:00 to 2027-06-30 19:00, and 30 June 19:00 UTC is already 1 July in India, so the window straddled the very boundary it was meant to exclude. The strategy in `tests/strategies.py` now builds the window in IST and converts, with a comment saying why.

#### Chain 5: Deadline changes

**Q.** An admin moves a deadline from the 10th to the 20th. What happens to the reminders already queued?

**A.** The deadline's `version` increments, every unsent reminder below the new version is cancelled, and a fresh fan-out runs at the new version, all in the same request transaction. The cancelled rows stay in the table as a record. The new rows carry `deadline_version = 2`, and the pre-send gate compares the reminder's version against the deadline's current version before every send, so even a stale row that somehow became claimable is cancelled rather than sent.

**Q. Follow-up.** The reminder's unique key includes the version. Why is that necessary?

**A.** Because the new fan-out has to be able to insert a row for the same student and the same offset. If the key were `(deadline_id, user_id, days_before)`, the new insert would collide with the cancelled version 1 row, `ON CONFLICT DO NOTHING` would skip it, and the student would never be told about the new date. Putting the version in the key makes the two rows different reminders, which is what they are.

**Q. Deeper.** What if the admin only fixes a typo in the title?

**A.** Nothing happens to the reminders. `replace_deadline` computes `cohort_or_date_changed` from `due_at`, `branch` and the resolved `target_admission_year` only, so a title or description edit writes the new text, flushes, and leaves the queue alone. Re-mailing a cohort because someone corrected a spelling is a bug, and separating the two cases is one boolean.

#### Chain 6: Session storage

**Q.** Where do you keep the session token, and why?

**A.** In an httpOnly, `Secure`, `SameSite=Strict` cookie. JavaScript cannot read it, so an XSS bug cannot exfiltrate the session, and `SameSite=Strict` means the browser will not attach it to a request another site initiated, which removes the cross-site request path without a CSRF token library.

**Q. Follow-up.** Most tutorials put the JWT in `localStorage`. What do you give up by not doing that?

**A.** Normally you give up cross-origin API calls, because a cookie scoped to one origin does not travel to an API on another. I give up nothing, because nginx serves the bundle and proxies `/api/*` from a single origin, so there is no cross-origin call to make. The one real cost of `SameSite=Strict` is that a link from an external site arrives without the cookie, so the first navigation looks signed out. For this app, where people arrive by typing the address or via an email link to a public page, that is acceptable.

**Q. Deeper.** If JavaScript cannot read the cookie, how does the app know the user's role?

**A.** `GET /api/auth/me`. The server reads the cookie, resolves it to a user row, and returns the name, role, branch, study year, subscription state and verification state. The React guards in `Guards.tsx` use that for navigation only. Role enforcement is server-side in `api/deps.py` on every protected endpoint, because a client-side guard is a convenience and never a control.

#### Chain 7: Worker crash recovery

**Q.** A worker gets `SIGKILL`ed holding ten claimed reminders. What happens?

**A.** Nothing immediately, which is the point. The rows stay `claimed` with a `claimed_until` in the future, so no other worker touches them. Once that lease lapses, the claim query's second branch, `status = 'claimed' AND claimed_until < now()`, makes them claimable again and a surviving worker picks them up. I measured it: three workers, 1,000 reminders, one killed mid-run, and all 1,000 still went out with 0 lost and 0 duplicated, in 28.71s at 35/s against 6.44s at 155/s for the clean run.

**Q. Follow-up.** Why is the crash run four times slower?

**A.** Because the dead worker's claims only become reclaimable after its lease lapses, and until then nobody is allowed to touch them. That wait is the recovery mechanism working rather than overhead. The harness sets `LEASE_SECONDS=6` specifically so the recovery is observable inside a test run; in production the lease is 300 seconds, so the same recovery would be correspondingly slower and still correct.

**Q. Deeper.** Why not detect the dead worker and release its rows immediately?

**A.** Because detecting it requires knowing the difference between a worker that is dead and a worker that is slow, and from the database's point of view they look the same. A heartbeat table plus a reaper would let me shorten the wait, at the price of a new way to be wrong: declare a live worker dead while it sits in a provider call and I have manufactured the exact duplicate the lease exists to prevent. The lease encodes that judgement as a single number, and `attempts` counting claims separately from `failure_count` means a reclaim costs the reminder nothing against its retry budget.

#### Chain 8: Testing concurrency

**Q.** How do you test something like this?

**A.** Three layers plus a harness. Unit tests on the pure functions, 20 properties with Hypothesis on the universally-quantified behaviour, and integration tests against real PostgreSQL, never SQLite, because `FOR UPDATE SKIP LOCKED` does not exist in SQLite and the whole concurrency design would go untested. On top of that, `scripts/loadtest.py` spawns real worker processes against real rows and fails non-zero if anything was lost or duplicated, which is why CI runs it as a gate rather than as a benchmark.

**Q. Follow-up.** What do the concurrency tests actually assert?

**A.** `tests/test_worker_concurrency.py` has six: three replicas deliver 1,000 reminders without duplicates; two replicas never claim the same row; a killed worker's reminder is picked up after the lease lapses; a slow send inside its lease is not reclaimed; an unsubscribe committed mid-send wins the row; and a failing send does not lose the reminder. Several of them need to hold a send open at a chosen moment, which is what `FAKE_MAILER_DELAY_SECONDS` exists for.

**Q. Deeper.** Give me a property Hypothesis found something in.

**A.** Property 9, the "no stale version is ever sent" invariant, modelled as a sequence of operations. It shrank to `['run_worker', 'move_date']` and showed my assertion was wrong, not the code: a reminder sent at version 1 is still correct after a later edit moves the deadline to version 2, because the invariant is about state at send time and I had written it about final state. It also found two real bugs, both now fixed with regression tests: re-subscribing could not restore reminders because `ON CONFLICT DO NOTHING` matched the cancelled rows the unsubscribe had left, and the backfill filtered deadlines by cohort but never re-checked the student's own eligibility, so an unverified address could acquire queued reminders.

#### Chain 9: No CORS

**Q.** I notice there is no CORS middleware anywhere. Is that an oversight?

**A.** No, it is the point of the nginx configuration. nginx serves the built React bundle and reverse-proxies `/api/*` on the same origin, so the browser only ever talks to one origin and never sends a preflight. There is nothing for CORS to permit. Adding the middleware would only create a way to weaken that later.

**Q. Follow-up.** How do you stop someone adding it in six months?

**A.** `tests/test_single_origin.py` asserts that `CORSMiddleware` is not in the app's middleware stack, that the strings `CORSMiddleware` and `allow_origins` appear nowhere under `api/`, and that no `Access-Control-*` header comes back from a request. If someone pastes in a permissive CORS block to fix a symptom, the build fails and tells them why. The docstring on that test says the reason out loud.

**Q. Deeper.** What else does the single origin buy you?

**A.** It is what makes the cookie choice possible. A cross-origin API would force `SameSite=None`, which reopens the cross-site request path and then needs CSRF tokens to close it again. One origin means `SameSite=Strict` works, which means no CSRF library, no token endpoint, and no double-submit pattern. It also means one TLS certificate and one Content-Security-Policy, and the CSP in the Caddyfile can be `default-src 'self'` with no exceptions beyond inline styles, because the bundle loads no third-party script, font or frame.

#### Chain 10: Deployment

**Q.** How do you deploy this?

**A.** `make deploy`, which runs `infra/deploy.sh` on the VM. It pulls, builds, starts the database, checks the credentials with one connection, recreates and runs the migration container, restarts the application, and then polls the public `/api/health` until it answers. The order is the part that matters: migrations must land before the new API and worker start, and the worker must not be running old code against a new schema.

**Q. Follow-up.** Why does it check the credentials separately before migrating?

**A.** Because that failure happened to me and cost real time. Postgres reads `POSTGRES_PASSWORD` only when it initialises an empty data directory, so after that the password in the volume wins and changing `.env` has no effect at all. Without the check, the symptom is a ninety-line SQLAlchemy traceback out of the migration container. With it, you get four lines naming the user, explaining that the volume holds the old password, and giving both recovery paths: `ALTER USER` to keep the data, or `down -v` to discard it.

**Q. Deeper.** What else bit you on that first deploy?

**A.** The same secret living in two places. `POSTGRES_PASSWORD` and a hand-written `DATABASE_URL` were two sources of truth and they diverged. `DATABASE_URL` is now gone from `.env.example`, the DSN is assembled in `api/config.py` from the components with the user and password percent-encoded, and Alembic reads the same assembly rather than the raw variable. The percent-encoding matters on its own: a password containing `@` makes the DSN parser read everything after it as the host, and you get an authentication error against a host that does not exist, which points nowhere near the cause.

### 7.7 STAR stories

Four incidents from this repository. Each one is in the code or the commit history, and I can show the file.

#### Story 1: Hypothesis shrank a timezone bug out of a test strategy

**Situation.** The property tests draw their inputs from shared Hypothesis strategies in `tests/strategies.py`, and several properties about cohort conversion need two instants inside the same academic session, because a student's year of study only holds fixed within one session. I had written that strategy as a UTC window: generate datetimes between 2026-07-01 00:00 and 2027-06-30 23:59 and tag them UTC. Property 1 then failed on an input pair, and Hypothesis shrank it to `a = 2026-07-01 00:00 UTC` and `b = 2027-06-30 19:00 UTC`.

**Task.** Work out whether the conversion function was wrong or the test was, and fix whichever was actually broken rather than whichever was easier to change.

**Action.** I traced both values through `academic_year_start`, which resolves the instant into IST before comparing the month against July. 2026-07-01 00:00 UTC is 05:30 IST on 1 July, inside the session. 2027-06-30 19:00 UTC is 00:30 IST on 1 July 2027, which is the first half-hour of the *next* session. So the two instants were in different sessions and the conversion was right to disagree about them. The defect was in the strategy: the window was defined in UTC while the boundary it was meant to respect is an IST calendar date, so a UTC-defined window leaks five and a half hours past the boundary at both ends and straddles the very thing it was built to exclude. I rewrote the strategy to build the window in IST and convert, `st.datetimes(...).map(lambda v: v.replace(tzinfo=IST).astimezone(UTC))`, and left a comment stating that 30 June 19:00 UTC is already 1 July in India so nobody reverts it.

**Result.** The property passed for every generated input, and the same IST-first window now feeds every property that needs a single session, so the fix propagated rather than being patched per test. More usefully, it taught me what the real rule is: any window whose boundary is a local calendar date has to be built in that local zone and converted, never defined in UTC and hoped over. The same reasoning is why `send_at` is computed from the deadline's IST calendar date rather than its UTC one.

#### Story 2: Two sources of truth for the database password

**Situation.** On the first deployment to the VM, every container that touched Postgres failed to authenticate as user `campus`, while `.env` plainly contained the password. The stack had worked locally for weeks.

**Task.** Find out why the credential was wrong, and make the class of failure impossible rather than fixing the one instance.

**Action.** There were two problems stacked on each other. The first was that `POSTGRES_PASSWORD` and a hand-written `DATABASE_URL` were two separate variables holding the same secret, and they had diverged, so Postgres was initialised with one value and the application was connecting with another. The second is a Postgres behaviour I did not know: the server reads `POSTGRES_PASSWORD` only when it initialises an empty data directory, and on every later start the password already stored in the volume wins, so editing `.env` and restarting changes nothing. I removed `DATABASE_URL` from `.env.example` and made `api/config.py` assemble the DSN from `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST` and `POSTGRES_PORT`, with the user and password percent-encoded through `quote(..., safe="")`, because a password containing `@`, `/`, `:` or `#` otherwise corrupts the DSN and surfaces as an authentication error against a host that does not exist. `DATABASE_URL` stays as an explicit override for an external database. Alembic reads the same assembly rather than the raw variable. Then I added step 4 of `infra/deploy.sh`, which opens one `psql` connection before migrations run and, on failure, prints four lines explaining that the volume holds the old password, with both recovery paths spelled out: `ALTER USER` to keep the data, or `down -v` to discard it.

**Result.** One secret, one place, and a deploy that diagnoses the remaining case in four lines instead of a ninety-line SQLAlchemy traceback from inside the migration container. `tests/test_database_url.py` covers the assembly, including the percent-encoding, and `tests/test_env_example.py` asserts `.env.example` lists every variable the config reads. The deploy script now fails before touching anything if any required secret is blank.

#### Story 3: nginx cached a container address and served 502s

**Situation.** After recreating the `api` container on the VM, every request through `/api/` returned 502 while the API container itself was healthy and answering on its own port. Restarting nginx fixed it, which is the shape of answer that tells you it is not the API's fault.

**Task.** Find out why a healthy upstream looked dead to the proxy, and fix it so recreating a container never needs a second container restarted.

**Action.** The cause is in nginx rather than in Docker. With a literal upstream like `proxy_pass http://api:8000`, nginx resolves the name once at startup and caches the address for the life of the worker process. Docker gives the recreated container a new address, so nginx keeps proxying to an address nobody answers until it is restarted. The fix in `infra/nginx.conf` is to defer resolution to request time: point `resolver` at Docker's embedded DNS on `127.0.0.11` with `valid=10s`, put the upstream in a variable with `set $api_upstream http://api:8000`, and `proxy_pass $api_upstream$request_uri`. The `$request_uri` is not decoration. When `proxy_pass` contains a variable, nginx stops appending the location's URI, so dropping it silently strips the `/api` prefix and every call 404s, which is a second bug wearing the first one's clothes.

**Result.** Recreating the API no longer takes the site down and no longer needs nginx restarted, which makes `deploy.sh` safe to re-run. The reasoning is written into the config file as a comment rather than only in the commit message, because the next person to simplify that line back to a literal upstream will be reading the config. It is also one of the seven entries in the README troubleshooting section, each of which is a failure that happened on a real deploy and cost real time.

#### Story 4: A healthcheck that graded a redirect chain

**Situation.** The `caddy` container reported `unhealthy` on the live deployment while the site served perfectly over HTTPS the whole time. `docker inspect` showed a `FailingStreak` of 300, and the probe output was an SSL alert followed by a connection reset. The probe had never passed, not once.

**Task.** Work out what the probe was actually measuring, and fix the class of mistake rather than the single probe.

**Action.** The healthcheck requested `http://127.0.0.1:80/`, and Caddy answers port 80 with its automatic HTTP-to-HTTPS redirect. `wget --spider` followed that redirect to `https://$SITE_DOMAIN/`, which loops straight back into Caddy, and that handshake carried no usable SNI, so it died with `tlsv1 alert internal error`. The probe was grading the redirect chain rather than liveness, and could never have succeeded. I added a dedicated `http://:80` site block to `infra/Caddyfile` that matches `/healthz` and responds `200 ok`: no upstream dial, no disk, no TLS, excluded from the access log because it runs every 30 seconds forever, and with everything else on port 80 still redirecting so the fix does not weaken the redirect for real traffic. Certificate issuance is unaffected, because Caddy answers the ACME HTTP-01 challenge ahead of any user-defined handler. Then the prescribed flag turned out not to exist: `--max-redirect=0` is a GNU wget option, and the stock `caddy:2.8-alpine` and `nginx:alpine` images ship BusyBox wget, which exits 1 with `unrecognized option` when given it. That is indistinguishable from a failing probe, so writing the flag against the stock image would have replaced a wrong probe with a broken one. Both images now install GNU wget, 428 KiB, and assert at build time that the flag is accepted, which is why Caddy is built from `infra/Dockerfile.caddy` rather than pulled. I also changed the redirect from `permanent` to `308`, because the Caddyfile's `permanent` means 301 and 301 allows a client to rewrite a POST as a GET, so an `http://` POST to `/api/*` would arrive as a GET and fail somewhere far from the cause.

**Result.** The probe passes and now tests the thing it names. This was the third healthcheck in the project aimed at the wrong target, after one that used `localhost` and resolved to `::1` while nginx bound only `0.0.0.0`, and a `migrate` service that diverged by image tag, so I closed the class from both ends. `tests/test_healthchecks.py` parses both compose files and the Dockerfile `HEALTHCHECK` instructions and asserts every HTTP probe names `127.0.0.1` explicitly and passes `--max-redirect=0`, covering both kinds of file so the rule cannot be dodged by moving a probe between them. A new CI job starts the real production overlay and waits for every container declaring a healthcheck to report healthy, which is how a probe reached a failing streak of 300 without anything going red in the first place.

### 7.8 Trade-offs and limitations to volunteer before being asked

Every item here is in the README's known limits. Volunteering them is cheaper than having them found, and each one is paired with the fix I would actually make.

**Delivery is at-least-once, not exactly-once.** A crash between a successful provider call and the commit that records it duplicates exactly one email. The pre-send gate and the conditional terminal write narrow the window and cannot close it, because the provider has no idempotency key. *Fix:* a provider that accepts an idempotency key, with the key derived from the reminder id and version, plus a `provider_message_id` column written before anything else so an ambiguous timeout can be reconciled against the provider's own records instead of retried blind.

**There is no session revocation.** No server-side session table, no refresh token, so a stolen cookie stays valid until `SESSION_TTL_SECONDS` elapses, which defaults to seven days. Logout clears the browser's copy only. *Fix:* a `token_epoch` integer on `users`, included in the JWT and compared on every request. Logout-everywhere, a password reset, and an admin disabling an account increment it. It costs one column and one comparison against a row `get_current_user` already loads.

**A password reset does not sign other sessions out.** Same root cause, worse consequence, because a reset is exactly when a user expects everything else to be logged out. If the reset follows a suspected compromise, the honest advice today is to wait out the TTL. *Fix:* the same token epoch, incremented in the reset confirm handler.

**Rotating `UNSUBSCRIBE_SECRET` invalidates every unsubscribe link ever mailed.** Unsubscribe tokens never expire, deliberately, because a link that stops working is the one failure mode that is never acceptable in a reminder email. The cost is that the secret is effectively permanent. *Fix:* dual-secret verification, accepting both the old and new secret for as long as old mail might still be opened, which turns rotation from a breaking change into a scheduled one.

**Mail goes out through a shared sending reputation.** Brevo's free tier verifies a sender address rather than a domain, which is what lets this project send to arbitrary classmate addresses without owning a domain, and the consequence is no SPF or DKIM alignment on a domain I control. Some mail lands in spam, and for a reminder service that is a product failure rather than a cosmetic one. *Fix:* buy a domain, authenticate it with the provider so DKIM signs with a key on that domain, publish SPF and a DMARC policy, and move `MAIL_FROM_EMAIL` onto it. About ₹1,000 a year and an afternoon.

**The free tier allows 300 sends a day.** One deadline for a 200-student cohort is 400 reminders across two offsets, so a single deadline can exceed a day's quota. *Fix:* a paid plan, and independently a per-day send budget in the worker so the quota is consumed predictably rather than exhausted by the first large fan-out of the morning, with the remainder deferred instead of burned as failures.

**Backups are local disk only.** `infra/backup.sh` writes a gzipped dump to `backups/` on the same VM and keeps 14 days. That protects against a bad migration or a mistaken `DELETE`, and not at all against losing the VM or the disk. The script says so in its own header. *Fix:* push each dump to object storage off the box, and test a restore on a schedule, because an untested backup is a belief rather than a backup.

**One VM is a single point of failure.** Postgres, the API, the worker, nginx and Caddy all run on one Azure B2ts_v2. If it goes, everything goes. *Fix,* in the order I would actually spend money: managed Postgres with point-in-time recovery first, because data loss is the only irreversible failure; off-box backups second; a second application host behind a load balancer last, since an hour of downtime on a campus reminder service costs far less than an hour of lost data.

**No pagination.** Both list endpoints cap at 200 rows and the client cannot tell when it was truncated. *Fix:* keyset pagination on `(due_at, id)` for deadlines and on the last attempt timestamp for reminders, with a cursor in the response.

**No observability beyond logs and healthchecks.** I can answer "is it up" and "what happened to this reminder". I cannot answer "is it getting slower" or "how many sends failed this week" without running SQL by hand. *Fix:* a `/api/metrics` endpoint exposing reminder counts by status and the age of the oldest `pending` reminder, scraped from off the box. Queue age is the single number that predicts failure here, because it rises before anyone notices mail has stopped.

### 7.9 Questions to ask the interviewer

1. How do you handle at-least-once delivery in your own pipelines? Do consumers deduplicate, or is the producer idempotent, or do you accept the duplicates and tell users?
2. Where does your scheduled or deferred work live today, and if it is a broker, what was the signal that moved you off a database table? I am curious whether it was contention, consumer fan-out, or operational preference.
3. What does on-call look like for the services this team owns, and what is the one alert that actually wakes someone? I want to know which number you treat as the leading indicator.
4. When a correctness bug reaches production here, what does the fix look like? Specifically, does a regression test against the real dependency come with it, or is that a separate ticket?
5. How do you run database migrations against a live system, and has a migration ever needed to be rolled back? I have only ever done this with four containers on one box, so the shape of it at your size is genuinely unknown to me.
6. How much of your test suite runs against real infrastructure versus mocks or in-memory substitutes, and where did you draw that line?
7. For a junior engineer joining this team, what does the first three months look like in terms of what you expect them to own? I would rather hear the real answer than a generous one.
8. What is the thing in the current codebase that everyone agrees is wrong and nobody has had time to fix? I find that answer tells me more about a team than the architecture diagram does.

### 7.10 Red flags in this repository, and how I would address them

An interviewer reading the repository carefully will find these. I would rather raise them myself.

**The `.kiro/` directory shows this was built with an AI coding agent against a written spec.** That is accurate and I say so plainly. The commits are phase-numbered because the task list is phase-numbered. What I own is the specification, the phase sequence, every design decision the spec records, and the diagnosis of all four incidents in section 7.7, which happened against a live VM and were debugged from logs and `docker inspect` output. The way to check that claim is to ask me why any line in here is the way it is, and I can answer for the claim query, the gate, the index choices, the config assembly and the healthcheck rules without opening the file. What I would not claim is that I typed every line.

**The README's testing section is stale.** It says 278 backend tests, 35 frontend tests and nineteen properties. The suite today has 331 backend test functions across 33 files, 55 frontend tests and 20 properties. Counts written into prose rot, and this is the proof. I would delete the numbers from that paragraph rather than keep chasing them, and leave the counts in the one place that is regenerated rather than remembered.

**Three workers appears in the README while production runs one replica.** Three is the measured load-test topology, which is where 155/s and the crash-recovery figures come from, and `docker-compose.prod.yml` sets `replicas: 1` with a comment explaining that a few hundred reminders a day needs one worker. It reads as a contradiction until you find the comment. I would state the deployed topology next to the measured one in the README so nobody has to find it.

**The measured numbers come from one machine.** Docker Desktop on Windows, PostgreSQL 16.16, a `FakeMailer` that does no network I/O, and a claim batch of 25. The throughput figures say what the claim and commit path sustains, and they say nothing about what a real provider sustains, because the real bottleneck in production is an HTTP call to Brevo that the fake mailer does not make. I quote them as what they are, which is a correctness result with a throughput number attached, not a capacity plan.

**Dates in the repository are inconsistent with a student timeline.** The initial migration carries a `Create Date` of 2026-12-25 and `ADMISSION_YEAR_MAX` is 2100. The first is a generated header I did not correct and would simply fix. The second is deliberate: the CHECK constraint is a sanity bound to catch a typo like 20024, not a prediction about the college's lifespan.

**There are suppressions in a `mypy --strict` codebase.** In the application code there are five: four `# type: ignore[arg-type]` comments where an ORM string column meets a Pydantic `Literal`, two in `api/routers/deadlines.py` for `branch` and `status` and two in `api/routers/auth.py` for `role` and `branch`, plus one in `api/routers/verification.py` where the mailer is passed as `object`. There is also a `rows: Any` in each of the two list endpoints, and a scoped `disallow_untyped_decorators = false` for the test package. The test suite carries more, mostly where a Hypothesis-generated dict is splatted into a typed constructor. The decorator override I defend, because Hypothesis rewrites signatures and strict mode cannot follow it. The `Any` annotations are the weakest typing in the project and the right fix is a typed row model, not a suppression. Claiming "strict and clean" without mentioning them would be the actual red flag.

**The smoke scripts are PowerShell and will not run in CI.** `smoke_journey.ps1`, `smoke_origin.ps1` and `smoke_reset.ps1` exist because I develop on Windows. They test things the pytest suite does not, including the real path through nginx and a real emailed token, and they run nowhere except my machine. I would port them to Python with `httpx` so they run in the same place as everything else.

## 8. Scaling and future work

### 8.1 What breaks first at 100x traffic

The provider breaks first, and it breaks immediately. Brevo's free tier allows **300 emails a day**. Every signup costs one verification message and every reminder costs one more, so the current ceiling is a few hundred students. At 100x that is roughly 30,000 messages a day and the free tier is gone on day one. The fix is money, not engineering: a paid Brevo plan, or a move to Amazon SES, which is a new module implementing the `Mailer` protocol and one line in `api/main.py:build_mailer`.

The worker is nowhere near its limit when that happens. The measured clean run is **1,000 reminders in 6.44s at 155/s** with three replicas, and the 10,000-reminder run held **104.78s at 95/s**. At 155/s three workers could in principle push 13.4 million messages a day. The provider allows 300. The gap is four orders of magnitude, which is why "what breaks first" has an unglamorous answer.

Reminders do not arrive evenly, which is the part worth saying out loud. Every reminder for a given day fires at 09:00 IST, so 30,000 messages a day is one burst of 30,000, not 0.35 a second. At the measured 95/s that burst drains in about 316 seconds. That is acceptable for a 09:00 reminder. It would not be acceptable for anything time-critical, and it is the reason `send_at` is a date-anchored instant rather than a promise about latency.

After the provider, in order:

1. **Memory.** 1 GiB with `max_connections=20` and a 144M worker cap. Adding replicas to drain the burst faster costs 144M each, and the limits already sum to 752M. The third replica does not fit. Fixing this is a bigger VM, which is a resize and a reboot, not a redesign.
2. **The claim query.** All replicas serialise on the same two partial indexes, `reminders_due_idx` and `reminders_lease_idx`. `SKIP LOCKED` keeps them off each other's rows, but every claim still scans the same index and writes the same pages. Past roughly ten replicas the contention is visible.
3. **Table bloat.** Every claim writes the row twice, and versioned re-fan-outs add generations of `cancelled` rows. At 100x, `reminders` grows by around 60,000 rows a day and autovacuum on a 0.5-CPU budget becomes something to watch. Partitioning by month, or archiving terminal rows, is the answer.
4. **The list endpoints.** `LIST_LIMIT` is 200 and there is no pagination. At 100x an admin cannot see their own data. This is the first user-visible break, and it is pure feature work.
5. **Disk.** Dumps, Caddy logs and WAL on one unmonitored volume. Nothing reports it until writes fail.

### 8.2 Fan-out at 100,000 students

Two offsets times 100,000 students is **200,000 reminder rows per deadline**, written by two `INSERT ... SELECT` statements inside the admin's HTTP request transaction. The statement count stays at two, which is the thing the set-based design bought. Everything else about it is now wrong.

That transaction holds locks and generates WAL for every one of those rows, plus index maintenance on `reminders_identity_key`, `reminders_due_idx` and `reminders_lease_idx`. nginx gives the request 30 seconds via `proxy_read_timeout`. A 200,000-row insert on a 1 GiB box will not reliably finish inside it, and a timeout leaves the admin unsure whether the deadline exists while the transaction keeps running.

Three options, in the order I would try them.

**Chunk it, still synchronously.** Keyset-paginate the `SELECT` over `users.id` and commit every few thousand rows. `ON CONFLICT DO NOTHING` already makes a re-run safe, so a partial failure is recoverable by repeating. The deadline and its first chunk can still share a transaction, which keeps the "a deadline without reminders never exists" invariant for the part that matters.

**Move the fan-out off the request path.** Insert the deadline, insert one `fanout_jobs` row describing the work, and return 201. A worker claims that job with the same `FOR UPDATE SKIP LOCKED` pattern already in `worker/claim.py` and does the chunked insert. This reuses the mechanism the system already proves under test, which is the strongest argument for it. The cost is a visible delay between creating a deadline and its reminders existing, which means the admin UI must show the job's state.

**Stop materialising reminders at all.** Compute the recipient set at send time by joining `deadlines` to `users` on the cohort predicate, and record only what was sent. This removes 200,000 rows per deadline entirely. It also removes per-row retry, per-row cancellation and the pre-send version gate, which are the features the row materialisation exists to provide. I would not take this one without a much stronger reason than row count.

### 8.3 What to refactor first

Moving the fan-out off the request path, for the reason in 8.2: it is the only unbounded unit of work on a user-facing request, and its upper bound grows with enrolment rather than with usage. Everything else on the request path reads at most 200 rows.

Second, pagination on both list endpoints. `LIST_LIMIT = 200` is a deliberate stand-in for pagination, and the comment in `list_deadlines` says an unbounded payload is worse than a truncated one. That is true and it is still a truncated payload.

Third, a seam for notification channels. `api/mailer/base.py:Mailer` is already a one-method `Protocol` and `BrevoMailer` is referenced only in its own module and in `build_mailer`. Email is still assumed in the shape of the data: `reminders` has no channel column and `delivery_logs` has no channel column. Adding one before a second channel is needed is cheaper than adding it after.

I would not refactor the claim query. It is the part with the most tests, the clearest invariants and the measured numbers behind it.

### 8.4 Security hardening

**Session revocation, first.** There is no server-side session table and no refresh token, so a stolen cookie stays valid until `SESSION_TTL_SECONDS` elapses, seven days by default. `POST /api/auth/logout` clears the browser's copy only. A password reset does not sign other sessions out either, which follows from the same absence. The cheap fix is a `token_epoch` integer on `users`, included in the JWT and compared in `api/deps.py:get_current_user`. Incrementing it invalidates every token for that user at once, which covers logout-everywhere and password reset, at the cost of nothing, since `get_current_user` already loads the user row on every request. A full session table buys per-device revocation and costs a write per login.

**Secret rotation.** `JWT_SECRET` can be rotated today at the price of signing everyone out, which is acceptable. `UNSUBSCRIBE_SECRET` cannot. Unsubscribe tokens never expire by design, because a link that stops working is the one failure mode that is never acceptable in a reminder email, so rotating the secret invalidates every unsubscribe link ever mailed. The fix is a dual-secret verification window: accept both the old and the new secret for as long as old mail might still be opened, sign with the new one only. That needs a second variable and a small change in `verify_unsubscribe_token`, and it is the only way the secret stops being permanent.

**Content-Security-Policy.** Caddy already sends one: `default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`. Two gaps remain. `style-src` still allows `'unsafe-inline'`, which should become hashes or nonces once the inline styles are inventoried. And `infra/nginx.conf` sets `X-Content-Type-Options`, `X-Frame-Options` and `Referrer-Policy` but no CSP, so anything reaching nginx without passing through Caddy has none. Moving the CSP into nginx, where the bundle is actually served, puts it on every path.

**Dependency scanning.** The dependency policy test pins versions and forbids unapproved packages, which bounds what is installed, not whether it has a known vulnerability. Adding `uv pip audit` and `npm audit --audit-level=high` as CI steps, plus Dependabot on both lock files, closes that. The exact pins make the upgrades mechanical.

**Also worth doing:** rate-limit the authenticated endpoints, which are unlimited today while login, signup, verification resend and password reset are limited.

### 8.5 Observability

Today there are structured logs and healthchecks. That is all. The worker logs one line per reminder as `reminder %s -> %s`, Caddy writes a JSON access log that rolls at 10 MiB keeping 5 files, Postgres logs statements over 1,000 ms, and three containers report healthy or not. There are no metrics, no dashboards, no alerts and no traces. Nobody is paged when anything fails.

In order, with the question each signal answers:

1. **Host disk and memory check.** Answers: will the box fall over tonight? This is first because it is the failure mode with no detection path at all today, and the cheapest possible version is a cron job that emails when the root filesystem crosses 80%.
2. **Queue age.** The oldest `pending` reminder whose `next_attempt_at` is in the past, as a single number. Answers: is mail actually flowing? One query against `reminders_due_idx`, and it catches a dead worker, a stuck lease and a database problem with the same signal.
3. **Delivery failure rate.** Failed over total `delivery_logs` rows in the last hour. Answers: is the provider healthy, or are we burning retries? This is the difference between "the provider is down" and "one address is bad", which the admin failure view shows one row at a time.
4. **API error rate and latency.** Answers: are users seeing failures? Caddy's JSON log already carries status and duration, so this is aggregation rather than instrumentation.
5. **Alerting on the first three.** A signal nobody looks at is a log line. This is the step that turns the preceding items into observability rather than data.
6. **Tracing, last.** Answers: where did this one request spend its time? With five components and one database, this earns its keep far later than the others.

### 8.6 Features next, and how each would be built

**Per-deadline `days_before`.** Today the offsets are the module constant `DAYS_BEFORE = (7, 1)` in `api/constants.py`, read by `fan_out_deadline` and `backfill_student`. The change is a `smallint[]` column on `deadlines`, defaulting to `{7,1}`, with a CHECK keeping values non-negative. Both fan-out functions loop over the deadline's own offsets instead of the constant. Changing the offsets must bump `version`, exactly as a date change does, so the existing cancel-and-refan path handles the rest and the pre-send gate keeps stale rows from being sent.

**Pagination.** Keyset pagination on `(due_at, id)`, which both list queries already order by, returning a `next_cursor` instead of a page number. Keyset rather than `OFFSET` because offset pagination re-scans and skews when rows are inserted between requests. `LIST_LIMIT` stays as the maximum page size. Property 15 already asserts that list endpoints are ordered and bounded, so the property gains a cursor rather than being rewritten.

**SMS or WhatsApp.** A `Notifier` protocol beside `Mailer`, a `channel` column on `reminders` and on `delivery_logs`, and a fan-out that inserts one row per student per offset per enabled channel. The unique index becomes `(deadline_id, user_id, deadline_version, days_before, channel)`. The claim query does not change at all, which is the payoff of having the queue be rows rather than a broker topic per channel. The real work is not the code: WhatsApp needs template approval and a per-message cost, and a phone number needs verification the way an email address does today.

**Deadline reactivation.** Cancellation is final today and `replace_deadline` returns 409 on a cancelled deadline, with the message to create a new one. Reactivation means setting `status = 'active'`, bumping `version`, and running `fan_out_deadline` at the new version. The subtlety is the already-sent rows at the old version: they must not be re-sent, and the fan-out's `send_at <= now` skip already handles offsets whose moment has passed. The gate handles the rest.

**An import path for notices.** The highest-value feature and the least certain. Draft-first is the only safe design: an admin uploads a notice, a parser proposes deadlines with title, date and cohort, and nothing is created until the admin confirms each one. Fan-out is irreversible from the student's point of view, since a wrongly dated deadline emails everybody, so the confirmation step is what keeps a parsing error from becoming an email.

### 8.7 When to leave PostgreSQL for a broker

Not on throughput headroom, and not on principle. The signal is a number, and it is **sustained demand above 1,000 claims a second, or needing more than about 20 worker replicas to keep queue age inside one poll interval.**

That figure comes from the measured ones. Three replicas sustained 155/s on a laptop against a local database and 95/s at 10,000 reminders. Replica count buys throughput until contention on the two partial indexes takes it back, which on this hardware starts mattering in the low tens of replicas. Above that, the work stops being "claim a row" and starts being "coordinate claimers", which is the problem a broker is actually built for.

Two other signals would also do it, and both are about shape rather than volume. If the system needs fan-out to many independent consumers of the same event, PostgreSQL stops being a natural fit and Kafka starts being one. If the workload needs sub-second delivery after enqueue, polling becomes the wrong mechanism, and the first step there is `LISTEN/NOTIFY` rather than a broker.

Until one of those is true, the answer to "why not a real queue?" is that this is a real queue. It is durable, it is transactional with the data it describes, it recovers from a `SIGKILL` without operator action, and it has the measured numbers and the property tests to say so.

## 9. Glossary and quick reference

### 9.1 Glossary

Terms are grouped by area. Each definition says what the thing is and, where it applies, where it
shows up in this repository.

#### Domain terms

- **Admission year.** The four-digit batch year a student joined in, stored in
  `users.admission_year`. Immutable. Chosen over year of study because a batch year never goes
  stale.
- **Study year.** A student's current year of study, 1 to 4. Spoken by the API and the UI, never
  stored. Derived from admission year at the query boundary by
  `api/timeutil.py:study_year_from_admission_year`.
- **Academic year start.** The calendar year in which the current Indian academic session began:
  the current year if the IST month is July or later, otherwise the previous year. Computed by
  `api/timeutil.py:academic_year_start`.
- **Cohort.** The audience of a deadline, expressed as a `(branch, target_admission_year)` pair
  where `NULL` in either position means "all". Gives four targeting shapes from two nullable
  columns.
- **Fan-out.** Creating one reminder row per matching student for a deadline, performed as a
  single `INSERT ... SELECT` in `api/fanout.py:fan_out_deadline`. Not a loop in Python.
- **Backfill.** Fan-out run from the student side: given one student, create reminders across
  every active future deadline that admits them. Used on verification, re-subscribe and after a
  cohort change.
- **days_before.** The offset in days at which a reminder fires, fixed at `(7, 1)` in
  `api/constants.py:DAYS_BEFORE`.
- **Send hour.** 09:00 IST, the clock time at which reminders fire, deliberately not the
  deadline's own time. A deadline due at 23:59 should not generate a reminder at 23:59.

#### Queue and concurrency terms

- **Job queue.** A durable list of work items that producers add to and consumers take from. Here
  the `reminders` table is the queue; there is no separate broker.
- **Claim.** Taking exclusive ownership of a batch of due reminders. Performed by the single
  statement in `worker/claim.py:CLAIM_SQL`.
- **Lease.** A time limit on ownership, stored in `reminders.claimed_until`. If the owner dies
  without finishing, the lease lapses and the row becomes claimable again. This is what makes
  crash recovery work without a supervisor.
- **`FOR UPDATE`.** A PostgreSQL clause that takes a row-level write lock on each selected row for
  the duration of the transaction.
- **`SKIP LOCKED`.** Modifier that makes a locking read skip rows another transaction already
  holds instead of waiting for them. Turns a queue table into something several workers can share
  without blocking each other.
- **MVCC, multi-version concurrency control.** PostgreSQL's model where writers create new row
  versions rather than overwriting, so readers never block writers. The reason a long-running
  read does not stall the worker loop.
- **At-least-once delivery.** A guarantee that a message is delivered one or more times. The
  window here is a crash between a successful provider call and the commit that records it.
- **Exactly-once delivery.** Delivery with no duplicates. Requires either a provider-side
  idempotency key or a distributed transaction, neither of which is available here.
- **Idempotent.** An operation that produces the same result when applied more than once. The
  fan-out is idempotent through `ON CONFLICT DO NOTHING` against the unique reminder index.
- **Pre-send gate.** The re-read of reminder status and parent deadline version and status
  immediately before the mail call, implemented in `worker/send.py:evaluate_gate`.
- **Terminal status.** A reminder status from which no transition is possible: `sent`, `failed`
  or `cancelled`.
- **Compare-and-set.** Writing only if the current value matches an expected one. Here,
  `UPDATE ... WHERE id = :id AND status = 'claimed'`, so a concurrent cancellation wins the row.

#### Database terms

- **`timestamptz`.** PostgreSQL's timestamp-with-time-zone type. Stores an absolute instant in
  UTC. Every timestamp in this schema uses it; local time is never stored.
- **Index.** An auxiliary structure that lets the database find rows without scanning the table.
- **Partial index.** An index covering only the rows matching a predicate, for example
  `reminders_due_idx ON reminders (next_attempt_at) WHERE status = 'pending'`. Smaller and
  cheaper to maintain, and usable only when the query's predicate implies the index's.
- **Expression index.** An index on the result of an expression rather than a bare column, for
  example `users_email_lower_key` on `lower(email)`, which gives case-insensitive uniqueness
  without the `citext` extension.
- **Composite index.** An index on more than one column, where column order decides which
  prefixes of a query can use it.
- **CHECK constraint.** A table-level rule the database enforces on every write, for example
  `users_role_cohort_check`, which requires a student to have both branch and admission year and
  an admin to have neither.
- **Foreign key.** A constraint that a column's value must exist in another table's key.
- **Migration.** A versioned, replayable schema change. Managed here by Alembic in
  `migrations/versions/`.
- **Transaction.** A unit of work that commits or rolls back as a whole.
- **Flush.** Sending pending ORM changes to the database without committing, so later statements
  in the same transaction can see them. Used in `api/routers/deadlines.py` to get a generated
  deadline id before fan-out.
- **Identity map.** SQLAlchemy's guarantee that one row maps to one Python object within a
  session.
- **Connection pool.** A set of reused database connections. Configured in `api/db.py` with
  `pool_pre_ping=True`, which costs one round trip per checkout and buys immunity to connections
  killed by a database restart.
- **N+1 query.** Fetching a list and then issuing one query per element. Avoided here because the
  hot paths are single set-based statements.

#### Web and security terms

- **ASGI.** Asynchronous Server Gateway Interface, the Python standard that lets a framework
  handle concurrent requests on one thread. FastAPI speaks it; Uvicorn implements it.
- **Dependency injection.** Declaring what a handler needs and letting the framework supply it.
  FastAPI's `Depends`, used throughout `api/deps.py`.
- **JWT, JSON Web Token.** A signed token carrying claims. Signed here with HS256 and PyJWT,
  carrying `sub`, `role`, `iat` and `exp`.
- **HMAC.** A keyed hash used to prove a message was produced by a holder of the secret. Used for
  unsubscribe tokens so a link clicked from an inbox needs no session.
- **httpOnly cookie.** A cookie JavaScript cannot read, which removes token theft by cross-site
  scripting.
- **SameSite=Strict.** A cookie attribute that stops the browser sending the cookie on any
  cross-site request. With a single origin it is sufficient CSRF defence.
- **CSRF, cross-site request forgery.** An attack where another site causes the browser to send an
  authenticated request. Defended here by `SameSite=Strict` rather than a token library.
- **CORS, cross-origin resource sharing.** The browser protocol for permitting cross-origin
  requests. Absent here by design, because there are no cross-origin requests to permit.
- **Single origin.** Serving the front end and API from one scheme, host and port. Implemented by
  `infra/nginx.conf`.
- **Reverse proxy.** A server that accepts requests and forwards them to a back end. nginx proxies
  `/api/*` to the API; Caddy proxies everything to nginx.
- **ACME and Let's Encrypt.** The protocol and certificate authority behind automatic TLS. Caddy
  handles the HTTP-01 challenge without a cron job.
- **bcrypt.** A deliberately slow password hashing function with a tunable cost factor. Truncates
  input beyond 72 bytes, which is why `api/security.py:validate_password` enforces a byte ceiling
  rather than a character one.
- **Rate limiting.** Capping attempts per key per window. Implemented in `api/ratelimit.py` with a
  database table, committed outside the caller's transaction so a rolled-back failed login still
  counts.

#### Tooling terms

- **uv.** A fast Python package manager and resolver that produces a lockfile. Replaces pip,
  venv and pyenv here.
- **Lockfile.** An exact record of every resolved dependency version, committed so installs are
  reproducible. `uv.lock` and `web/package-lock.json`.
- **Property-based testing.** Asserting a rule that must hold for all inputs and letting the
  library search for a counterexample. Hypothesis, used for the 20 properties.
- **Shrinking.** Reducing a failing input to the smallest one that still fails, which is what made
  the July boundary bug legible.
- **Fixture.** Reusable test setup, in pytest provided by `tests/conftest.py`.
- **Healthcheck.** A command Docker runs periodically to decide whether a container is healthy.
- **Multi-stage build.** A Dockerfile that builds artefacts in one image and copies them into a
  smaller runtime image. Used by `infra/Dockerfile.web` to build with Node and serve with nginx.
- **Bind mount.** Mapping a host path into a container. Docker creates a missing source as an
  empty directory, which is why `tests/test_compose_paths.py` asserts every source exists.

### 9.2 One-page cheat sheet

Read this on the way to the interview.

#### Stack

```text
Frontend   React 18.3.1 + TypeScript 7.1.2, built by Vite 8.4.6
           react-router-dom 7.18.8, no state library, no UI kit
API        Python 3.12, FastAPI 0.169.0, Pydantic 2.14.4
           SQLAlchemy 2.1.10 async, Alembic 1.20.1, psycopg 3.3.11
Worker     Same image as the API, entry point python -m worker.loop
Database   PostgreSQL 16, also the job queue
Mail       Brevo transactional API over httpx 0.29.0
Edge       nginx 1.27 (bundle + /api proxy), Caddy 2.8 (TLS)
Runtime    Docker Compose, 5 containers, one Azure B2ts_v2 VM
Tooling    uv, ruff 0.17.8, mypy 2.5.0 strict, pytest 9.2.0, Hypothesis 6.179.0
```

#### Architecture in one picture

```text
browser ──HTTPS──> Caddy :443 ──> nginx :80 ──┬──> React bundle (static)
                     (TLS, HSTS)              └──> /api/* ──> api :8000
                                                                  │
                                           worker ──> PostgreSQL <┘
                                              │        (data + queue)
                                              └──> Brevo ──> inbox
```

#### The five decisions to lead with

1. **PostgreSQL is the queue.** One fewer moving part, and a deadline edit and its reminder
   cancellations commit in the same transaction. A broker cannot give that.
2. **Lease-based claiming.** `FOR UPDATE SKIP LOCKED` plus `claimed_until`, so workers never
   collide and a crash costs nothing but the lease duration.
3. **Versioned deadlines.** A moved date supersedes old reminders rather than mutating them, and
   the pre-send gate re-checks the version inside the send transaction.
4. **Admission year, not study year.** The stored value never goes stale, so nothing breaks every
   July and there is no promotion job.
5. **Single origin, httpOnly cookie.** No CORS at all, no token in localStorage, no CSRF library.

#### Numbers to have ready

| Thing | Number |
| --- | --- |
| Clean run | 1,000 sent, 0 lost, 0 duplicated, 6.44s, 155/s |
| Worker killed mid-run | 1,000 sent, 0 lost, 0 duplicated, 28.71s, 35/s |
| Larger batch | 10,000 sent, 0 lost, 0 duplicated, 104.78s, 95/s |
| Backend tests | 331 functions across 33 files |
| Frontend tests | 55 |
| Hypothesis properties | 20 |
| Endpoints / tables / migrations | 17 / 7 / 2 |
| Retry schedule | 1 min, 5 min, 30 min, then failed |
| Lease / poll / batch defaults | 300s / 5s / 10 |
| Brevo free tier | 300 emails per day |

#### The limitations to volunteer

- At-least-once delivery. A crash between the provider call and the commit duplicates one email.
- No session revocation. A stolen cookie stays valid until `SESSION_TTL_SECONDS` elapses.
- Rotating `UNSUBSCRIBE_SECRET` invalidates every unsubscribe link ever mailed.
- Backups are local disk on one VM, which protects against a bad migration, not against losing
  the VM.
- The README's test counts are stale against the current suite, which is a documentation bug.

#### Elevator pitch, one sentence

> A campus deadline reminder service whose scheduler I built on PostgreSQL itself, using
> `FOR UPDATE SKIP LOCKED` with leases so several workers share one queue and a worker killed
> mid-send loses nothing, measured at ten thousand reminders with zero lost and zero duplicated.

## 10. Study plan

### 10.1 Seven-day plan

Roughly 90 minutes a day. The order matters: the architecture section makes the stack chapters
legible, and the code walkthrough makes the interview answers defensible rather than memorised.

#### Day 1 — Own the pitch

- Read Section 1 end to end.
- Say the 30-second pitch out loud five times without reading it. Then the 2-minute one.
- Memorise the three measured rows in the results table. Interviewers remember numbers.
- Read Section 9.2 and keep it open as you go.

#### Day 2 — Architecture and data flow

- Read Section 2 fully.
- Redraw the component diagram and the reminder state machine from memory on paper.
- Trace both paths yourself in the code: `api/routers/deadlines.py:create_deadline` into
  `api/fanout.py:fan_out_deadline`, and `worker/loop.py` into `worker/claim.py` and
  `worker/send.py`.
- Answer out loud: why Postgres instead of Redis, and what would change your mind.

#### Day 3 — The queue, deeply

- Read Section 5 for the schema, indexes and state machine.
- Read `worker/claim.py` and `worker/send.py` line by line, with Section 4's line-by-line
  subsection beside them.
- Be able to explain `SKIP LOCKED`, the lease, the pre-send gate and the conditional terminal
  write without notes.
- Answer out loud: why can a reminder still be sent twice.

#### Day 4 — Backend stack

- Read Section 3 chapters on Python asyncio, FastAPI, Pydantic, SQLAlchemy async, Alembic and
  PostgreSQL.
- Skim the Beginner level, read Intermediate carefully, study Advanced.
- Run the suite locally and read one failing test deliberately by breaking something small.

#### Day 5 — Frontend and the security story

- Read Section 3 chapters on React, TypeScript, Vite, react-router and Vitest.
- Read `web/src/api/client.ts`, `web/src/session.tsx` and `web/src/lib/datetime.ts`.
- Be able to explain the httpOnly cookie, the single origin, why `GET /api/auth/me` has to exist,
  and why client-side guards are not security.

#### Day 6 — Operations and scaling

- Read Sections 6 and 8.
- Walk `infra/deploy.sh` and `.github/workflows/ci.yml` and be able to say what each CI job proves.
- Answer out loud: what breaks first at 100,000 students, and when would you move to a broker.

#### Day 7 — Interview rehearsal

- Work through Section 7 in order. Answer each question out loud before reading the model answer.
- Drill the ten follow-up chains in 7.6 until the third level does not surprise you.
- Rehearse the four STAR stories in 7.7 until each lands in about 90 seconds.
- Read 7.8 and 7.10 last, so the limitations are fresh and you volunteer them rather than get
  caught by them.

### 10.2 One-day cram

Four hours, in this order.

| Time | What to read | Goal |
| --- | --- | --- |
| 0:00–0:30 | Section 1 and Section 9.2 | Pitch and numbers, said aloud |
| 0:30–1:15 | Section 2, both diagrams | Draw the architecture from memory |
| 1:15–2:00 | `worker/claim.py`, `worker/send.py`, Section 4's line-by-line subsection | Defend the queue |
| 2:00–2:30 | Section 5 indexes and state machine | Answer "which indexes and why" |
| 2:30–3:30 | Section 7.1 to 7.3, and all of 7.6 | Spoken answers under pressure |
| 3:30–4:00 | Sections 7.7 and 7.8 | Stories and limitations |

### 10.3 Thirty minutes before the interview

Read only these, in this order.

1. The elevator pitch in 9.2.
2. The numbers table in 9.2.
3. The five decisions to lead with in 9.2.
4. The limitations list in 9.2, so you volunteer them first.
5. One STAR story from 7.7, whichever you tell best.

### 10.4 How to use this guide honestly

Two rules that matter more than any section here.

Do not claim a number you have not measured. Every figure in this guide comes from
`scripts/loadtest.py` or from counting the repository. If an interviewer asks about latency under
load, or deliverability, or concurrent users, the correct answer is that you did not measure it
and here is how you would.

Do not defend a decision you would not make again. Several choices in this project are
compromises for a single free VM: one worker replica, local-disk backups, a shared sending
subdomain, no observability stack. Saying "that was the right call for one VM and the wrong call
for production, and here is what I would change first" reads as judgement. Defending it as
optimal reads as inexperience.
