"""Input validators written in our own code.

Pydantic's ``EmailStr`` requires the ``email-validator`` package, which is not on
the approved dependency list, so address checking is hand-rolled here. The goal
is to reject typos and obvious junk, not to implement RFC 5322: the
authoritative proof that an address works is that its verification email
arrives.
"""

import re

#: Deliberately conservative. Accepts the addresses a college actually issues and
#: rejects whitespace, missing TLDs, consecutive dots and bracketed literals.
_EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
    r"(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}$"
)

MAX_EMAIL_LENGTH = 254
MAX_LOCAL_PART_LENGTH = 64


class EmailFormatError(ValueError):
    """The supplied string is not a usable email address."""


def normalise_email(raw: str) -> str:
    """Trim and lower-case an address, or raise :class:`EmailFormatError`.

    Addresses are stored as given but compared case-insensitively through a
    unique index on ``lower(email)``; normalising here keeps the two consistent.
    """
    candidate = raw.strip()
    if not candidate:
        raise EmailFormatError("Email address is required.")
    if len(candidate) > MAX_EMAIL_LENGTH:
        raise EmailFormatError(f"Email address must be at most {MAX_EMAIL_LENGTH} characters.")
    local_part, _, _domain = candidate.partition("@")
    if len(local_part) > MAX_LOCAL_PART_LENGTH:
        raise EmailFormatError("Email address local part is too long.")
    if not _EMAIL_PATTERN.match(candidate):
        raise EmailFormatError("Enter a valid email address.")
    return candidate.lower()


def email_domain(address: str) -> str:
    """Domain portion of an already-normalised address."""
    return address.rpartition("@")[2]


def is_domain_allowed(address: str, allowed_domains: tuple[str, ...]) -> bool:
    """True when the allowlist is empty, or the address matches an entry.

    An entry matches its own domain and any subdomain of it, so
    ``college.edu`` admits ``cse.college.edu``.
    """
    if not allowed_domains:
        return True
    domain = email_domain(address)
    return any(domain == entry or domain.endswith(f".{entry}") for entry in allowed_domains)
