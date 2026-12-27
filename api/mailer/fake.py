"""In-memory mailer used by every automated test and the load harness.

Never touches the network. The failure rate is configurable so the retry and
give-up paths can be exercised deterministically at 0.0 and 1.0, and
probabilistically in between.
"""

import asyncio
import random
from dataclasses import dataclass, field

from api.mailer.base import SendFailed


@dataclass(frozen=True, slots=True)
class SentMessage:
    to: str
    subject: str
    html: str
    text: str


@dataclass
class FakeMailer:
    """Records what it was asked to send and fails at a configured rate."""

    failure_rate: float = 0.0
    #: Artificial delay per send, used by the lease-safety test.
    delay_seconds: float = 0.0
    seed: int | None = None
    outbox: list[SentMessage] = field(default_factory=list)
    attempts: int = 0

    def __post_init__(self) -> None:
        if not 0.0 <= self.failure_rate <= 1.0:
            raise ValueError("failure_rate must be between 0.0 and 1.0")
        self._random = random.Random(self.seed)

    async def send(self, *, to: str, subject: str, html: str, text: str) -> None:
        self.attempts += 1
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.failure_rate >= 1.0 or (
            self.failure_rate > 0.0 and self._random.random() < self.failure_rate
        ):
            raise SendFailed(f"FakeMailer: simulated provider failure for {to}")
        self.outbox.append(SentMessage(to=to, subject=subject, html=html, text=text))

    def recipients(self) -> list[str]:
        return [message.to for message in self.outbox]

    def clear(self) -> None:
        self.outbox.clear()
        self.attempts = 0
