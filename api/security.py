"""Password hashing, session tokens, and signed tokens for sessionless actions.

Three independent mechanisms live here:

* **Passwords** - bcrypt directly, at a configurable cost. Not passlib, which is
  effectively unmaintained and breaks against bcrypt 4.x and later.
* **Sessions** - a JWT carried in an httpOnly, Secure, SameSite=Strict cookie.
  PyJWT, not python-jose.
* **Unsubscribe and verification tokens** - HMAC-SHA256 over a user id, and a
  random single-use token stored only as a hash.
"""

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt

from api.constants import PASSWORD_MAX_BYTES, PASSWORD_MIN_CHARS

_JWT_ALGORITHM = "HS256"


class PasswordPolicyError(ValueError):
    """The supplied password violates the length policy."""


class TokenError(ValueError):
    """A token failed to verify, decode, or has expired."""


# --- Passwords ----------------------------------------------------------


def validate_password(password: str) -> None:
    """Enforce the length policy in the units that matter.

    bcrypt silently truncates input beyond 72 bytes, so a longer password would
    validate and then authenticate on only its first 72 bytes. The byte ceiling
    is therefore measured on the UTF-8 encoding, not the character count: a
    40-character Devanagari password is well over the limit.
    """
    if len(password) < PASSWORD_MIN_CHARS:
        raise PasswordPolicyError(f"Password must be at least {PASSWORD_MIN_CHARS} characters.")
    encoded_length = len(password.encode("utf-8"))
    if encoded_length > PASSWORD_MAX_BYTES:
        raise PasswordPolicyError(
            f"Password must be at most {PASSWORD_MAX_BYTES} bytes when UTF-8 encoded; "
            f"this one is {encoded_length}. Accented or non-Latin characters take "
            f"more than one byte each."
        )


def hash_password(password: str, *, cost: int) -> str:
    """Validate then bcrypt-hash a password. Never logs or stores the plaintext."""
    validate_password(password)
    digest = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=cost))
    return digest.decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time password check. Returns False on any malformed hash."""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False


# --- Session tokens -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class SessionClaims:
    """The subset of JWT claims the application acts on."""

    user_id: int
    role: str
    expires_at: datetime


def create_session_token(
    *, user_id: int, role: str, secret: str, ttl_seconds: int, now: datetime | None = None
) -> str:
    """Issue a session JWT whose lifetime matches the cookie Max-Age exactly."""
    issued_at = now or datetime.now(tz=UTC)
    expires_at = issued_at + timedelta(seconds=ttl_seconds)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=_JWT_ALGORITHM)


def decode_session_token(token: str, *, secret: str) -> SessionClaims:
    """Verify and decode a session JWT, or raise :class:`TokenError`."""
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[_JWT_ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("Session has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("Session token is invalid.") from exc

    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TokenError("Session token carries no usable subject.") from exc

    role = payload.get("role")
    if not isinstance(role, str):
        raise TokenError("Session token carries no role.")

    return SessionClaims(
        user_id=user_id,
        role=role,
        expires_at=datetime.fromtimestamp(payload["exp"], tz=UTC),
    )


# --- HMAC unsubscribe tokens -------------------------------------------
#
# Clicked from an inbox with no session, so the token must identify the student
# on its own. It never expires: an unsubscribe link that stops working is the
# one failure mode that is never acceptable.


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _unsubscribe_signature(payload: str, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
    return _b64url_encode(digest)


def create_unsubscribe_token(user_id: int, *, secret: str) -> str:
    """Sign a user id into a self-describing, non-expiring unsubscribe token."""
    payload = _b64url_encode(str(user_id).encode("ascii"))
    return f"{payload}.{_unsubscribe_signature(payload, secret)}"


def verify_unsubscribe_token(token: str, *, secret: str) -> int:
    """Return the user id carried by a valid token, or raise :class:`TokenError`.

    A bare user id is not a token and is rejected: the signature is what proves
    the clicker holds a link we sent.
    """
    payload, separator, signature = token.partition(".")
    if not separator or not payload or not signature:
        raise TokenError("Unsubscribe token is malformed.")

    expected = _unsubscribe_signature(payload, secret)
    if not hmac.compare_digest(signature, expected):
        raise TokenError("Unsubscribe token signature does not verify.")

    try:
        return int(_b64url_decode(payload).decode("ascii"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TokenError("Unsubscribe token payload is not a user id.") from exc


# --- Verification tokens ------------------------------------------------


def generate_verification_token() -> tuple[str, str]:
    """Return ``(raw_token, token_hash)``.

    Only the hash is stored, so a leaked database backup yields no usable
    verification links.
    """
    raw = secrets.token_urlsafe(32)
    return raw, hash_verification_token(raw)


def hash_verification_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# --- Password reset tokens ----------------------------------------------
#
# Same construction as a verification token, kept as distinct functions so the
# two can never be used interchangeably. A reset token can change a credential;
# a confirmation link cannot.


def generate_password_reset_token() -> tuple[str, str]:
    """Return ``(raw_token, token_hash)`` for a password reset."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_password_reset_token(raw)


def hash_password_reset_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
