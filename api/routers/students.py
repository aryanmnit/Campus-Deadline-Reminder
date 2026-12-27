"""Student signup and self-service profile edits.

Signup always answers 202 with the same body, whether the address was new,
already registered but unverified, or already verified. Behind that single
response the system sends a different email in each case, so there is no
enumeration oracle while the real owner of the address still learns what
happened.
"""

from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import func, select

from api.constants import (
    RATE_LIMIT_SIGNUP,
    VERIFICATION_TOKEN_TTL_HOURS,
)
from api.deps import ClientIpDep, SessionDep, SessionFactoryDep, SettingsDep, StudentDep
from api.fanout import backfill_student, cancel_mismatched_for_user
from api.models import User, VerificationToken
from api.notifications import send_signup_notice_email, send_verification_email
from api.ratelimit import RateLimited, enforce, signup_key
from api.routers.auth import to_me_response
from api.schemas import MeResponse, MessageResponse, StudentCreate, StudentUpdate
from api.security import PasswordPolicyError, generate_verification_token, hash_password
from api.timeutil import (
    admission_year_from_study_year,
    now_utc,
    study_year_from_admission_year,
)
from api.validators import is_domain_allowed

router = APIRouter(prefix="/api/students", tags=["students"])

#: Identical for every signup outcome.
_SIGNUP_ACCEPTED = (
    "Check your inbox. If the address can be used, a confirmation link is on its way."
)


async def _issue_verification(
    session: SessionDep, *, user: User, settings: SettingsDep, mailer: object
) -> None:
    raw, token_hash = generate_verification_token()
    expires_at = now_utc() + timedelta(hours=VERIFICATION_TOKEN_TTL_HOURS)
    session.add(VerificationToken(user_id=user.id, token_hash=token_hash, expires_at=expires_at))
    await session.flush()
    await send_verification_email(
        mailer,  # type: ignore[arg-type]
        to=user.email,
        name=user.name,
        branch=user.branch or "",
        study_year=study_year_from_admission_year(user.admission_year or 0, now_utc())
        if user.admission_year
        else 0,
        token=raw,
        expires_at=expires_at,
        base_url=settings.app_base_url,
    )


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=MessageResponse)
async def create_student(
    payload: StudentCreate,
    request: Request,
    session: SessionDep,
    factory: SessionFactoryDep,
    settings: SettingsDep,
    ip: ClientIpDep,
) -> MessageResponse:
    limit, window = RATE_LIMIT_SIGNUP
    try:
        await enforce(factory, key=signup_key(ip), limit=limit, window_seconds=window)
    except RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many sign-up attempts from this network. Try again later.",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc

    if not is_domain_allowed(payload.email, settings.allowed_email_domains):
        allowed = ", ".join(settings.allowed_email_domains)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Sign-up is restricted to these email domains: {allowed}.",
        )

    try:
        password_hash = hash_password(payload.password, cost=settings.bcrypt_cost)
    except PasswordPolicyError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    mailer = request.app.state.mailer
    existing = await session.scalar(select(User).where(func.lower(User.email) == payload.email))

    if existing is not None:
        # Same response either way; the email differs.
        if existing.email_verified:
            await send_signup_notice_email(
                mailer, to=existing.email, name=existing.name, base_url=settings.app_base_url
            )
        else:
            await _issue_verification(session, user=existing, settings=settings, mailer=mailer)
        return MessageResponse(message=_SIGNUP_ACCEPTED)

    user = User(
        name=payload.name,
        email=payload.email,
        password_hash=password_hash,
        role="student",
        branch=payload.branch,
        admission_year=admission_year_from_study_year(payload.study_year, now_utc()),
        subscribed=True,
        email_verified=False,
    )
    session.add(user)
    await session.flush()

    await _issue_verification(session, user=user, settings=settings, mailer=mailer)
    return MessageResponse(message=_SIGNUP_ACCEPTED)


@router.patch("/me", response_model=MeResponse)
async def update_me(payload: StudentUpdate, user: StudentDep, session: SessionDep) -> MeResponse:
    """Correct a name, branch or year of study.

    A cohort change cancels the reminders that no longer apply and backfills the
    ones that now do, in this request's transaction. Email changes are out of
    scope for version 1: they would need re-verification.
    """
    at = now_utc()
    cohort_changed = False

    if payload.name is not None:
        user.name = payload.name

    if payload.branch is not None and payload.branch != user.branch:
        user.branch = payload.branch
        cohort_changed = True

    if payload.study_year is not None:
        new_admission_year = admission_year_from_study_year(payload.study_year, at)
        if new_admission_year != user.admission_year:
            user.admission_year = new_admission_year
            cohort_changed = True

    await session.flush()

    if cohort_changed and user.branch is not None and user.admission_year is not None:
        await cancel_mismatched_for_user(
            session,
            user_id=user.id,
            branch=user.branch,
            admission_year=user.admission_year,
        )
        if user.subscribed and user.email_verified:
            await backfill_student(
                session,
                user_id=user.id,
                branch=user.branch,
                admission_year=user.admission_year,
                now=at,
            )

    return to_me_response(user)
