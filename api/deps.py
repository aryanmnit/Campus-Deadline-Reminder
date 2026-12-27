"""FastAPI dependencies: database sessions, settings, and the current user.

Role enforcement lives here and is applied on every protected endpoint. The
React app also guards admin routes, but only for navigation: client-side guards
are not security.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.config import Settings
from api.models import User
from api.security import TokenError, decode_session_token

#: Name of the httpOnly session cookie.
SESSION_COOKIE = "session"


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    """The raw factory, for work that must commit outside the request transaction.

    Rate limiting uses this: an attempt counter that rolls back with the failed
    request it is counting does not limit anything.
    """
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    return factory


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, committed on success and rolled back on error."""
    factory = request.app.state.session_factory
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
SessionFactoryDep = Annotated["async_sessionmaker[AsyncSession]", Depends(get_session_factory)]


def client_ip(request: Request) -> str:
    """Caller's IP, honouring the X-Forwarded-For header our own nginx sets.

    Only the left-most entry is used, and only because this service is never
    exposed except behind that proxy.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


ClientIpDep = Annotated[str, Depends(client_ip)]

_UNAUTHENTICATED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not signed in.",
)


async def get_current_user(request: Request, session: SessionDep, settings: SettingsDep) -> User:
    """Resolve the session cookie to a user row, or raise 401."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise _UNAUTHENTICATED

    try:
        claims = decode_session_token(token, secret=settings.jwt_secret)
    except TokenError as exc:
        raise _UNAUTHENTICATED from exc

    user = await session.scalar(select(User).where(User.id == claims.user_id))
    if user is None:
        # The account was removed while a valid cookie was still in circulation.
        raise _UNAUTHENTICATED
    return user


CurrentUserDep = Annotated[User, Depends(get_current_user)]


async def require_admin(user: CurrentUserDep) -> User:
    """Server-side admin enforcement. Applied to every privileged endpoint."""
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access is required.",
        )
    return user


async def require_student(user: CurrentUserDep) -> User:
    if user.role != "student":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This endpoint is for student accounts.",
        )
    return user


AdminDep = Annotated[User, Depends(require_admin)]
StudentDep = Annotated[User, Depends(require_student)]
