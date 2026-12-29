"""ASGI application.

No CORS middleware is registered, and that is deliberate: nginx serves the
built bundle and proxies `/api/*` from the same origin, so cross-origin requests
never occur. Adding CORS here would only create a way to weaken that.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from api.config import Settings, get_settings, validate_runtime_config
from api.db import create_engine, create_session_factory
from api.mailer.base import Mailer
from api.mailer.fake import FakeMailer
from api.routers import (
    auth,
    deadlines,
    password_reset,
    reminders,
    students,
    subscription,
    verification,
)
from api.schemas import MessageResponse


def build_mailer(settings: Settings) -> Mailer:
    """Select the mail implementation from configuration.

    The provider client is referenced only here and inside its own module.
    """
    if settings.mailer_backend == "brevo":
        from api.mailer.brevo import BrevoMailer

        return BrevoMailer(
            api_key=settings.brevo_api_key,
            from_email=settings.mail_from_email,
            from_name=settings.mail_from_name,
            timeout_seconds=settings.mailer_timeout_seconds,
        )
    return FakeMailer(
        failure_rate=settings.fake_mailer_failure_rate,
        delay_seconds=settings.fake_mailer_delay_seconds,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    validate_runtime_config(settings)

    engine = create_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    if not hasattr(app.state, "mailer"):
        app.state.mailer = build_mailer(settings)

    try:
        yield
    finally:
        await engine.dispose()


def create_app(settings: Settings | None = None, mailer: Mailer | None = None) -> FastAPI:
    """Build the application. Tests inject settings and a FakeMailer."""
    app = FastAPI(
        title="Campus Deadline Reminder System",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        # FastAPI otherwise registers /redoc and /docs/oauth2-redirect outside
        # the /api prefix, which nginx does not proxy. We use neither.
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
    )
    if settings is not None:
        app.state.settings = settings
    if mailer is not None:
        app.state.mailer = mailer

    app.include_router(auth.router)
    app.include_router(password_reset.router)
    app.include_router(students.router)
    app.include_router(verification.router)
    app.include_router(deadlines.router)
    app.include_router(reminders.router)
    app.include_router(subscription.router)

    @app.get("/api/health", response_model=MessageResponse, tags=["meta"])
    async def health() -> MessageResponse:
        return MessageResponse(message="ok")

    @app.exception_handler(ValueError)
    async def value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        """Surface domain validation errors as 422 rather than 500."""
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    return app


app = create_app()
