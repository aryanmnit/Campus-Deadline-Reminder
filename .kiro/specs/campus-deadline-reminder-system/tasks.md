# Implementation Plan

## Overview

Phases are ordered so each one is independently runnable: at the end of every phase the stack starts and something observable works. Property-test tasks map one-to-one onto the correctness properties in the design document, and each required backend and frontend test from the brief has its own task.

## Tasks

### Phase 1 — Repository, schema, migrations, Postgres

- [ ] 1.1 Create the repository skeleton: `/api`, `/worker`, `/web`, `/infra`, `/migrations`, `/scripts`, `/tests`. Run `uv python pin 3.12` and commit `.python-version`. Initialise the uv project with `requires-python = "==3.12.*"` and `pyproject.toml` pinning fastapi, uvicorn[standard], sqlalchemy, alembic, psycopg[binary], pydantic, pydantic-settings, pyjwt, bcrypt, httpx and jinja2 at exact versions, and pytest, pytest-asyncio, hypothesis, ruff and mypy as dev-only. Commit `uv.lock`, a `.gitignore` covering `.env`, `node_modules` and `.hypothesis/`, and a `.env.example` with every variable present and empty.
  - _Requirements: 20.1, 20.2, 23.4_

- [ ] 1.2 Write `api/constants.py` as the single source of the branch tuple, the study-year bounds, the admission-year range, the `DAYS_BEFORE = (7, 1)` constant and the deadline and reminder status literals. Export them in the shape both the Pydantic models and the Alembic CHECK constraints consume, so the API and the database cannot disagree.
  - _Requirements: 10.3, 21.3, 21.5, 21.9_

- [ ] 1.3 Implement `api/timeutil.py`: `academic_year_start`, `admission_year_from_study_year`, `study_year_from_admission_year` and `send_at_utc`, all using `zoneinfo("Asia/Kolkata")` with no hard-coded offset anywhere.
  - _Requirements: 1.2, 10.1, 10.5_

- [ ] 1.4 Build `tests/strategies.py` with the shared Hypothesis strategies (aware UTC datetimes, branches, study years, admission years, password candidates spanning the 72-byte boundary, user populations, deadline cohorts, reminder state tuples) and register the project Hypothesis profile in `conftest.py` with `max_examples=200`. Then write the property test for Property 1: study-year and admission-year conversion round trip, constant within an academic year and incrementing by one across the 1 July IST boundary.
  - _Requirements: 1.2, 5.2, 12.4_

- [ ] 1.5 Define the SQLAlchemy 2.x declarative models for `users`, `deadlines`, `reminders`, `delivery_logs`, `verification_tokens` and `rate_limit_events`, with `bigint` identity keys and the timestamp columns from the design.
  - _Requirements: 21.1, 21.2, 21.8_

- [ ] 1.6 Write the initial Alembic migration creating all six tables with every CHECK constraint (branch, role/cohort split, admission-year range, status domains), the unique index on `lower(email)`, the unique reminder identity index, and the three required partial indexes plus the rate-limit and deadline indexes.
  - _Requirements: 21.3, 21.4, 21.5, 21.6, 21.7, 21.9_

- [ ] 1.7 Write `infra/docker-compose.yml` with a `postgres:16` service and named volume, `infra/Dockerfile.api` on a `python:3.12-slim` base, and an explicit migration step; confirm nothing calls `metadata.create_all` at runtime.
  - _Requirements: 22.5, 22.6_

- [ ] 1.8 Add the pytest fixtures: a session-scoped fixture that starts real PostgreSQL in Docker and applies Alembic migrations, and a function-scoped transactional async session fixture. Assert the test DSN is a Postgres DSN so SQLite can never be substituted.
  - _Requirements: 23.2_

- [ ] 1.9 Write the schema-assertion integration test reading `information_schema` and `pg_indexes`: every timestamp column is `timestamptz`, every primary key is `bigint` identity, the four required indexes exist with their partial predicates, `delivery_logs` and `rate_limit_events` have `created_at` and no `updated_at`, and the migrated schema matches ORM metadata.
  - _Requirements: 21.1, 21.2, 21.6, 21.7, 21.8, 22.6_

- [ ] 1.10 Checkpoint: `docker compose up postgres` plus the migration step produces the full schema, and the schema-assertion test passes against it.

### Phase 2 — Auth, deadline CRUD, set-based fan-out

- [ ] 2.1 Implement `api/config.py` with pydantic-settings covering the database URL, `SESSION_TTL_SECONDS`, `BCRYPT_COST`, `CLAIM_BATCH_SIZE`, `POLL_INTERVAL_SECONDS`, `LEASE_SECONDS`, `MAILER_TIMEOUT_SECONDS`, `ALLOWED_EMAIL_DOMAINS`, `UNSUBSCRIBE_SECRET`, `JWT_SECRET` and the Brevo credentials, with the documented defaults, and the startup assertion that `LEASE_SECONDS >= 3 × MAILER_TIMEOUT_SECONDS`. Add a test asserting every settings field appears in `.env.example`.
  - _Requirements: 20.2, 20.3, 20.4, 20.6_

- [ ] 2.2 Write the property test for Property 17: configuration validation — startup succeeds exactly when the lease-to-timeout ratio holds, and the JWT `exp` and cookie `Max-Age` derive one lifetime from one variable.
  - _Requirements: 3.2, 20.4_

- [ ] 2.3 Implement `api/security.py`: bcrypt hashing and verification at the configured cost, JWT issue and verify with PyJWT, and the cookie helper setting `httpOnly`, `Secure`, `SameSite=Strict` and `Max-Age` from `SESSION_TTL_SECONDS`.
  - _Requirements: 1.9, 3.1, 3.2_

- [ ] 2.4 Write the property test for Property 18: a password is accepted only when it is at least 10 characters and at most 72 UTF-8 bytes, with multi-byte strings that pass the character check but exceed the byte cap rejected rather than truncated.
  - _Requirements: 1.6_

- [ ] 2.5 Implement `api/deps.py`: a `current_user` dependency reading the session cookie and a `require_admin` dependency returning `403` with no state change for non-admin callers.
  - _Requirements: 3.6, 4.5, 4.6_

- [ ] 2.6 Implement the auth router: `POST /api/auth/login` (including the `403` for unverified students and an existence-neutral `401`), `POST /api/auth/logout`, and `GET /api/auth/me` returning id, name, email, role, branch, derived study_year and subscribed.
  - _Requirements: 3.1, 3.3, 3.4, 3.5, 3.6, 3.7_

- [ ] 2.7 Implement `api/ratelimit.py` as a DB-backed window counter over `rate_limit_events`, and wire it into login (10 per 15 min per email+IP), signup (5 per hour per IP) and verification resend (3 per hour per email), returning `429` with `Retry-After` and an existence-neutral body.
  - _Requirements: 18.1, 18.2, 18.3, 18.4, 18.5_

- [ ] 2.8 Write the property test for Property 19: for every generated sequence of attempt timestamps and every (limit, window) pair, a request is rejected exactly when prior in-window events reach the limit, and out-of-window events never affect the decision.
  - _Requirements: 18.2_

- [ ] 2.9 Implement `POST /api/students`: validation of branch, study_year, password bounds and the domain allowlist, consent enforcement, study-year-to-admission-year conversion, bcrypt hashing, and the three-way existence-neutral `202` covering new, existing-unverified and existing-verified addresses.
  - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 1.10, 1.11, 1.12_

- [ ] 2.10 Implement `api/cli.py` with the `seed-admin` command reading `ADMIN_EMAIL` and `ADMIN_PASSWORD`, creating a verified admin with no branch or admission_year, exiting non-zero on a missing variable, and reporting no-op when the admin already exists. Add a test asserting no route can create a user with `role = 'admin'`.
  - _Requirements: 4.1, 4.2, 4.3, 4.4_

- [ ] 2.11 Implement `api/fanout.py` with both set-based statements: the deadline-side `INSERT ... SELECT FROM users` (one per `days_before`, skipped when the computed `send_at` is not in the future) and the student-side backfill `INSERT ... SELECT FROM deadlines` with the IST send-time expression inline, both using `ON CONFLICT DO NOTHING` on the reminder identity key. No Python iteration over users.
  - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 11.1, 11.2, 11.3, 11.4_

- [ ] 2.12 Write the property test for Property 2: `send_at` is always 09:00 IST on the IST calendar day `days_before` days before `due_at` regardless of the deadline's own clock time, and the SQL expression used by the backfill returns a value identical to the Python helper for every generated input.
  - _Requirements: 10.1, 10.3_

- [ ] 2.13 Write the property test for Property 5: the fan-out selection, the backfill selection and a reference Python predicate agree for every generated population and all four wildcard combinations, and no admin, unsubscribed or unverified user ever appears.
  - _Requirements: 8.1, 9.2_

- [ ] 2.14 Write the property test for Property 6: repeated fan-out produces the same reminder set as a single run, with no duplicate-key error.
  - _Requirements: 9.3_

- [ ] 2.15 Write the property test for Property 4: no reminder row with a `send_at` in the past exists after any fan-out or backfill operation, from either entry point.
  - _Requirements: 10.4, 11.3_

- [ ] 2.16 Implement the deadlines router: `POST` (future-only `due_at`, study-year frozen to `target_admission_year`, NULL wildcards, fan-out in the same transaction), `PUT` (full replace, `422` on a missing field, version bump only on `due_at`/branch/cohort change, cancel-then-re-fan-out, `409` on a cancelled deadline), `DELETE` (terminal cancel plus unsent-reminder cancellation in one transaction) and `GET` (cohort-scoped for students, filterable for admins, ordered by `due_at`, hard limit 200, ISO-8601 UTC output).
  - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 6.1, 6.2, 6.3, 6.4, 6.7, 6.8, 7.1, 7.2, 7.3, 7.4, 8.1, 8.2, 8.3, 8.4, 8.5_

- [ ] 2.17 Write the property test for Property 12: the shared cancellation operation maps `pending` and `claimed` to `cancelled` and is the identity on `sent`, `failed` and `cancelled`.
  - _Requirements: 6.5_

- [ ] 2.18 Write the property test for Property 15: deadline lists are ordered by `due_at` ascending, reminder lists by most recent attempt first, and neither exceeds 200 rows for any generated dataset.
  - _Requirements: 8.4, 17.4_

- [ ] 2.19 Write the property test for Property 16: every registered route path begins with `/api`, and every admin-only route returns `403` to a student session while leaving the database unchanged.
  - _Requirements: 4.5, 22.2_

- [ ] 2.20 Write the deadline integration tests: a past computed `send_at` never creates a row (required test 5); a student signing up after a deadline exists receives its future reminders (required test 6); moving `due_at` by `PUT` cancels old unsent reminders and creates new ones at the new version (required test 4); and a title-only edit leaves `version` and every reminder row untouched.
  - _Requirements: 6.3, 6.4, 6.5, 10.4, 11.1_

- [ ] 2.21 Implement `PATCH /api/students/me` accepting name, branch and study_year only, rejecting email, role, `email_verified` and `subscribed` with `422`, and on a cohort change cancelling now-unmatched pending reminders and running the backfill in one transaction.
  - _Requirements: 12.1, 12.2, 12.3, 12.4_

- [ ] 2.22 Checkpoint: with the API container running, seeding the admin, logging in, creating a deadline for a seeded cohort and listing it as a student all work end to end, and creating a deadline produces reminder rows.

### Phase 3 — Single worker and the mailer

- [ ] 3.1 Define the `Mailer` protocol with its single `send(to, subject, html, text)` operation, the shared `SendFailed` exception, and `FakeMailer` with a configurable failure rate and an in-memory outbox.
  - _Requirements: 19.1, 19.3_

- [ ] 3.2 Write the Jinja2 HTML and text templates for the reminder, verification and signup-notice emails, rendering every timestamp in IST and including the unsubscribe link placeholder in every reminder body.
  - _Requirements: 19.5, 13.1_

- [ ] 3.3 Implement `BrevoMailer` posting to the Brevo transactional endpoint over HTTPS with `httpx`, an `api-key` header from configuration and a `MAILER_TIMEOUT_SECONDS` timeout, raising `SendFailed` on any non-2xx or transport error. Select the implementation from configuration with no provider reference outside the module.
  - _Requirements: 19.2, 19.4, 19.6_

- [ ] 3.4 Write the property test for Property 3: stored UTC instants round trip to the same IST wall clock, the API serialises them as ISO-8601 UTC, and the rendered email body shows the same IST wall clock.
  - _Requirements: 8.5, 10.2, 19.5_

- [ ] 3.5 Implement `worker/claim.py` as the single `UPDATE ... SET status='claimed', claimed_until = now() + lease, attempts = attempts + 1 WHERE id IN (SELECT ... ORDER BY send_at LIMIT :batch FOR UPDATE SKIP LOCKED) RETURNING *` statement, with no select-then-update path anywhere.
  - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5_

- [ ] 3.6 Implement `worker/send.py`: the pre-send gate re-reading reminder status, deadline version and deadline status inside the send transaction immediately before the mailer call; skip-and-cancel on a stale version or inactive deadline; the terminal write conditional on the row still being `claimed`; and exactly one `delivery_logs` row per attempt.
  - _Requirements: 15.1, 15.2, 15.3, 15.4, 15.5, 16.4_

- [ ] 3.7 Write the property test for Property 8: the pre-send gate is total over every combination of reminder status, versions and parent status, returns send only in the fully-valid case, and never transitions a row out of a terminal status.
  - _Requirements: 15.2, 15.3, 15.4_

- [ ] 3.8 Implement `worker/loop.py`: startup config validation, the poll-claim-process cycle with one transaction per reminder, `POLL_INTERVAL_SECONDS` backoff on an empty batch, and graceful `SIGTERM` shutdown after the current reminder.
  - _Requirements: 20.3, 20.4_

- [ ] 3.9 Write the integration test for a single worker against `FakeMailer(failure_rate=0)`: a due reminder is claimed, sent, marked `sent`, and logged exactly once.
  - _Requirements: 14.6, 16.4_

- [ ] 3.10 Checkpoint: `docker compose up postgres api worker` delivers a seeded due reminder through `FakeMailer` and records it in `delivery_logs`.

### Phase 4 — Concurrency, retries, crash recovery

- [ ] 4.1 Implement the retry scheduling in `worker/send.py`: on failure increment `failure_count`, return the row to `pending`, clear `claimed_until`, and set `next_attempt_at` to `now()` plus 1, 5 or 30 minutes by failure number; on the third failure set `status = 'failed'`. Keep `attempts` as a claim counter, incremented only by the claim statement.
  - _Requirements: 16.1, 16.2, 16.3, 16.5, 14.8_

- [ ] 4.2 Write the property test for Property 10: the retry intervals are exactly 1, 5 and 30 minutes by failure number, `failure_count` reaching 3 sets `failed`, and no sequence of claims moves a `failed` reminder to any other status.
  - _Requirements: 16.1, 16.3_

- [ ] 4.3 Write the property test for Property 11: across any sequence of claims, crashes and send outcomes, `attempts` equals the claim count, `failure_count` equals the failed-send count, and `delivery_logs` rows equal the attempts that reached the mailer.
  - _Requirements: 14.8, 16.4, 16.5_

- [ ] 4.4 Write the property test for Property 7: the claim query returns exactly the reference predicate restricted to the `send_at`-ordered prefix of `CLAIM_BATCH_SIZE`, and never returns a `sent`, `failed` or `cancelled` row.
  - _Requirements: 14.3, 14.4, 14.5_

- [ ] 4.5 Write the retry integration test (required test 3): `FakeMailer(failure_rate=1.0)` produces retries at the 1, 5 and 30-minute marks using a controllable clock, status `failed` after the third failure, and one `delivery_logs` row per attempt.
  - _Requirements: 16.1, 16.2, 16.3, 16.4_

- [ ] 4.6 Write the concurrency integration test (required test 1): three worker replicas against 1,000 seeded due reminders with `FakeMailer` yield exactly 1,000 `sent` reminders and zero duplicate successful `delivery_logs` rows.
  - _Requirements: 14.6_

- [ ] 4.7 Write the crash-recovery integration test (required test 2): `SIGKILL` a worker mid-send, assert its claimed reminders are reclaimed once `claimed_until` lapses and are still delivered, and that `attempts` reflects the reclaim while `failure_count` does not.
  - _Requirements: 14.7, 14.8_

- [ ] 4.8 Write the lease-safety integration test: a send lasting longer than `POLL_INTERVAL_SECONDS` but less than `LEASE_SECONDS` is not reclaimed by a second worker.
  - _Requirements: 20.5_

- [ ] 4.9 Write the property test for Property 9: across generated interleavings of deadline edits, cancellations and worker cycles, every outbox entry corresponds to a reminder whose version matched its parent and whose parent was active at send time.
  - _Requirements: 6.6, 9.5_

- [ ] 4.10 Write the mid-send cancellation integration test: an unsubscribe or deadline cancel committed while a reminder is `claimed` wins the row, the conditional terminal write affects zero rows, and the `delivery_logs` row is still recorded for the mail that already left.
  - _Requirements: 15.5, 13.3_

- [ ] 4.11 Scale the compose worker service to three replicas and add the rate-limit event pruning (events older than 24 hours) to the worker's existing polling loop.
  - _Requirements: 18.6, 22.5_

- [ ] 4.12 Checkpoint: the full backend reliability suite — concurrency, crash recovery, retries, lease safety and stale-version safety — passes against real PostgreSQL.

### Phase 5 — React scaffold, API client, core pages

- [ ] 5.1 Scaffold `/web` with Vite, React 18 and TypeScript in strict mode, pinning react, react-dom and react-router-dom as runtime dependencies and vite, @vitejs/plugin-react, typescript, the React type packages, vitest, the Testing Library packages and jsdom as dev-only. Configure `server.proxy` to forward `/api` to the api service and commit `package-lock.json`.
  - _Requirements: 22.3, 23.4_

- [ ] 5.2 Declare every API response and request type in `web/src/api/types.ts`, with no `any` anywhere.
  - _Requirements: 8.5_

- [ ] 5.3 Implement `web/src/api/client.ts` as the only module holding URLs: typed functions per endpoint, `credentials: 'same-origin'` on every call, `ApiError` thrown on non-2xx and a distinguishable `UnauthorizedError` on 401. No component calls `fetch`.
  - _Requirements: 3.8, 3.9_

- [ ] 5.4 Implement `web/src/lib/datetime.ts` formatting UTC ISO strings in Asia/Kolkata with `Intl.DateTimeFormat` and computing whole days remaining, with no date library.
  - _Requirements: 8.6_

- [ ] 5.5 Build the app shell: the router, a session context loading `GET /api/auth/me` once at mount, client-side `/admin/*` guards for navigation, a global redirect to `/login` on `UnauthorizedError`, and the shared `Loading` and `ErrorBanner` components used by every networked page.
  - _Requirements: 3.8, 4.6_

- [ ] 5.6 Build `/signup` with name, email, branch and study-year dropdowns, password and an explicit consent checkbox; field-level validation mirroring the API bounds; submit blocked without consent; and a "check your email" screen on `202`.
  - _Requirements: 1.1, 1.3, 1.4, 1.5, 1.6, 1.7_

- [ ] 5.7 Write frontend test 7: the signup form shows field-level validation errors and blocks submit without consent.
  - _Requirements: 1.3, 1.6_

- [ ] 5.8 Build `/login` with loading and error states, including the distinct unverified-email message on `403`.
  - _Requirements: 3.1, 3.4_

- [ ] 5.9 Build `/deadlines` listing the student's upcoming deadlines in IST with days remaining, plus the explanatory empty state when the derived study_year exceeds 4.
  - _Requirements: 8.1, 8.6, 8.7_

- [ ] 5.10 Write frontend test 8: the deadline list renders UTC timestamps as the correct IST dates.
  - _Requirements: 8.6_

- [ ] 5.11 Write `infra/nginx.conf` serving the built bundle and reverse-proxying `/api/*` to the api container, add `infra/Dockerfile.web` with the production build, add the `web` service to compose, and assert no CORS middleware is registered on the API.
  - _Requirements: 22.1, 22.2, 22.4, 22.5_

- [ ] 5.12 Checkpoint: the whole stack runs on one origin — sign up, log in and view cohort-scoped deadlines in IST through nginx with an httpOnly cookie and no CORS.

### Phase 6 — Verification, unsubscribe, admin pages

- [ ] 6.1 Implement verification: hashed single-use tokens with a 24-hour expiry, the verification email on signup, `POST /api/verification/verify` setting `email_verified` and triggering the backfill, `POST /api/verification/resend` always returning `202`, and `400` responses distinguishing expired from invalid.
  - _Requirements: 2.1, 2.3, 2.4, 2.5, 2.7_

- [ ] 6.2 Write the property test for Property 14: across generated sequences of deadline, fan-out and worker operations, the outbox contains no message to an unverified student other than verification and signup-notice mail.
  - _Requirements: 2.6_

- [ ] 6.3 Build the `/verify/:token` route calling the API on mount and showing success, expired or invalid outcomes.
  - _Requirements: 2.2_

- [ ] 6.4 Implement HMAC unsubscribe tokens signed with `UNSUBSCRIBE_SECRET`, embed the link in every reminder email, and implement `POST /api/unsubscribe` setting `subscribed = false` and cancelling pending and claimed reminders in one transaction, idempotent on repeat, `400` on a bad signature, and rejecting a bare user id.
  - _Requirements: 13.1, 13.3, 13.4, 13.5, 13.6_

- [ ] 6.5 Write the property test for Property 13: tokens round trip to their student id, every single-character mutation and every wrong-secret signature fails verification, age never affects verification, and repeated unsubscribes leave identical state and response.
  - _Requirements: 13.1, 13.4, 13.5_

- [ ] 6.6 Build the `/unsubscribe/:token` route showing confirmation then result, with repeat visits showing the same confirmation.
  - _Requirements: 13.2, 13.4_

- [ ] 6.7 Implement `POST /api/subscription` re-subscribing and running the backfill, and add the subscription toggle to `/deadlines` driven by `GET /api/auth/me`.
  - _Requirements: 13.7, 13.8_

- [ ] 6.8 Build `/admin/deadlines` with list, create, edit and cancel, two dropdowns each carrying an explicit "All" option, and the audience rendered back as text before submit.
  - _Requirements: 5.7, 6.1, 7.1_

- [ ] 6.9 Implement `GET /api/reminders` defaulting to `status=failed`, validating the status against the column enumeration, including student name and email, deadline title, attempts, failure count and latest error, ordered by most recent attempt with a 200-row limit; then build `/admin/reminders?status=failed` against it.
  - _Requirements: 17.1, 17.2, 17.3, 17.4, 17.5_

- [ ] 6.10 Write frontend test 9: a non-admin visiting `/admin/deadlines` is redirected.
  - _Requirements: 4.6_

- [ ] 6.11 Checkpoint: a student can verify by email, receive a reminder carrying a working unsubscribe link, unsubscribe without a session and re-subscribe; an admin can manage deadlines and inspect failures.

### Phase 7 — Load test, CI, README

- [ ] 7.1 Write `scripts/loadtest.py` as a runnable harness that seeds N due reminders, runs three workers against `FakeMailer`, and prints sent, lost and duplicate counts.
  - _Requirements: 23.1_

- [ ] 7.2 Add the GitHub Actions workflow running ruff, mypy, pytest against a PostgreSQL service container, and the frontend tests, on every push, with the interpreter set to Python 3.12 and Node 22.
  - _Requirements: 23.3_

- [ ] 7.3 Write the README covering setup, every environment variable, the architecture, the at-least-once duplicate caveat, the unsubscribe-secret rotation warning, the absence of session revocation, the no-shrinking limit of the property harness, the chosen indexes and why, and an empty slot for measured numbers.
  - _Requirements: 15.6, 23.5_

- [ ] 7.4 Add the dependency-policy test asserting no `>=`, `^` or `~` version ranges in `pyproject.toml` or `package.json`, that both lock files are committed, and that the installed package set matches the approved list exactly.
  - _Requirements: 23.2, 23.4_

- [ ]* 7.5 Run the load-test harness at 1,000 and 10,000 reminders with three workers, once cleanly and once with a worker killed mid-run, and record the sent, lost and duplicate counts in the README's measured-numbers slot.
  - _Requirements: 23.1, 23.5_

- [ ] 7.6 Checkpoint: a clean clone runs `docker compose up`, applies migrations, seeds the admin, serves the app on one origin, and passes the full suite in CI.

### Phase 9 — Password visibility toggle and password reset

- [ ] 9.1 Build `web/src/components/PasswordField.tsx`: the reveal control sits inside the input, starts concealed, is a `type="button"` that never submits, carries the accessible label "Show password" / "Hide password" with `aria-pressed`, never takes focus automatically, and never persists revealed state across mounts. Toggling changes only the input's `type`.
  - _Requirements: 24.1-24.9_

- [ ] 9.2 Write the Vitest test for `PasswordField`: toggling switches the input type between `password` and `text` and back, the accessible label changes with it, the value and validation state survive a toggle, and the control does not submit its form.
  - _Requirements: 24.4, 24.6, 24.7_

- [ ] 9.3 Adopt `PasswordField` on `/signup` and `/login`, replacing their bare password inputs, and add the "Forgot password?" link below the sign-in button.
  - _Requirements: 24.1, 25.13_

- [ ] 9.4 Add the `password_reset_tokens` table in a new Alembic migration `0002`, mirroring `verification_tokens` with a unique `token_hash` and a user index. Do not edit `0001`. Extend the ORM models and the schema-assertion test to cover it.
  - _Requirements: 25.4, 21.1, 21.2, 21.8_

- [ ] 9.5 Add reset-token helpers to `api/security.py` (32 random bytes, URL-safe, SHA-256 hash stored) and the Jinja2 HTML and text template pair stating the one-hour expiry and the ignore-if-not-you line.
  - _Requirements: 25.3, 25.11_

- [ ] 9.6 Implement `POST /api/auth/password-reset/request`: existence-neutral `202`, mail only for a real user, rate limited to 3 per hour per email and 5 per hour per client IP with `429` and `Retry-After`.
  - _Requirements: 25.1, 25.2, 25.10_

- [ ] 9.7 Implement `POST /api/auth/password-reset/confirm`: same password bounds as signup, bcrypt at `BCRYPT_COST`, marks the token used and invalidates every other outstanding token for that user in one transaction, `400` distinguishing expired from invalid, sets `email_verified` and runs the backfill when the account was unverified, and establishes no session.
  - _Requirements: 25.5, 25.6, 25.7, 25.8, 25.9_

- [ ] 9.8 Write the property test for Property 20: the stored hash never equals the token and always equals its SHA-256 digest, verification succeeds only inside the one-hour window, and no sequence of confirmations succeeds twice with one token.
  - _Requirements: 25.3, 25.6, 25.7_

- [ ] 9.9 Write the reset integration tests: full happy path; expired token rejected; a used token rejected on every repeat; a second request invalidating the first token; byte-identical responses for a registered and an unregistered address; `429` once the limit is spent; and a reset by an unverified user setting `email_verified` and backfilling reminders.
  - _Requirements: 25.1, 25.6, 25.7, 25.8, 25.10_

- [ ] 9.10 Build `/forgot-password` and `/reset-password/:token`, register both as public routes, and write the two frontend tests: the forgot form shows the generic confirmation, and the reset form blocks a password under 10 characters.
  - _Requirements: 25.12_

- [ ] 9.11 Add the reset limitation to the README's known limits beside the session-revocation note, and update the dependency-policy and README tests if any manifest or setting changed.
  - _Requirements: 25.14, 23.5_

- [ ] 9.12 Checkpoint: a student requests a reset, follows the emailed link, sets a new password, is sent to sign-in rather than signed in automatically, and can then sign in with the new password and not the old one.

### Phase 8 — Deployment to a single ARM64 VM

- [ ] 8.1 Verify every pinned runtime dependency resolves to an ARM64 wheel, and add a test that fails if one ever does not. Report any x86-only wheel rather than falling back to a source build.
  - _Requirements: 26.1_

- [ ] 8.2 Fix the three known defects: give nginx a runtime resolver with a variable upstream so recreating the api container does not 502 until web restarts; fix the web healthcheck's connection-refused failure; and confirm the three Python services share one image tag so a partial rebuild cannot reproduce the divergent-migrate bug.
  - _Requirements: 26.4_

- [ ] 8.3 Add an `ENVIRONMENT` setting and make the API and worker refuse to start with the fake mailer when it is `production`.
  - _Requirements: 26.5, 26.6_

- [ ] 8.4 Bind the postgres and web host ports to the loopback interface in the base compose file, so nothing but the TLS terminator is reachable from outside the VM.
  - _Requirements: 26.3_

- [ ] 8.5 Write `infra/docker-compose.prod.yml` layering Caddy and the production overrides over the existing file, and `infra/Caddyfile`. One worker replica, explicit migration step, PostgreSQL tuned for the VM shape.
  - _Requirements: 26.2, 26.7, 26.8_

- [ ] 8.6 Write the deploy and backup scripts plus a Makefile: pull, build, migrate, restart in that order; a nightly `pg_dump` to local disk with retention; and a documented restore.
  - _Requirements: 26.9, 26.10_

- [ ] 8.7 Write the README deployment section: VM creation, the security-list and host-firewall rules, DNS, first deploy, seeding the admin, backup and restore, rollback, the secret table with generation commands, and the live smoke-test checklist.
  - _Requirements: 26.11, 26.12, 26.13_

- [ ] 8.8 Add a CI job that builds the images for `linux/arm64` under emulation, and tests asserting the production compose file's guarantees: no public database port, one worker replica, `COOKIE_SECURE` true, and the production mailer check.
  - _Requirements: 26.1, 26.3, 26.5, 26.7_

- [ ] 8.9 Checkpoint: `docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml config` validates, the ARM64 build succeeds in CI, and the runbook has been followed end to end on the VM by the operator.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0,  "tasks": ["1.1"] },
    { "id": 1,  "tasks": ["1.2", "1.7"] },
    { "id": 2,  "tasks": ["1.3", "1.5"] },
    { "id": 3,  "tasks": ["1.4", "1.6"] },
    { "id": 4,  "tasks": ["1.8"] },
    { "id": 5,  "tasks": ["1.9"] },
    { "id": 6,  "tasks": ["1.10"] },
    { "id": 7,  "tasks": ["2.1", "2.3"] },
    { "id": 8,  "tasks": ["2.2", "2.4", "2.5", "2.7"] },
    { "id": 9,  "tasks": ["2.6", "2.8", "2.11"] },
    { "id": 10, "tasks": ["2.9", "2.10", "2.12", "2.13", "2.14"] },
    { "id": 11, "tasks": ["2.15", "2.16", "2.21"] },
    { "id": 12, "tasks": ["2.17", "2.18", "2.19", "2.20"] },
    { "id": 13, "tasks": ["2.22"] },
    { "id": 14, "tasks": ["3.1", "3.2"] },
    { "id": 15, "tasks": ["3.3", "3.4", "3.5"] },
    { "id": 16, "tasks": ["3.6"] },
    { "id": 17, "tasks": ["3.7", "3.8"] },
    { "id": 18, "tasks": ["3.9"] },
    { "id": 19, "tasks": ["3.10"] },
    { "id": 20, "tasks": ["4.1"] },
    { "id": 21, "tasks": ["4.2", "4.3", "4.4"] },
    { "id": 22, "tasks": ["4.5", "4.6", "4.7", "4.8", "4.11"] },
    { "id": 23, "tasks": ["4.9", "4.10"] },
    { "id": 24, "tasks": ["4.12"] },
    { "id": 25, "tasks": ["5.1"] },
    { "id": 26, "tasks": ["5.2"] },
    { "id": 27, "tasks": ["5.3", "5.4"] },
    { "id": 28, "tasks": ["5.5"] },
    { "id": 29, "tasks": ["5.6", "5.8"] },
    { "id": 30, "tasks": ["5.7", "5.9"] },
    { "id": 31, "tasks": ["5.10", "5.11"] },
    { "id": 32, "tasks": ["5.12"] },
    { "id": 33, "tasks": ["6.1", "6.4"] },
    { "id": 34, "tasks": ["6.2", "6.5", "6.7", "6.9"] },
    { "id": 35, "tasks": ["6.3", "6.6", "6.8"] },
    { "id": 36, "tasks": ["6.10"] },
    { "id": 37, "tasks": ["6.11"] },
    { "id": 38, "tasks": ["7.1", "7.2", "7.4"] },
    { "id": 39, "tasks": ["7.3"] },
    { "id": 40, "tasks": ["7.5"] },
    { "id": 41, "tasks": ["7.6"] },
    { "id": 42, "tasks": ["9.1", "9.4"] },
    { "id": 43, "tasks": ["9.2", "9.3", "9.5"] },
    { "id": 44, "tasks": ["9.6"] },
    { "id": 45, "tasks": ["9.7"] },
    { "id": 46, "tasks": ["9.8", "9.9"] },
    { "id": 47, "tasks": ["9.10"] },
    { "id": 48, "tasks": ["9.11"] },
    { "id": 49, "tasks": ["9.12"] },
    { "id": 50, "tasks": ["8.1", "8.2", "8.3", "8.4"] },
    { "id": 51, "tasks": ["8.5"] },
    { "id": 52, "tasks": ["8.6"] },
    { "id": 53, "tasks": ["8.7", "8.8"] },
    { "id": 54, "tasks": ["8.9"] }
  ]
}
```

## Notes

- Tasks marked `- [ ]*` are optional. Only 7.5 (recording measured numbers) is optional; everything else is required.
- Property tasks 1.4, 2.2, 2.4, 2.8, 2.12, 2.13, 2.14, 2.15, 2.17, 2.18, 2.19, 3.4, 3.7, 4.2, 4.3, 4.4, 4.9, 6.2 and 6.5 correspond one-to-one with design Properties 1 through 19.
- Every integration task runs against real PostgreSQL 16 in Docker. Do not substitute SQLite at any point; `FOR UPDATE SKIP LOCKED` does not exist there and the concurrency design would go untested.
- No package outside the approved dependency lists, plus `hypothesis` as dev-only, may be added while executing these tasks. If a task appears to require one, solve it in our own code or stop and ask.
- Python is pinned to 3.12 via `.python-version`, `requires-python = "==3.12.*"`, the `python:3.12-slim` image base and the CI interpreter.
- Task 3.3 is blocked on `BREVO_API_KEY`. Build `BrevoMailer` fully against the environment variable, leave it empty in `.env.example`, and keep every test on `FakeMailer`.
- The checkpoint tasks (1.10, 2.22, 3.10, 4.12, 5.12, 6.11, 7.6) are integration boundaries, not code. Each one must demonstrably run before the next phase begins.
