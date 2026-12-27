"""The mailer interface.

One operation, no provider types in the signature, so swapping providers is a
new file and nothing else.
"""

from typing import Protocol, runtime_checkable


class SendFailed(Exception):
    """A send attempt failed. The message is recorded in delivery_logs."""


@runtime_checkable
class Mailer(Protocol):
    """Anything that can deliver one message."""

    async def send(self, *, to: str, subject: str, html: str, text: str) -> None:
        """Deliver a message, or raise :class:`SendFailed`."""
        ...
