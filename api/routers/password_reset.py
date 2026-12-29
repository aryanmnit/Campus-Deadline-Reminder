"""Password reset.

Two endpoints, both public, both answering without revealing whether an address
is registered. The token in the link is the only credential, so it is 32 random
bytes, stored only as a SHA-256 hash, valid for one hour, and usable once.

Completing a reset proves control of the inbox, so it also confirms an
unverified address and backfills that student's reminders - the same evidence
the verification link provides.

It deliberately does **not** sign the user in. A reset link arrives by email,
and email is forwarded, shared and left open on shared machines; requiring the
new password to be typed once more keeps possession of the link from being
possession of the session.
"""

from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import func, select, text

from api.constants import (
    PASSWORD_RESET_TOKEN_TTL_HOURS,
    RATE_LIMIT_PASSWORD_RESET_EMAIL,
    RATE_LIMIT_PASSWORD_RESET_IP,
)
from api.db import execute_rowcount
from api.deps import ClientIpDep, SessionDep, SessionFactoryDep, SettingsDep
from api.fanout import backfill_student
from api.models import PasswordResetToken, User
from api.notifications import send_password_reset_email
from api.ratelimit import (
    RateLimited,
    enforce,
    password_reset_email_key,
    password_reset_ip_key,
)
from api.schemas import EmailRequest, MessageResponse, PasswordResetConfirm
from api.security import (
    PasswordPolicyError,
    generate_password_reset_token,
    hash_password,
    hash_password_reset_token,
)
from api.timeutil import now_utc

router = APIRouter(prefix="/api/auth/password-reset", tags=["password-reset"])

#: Identical whether or not the address exists.
_REQUEST_ACCEPTED = "If that address is registered, a password reset link is on its way."

_RATE_LIMITED = "Too many password reset requests. Try again later."


@router.post("/request", status_code=status.HTTP_202_ACCEPTED, response_model=MessageResponse)
async def request_reset(
    payload: EmailRequest,
    request: Request,
    session: SessionDep,
    factory: SessionFactoryDep,
    settings: SettingsDep,
    ip: ClientIpDep,
) -> MessageResponse:
    """Email a reset link, if the address belongs to a real account."""
    email_limit, email_window = RATE_LIMIT_PASSWORD_RESET_EMAIL
    ip_limit, ip_window = RATE_LIMIT_PASSWORD_RESET_IP

    try:
        # The IP limit is checked first so that probing many addresses from one
        # machine is capped even when each address is only tried once.
        await enforce(
            factory,
            key=password_reset_ip_key(ip),
            limit=ip_limit,
            window_seconds=ip_window,
        )
        await enforce(
            factory,
            key=password_reset_email_key(payload.email),
            limit=email_limit,
            window_seconds=email_window,
        )
    except RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=_RATE_LIMITED,
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc

    user = await session.scalar(select(User).where(func.lower(User.email) == payload.email))

    if user is not None:
        raw, token_hash = generate_password_reset_token()
        expires_at = now_utc() + timedelta(hours=PASSWORD_RESET_TOKEN_TTL_HOURS)
        session.add(
            PasswordResetToken(user_id=user.id, token_hash=token_hash, expires_at=expires_at)
        )
        await session.flush()
        await send_password_reset_email(
            request.app.state.mailer,
            to=user.email,
            name=user.name,
            token=raw,
            expires_at=expires_at,
            base_url=settings.app_base_url,
        )

    return MessageResponse(message=_REQUEST_ACCEPTED)


@router.post("/confirm", response_model=MessageResponse)
async def confirm_reset(
    payload: PasswordResetConfirm, session: SessionDep, settings: SettingsDep
) -> MessageResponse:
    """Consume a reset token and set the new password.

    Expired and invalid are reported distinctly: the holder already has the
    token, so naming which it is leaks nothing and tells them what to do next.
    """
    at = now_utc()
    token_hash = hash_password_reset_token(payload.token)

    record = await session.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link is not valid. Request a new one.",
        )
    if record.used_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link has already been used. Request a new one.",
        )
    if record.expires_at <= at:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link has expired. Request a new one.",
        )

    user = await session.scalar(select(User).where(User.id == record.user_id))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link is not valid.",
        )

    # Same bounds as signup, from the same validator.
    try:
        user.password_hash = hash_password(payload.password, cost=settings.bcrypt_cost)
    except PasswordPolicyError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    record.used_at = at

    # Any other outstanding token for this user is now void: a completed reset
    # means every earlier request has served its purpose or was not the user's.
    await execute_rowcount(
        session,
        text(
            "UPDATE password_reset_tokens SET used_at = CAST(:at AS timestamptz) "
            "WHERE user_id = CAST(:user_id AS bigint) AND used_at IS NULL"
        ),
        {"at": at, "user_id": user.id},
    )

    # Receiving the link proves control of the inbox, which is exactly what the
    # verification link proves, so an unverified account becomes verified here.
    became_verified = not user.email_verified
    if became_verified:
        user.email_verified = True
    await session.flush()

    if (
        became_verified
        and user.role == "student"
        and user.subscribed
        and user.branch is not None
        and user.admission_year is not None
    ):
        await backfill_student(
            session,
            user_id=user.id,
            branch=user.branch,
            admission_year=user.admission_year,
            now=at,
        )

    # No session is established: possession of an emailed link must not be
    # possession of a session.
    return MessageResponse(message="Your password has been changed. You can sign in now.")
