"""Email verification.

Until an address is confirmed the system sends it nothing but verification and
signup-notice mail, and the account cannot sign in. Confirming it runs the
backfill, so a student who verifies a week after signing up still receives
reminders for every upcoming deadline.
"""

from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import func, select

from api.constants import RATE_LIMIT_VERIFICATION_RESEND, VERIFICATION_TOKEN_TTL_HOURS
from api.deps import SessionDep, SessionFactoryDep, SettingsDep
from api.fanout import backfill_student
from api.models import User, VerificationToken
from api.notifications import send_verification_email
from api.ratelimit import RateLimited, enforce, verification_resend_key
from api.schemas import EmailRequest, MessageResponse, TokenRequest
from api.security import generate_verification_token, hash_verification_token
from api.timeutil import now_utc, study_year_from_admission_year

router = APIRouter(prefix="/api/verification", tags=["verification"])

#: Identical whether or not the address exists, so resend is not an oracle.
_RESEND_ACCEPTED = "If that address needs confirming, a new link is on its way."


async def issue_and_send(
    session: SessionDep, *, user: User, settings: SettingsDep, mailer: object
) -> None:
    """Create a fresh verification token and email its link.

    Only the hash is stored, so a leaked backup yields no usable links.
    """
    raw, token_hash = generate_verification_token()
    expires_at = now_utc() + timedelta(hours=VERIFICATION_TOKEN_TTL_HOURS)
    session.add(VerificationToken(user_id=user.id, token_hash=token_hash, expires_at=expires_at))
    await session.flush()

    study_year = (
        study_year_from_admission_year(user.admission_year, now_utc())
        if user.admission_year is not None
        else 0
    )
    await send_verification_email(
        mailer,  # type: ignore[arg-type]
        to=user.email,
        name=user.name,
        branch=user.branch or "",
        study_year=study_year,
        token=raw,
        expires_at=expires_at,
        base_url=settings.app_base_url,
    )


@router.post("/verify", response_model=MessageResponse)
async def verify(payload: TokenRequest, session: SessionDep) -> MessageResponse:
    """Consume a verification token.

    Expired and invalid are reported distinctly: the holder already has the
    token, so saying which it is leaks nothing and tells them what to do next.
    """
    at = now_utc()
    token_hash = hash_verification_token(payload.token)

    record = await session.scalar(
        select(VerificationToken).where(VerificationToken.token_hash == token_hash)
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This confirmation link is not valid. Request a new one by signing up again.",
        )
    if record.used_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This confirmation link has already been used. Try signing in.",
        )
    if record.expires_at <= at:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "This confirmation link has expired. Sign up again with the same address "
                "to get a fresh one."
            ),
        )

    user = await session.scalar(select(User).where(User.id == record.user_id))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This confirmation link is not valid.",
        )

    record.used_at = at
    already_verified = user.email_verified
    user.email_verified = True
    await session.flush()

    # Newly eligible: create reminders for every upcoming deadline that matches.
    if not already_verified and user.branch is not None and user.admission_year is not None:
        if user.subscribed:
            await backfill_student(
                session,
                user_id=user.id,
                branch=user.branch,
                admission_year=user.admission_year,
                now=at,
            )

    return MessageResponse(message="Your email address is confirmed. You can sign in now.")


@router.post("/resend", status_code=status.HTTP_202_ACCEPTED, response_model=MessageResponse)
async def resend(
    payload: EmailRequest,
    request: Request,
    session: SessionDep,
    factory: SessionFactoryDep,
    settings: SettingsDep,
) -> MessageResponse:
    """Send a fresh verification link, if the address needs one."""
    limit, window = RATE_LIMIT_VERIFICATION_RESEND
    try:
        await enforce(
            factory,
            key=verification_resend_key(payload.email),
            limit=limit,
            window_seconds=window,
        )
    except RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many confirmation emails requested. Try again later.",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc

    user = await session.scalar(select(User).where(func.lower(User.email) == payload.email))

    # Same response for every case; only an unverified student gets mail.
    if user is not None and user.role == "student" and not user.email_verified:
        await issue_and_send(session, user=user, settings=settings, mailer=request.app.state.mailer)

    return MessageResponse(message=_RESEND_ACCEPTED)
