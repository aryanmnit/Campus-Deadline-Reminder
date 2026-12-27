"""Authentication: login, logout, and the session identity endpoint.

The JWT is carried in an httpOnly, Secure, SameSite=Strict cookie. JavaScript
cannot read it, which is why `GET /api/auth/me` exists: the React app has no
other way to learn its own role.
"""

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import func, select

from api.constants import RATE_LIMIT_LOGIN
from api.deps import (
    SESSION_COOKIE,
    ClientIpDep,
    CurrentUserDep,
    SessionDep,
    SessionFactoryDep,
    SettingsDep,
)
from api.models import User
from api.ratelimit import RateLimited, enforce, login_key
from api.schemas import LoginRequest, MeResponse, MessageResponse
from api.security import create_session_token, verify_password
from api.timeutil import now_utc, study_year_from_admission_year

router = APIRouter(prefix="/api/auth", tags=["auth"])

#: One message for both "no such account" and "wrong password", so the endpoint
#: is not an oracle for which addresses are registered.
_INVALID_CREDENTIALS = "Email or password is incorrect."


def _set_session_cookie(response: Response, token: str, *, settings: SettingsDep) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )


def to_me_response(user: User) -> MeResponse:
    study_year = (
        study_year_from_admission_year(user.admission_year, now_utc())
        if user.admission_year is not None
        else None
    )
    return MeResponse(
        id=user.id,
        name=user.name,
        email=user.email,
        role=user.role,  # type: ignore[arg-type]
        branch=user.branch,  # type: ignore[arg-type]
        study_year=study_year,
        subscribed=user.subscribed,
        email_verified=user.email_verified,
    )


@router.post("/login", response_model=MessageResponse)
async def login(
    payload: LoginRequest,
    response: Response,
    session: SessionDep,
    factory: SessionFactoryDep,
    settings: SettingsDep,
    ip: ClientIpDep,
) -> MessageResponse:
    limit, window = RATE_LIMIT_LOGIN
    try:
        await enforce(
            factory,
            key=login_key(payload.email, ip),
            limit=limit,
            window_seconds=window,
        )
    except RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many sign-in attempts. Try again shortly.",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc

    user = await session.scalar(select(User).where(func.lower(User.email) == payload.email))

    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_INVALID_CREDENTIALS)

    if user.role == "student" and not user.email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Verify your email address before signing in. Check your inbox for the link.",
        )

    token = create_session_token(
        user_id=user.id,
        role=user.role,
        secret=settings.jwt_secret,
        ttl_seconds=settings.session_ttl_seconds,
    )
    _set_session_cookie(response, token, settings=settings)
    return MessageResponse(message="Signed in.")


@router.post("/logout", response_model=MessageResponse)
async def logout(response: Response, settings: SettingsDep) -> MessageResponse:
    """Clear the cookie.

    There is no server-side session table and no revocation list in version 1,
    so this clears the browser's copy only; a token already stolen stays valid
    until it expires. That limitation is recorded in the README.
    """
    response.delete_cookie(
        key=SESSION_COOKIE,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )
    return MessageResponse(message="Signed out.")


@router.get("/me", response_model=MeResponse)
async def me(user: CurrentUserDep) -> MeResponse:
    return to_me_response(user)
