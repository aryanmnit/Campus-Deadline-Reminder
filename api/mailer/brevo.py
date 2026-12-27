"""Brevo transactional email client.

Chosen because Brevo's free tier verifies a *sender address* rather than
requiring a verified domain, so it can actually deliver to arbitrary classmate
addresses without owning a domain.

The provider is referenced only in this file. Swapping to SES or SMTP means a
new module implementing :class:`~api.mailer.base.Mailer` and a line in
``build_mailer``; nothing else changes.
"""

from collections.abc import Callable

import httpx

from api.mailer.base import SendFailed

BREVO_ENDPOINT = "https://api.brevo.com/v3/smtp/email"


class BrevoMailer:
    """Posts one message per call to the Brevo transactional API."""

    def __init__(
        self,
        *,
        api_key: str,
        from_email: str,
        from_name: str,
        timeout_seconds: float,
    ) -> None:
        if not api_key:
            raise ValueError("BREVO_API_KEY is required for the Brevo mailer.")
        if not from_email:
            raise ValueError("MAIL_FROM_EMAIL is required for the Brevo mailer.")
        self._api_key = api_key
        self._from_email = from_email
        self._from_name = from_name
        self._timeout = timeout_seconds
        # Overridden in tests with a MockTransport, so no test ever needs a real
        # API key or network access.
        self._client_factory: Callable[[], httpx.AsyncClient] = self._default_client

    def _default_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout)

    async def send(self, *, to: str, subject: str, html: str, text: str) -> None:
        payload = {
            "sender": {"email": self._from_email, "name": self._from_name},
            "to": [{"email": to}],
            "subject": subject,
            "htmlContent": html,
            "textContent": text,
        }
        headers = {
            "api-key": self._api_key,
            "content-type": "application/json",
            "accept": "application/json",
        }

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
