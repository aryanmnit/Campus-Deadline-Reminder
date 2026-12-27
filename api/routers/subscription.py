"""Unsubscribe and re-subscribe.

Unsubscribe is clicked from an inbox with no session, so it takes an HMAC-signed
token rather than a user id and needs no authentication. The token never
expires: a link that stops working is the one failure mode that is never
acceptable in a reminder email.

Re-subscribing is the authenticated mirror image and runs the same backfill as
verification, so the student's upcoming reminders come back.
"""

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from api.deps import SessionDep, SettingsDep, StudentDep
from api.fanout import backfill_student, cancel_unsent_for_user
from api.models import User
from api.schemas import MessageResponse, SubscriptionRequest, TokenRequest
from api.security import TokenError, verify_unsubscribe_token
from api.timeutil import now_utc

router = APIRouter(tags=["subscription"])


@router.post("/api/unsubscribe", response_model=MessageResponse)
async def unsubscribe(
    payload: TokenRequest, session: SessionDep, settings: SettingsDep
) -> MessageResponse:
    """Stop all reminder email for the student the token identifies.

    Idempotent: a second click returns the same 200 and the same message, which
    matters because mail clients prefetch links.
    """
    try:
        user_id = verify_unsubscribe_token(payload.token, secret=settings.unsubscribe_secret)
    except TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This unsubscribe link is not valid.",
        ) from exc

    user = await session.scalar(select(User).where(User.id == user_id))
    if user is None:
        # The signature verified, so the link was ours; the account is simply
        # gone. Nothing to do, and nothing to reveal.
        return MessageResponse(message="You will not receive any more reminder emails.")

    user.subscribed = False
    await session.flush()
    # Cancels mail already queued for tonight, not just future deadlines.
    await cancel_unsent_for_user(session, user_id=user.id)

    return MessageResponse(message="You will not receive any more reminder emails.")


@router.post("/api/subscription", response_model=MessageResponse)
async def set_subscription(
    payload: SubscriptionRequest, user: StudentDep, session: SessionDep
) -> MessageResponse:
    """Turn reminder email on or off for the signed-in student."""
    at = now_utc()

    if payload.subscribed == user.subscribed:
        return MessageResponse(
            message=(
                "Reminder emails are already on."
                if user.subscribed
                else "Reminder emails are already off."
            )
        )

    user.subscribed = payload.subscribed
    await session.flush()

    if not payload.subscribed:
        await cancel_unsent_for_user(session, user_id=user.id)
        return MessageResponse(message="Reminder emails are off.")

    if user.email_verified and user.branch is not None and user.admission_year is not None:
        await backfill_student(
            session,
            user_id=user.id,
            branch=user.branch,
            admission_year=user.admission_year,
            now=at,
        )
    return MessageResponse(message="Reminder emails are back on.")
