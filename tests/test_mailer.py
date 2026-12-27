"""Mailer interface and implementations.

Validates Requirements 19.1-19.6.

The Brevo client is asserted against a stub transport, never the network. No
test ever needs BREVO_API_KEY.
"""

import httpx
import pytest

from api.config import Settings
from api.mailer.base import Mailer, SendFailed
from api.mailer.brevo import BREVO_ENDPOINT, BrevoMailer
from api.mailer.fake import FakeMailer
from api.main import build_mailer


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": "postgresql+psycopg://u:p@localhost:5432/d",
        "jwt_secret": "x" * 32,
        "unsubscribe_secret": "y" * 32,
    }
    return Settings(**{**base, **overrides})  # type: ignore[arg-type]


# --- Interface ----------------------------------------------------------


def test_both_implementations_satisfy_the_protocol() -> None:
    assert isinstance(FakeMailer(), Mailer)
    assert isinstance(
        BrevoMailer(api_key="k", from_email="a@b.test", from_name="n", timeout_seconds=10),
        Mailer,
    )


def test_the_backend_is_selected_from_configuration() -> None:
    assert isinstance(build_mailer(_settings(mailer_backend="fake")), FakeMailer)
    brevo = build_mailer(
        _settings(mailer_backend="brevo", brevo_api_key="secret", mail_from_email="noreply@test")
    )
    assert isinstance(brevo, BrevoMailer)


def test_brevo_requires_its_credentials() -> None:
    with pytest.raises(ValueError, match="BREVO_API_KEY"):
        BrevoMailer(api_key="", from_email="a@b.test", from_name="n", timeout_seconds=10)
    with pytest.raises(ValueError, match="MAIL_FROM_EMAIL"):
        BrevoMailer(api_key="k", from_email="", from_name="n", timeout_seconds=10)


# --- FakeMailer ----------------------------------------------------------


async def test_fake_mailer_records_what_it_sent() -> None:
    mailer = FakeMailer(failure_rate=0.0)
    await mailer.send(to="a@b.test", subject="s", html="<p>h</p>", text="t")

    assert mailer.recipients() == ["a@b.test"]
    assert mailer.outbox[0].subject == "s"
    assert mailer.attempts == 1


async def test_fake_mailer_at_rate_one_always_fails() -> None:
    mailer = FakeMailer(failure_rate=1.0)
    with pytest.raises(SendFailed):
        await mailer.send(to="a@b.test", subject="s", html="h", text="t")
    assert mailer.outbox == []
    assert mailer.attempts == 1


async def test_fake_mailer_at_rate_zero_never_fails() -> None:
    mailer = FakeMailer(failure_rate=0.0)
    for index in range(50):
        await mailer.send(to=f"{index}@b.test", subject="s", html="h", text="t")
    assert len(mailer.outbox) == 50


async def test_fake_mailer_is_deterministic_under_a_seed() -> None:
    async def run() -> int:
        mailer = FakeMailer(failure_rate=0.5, seed=1234)
        delivered = 0
        for index in range(40):
            try:
                await mailer.send(to=f"{index}@b.test", subject="s", html="h", text="t")
            except SendFailed:
                continue
            delivered += 1
        return delivered

    assert await run() == await run()


def test_fake_mailer_rejects_an_impossible_rate() -> None:
    with pytest.raises(ValueError, match="failure_rate"):
        FakeMailer(failure_rate=1.5)


# --- BrevoMailer against a stub transport -------------------------------


async def test_brevo_posts_the_expected_request() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["api_key"] = request.headers.get("api-key")
        captured["body"] = request.read().decode()
        return httpx.Response(201, json={"messageId": "abc"})

    mailer = BrevoMailer(
        api_key="test-key", from_email="noreply@campus.test", from_name="Campus", timeout_seconds=5
    )
    transport = httpx.MockTransport(handler)
    mailer._client_factory = lambda: httpx.AsyncClient(transport=transport, timeout=5)

    await mailer.send(to="student@campus.test", subject="Reminder", html="<p>x</p>", text="x")

    assert captured["url"] == BREVO_ENDPOINT
    assert captured["api_key"] == "test-key"
    body = str(captured["body"])
    assert "student@campus.test" in body
    assert "noreply@campus.test" in body
    assert "htmlContent" in body
    assert "textContent" in body


@pytest.mark.parametrize("status_code", [400, 401, 402, 429, 500, 503])
async def test_brevo_turns_an_error_response_into_send_failed(status_code: int) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"code": "bad", "message": "nope"})

    mailer = BrevoMailer(api_key="k", from_email="a@b.test", from_name="n", timeout_seconds=5)
    transport = httpx.MockTransport(handler)
    mailer._client_factory = lambda: httpx.AsyncClient(transport=transport, timeout=5)

    with pytest.raises(SendFailed, match=str(status_code)):
        await mailer.send(to="a@b.test", subject="s", html="h", text="t")


async def test_brevo_turns_a_transport_error_into_send_failed() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out")

    mailer = BrevoMailer(api_key="k", from_email="a@b.test", from_name="n", timeout_seconds=1)
    transport = httpx.MockTransport(handler)
    mailer._client_factory = lambda: httpx.AsyncClient(transport=transport, timeout=1)

    with pytest.raises(SendFailed, match="request failed"):
        await mailer.send(to="a@b.test", subject="s", html="h", text="t")


def test_the_provider_protocol_lives_only_in_its_own_module() -> None:
    """Requirement 19.4: swapping providers must be one new file.

    Two modules may *name* the backend - `config.py` declares the setting and
    `main.py` selects it - but neither may know the wire protocol. The endpoint
    URL and the `api-key` header are the markers of that knowledge.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    protocol_markers = ("api.brevo.com", "api-key", "htmlContent", "textContent")

    offenders: list[str] = []
    for path in list((root / "api").rglob("*.py")) + list((root / "worker").rglob("*.py")):
        if path.name == "brevo.py":
            continue
        content = path.read_text(encoding="utf-8")
        if any(marker in content for marker in protocol_markers):
            offenders.append(str(path.relative_to(root)))

    assert offenders == [], f"Brevo wire details leaked into: {offenders}"


def test_only_configuration_and_the_factory_name_the_backend() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    allowed = {"brevo.py", "config.py", "main.py"}

    namers = sorted(
        path.name
        for path in list((root / "api").rglob("*.py")) + list((root / "worker").rglob("*.py"))
        if "brevo" in path.read_text(encoding="utf-8").lower()
    )
    assert set(namers) <= allowed, f"unexpected modules naming the provider: {namers}"
