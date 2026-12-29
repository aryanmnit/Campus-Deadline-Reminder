# Requirements Document

## Introduction

The Campus Deadline Reminder System stores college deadlines (exam forms, fee payments, placement dates) and emails the matching students 7 days and 1 day before each one. Deadlines are scattered across notices and group messages today, so students miss them.

The system is built around a self-hosted job scheduler: PostgreSQL is both the data store and the job queue. Workers claim due reminders with a time-limited lease using `FOR UPDATE SKIP LOCKED`, so a crashed worker's reminders are picked up again and a failed send is retried on a fixed schedule before being marked failed. Delivery is at-least-once, not exactly-once; a crash between a successful send and its commit can duplicate one email.

The stack is fixed: Python 3.12 + FastAPI + SQLAlchemy 2.x (async) + Alembic + PostgreSQL 16 on the backend, React 18 + TypeScript + Vite on the frontend, served from a single origin by nginx so authentication can use an httpOnly cookie and CORS does not exist. There is no Redis, no Celery, no message broker, and no scheduler library.

All timestamps are stored as `timestamptz` in UTC, returned by the API as ISO-8601 UTC, and converted to Asia/Kolkata for display and for email bodies.

## Glossary

| Term | Definition |
| --- | --- |
| THE API | The FastAPI application serving all `/api/*` HTTP endpoints. |
| THE worker | The background process that claims due reminders from PostgreSQL and sends them. Runs as 1..N identical replicas. |
| THE web app | The React 18 single-page application served as static files by nginx. |
| THE mailer | The email-sending interface with two implementations: `BrevoMailer` (real) and `FakeMailer` (tests). |
| THE admin CLI | The command-line entry point that seeds the single admin account from environment variables. |
| THE system | THE API, THE worker, THE web app, THE mailer and THE admin CLI considered together. |
| Student | A user with `role = 'student'`, having a branch and an admission_year, who receives reminders. |
| Admin | A user with `role = 'admin'`, having no branch and no admission_year, who manages deadlines. |
| Deadline | A dated obligation with a title, a `due_at` instant, a target cohort, a version and a status. |
| Reminder | One queued email for one student about one deadline at one `days_before` offset and one deadline version. |
| Cohort | The audience of a deadline, expressed as (branch, target_admission_year) where NULL in either position means "all". |
| Branch | One of `CSE`, `ECE`, `ME`, `CE`, `EE`, `IT`. |
| admission_year | The four-digit batch year a student was admitted in. Stored in the database; never changes. |
| study_year | The student's current year of study, 1 to 4. Derived from admission_year at the query boundary; never stored. |
| Academic year start | `Y` if the current month is July or later, otherwise `Y - 1`, where `Y` is the current year in Asia/Kolkata. |
| IST | The Asia/Kolkata time zone, resolved via `zoneinfo("Asia/Kolkata")`. |
| Send hour | 09:00 IST on the calculated send day. |
| days_before | The offset of a reminder from its deadline, fixed at 7 and 1 in version 1. |
| Lease | The `claimed_until` window during which a claiming worker owns a reminder exclusively. |
| Claim query | The single `UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED)` statement workers use to take ownership of due reminders. |
| Fan-out | Creating reminder rows for every student matching a deadline's cohort, as one set-based `INSERT ... SELECT`. |
| Backfill | Fan-out run from the student side — for one student across all active future deadlines. |
| Unsubscribe token | An HMAC-signed, non-expiring token embedded in every reminder email that identifies a student for unsubscribe without a session. |
| Verification token | A single-use, 24-hour token emailed at signup that activates a student's email address. |

## Requirements

### Requirement 1: Student signup with explicit consent

**User Story:** As a prospective student user, I want to sign up with my name, email, branch, year and password and give explicit consent, so that I start receiving deadline reminders without being enrolled against my will.

#### Acceptance Criteria

1.1 WHEN a client sends `POST /api/students` with a valid name, email, branch, study_year, password and `consent = true`, THE API SHALL create a student with `role = 'student'`, `subscribed = true`, `email_verified = false`, and respond `202 Accepted` with no user object in the body.

1.2 WHEN THE API creates a student, THE API SHALL convert the submitted study_year to an admission_year and persist admission_year, never study_year.

1.3 IF the request body omits `consent` or sets it to `false`, THEN THE API SHALL reject the request with `422` and SHALL NOT create a user.

1.4 IF the submitted branch is not one of the six permitted branch values, THEN THE API SHALL reject the request with `422`.

1.5 IF the submitted study_year is not an integer from 1 to 4 inclusive, THEN THE API SHALL reject the request with `422`.

1.6 IF the submitted password is shorter than 10 characters or longer than 72 bytes when UTF-8 encoded, THEN THE API SHALL reject the request with `422` and a message naming the violated bound.

1.7 WHERE `ALLOWED_EMAIL_DOMAINS` is a non-empty list, IF the submitted email's domain is not in that list, THEN THE API SHALL reject the request with `422`.

1.8 WHERE `ALLOWED_EMAIL_DOMAINS` is empty, THE API SHALL accept any syntactically valid email address.

1.9 WHEN THE API stores a password, THE API SHALL store only a bcrypt hash produced at the cost factor given by `BCRYPT_COST`, and SHALL NOT store or log the plaintext.

1.10 IF the submitted email already belongs to an unverified student, THEN THE API SHALL respond `202 Accepted`, SHALL NOT create a second user, and SHALL send a fresh verification email to that address.

1.11 IF the submitted email already belongs to a verified user, THEN THE API SHALL respond `202 Accepted`, SHALL NOT create a second user, and SHALL send that address a notice that someone attempted signup, containing a login link and no verification link.

1.12 THE API SHALL return an identical response body and status for criteria 1.1, 1.10 and 1.11, so that no caller can determine whether an email address is registered.

### Requirement 2: Email verification

**User Story:** As the system operator, I want every student email address verified before any reminder is sent to it, so that the system does not mail unconfirmed or mistyped addresses.

#### Acceptance Criteria

2.1 WHEN THE API creates or re-notifies an unverified student, THE API SHALL issue a single-use verification token that expires 24 hours after issue and SHALL email a verification link containing it.

2.2 THE verification link SHALL point at THE web app route `/verify/:token`, which SHALL call THE API and display the outcome.

2.3 WHEN a client sends a verification request with an unexpired, unused token, THE API SHALL set that student's `email_verified` to `true`, SHALL mark the token used, and SHALL respond `200`.

2.4 WHEN a student's `email_verified` becomes `true`, THE API SHALL run the backfill described in Requirement 11 for that student.

2.5 IF a verification token is expired, already used, or unknown, THEN THE API SHALL respond `400` with a reason distinguishing expired from invalid, and SHALL NOT change any user.

2.6 WHILE a student has `email_verified = false`, THE system SHALL send that student no email other than verification and signup-notice messages.

2.7 WHEN a client sends `POST /api/verification/resend` with an email address, THE API SHALL respond `202` regardless of whether that address exists, and SHALL send a fresh verification email only when the address belongs to an unverified student.

### Requirement 3: Cookie-based authentication and session

**User Story:** As a user, I want to log in and have my session carried by a secure cookie, so that no credential or token is readable by JavaScript in my browser.

#### Acceptance Criteria

3.1 WHEN a client sends `POST /api/auth/login` with an email and password matching a stored bcrypt hash, THE API SHALL respond `200` and SHALL set a JWT in a cookie marked `httpOnly`, `Secure` and `SameSite=Strict`.

3.2 THE API SHALL set the JWT expiry and the cookie `Max-Age` from the single environment variable `SESSION_TTL_SECONDS`, defaulting to 7 days.

3.3 IF login credentials do not match any user, THEN THE API SHALL respond `401` with a message that does not reveal whether the email address exists.

3.4 IF the credentials belong to a student whose `email_verified` is `false`, THEN THE API SHALL respond `403` with a message instructing the user to verify their email.

3.5 WHEN a client sends `GET /api/auth/me` with a valid session cookie, THE API SHALL respond `200` with the caller's id, name, email, role, branch, derived study_year and subscribed flag.

3.6 IF a request to `GET /api/auth/me` carries no cookie or an expired or invalid one, THEN THE API SHALL respond `401`.

3.7 WHEN a client sends `POST /api/auth/logout`, THE API SHALL clear the session cookie and respond `200`.

3.8 WHEN THE web app receives `401` from any API call, THE web app SHALL redirect to `/login`.

3.9 THE web app SHALL NOT write any session token to `localStorage` or `sessionStorage`, and SHALL issue every API request with `credentials: 'same-origin'`.

### Requirement 4: Admin account and server-side authorization

**User Story:** As the system operator, I want exactly one admin seeded from the environment and every privileged endpoint checked on the server, so that nobody can register themselves as an admin.

#### Acceptance Criteria

4.1 THE API SHALL expose no endpoint that creates a user with `role = 'admin'`.

4.2 WHEN THE admin CLI seed command runs with `ADMIN_EMAIL` and `ADMIN_PASSWORD` set, THE admin CLI SHALL create an admin with `email_verified = true`, no branch and no admission_year.

4.3 IF the seed command runs while an admin with that email already exists, THEN THE admin CLI SHALL leave the existing account unchanged and SHALL report that no action was taken.

4.4 IF either `ADMIN_EMAIL` or `ADMIN_PASSWORD` is unset or empty, THEN THE admin CLI SHALL exit non-zero with a message naming the missing variable and SHALL create nothing.

4.5 IF a caller without `role = 'admin'` requests any deadline write endpoint or any reminder administration endpoint, THEN THE API SHALL respond `403` and SHALL perform no state change.

4.6 THE web app SHALL guard `/admin/*` routes client-side for navigation purposes only, and THE API SHALL enforce the same restriction independently on every request.

### Requirement 5: Deadline creation and cohort targeting

**User Story:** As an admin, I want to add a deadline for a chosen branch and year, with "All" available in each position, so that one entry reaches exactly the students it concerns.

#### Acceptance Criteria

5.1 WHEN an admin sends `POST /api/deadlines` with a title, `due_at`, branch and study_year, THE API SHALL create a deadline with `version = 1` and `status = 'active'`, and SHALL respond `201` with the created deadline.

5.2 WHERE the submitted study_year is present, THE API SHALL convert it to a `target_admission_year` at creation time and SHALL store that converted value as the deadline's cohort year.

5.3 WHERE the submitted branch is `null`, THE API SHALL store `branch = NULL`, meaning all branches.

5.4 WHERE the submitted study_year is `null`, THE API SHALL store `target_admission_year = NULL`, meaning all years.

5.5 IF the submitted `due_at` is not strictly in the future, THEN THE API SHALL reject the request with `422` and SHALL create no deadline.

5.6 WHEN THE API creates a deadline, THE API SHALL perform the fan-out described in Requirement 9 within the same transaction as the insert.

5.7 THE web app admin form SHALL present branch and year as two dropdowns each carrying an explicit "All" option, and SHALL render the resulting audience back as text such as "All branches · Year 3" before submission.

### Requirement 6: Deadline editing and version semantics

**User Story:** As an admin, I want a date change to replace the unsent reminders while a typo fix does not, so that correcting a title never re-mails students.

#### Acceptance Criteria

6.1 THE API SHALL accept deadline edits only as `PUT /api/deadlines/{id}` with every mutable field present.

6.2 IF a `PUT /api/deadlines/{id}` body omits any mutable field, THEN THE API SHALL respond `422` and SHALL change nothing.

6.3 WHEN a `PUT` changes `due_at`, branch or target cohort year, THE API SHALL increment the deadline's `version` by one, SHALL set every unsent reminder of a prior version to `status = 'cancelled'`, and SHALL fan out fresh reminders at the new version.

6.4 WHEN a `PUT` changes only the title or description, THE API SHALL update the row in place, SHALL leave `version` unchanged, and SHALL leave every existing reminder row untouched.

6.5 WHEN THE API cancels reminders of a prior version, THE API SHALL cancel only those with status `pending` or `claimed`, and SHALL leave `sent` and `failed` rows unchanged as a delivery record.

6.6 THE system SHALL never send a reminder whose `deadline_version` is lower than its parent deadline's current `version`.

6.7 IF a `PUT` sets `due_at` to an instant not strictly in the future, THEN THE API SHALL respond `422` and SHALL change nothing.

6.8 IF a `PUT` targets a deadline whose status is `cancelled`, THEN THE API SHALL respond `409` and SHALL change nothing.

### Requirement 7: Deadline cancellation

**User Story:** As an admin, I want cancelling a deadline to stop its unsent reminders immediately, so that students are not told about an obligation that no longer exists.

#### Acceptance Criteria

7.1 WHEN an admin sends `DELETE /api/deadlines/{id}`, THE API SHALL set that deadline's `status` to `cancelled` and SHALL set every `pending` or `claimed` reminder of that deadline to `cancelled`, in one transaction.

7.2 THE API SHALL NOT delete any deadline row.

7.3 THE system SHALL treat cancellation as terminal and SHALL provide no path that returns a cancelled deadline to `active`.

7.4 IF a caller cancels an already-cancelled deadline, THEN THE API SHALL respond `200` without further state change.

### Requirement 8: Role-scoped deadline listing

**User Story:** As a student, I want to see only the deadlines that apply to me, and as an admin I want to see all of them, so that each role sees a list it can act on.

#### Acceptance Criteria

8.1 WHEN a student requests `GET /api/deadlines`, THE API SHALL return only deadlines with `status = 'active'` and `due_at > now()` whose cohort matches that student's branch and admission_year, including deadlines whose branch or cohort year is `NULL`.

8.2 WHEN an admin requests `GET /api/deadlines`, THE API SHALL return deadlines of any status and any date, defaulting to `status = 'active'` and `due_at > now()` when no filter is supplied.

8.3 WHERE an admin supplies `status`, `from` or `to` query parameters, THE API SHALL filter the result accordingly and SHALL reject an unrecognised status value with `422`.

8.4 THE API SHALL order every deadline list by `due_at` ascending and SHALL apply a hard limit of 200 rows.

8.5 THE API SHALL return every timestamp as an ISO-8601 UTC string.

8.6 WHEN THE web app renders a deadline, THE web app SHALL display its date and time in IST using `Intl.DateTimeFormat` and SHALL display the whole number of days remaining.

8.7 IF a student's derived study_year is greater than 4, THEN THE web app SHALL display an explanatory message in place of an empty list.

### Requirement 9: Set-based reminder fan-out

**User Story:** As the system operator, I want fan-out performed as a single SQL statement, so that creating a deadline for a large cohort stays one database round trip.

#### Acceptance Criteria

9.1 WHEN THE API fans out a deadline, THE API SHALL execute one `INSERT INTO reminders (...) SELECT ... FROM users` statement per `days_before` value and SHALL NOT iterate over users in Python.

9.2 THE fan-out statement SHALL select only users where `role = 'student'`, `subscribed` is true, `email_verified` is true, `(:branch IS NULL OR branch = :branch)` and `(:target_admission_year IS NULL OR admission_year = :target_admission_year)`.

9.3 THE fan-out statement SHALL use `ON CONFLICT DO NOTHING` against the unique key `(deadline_id, user_id, deadline_version, days_before)`.

9.4 WHEN THE API creates a reminder row, THE API SHALL set `status = 'pending'`, `attempts = 0`, `failure_count = 0`, `claimed_until = NULL` and `next_attempt_at = send_at`.

9.5 THE API SHALL record the parent deadline's current `version` in each created reminder's `deadline_version`.

### Requirement 10: Reminder send times

**User Story:** As a student, I want reminders to arrive in the morning 7 days and 1 day before the deadline, so that they land at a useful hour rather than at the deadline's own clock time.

#### Acceptance Criteria

10.1 THE system SHALL compute each reminder's `send_at` as 09:00 IST on the calendar day that is `days_before` days before the deadline's `due_at` as observed in IST.

10.2 THE system SHALL convert the computed IST instant to UTC before storing it, and SHALL store it as `timestamptz`.

10.3 THE system SHALL use the `days_before` set {7, 1} for every deadline in version 1, defined as one module-level constant.

10.4 IF a computed `send_at` is not strictly in the future at the moment of fan-out, THEN THE system SHALL NOT create that reminder row.

10.5 THE system SHALL resolve IST through `zoneinfo("Asia/Kolkata")` and SHALL NOT hard-code a fixed UTC offset anywhere.

### Requirement 11: Backfill for late signups

**User Story:** As a student who signs up after deadlines already exist, I want reminders for the upcoming ones, so that joining late does not cost me the next month of notices.

#### Acceptance Criteria

11.1 WHEN a student becomes eligible to receive mail, THE API SHALL insert reminders for every `active` deadline with `due_at > now()` whose cohort matches that student.

11.2 THE backfill SHALL execute as one set-based `INSERT ... SELECT ... ON CONFLICT DO NOTHING` statement per `days_before` value.

11.3 THE backfill SHALL skip any reminder whose computed `send_at` is already in the past.

11.4 THE backfill SHALL use each deadline's current `version` for the reminders it creates.

### Requirement 12: Student profile and cohort change

**User Story:** As a student who picked the wrong branch at signup, I want to correct it, so that I stop receiving the wrong cohort's reminders and start receiving mine.

#### Acceptance Criteria

12.1 WHEN a student sends `PATCH /api/students/me` with any of name, branch or study_year, THE API SHALL update the supplied fields for the authenticated caller only.

12.2 THE API SHALL reject any attempt to change email, role, `email_verified` or `subscribed` through this endpoint with `422`.

12.3 WHEN a `PATCH` changes a student's branch or admission_year, THE API SHALL cancel that student's `pending` reminders whose deadline cohort no longer matches, and SHALL run the Requirement 11 backfill for the new cohort, in one transaction.

12.4 THE API SHALL store a study_year submitted to this endpoint as a converted admission_year.

### Requirement 13: Subscription and sessionless unsubscribe

**User Story:** As a student reading a reminder in my inbox, I want one click to stop the emails without logging in, so that opting out never requires a password I have forgotten.

#### Acceptance Criteria

13.1 THE system SHALL include an unsubscribe link in every reminder email, carrying an HMAC-signed token derived from the student identity and a secret read from the environment.

13.2 THE unsubscribe link SHALL point at THE web app route `/unsubscribe/:token`, which SHALL call `POST /api/unsubscribe` with that token and display the result.

13.3 WHEN THE API receives `POST /api/unsubscribe` with a token whose HMAC signature verifies, THE API SHALL set that student's `subscribed` to `false` and SHALL set every `pending` or `claimed` reminder of that student to `cancelled`, in one transaction.

13.4 THE API SHALL accept the unsubscribe token irrespective of age, and SHALL treat repeated unsubscribes of the same student as successful, returning the same `200` and the same confirmation.

13.5 IF an unsubscribe token's signature does not verify, THEN THE API SHALL respond `400` and SHALL change nothing.

13.6 THE API SHALL NOT accept a bare user id in place of a signed token on this endpoint.

13.7 WHEN an authenticated student sends `POST /api/subscription` with `subscribed = true`, THE API SHALL set `subscribed` to `true` and SHALL run the Requirement 11 backfill for that student.

13.8 THE web app SHALL present a subscription toggle on `/deadlines` reflecting the value returned by `GET /api/auth/me`.

### Requirement 14: Concurrent claiming with a lease

**User Story:** As the system operator, I want several workers to share one queue without ever sending the same reminder twice in a normal run, so that the system scales by adding replicas.

#### Acceptance Criteria

14.1 THE worker SHALL claim reminders using a single `UPDATE reminders SET status = 'claimed', claimed_until = now() + lease, attempts = attempts + 1 WHERE id IN (SELECT id ... FOR UPDATE SKIP LOCKED) RETURNING *` statement.

14.2 THE worker SHALL NOT select candidate reminders in one statement and update them in another.

14.3 THE claim query SHALL select rows where `status = 'pending' AND next_attempt_at <= now()`, or where `status = 'claimed' AND claimed_until < now()`.

14.4 THE claim query SHALL exclude every reminder whose status is `sent`, `failed` or `cancelled`.

14.5 THE claim query SHALL order by `send_at` and SHALL limit its batch to `CLAIM_BATCH_SIZE`.

14.6 WHILE two or more workers run concurrently, THE system SHALL deliver each due reminder exactly once in the absence of a worker crash, and SHALL write no duplicate successful delivery log row for any reminder.

14.7 WHEN a worker process terminates without committing, THE system SHALL make its claimed reminders claimable again once `claimed_until` has passed, and SHALL deliver them on a later claim.

14.8 THE worker SHALL increment `attempts` on every claim, including reclaims after a crash, and SHALL NOT treat `attempts` as a count of failed sends.

### Requirement 15: Pre-send staleness check

**User Story:** As a student whose deadline moved, I want the old reminder never to arrive, so that I am not given a date that has been replaced.

#### Acceptance Criteria

15.1 WHILE inside the send transaction and immediately before invoking THE mailer, THE worker SHALL re-read the reminder's `status` and its parent deadline's `version` and `status`.

15.2 IF the reminder's status is no longer `claimed`, THEN THE worker SHALL skip the send and SHALL leave the row for its current owner.

15.3 IF the reminder's `deadline_version` no longer equals its parent deadline's `version`, THEN THE worker SHALL skip the send and SHALL set that reminder to `cancelled`.

15.4 IF the parent deadline's status is not `active`, THEN THE worker SHALL skip the send and SHALL set that reminder to `cancelled`.

15.5 WHEN a send succeeds, THE worker SHALL write the terminal status conditionally on the row still being `claimed`, so that a cancellation committed mid-send is not overwritten.

15.6 THE system SHALL guarantee delivery at-least-once and SHALL document in the README that a crash between a successful send and its commit can duplicate exactly one email.

### Requirement 16: Retry schedule and terminal failure

**User Story:** As the system operator, I want a transient mail outage retried on a bounded schedule and a persistent one given up on, so that the queue drains instead of spinning forever.

#### Acceptance Criteria

16.1 IF a send attempt fails, THEN THE worker SHALL increment `failure_count`, SHALL set `status` back to `pending`, SHALL clear `claimed_until`, and SHALL set `next_attempt_at` to `now()` plus the interval for that failure number.

16.2 THE worker SHALL use the retry intervals 1 minute after the first failure, 5 minutes after the second, and 30 minutes after the third.

16.3 WHEN `failure_count` reaches 3, THE worker SHALL set `status = 'failed'` and the system SHALL stop claiming that reminder.

16.4 THE worker SHALL write exactly one `delivery_logs` row per attempt, recording the attempt instant, the result and the provider error message on failure.

16.5 THE worker SHALL count failed sends in `failure_count` only, separately from `attempts`.

### Requirement 17: Delivery records and the admin failure view

**User Story:** As an admin, I want to see which reminders failed and for whom, so that I can check the address or contact the student.

#### Acceptance Criteria

17.1 WHEN an admin requests `GET /api/reminders`, THE API SHALL default the `status` filter to `failed` when the parameter is absent.

17.2 THE API SHALL accept any reminder status value on that filter, validated against the same enumeration as the column, and SHALL reject an unrecognised value with `422`.

17.3 THE API SHALL include each listed reminder's student name and email, its deadline title, its attempt count, its failure count and its most recent error message.

17.4 THE API SHALL order that list by most recent attempt first and SHALL apply a hard limit of 200 rows.

17.5 THE API SHALL expose no endpoint that lists students other than through this reminder view.

### Requirement 18: Abuse rate limiting

**User Story:** As the system operator, I want login and email-triggering endpoints rate limited in the database, so that the system resists brute force without a new dependency.

#### Acceptance Criteria

18.1 THE API SHALL record rate-limit events in a database table and SHALL NOT depend on any in-memory or external rate-limiting service.

18.2 IF more than 10 login attempts occur for the same email and client IP within 15 minutes, THEN THE API SHALL respond `429` with a `Retry-After` header.

18.3 IF more than 3 verification resend requests occur for the same email within 1 hour, THEN THE API SHALL respond `429` with a `Retry-After` header.

18.4 IF more than 5 signup requests occur from the same client IP within 1 hour, THEN THE API SHALL respond `429` with a `Retry-After` header.

18.5 THE API SHALL return a rate-limit response that does not reveal whether the email address exists.

18.6 THE worker SHALL delete rate-limit events older than 24 hours as part of its existing polling loop.

### Requirement 19: The mailer interface

**User Story:** As a developer, I want one narrow mail interface with a real and a fake implementation, so that tests never touch the network and a provider swap is one new file.

#### Acceptance Criteria

19.1 THE mailer SHALL expose a single operation taking a recipient address, a subject, an HTML body and a text body.

19.2 THE system SHALL provide a Brevo implementation that posts to the Brevo transactional endpoint over HTTPS using `httpx` with an `api-key` header read from the environment.

19.3 THE system SHALL provide a FakeMailer implementation with a configurable failure rate, used by every automated test.

19.4 THE system SHALL select the implementation from configuration and SHALL NOT reference a provider client anywhere outside its own module.

19.5 THE system SHALL render email bodies with Jinja2 templates and SHALL display every timestamp in those bodies in IST.

19.6 THE system SHALL apply a request timeout of `MAILER_TIMEOUT_SECONDS` to every real send.

### Requirement 20: Configuration, secrets and startup validation

**User Story:** As the system operator, I want all tunables and secrets in the environment and bad configuration rejected at boot, so that a misconfiguration fails loudly instead of corrupting deliveries.

#### Acceptance Criteria

20.1 THE system SHALL read every secret from environment variables and SHALL contain no credential in any committed file, including frontend source.

20.2 THE repository SHALL contain a `.env.example` listing every variable with empty values, and a `.gitignore` covering `.env` and `node_modules`.

20.3 THE system SHALL read `CLAIM_BATCH_SIZE`, `POLL_INTERVAL_SECONDS`, `LEASE_SECONDS` and `MAILER_TIMEOUT_SECONDS` from the environment, defaulting to 10, 5, 300 and 10 respectively.

20.4 IF `LEASE_SECONDS` is less than three times `MAILER_TIMEOUT_SECONDS` at startup, THEN THE worker SHALL exit non-zero with a message naming both values and SHALL claim nothing.

20.5 WHILE a send is in progress for longer than `POLL_INTERVAL_SECONDS` but less than `LEASE_SECONDS`, THE system SHALL NOT allow another worker to reclaim that reminder.

20.6 THE system SHALL read `BCRYPT_COST` from the environment with a default of 12.

### Requirement 21: Schema, time and index guarantees

**User Story:** As a developer, I want the schema, its constraints and its indexes fixed by migration, so that correctness does not rely on application code alone.

#### Acceptance Criteria

21.1 THE system SHALL store every timestamp as `timestamptz` in UTC and SHALL never store a local time.

21.2 THE system SHALL give every table a `bigint` identity primary key and SHALL use no UUID keys.

21.3 THE system SHALL constrain `users.branch` with a CHECK against the six permitted branch values rather than a PostgreSQL enum type.

21.4 THE system SHALL constrain `users` so that a student has both a branch and an admission_year and an admin has neither.

21.5 THE system SHALL constrain `users.admission_year` to a plausible four-digit batch range and SHALL validate study_year 1 to 4 at the API boundary using the same shared constant set as the database constraint.

21.6 THE initial migration SHALL create a unique index on `reminders (deadline_id, user_id, deadline_version, days_before)`.

21.7 THE initial migration SHALL create a partial index on `reminders (next_attempt_at) WHERE status = 'pending'`, a partial index on `reminders (claimed_until) WHERE status = 'claimed'`, and a partial index on `users (branch, admission_year) WHERE subscribed AND email_verified AND role = 'student'`.

21.8 THE system SHALL give every domain table `created_at` and `updated_at`, and SHALL give the append-only `delivery_logs` and rate-limit tables `created_at` only.

21.9 THE system SHALL restrict `deadlines.status` to `active` and `cancelled`, and `reminders.status` to `pending`, `claimed`, `sent`, `failed` and `cancelled`.

### Requirement 22: Single-origin serving and local stack

**User Story:** As the system operator, I want one origin in production and a Compose stack locally, so that CORS does not exist and the whole system runs with one command.

#### Acceptance Criteria

22.1 THE system SHALL serve the built frontend bundle and proxy `/api/*` to THE API from a single nginx origin in production.

22.2 THE system SHALL prefix every API path with `/api`.

22.3 THE system SHALL configure the Vite dev server to proxy `/api` to THE API service, so that URL shapes match between development and production.

22.4 THE system SHALL NOT configure any CORS middleware.

22.5 THE system SHALL provide a Docker Compose stack with postgres, api, worker and web services, where the worker service scales to three replicas.

22.6 THE system SHALL apply Alembic migrations as an explicit step and SHALL NOT create schema from ORM metadata at runtime.

### Requirement 23: Verification harness and continuous integration

**User Story:** As the author, I want a runnable load test and CI on every push, so that the reliability claims come with measured numbers.

#### Acceptance Criteria

23.1 THE system SHALL provide a runnable load-test script that seeds due reminders, runs three workers against FakeMailer, and prints sent, lost and duplicate counts.

23.2 THE system SHALL run every integration test against a real PostgreSQL instance and SHALL NOT substitute SQLite.

23.3 THE system SHALL provide a GitHub Actions workflow running ruff, mypy, pytest and the frontend tests on every push.

23.4 THE repository SHALL commit both `uv.lock` and `package-lock.json`, and SHALL pin every dependency to an exact version.

23.5 THE README SHALL cover setup, environment variables, architecture, the at-least-once caveat, the unsubscribe-secret rotation warning, the absence of token revocation, and a slot for measured numbers.

### Requirement 24: Password visibility toggle

**User Story:** As someone typing a password on a phone keyboard, I want to reveal what I have typed, so that I can correct a typo instead of guessing why sign-in failed.

#### Acceptance Criteria

24.1 THE web app SHALL provide one reusable password field component and SHALL use it on every page where a password is entered.

24.2 THE password field SHALL render its reveal control inside the input's visual bounds, not beside the field.

24.3 THE password field SHALL conceal the password by default.

24.4 WHEN a user activates the reveal control, THE password field SHALL switch the input's type between `password` and `text`.

24.5 THE reveal control SHALL be a `button` with `type="button"` and SHALL NOT submit the form that contains it.

24.6 THE reveal control SHALL expose the accessible label "Show password" while concealed and "Hide password" while revealed, with `aria-pressed` reflecting the current state.

24.7 WHEN the reveal state changes, THE password field SHALL NOT alter the input's value, its selection, or its validation state.

24.8 THE password field SHALL NOT place focus on the reveal control automatically.

24.9 THE web app SHALL NOT persist the revealed state across navigations; every mount SHALL start concealed.

### Requirement 25: Password reset

**User Story:** As a student who has forgotten my password, I want a link emailed to me that lets me set a new one, so that I am not locked out of my deadlines permanently.

#### Acceptance Criteria

25.1 WHEN a client sends `POST /api/auth/password-reset/request` with an email address, THE API SHALL respond `202 Accepted` with a body and status identical whether or not that address belongs to a user.

25.2 THE API SHALL send a reset email only when the submitted address belongs to an existing user.

25.3 WHEN THE API issues a reset token, THE API SHALL generate at least 32 random bytes rendered URL-safe, SHALL store only its SHA-256 hash, and SHALL set its expiry one hour after issue.

25.4 THE system SHALL store password reset tokens in a table separate from verification tokens, created by a new migration rather than an edit to the initial one.

25.5 WHEN a client sends `POST /api/auth/password-reset/confirm` with an unexpired, unused token and a new password, THE API SHALL apply the same password bounds as signup, SHALL store a bcrypt hash produced at `BCRYPT_COST`, and SHALL respond `200`.

25.6 WHEN a reset is confirmed, THE API SHALL mark that token used and SHALL invalidate every other outstanding reset token for the same user, in one transaction.

25.7 IF a reset token is expired, already used, or unknown, THEN THE API SHALL respond `400` with a reason distinguishing expired from invalid, and SHALL change no password.

25.8 WHEN a reset is confirmed for a user whose `email_verified` is `false`, THE API SHALL set it to `true` and SHALL run the Requirement 11 backfill, because completing a reset proves control of the inbox.

25.9 THE API SHALL NOT establish a session on a successful reset, and THE web app SHALL direct the user to `/login`.

25.10 IF more than 3 reset requests occur for the same email within 1 hour, or more than 5 from the same client IP within 1 hour, THEN THE API SHALL respond `429` with a `Retry-After` header and a body that does not reveal whether the account exists.

25.11 THE reset email SHALL state that the link expires in one hour and that the message can be ignored if the recipient did not request it.

25.12 THE web app SHALL provide `/forgot-password`, which SHALL show a confirmation that does not reveal whether the address is registered, and `/reset-password/:token`, which SHALL validate the password bounds in the form and SHALL distinguish expired from invalid tokens.

25.13 THE web app SHALL present a "Forgot password?" link on the sign-in page, below the submit control.

25.14 THE system SHALL NOT invalidate existing sessions on a password reset, and SHALL document that limitation alongside the absence of session revocation.

### Requirement 26: Production deployment

**User Story:** As the author, I want the system running on a free always-on host with a valid certificate, so that classmates can actually use it and the resume line refers to something live.

#### Acceptance Criteria

26.1 THE system SHALL build every image for `linux/arm64`, and THE repository SHALL contain a check that every pinned runtime dependency resolves to an ARM64 wheel.

26.2 THE production stack SHALL place a TLS terminator in front of the existing nginx container, SHALL obtain and renew certificates automatically, and SHALL publish only ports 80 and 443 to the public internet.

26.3 THE production stack SHALL NOT publish the PostgreSQL port or the API port beyond the host loopback interface.

26.4 THE nginx container SHALL resolve the API container's address at request time rather than once at startup, so that recreating the API container does not require restarting nginx.

26.5 WHERE `ENVIRONMENT` is `production`, THE API and THE worker SHALL refuse to start when `MAILER_BACKEND` is `fake`.

26.6 WHERE `ENVIRONMENT` is `production`, THE system SHALL set `COOKIE_SECURE` to true.

26.7 THE production stack SHALL run exactly one worker replica.

26.8 THE system SHALL apply migrations as an explicit deployment step that completes before the API and worker start, and never from application startup.

26.9 THE repository SHALL provide a deployment command that pulls, builds, migrates and restarts in that order.

26.10 THE system SHALL take a nightly `pg_dump` to local disk and SHALL document the restore command.

26.11 THE README SHALL document VM creation, the ingress rules required in both the cloud security list and the host firewall, DNS setup, the first deploy, seeding the admin, backup and restore, and rollback.

26.12 THE README SHALL list every secret the operator must supply, with a command to generate those that are random, and THE repository SHALL contain no secret value.

26.13 THE README SHALL provide a smoke-test checklist to run against the live HTTPS URL.

## Out of Scope (Version 1)

The following are deliberately excluded and recorded here so their absence is not read as an oversight:

- **Per-deadline configurable `days_before`.** Fixed at {7, 1} as a constant; the column remains so this becomes a configuration change rather than a migration.
- **Deadline reactivation after cancel.** Cancellation is terminal; re-creating a deadline replaces it.
- **Pagination on list endpoints.** Both list endpoints apply a hard `LIMIT 200` instead.
- **An SMTP mailer implementation.** The interface admits one, but only the Brevo client ships.
- **Token revocation and refresh tokens.** No server-side session table and no revocation list; a stolen cookie stays valid until its TTL expires. A password reset therefore does not sign other sessions out either.
- **Student email-address changes.** These would require re-verification flow.
- **Admin student directory and CSV export.** Student contact details appear only in the reminder failure view.
- **Automatic date extraction from notices, a mobile app, and WhatsApp delivery.** Excluded by the brief itself.
