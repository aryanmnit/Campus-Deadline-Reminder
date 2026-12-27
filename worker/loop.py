"""Worker entry point: poll, claim, send, record.

Run with:
    uv run python -m worker.loop

Scales by running more replicas; `SKIP LOCKED` keeps them off each other's rows.
Startup validates that the lease comfortably exceeds the mailer timeout, because
a lease expiring mid-send is how duplicate deliveries are manufactured.
"""

import asyncio
import contextlib
import logging
import os
import signal
import sys
import time
from types import FrameType

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.config import Settings, get_settings, validate_runtime_config, validate_worker_config
from api.db import create_engine, create_session_factory
from api.mailer.base import Mailer
from api.main import build_mailer
from api.ratelimit import prune
from worker.claim import claim_batch
from worker.send import Outcome, process_reminder

logger = logging.getLogger("worker")

#: Prune rate-limit events every N idle polls rather than every pass.
PRUNE_EVERY_N_POLLS = 120

#: Safety valve, read from the environment and unset in normal operation. The
#: crash-recovery test spawns a real worker and kills it; if the test process is
#: itself interrupted first, that child would otherwise keep polling the test
#: database forever and quietly consume other tests' reminders.
MAX_RUNTIME_ENV = "WORKER_EXIT_AFTER_SECONDS"


class Worker:
    """One polling worker. Owns no state beyond its shutdown flag."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        mailer: Mailer,
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._mailer = mailer
        self._settings = settings
        self._stopping = False
        self._polls = 0

    def request_stop(self) -> None:
        """Finish the reminder in hand, then exit."""
        self._stopping = True

    @staticmethod
    def _runtime_deadline() -> float | None:
        raw = os.environ.get(MAX_RUNTIME_ENV, "").strip()
        if not raw:
            return None
        return time.monotonic() + float(raw)

    async def claim_and_process_once(self) -> list[Outcome]:
        """One cycle: claim a batch, then process each reminder in its own
        transaction. Returns the outcome of each reminder claimed."""
        async with self._session_factory() as session:
            claimed = await claim_batch(
                session,
                batch_size=self._settings.claim_batch_size,
                lease_seconds=self._settings.lease_seconds,
            )
            # Ownership is not real until this commits.
            await session.commit()

        outcomes: list[Outcome] = []
        for reminder in claimed:
            async with self._session_factory() as session:
                try:
                    outcome = await process_reminder(
                        session,
                        reminder=reminder,
                        mailer=self._mailer,
                        settings=self._settings,
                    )
                    await session.commit()
                except Exception:
                    await session.rollback()
                    # The lease lapses and another worker retries it.
                    logger.exception("reminder %s raised; leaving it to the lease", reminder.id)
                    continue
                outcomes.append(outcome)
                logger.info("reminder %s -> %s", reminder.id, outcome.value)

        return outcomes

    async def _maybe_prune(self) -> None:
        self._polls += 1
        if self._polls % PRUNE_EVERY_N_POLLS:
            return
        async with self._session_factory() as session:
            removed = await prune(session)
            await session.commit()
        if removed:
            logger.info("pruned %s expired rate-limit events", removed)

    async def run_forever(self) -> None:
        logger.info(
            "worker started: batch=%s poll=%ss lease=%ss timeout=%ss",
            self._settings.claim_batch_size,
            self._settings.poll_interval_seconds,
            self._settings.lease_seconds,
            self._settings.mailer_timeout_seconds,
        )
        deadline = self._runtime_deadline()
        while not self._stopping:
            if deadline is not None and time.monotonic() > deadline:
                logger.info("%s elapsed; exiting", MAX_RUNTIME_ENV)
                break
            try:
                outcomes = await self.claim_and_process_once()
            except Exception:
                logger.exception("claim cycle failed; backing off")
                await asyncio.sleep(self._settings.poll_interval_seconds)
                continue

            await self._maybe_prune()

            if not outcomes:
                # Nothing due: wait before asking again.
                await asyncio.sleep(self._settings.poll_interval_seconds)

        logger.info("worker stopped")


async def run() -> int:
    settings = get_settings()
    validate_runtime_config(settings)
    # Fails fast and loudly: a short lease duplicates deliveries.
    validate_worker_config(settings)

    engine = create_engine(settings.database_url)
    worker = Worker(
        session_factory=create_session_factory(engine),
        mailer=build_mailer(settings),
        settings=settings,
    )

    loop = asyncio.get_running_loop()

    def handle_signal(_signum: int, _frame: FrameType | None) -> None:
        logger.info("shutdown signal received; finishing the current reminder")
        worker.request_stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, AttributeError):
            loop.add_signal_handler(sig, worker.request_stop)
        if sys.platform == "win32":
            signal.signal(sig, handle_signal)

    try:
        await worker.run_forever()
    finally:
        await engine.dispose()
    return 0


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


if __name__ == "__main__":
    raise SystemExit(main())
