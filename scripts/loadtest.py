"""Load-test harness for the reminder queue.

Seeds N due reminders, runs several workers against the FakeMailer, and prints
sent, lost and duplicate counts. Nothing here touches the network or a real mail
provider.

    uv run python -m scripts.loadtest --reminders 1000 --workers 3
    uv run python -m scripts.loadtest --reminders 1000 --workers 3 --kill-one

Definitions, stated so the numbers mean something:

* **sent**      - reminders whose status is 'sent'.
* **lost**      - reminders still 'pending' or 'claimed' when every worker has
                  stopped, plus any that vanished. A correct run loses none.
* **duplicate** - reminders with more than one successful delivery_logs row.
                  Delivery is at-least-once, so a crash mid-run can produce one.

Exit status is non-zero when anything was lost or duplicated, so the script can
gate a build.
"""

import argparse
import asyncio
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from api.config import Settings, get_settings
from api.db import create_engine, create_session_factory
from api.mailer.fake import FakeMailer
from api.security import hash_password
from api.timeutil import now_utc
from worker.loop import Worker

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: bcrypt minimum. The harness creates thousands of users and never authenticates.
SEED_COST = 4


@dataclass(frozen=True, slots=True)
class Counts:
    seeded: int
    sent: int
    pending: int
    claimed: int
    failed: int
    cancelled: int
    successful_logs: int
    duplicated: int

    @property
    def lost(self) -> int:
        """Anything neither delivered nor deliberately stopped."""
        return self.seeded - self.sent - self.failed - self.cancelled

    @property
    def clean(self) -> bool:
        return self.lost == 0 and self.duplicated == 0


#: Same order the test suite uses. TRUNCATE locks each table in the order given
#: and CASCADE pulls in anything referencing them, so two sessions truncating in
#: different orders deadlock. The harness does not import from tests/, so the
#: order is restated here rather than shared.
TRUNCATE_ALL = text(
    "TRUNCATE delivery_logs, reminders, verification_tokens, password_reset_tokens, "
    "rate_limit_events, deadlines, users RESTART IDENTITY CASCADE"
)


async def reset(session: AsyncSession) -> None:
    await session.execute(TRUNCATE_ALL)
    await session.commit()


async def seed(session: AsyncSession, count: int) -> int:
    """Create `count` verified students, one deadline, and `count` due reminders.

    Set-based: seeding 10,000 rows one INSERT at a time would dominate the
    measurement and tell us nothing about the queue.
    """
    password_hash = hash_password("load-test-password", cost=SEED_COST)

    await session.execute(
        text(
            "INSERT INTO users (name, email, password_hash, role, branch, admission_year, "
            "subscribed, email_verified) "
            "SELECT 'Load Student ' || i, 'load' || i || '@example.test', :password_hash, "
            "'student', 'CSE', 2024, true, true FROM generate_series(1, :count) AS i"
        ),
        {"count": count, "password_hash": password_hash},
    )

    result = await session.execute(
        text(
            "INSERT INTO deadlines (title, description, due_at, branch, "
            "target_admission_year, version, status) "
            "VALUES ('Load test deadline', '', :due_at, 'CSE', 2024, 1, 'active') RETURNING id"
        ),
        {"due_at": now_utc() + timedelta(days=90)},
    )
    deadline_id = int(result.scalar_one())

    due_at = now_utc() - timedelta(minutes=5)
    await session.execute(
        text(
            "INSERT INTO reminders (deadline_id, user_id, deadline_version, days_before, "
            "send_at, next_attempt_at, status) "
            "SELECT :deadline_id, u.id, 1, 7, :due_at, :due_at, 'pending' "
            "FROM users u WHERE u.role = 'student'"
        ),
        {"deadline_id": deadline_id, "due_at": due_at},
    )
    await session.commit()
    return deadline_id


async def measure(session: AsyncSession, seeded: int) -> Counts:
    rows = await session.execute(text("SELECT status, count(*) FROM reminders GROUP BY status"))
    by_status = {status: int(count) for status, count in rows}

    successful = await session.execute(
        text("SELECT count(*) FROM delivery_logs WHERE result = 'sent'")
    )
    duplicates = await session.execute(
        text(
            "SELECT count(*) FROM (SELECT reminder_id FROM delivery_logs WHERE result = 'sent' "
            "GROUP BY reminder_id HAVING count(*) > 1) AS d"
        )
    )

    return Counts(
        seeded=seeded,
        sent=by_status.get("sent", 0),
        pending=by_status.get("pending", 0),
        claimed=by_status.get("claimed", 0),
        failed=by_status.get("failed", 0),
        cancelled=by_status.get("cancelled", 0),
        successful_logs=int(successful.scalar_one()),
        duplicated=int(duplicates.scalar_one()),
    )


async def run_in_process_workers(
    engine: AsyncEngine, settings: Settings, worker_count: int, failure_rate: float
) -> None:
    """Run `worker_count` workers concurrently until the queue drains."""

    async def replica() -> None:
        worker = Worker(
            session_factory=create_session_factory(engine),
            mailer=FakeMailer(failure_rate=failure_rate),
            settings=settings,
        )
        while True:
            outcomes = await worker.claim_and_process_once()
            if not outcomes:
                return

    await asyncio.gather(*(replica() for _ in range(worker_count)))


def spawn_worker(database_url: str, settings: Settings) -> subprocess.Popen[str]:
    """Start a real worker process, so it can be killed ungracefully."""
    child_env = {
        **os.environ,
        "DATABASE_URL": database_url,
        "JWT_SECRET": settings.jwt_secret or "loadtest-jwt-secret-placeholder-value",
        "UNSUBSCRIBE_SECRET": settings.unsubscribe_secret or "loadtest-unsub-placeholder",
        "MAILER_BACKEND": "fake",
        "FAKE_MAILER_FAILURE_RATE": "0.0",
        "MAILER_TIMEOUT_SECONDS": "2",
        "LEASE_SECONDS": "6",
        "POLL_INTERVAL_SECONDS": "0.2",
        "CLAIM_BATCH_SIZE": "25",
        "BCRYPT_COST": "4",
        "PYTHONUNBUFFERED": "1",
        # Never outlive the harness, even if it is interrupted.
        "WORKER_EXIT_AFTER_SECONDS": "300",
    }
    return subprocess.Popen(
        [sys.executable, "-m", "worker.loop"],
        cwd=REPO_ROOT,
        env=child_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )


async def run_with_a_kill(
    session: AsyncSession, database_url: str, settings: Settings, worker_count: int
) -> None:
    """Run real worker processes and SIGKILL one mid-flight.

    The survivors must pick up its claims once the lease lapses. This is the
    scenario the resume line refers to, so it uses real processes rather than
    simulated crashes.
    """
    children = [spawn_worker(database_url, settings) for _ in range(worker_count)]
    killed = False
    try:
        for _ in range(600):
            await asyncio.sleep(0.25)
            counts = await measure(session, seeded=0)
            await session.commit()

            # Kill one worker once the batch is visibly in flight.
            if not killed and counts.sent > 0:
                children[0].kill()
                children[0].wait(timeout=30)
                killed = True
                print(f"  killed worker pid {children[0].pid} after {counts.sent} sends")

            if counts.pending == 0 and counts.claimed == 0:
                break
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    child.kill()

    if not killed:
        print("  warning: the run drained before a worker could be killed")


def report(counts: Counts, elapsed: float, label: str) -> None:
    rate = counts.sent / elapsed if elapsed > 0 else 0.0
    print()
    print(f"  {label}")
    print(f"  {'-' * len(label)}")
    print(f"  seeded      {counts.seeded}")
    print(f"  sent        {counts.sent}")
    print(f"  lost        {counts.lost}")
    print(f"  duplicated  {counts.duplicated}")
    print(f"  failed      {counts.failed}")
    print(f"  cancelled   {counts.cancelled}")
    print(f"  still queued pending={counts.pending} claimed={counts.claimed}")
    print(f"  delivery_logs successful rows  {counts.successful_logs}")
    print(f"  elapsed     {elapsed:.2f}s")
    print(f"  throughput  {rate:.0f} reminders/s")
    print()
    print(f"  RESULT: sent={counts.sent}  lost={counts.lost}  duplicated={counts.duplicated}")


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()

    # The harness truncates every table before it seeds. Pointing it at a
    # production database would delete every deadline, student and delivery
    # record, so refuse outright rather than trusting the operator to notice
    # which shell they are in.
    if settings.is_production:
        print(
            "error: refusing to run against ENVIRONMENT=production. This harness "
            "truncates every table. Point TEST_DATABASE_URL or DATABASE_URL at a "
            "throwaway database and unset ENVIRONMENT.",
            file=sys.stderr,
        )
        return 2

    database_url = settings.database_url
    if not database_url:
        print(
            "error: no database connection string. Set POSTGRES_PASSWORD, or "
            "DATABASE_URL for an external database.",
            file=sys.stderr,
        )
        return 2

    engine = create_engine(database_url)
    factory = create_session_factory(engine)

    try:
        async with factory() as session:
            print(f"seeding {args.reminders} due reminders...")
            await reset(session)
            await seed(session, args.reminders)

        run_settings = settings.model_copy(
            update={
                "claim_batch_size": args.batch_size,
                "poll_interval_seconds": 0.1,
                "lease_seconds": max(settings.lease_seconds, 30),
            }
        )

        started = time.perf_counter()
        if args.kill_one:
            print(f"running {args.workers} worker processes, killing one mid-flight...")
            async with factory() as session:
                await run_with_a_kill(session, database_url, run_settings, args.workers)
        else:
            print(f"running {args.workers} in-process workers...")
            await run_in_process_workers(engine, run_settings, args.workers, args.failure_rate)
        elapsed = time.perf_counter() - started

        async with factory() as session:
            counts = await measure(session, seeded=args.reminders)

        label = (
            f"{args.workers} workers, {args.reminders} reminders"
            + (", one killed mid-run" if args.kill_one else "")
            + (f", failure rate {args.failure_rate}" if args.failure_rate else "")
        )
        report(counts, elapsed, label)

        if args.failure_rate > 0:
            # Failures are the point of that run; only duplicates are a defect.
            return 0 if counts.duplicated == 0 else 1
        return 0 if counts.clean else 1
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.loadtest", description=__doc__)
    parser.add_argument("--reminders", type=int, default=1000, help="how many to seed")
    parser.add_argument("--workers", type=int, default=3, help="concurrent workers")
    parser.add_argument("--batch-size", type=int, default=25, help="claim batch size")
    parser.add_argument(
        "--failure-rate", type=float, default=0.0, help="FakeMailer failure probability"
    )
    parser.add_argument(
        "--kill-one",
        action="store_true",
        help="run real worker processes and SIGKILL one mid-flight",
    )
    args = parser.parse_args(argv)

    if sys.platform == "win32":
        # psycopg's async mode cannot drive the default ProactorEventLoop.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
