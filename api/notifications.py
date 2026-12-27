"""Composing and sending the system's emails.

Templates render every timestamp in IST, because the recipient reads them in
India; the database and the API stay in UTC. This module is the only place that
knows what each message says.
"""

from datetime import datetime
from typing import Any

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape

from api.mailer.base import Mailer
from api.timeutil import IST

_env = Environment(
    loader=PackageLoader("api.mailer", "templates"),
    autoescape=select_autoescape(["html"]),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def format_ist(value: datetime, *, with_time: bool = True) -> str:
    """Render a UTC instant as an IST wall-clock string for an email body."""
    local = value.astimezone(IST)
    if with_time:
        return local.strftime("%d %b %Y, %I:%M %p").replace(" 0", " ")
    return local.strftime("%d %b %Y")


_env.filters["ist"] = format_ist


def render(template: str, **context: Any) -> tuple[str, str]:
    """Render the HTML and text bodies of a template pair."""
    html = _env.get_template(f"{template}.html").render(**context)
    text = _env.get_template(f"{template}.txt").render(**context)
    return html, text


async def send_verification_email(
    mailer: Mailer,
    *,
    to: str,
    name: str,
    branch: str,
    study_year: int,
    token: str,
    expires_at: datetime,
    base_url: str,
) -> None:
    html, text = render(
        "verification",
        name=name,
        branch=branch,
        study_year=study_year,
        verification_url=f"{base_url.rstrip('/')}/verify/{token}",
        expires_at_ist=format_ist(expires_at),
    )
    await mailer.send(
        to=to, subject="Confirm your email for campus deadline reminders", html=html, text=text
    )


async def send_signup_notice_email(mailer: Mailer, *, to: str, name: str, base_url: str) -> None:
    """Sent when someone tries to sign up with an address that already exists.

    Carries a login link and never a verification link, so the response to the
    signup request can stay identical regardless of which case applied.
    """
    html, text = render(
        "signup_notice",
        name=name,
        login_url=f"{base_url.rstrip('/')}/login",
    )
    await mailer.send(
        to=to,
        subject="Someone tried to sign up with your address",
        html=html,
        text=text,
    )
