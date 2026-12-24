"""Opaque server-side sessions.

The browser receives a random token; the database stores only its SHA-256
digest. A dump of the ``sessions`` table therefore does not hand anyone a
usable cookie, and revocation is a row update rather than a signature check.

Sessions carry no tenant. Every request resolves membership from the database
for the tenant it addresses, so a stale or forged tenant claim cannot outlive
the membership it would need.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

SESSION_COOKIE_NAME = "ai_eval_session"
OIDC_ATTEMPT_COOKIE_NAME = "ai_eval_oidc_attempt"
DEFAULT_SESSION_TTL_SECONDS = 8 * 60 * 60
MINIMUM_SESSION_TTL_SECONDS = 60
MAXIMUM_SESSION_TTL_SECONDS = 7 * 24 * 60 * 60

_TOKEN_BYTES = 32


class SessionError(RuntimeError):
    """A session token is unusable."""


@dataclass(frozen=True)
class SessionPolicy:
    ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS
    cookie_secure: bool = True
    cookie_name: str = SESSION_COOKIE_NAME

    def __post_init__(self) -> None:
        if not MINIMUM_SESSION_TTL_SECONDS <= self.ttl_seconds <= MAXIMUM_SESSION_TTL_SECONDS:
            raise SessionError(
                f"Session lifetime must be between {MINIMUM_SESSION_TTL_SECONDS} "
                f"and {MAXIMUM_SESSION_TTL_SECONDS} seconds."
            )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def issue_token() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)


def hash_token(token: str) -> str:
    if not token or not token.strip():
        raise SessionError("An empty session token is not valid.")

    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def expires_at(issued_at: datetime, policy: SessionPolicy) -> datetime:
    return issued_at + timedelta(seconds=policy.ttl_seconds)


def is_active(
    *,
    expires_at: datetime | None,
    revoked_at: datetime | None,
    now: datetime | None = None,
) -> bool:
    if expires_at is None or revoked_at is not None:
        return False

    moment = now or utc_now()

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    return expires_at > moment


def cookie_parameters(policy: SessionPolicy) -> dict[str, object]:
    """Cookie flags shared by the login and logout responses."""
    return {
        "key": policy.cookie_name,
        "httponly": True,
        "secure": policy.cookie_secure,
        "samesite": "lax",
        "path": "/",
    }


__all__ = [
    "DEFAULT_SESSION_TTL_SECONDS",
    "MAXIMUM_SESSION_TTL_SECONDS",
    "MINIMUM_SESSION_TTL_SECONDS",
    "OIDC_ATTEMPT_COOKIE_NAME",
    "SESSION_COOKIE_NAME",
    "SessionError",
    "SessionPolicy",
    "cookie_parameters",
    "expires_at",
    "hash_token",
    "is_active",
    "issue_token",
    "utc_now",
]
