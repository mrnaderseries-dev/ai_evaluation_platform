"""Process runtime configuration with fail-fast validation.

Every error names an environment variable and never echoes its value, so a
misconfiguration can be logged or shown to an operator without leaking a
connection string or credential.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

DATABASE_URL_ENV = "DATABASE_URL"
API_HOST_ENV = "API_HOST"
API_PORT_ENV = "API_PORT"
OUTBOX_INTERVAL_ENV = "OUTBOX_RELAY_INTERVAL_SECONDS"
WORKER_LEASE_SECONDS_ENV = "AI_EVAL_WORKER_LEASE_SECONDS"
WORKER_LEASE_RENEW_SECONDS_ENV = "AI_EVAL_WORKER_LEASE_RENEW_SECONDS"
DEFAULT_WORKER_LEASE_SECONDS = 120.0


class RuntimeConfigurationError(RuntimeError):
    """A required runtime setting is missing or invalid."""


def _env(name: str, default: str | None = None) -> str | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if raw is None:
        return default

    try:
        return int(raw)
    except ValueError:
        raise RuntimeConfigurationError(f"{name} must be an integer.") from None


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if raw is None:
        return default

    try:
        return float(raw)
    except ValueError:
        raise RuntimeConfigurationError(f"{name} must be a number.") from None


@dataclass(frozen=True)
class RuntimeSettings:
    database_url: str
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    outbox_relay_interval_seconds: float = 1.0


@dataclass(frozen=True)
class WorkerLeaseSettings:
    lease_seconds: float
    lease_renew_seconds: float


def load_worker_lease_settings(
    environ: Mapping[str, str] | None = None,
) -> WorkerLeaseSettings:
    """Load and validate the worker claim TTL and renewal interval."""
    source = os.environ if environ is None else environ

    def _number(name: str) -> float | None:
        raw = source.get(name)
        if raw is None or not raw.strip():
            return None
        try:
            return float(raw.strip())
        except ValueError:
            raise RuntimeConfigurationError(f"{name} must be a number.") from None

    lease_seconds = _number(WORKER_LEASE_SECONDS_ENV)
    if lease_seconds is None:
        lease_seconds = DEFAULT_WORKER_LEASE_SECONDS
    elif lease_seconds <= 0:
        raise RuntimeConfigurationError(
            f"{WORKER_LEASE_SECONDS_ENV} must be positive."
        )

    renew_seconds = _number(WORKER_LEASE_RENEW_SECONDS_ENV)
    if renew_seconds is None:
        renew_seconds = lease_seconds / 3.0
    elif renew_seconds <= 0:
        raise RuntimeConfigurationError(
            f"{WORKER_LEASE_RENEW_SECONDS_ENV} must be positive."
        )

    if renew_seconds >= lease_seconds:
        raise RuntimeConfigurationError(
            f"{WORKER_LEASE_RENEW_SECONDS_ENV} must be less than "
            f"{WORKER_LEASE_SECONDS_ENV}."
        )

    return WorkerLeaseSettings(
        lease_seconds=lease_seconds,
        lease_renew_seconds=renew_seconds,
    )


def database_url_configured() -> bool:
    """True when ``DATABASE_URL`` is set to a non-empty value."""
    return _env(DATABASE_URL_ENV) is not None


def load_settings(*, require_database: bool = True) -> RuntimeSettings:
    """Load and validate runtime settings.

    Raises ``RuntimeConfigurationError`` naming the offending variable (never
    its value) so a failed start is safe to log.
    """
    database_url = _env(DATABASE_URL_ENV)

    if database_url is None:
        if require_database:
            raise RuntimeConfigurationError(f"{DATABASE_URL_ENV} is not set.")
        database_url = ""

    api_port = _env_int(API_PORT_ENV, 8000)

    if not 1 <= api_port <= 65535:
        raise RuntimeConfigurationError(
            f"{API_PORT_ENV} must be between 1 and 65535."
        )

    interval = _env_float(OUTBOX_INTERVAL_ENV, 1.0)

    if interval <= 0:
        raise RuntimeConfigurationError(f"{OUTBOX_INTERVAL_ENV} must be positive.")

    return RuntimeSettings(
        database_url=database_url,
        api_host=_env(API_HOST_ENV, "0.0.0.0") or "0.0.0.0",
        api_port=api_port,
        outbox_relay_interval_seconds=interval,
    )


def validate_environment(*, require_database: bool = True) -> tuple[str, ...]:
    """Return configuration problems as variable names, or an empty tuple."""
    try:
        load_settings(require_database=require_database)
    except RuntimeConfigurationError as exc:
        return (str(exc),)
    return ()


OIDC_ISSUER_ENV = "AI_EVAL_OIDC_ISSUER"
OIDC_CLIENT_ID_ENV = "AI_EVAL_OIDC_CLIENT_ID"
OIDC_CLIENT_SECRET_ENV = "AI_EVAL_OIDC_CLIENT_SECRET"
OIDC_REDIRECT_URI_ENV = "AI_EVAL_OIDC_REDIRECT_URI"
OIDC_SCOPES_ENV = "AI_EVAL_OIDC_SCOPES"
SESSION_TTL_ENV = "AI_EVAL_SESSION_TTL_SECONDS"
SESSION_COOKIE_SECURE_ENV = "AI_EVAL_SESSION_COOKIE_SECURE"
INVITATION_TTL_ENV = "AI_EVAL_INVITATION_TTL_SECONDS"

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class IdentitySettings:
    """Human authentication configuration, separate from the database URL."""

    oidc: Any
    session: Any
    invitation_ttl_seconds: int = 604800


def _identity_value(name: str, environ: Mapping[str, str] | None) -> str | None:
    source = os.environ if environ is None else environ
    raw = source.get(name)

    if raw is None or not raw.strip():
        return None

    return raw.strip()


def _identity_bool(name: str, default: bool, environ: Mapping[str, str] | None) -> bool:
    value = _identity_value(name, environ)

    if value is None:
        return default

    lowered = value.lower()

    if lowered in _TRUTHY:
        return True

    if lowered in _FALSY:
        return False

    raise RuntimeConfigurationError(f"{name} must be a boolean.")


def load_identity_settings(
    environ: Mapping[str, str] | None = None,
) -> IdentitySettings | None:
    """Load OIDC settings, or ``None`` when human authentication is disabled.

    A partially configured provider is refused instead of being silently
    treated as "off": an operator who set an issuer but no client id meant to
    enable logins, and starting without them would hide that mistake.
    """
    from ai_eval_platform.security.oidc import OIDCError, OIDCSettings
    from ai_eval_platform.security.session import (
        DEFAULT_SESSION_TTL_SECONDS,
        MAXIMUM_SESSION_TTL_SECONDS,
        MINIMUM_SESSION_TTL_SECONDS,
        SessionError,
        SessionPolicy,
    )

    issuer = _identity_value(OIDC_ISSUER_ENV, environ)
    client_id = _identity_value(OIDC_CLIENT_ID_ENV, environ)
    redirect_uri = _identity_value(OIDC_REDIRECT_URI_ENV, environ)

    configured = {
        OIDC_ISSUER_ENV: issuer,
        OIDC_CLIENT_ID_ENV: client_id,
        OIDC_REDIRECT_URI_ENV: redirect_uri,
    }

    if all(value is None for value in configured.values()):
        return None

    missing = [name for name, value in configured.items() if value is None]

    if missing:
        raise RuntimeConfigurationError(
            f"{', '.join(missing)} must be set to enable OIDC."
        )

    scopes_raw = _identity_value(OIDC_SCOPES_ENV, environ)
    scopes = tuple(scopes_raw.split()) if scopes_raw else ("openid", "profile", "email")

    try:
        oidc = OIDCSettings(
            issuer=issuer or "",
            client_id=client_id or "",
            redirect_uri=redirect_uri or "",
            client_secret=_identity_value(OIDC_CLIENT_SECRET_ENV, environ),
            scopes=scopes,
        )
    except OIDCError as exc:
        raise RuntimeConfigurationError(
            f"{OIDC_ISSUER_ENV}, {OIDC_CLIENT_ID_ENV} or "
            f"{OIDC_REDIRECT_URI_ENV} is invalid: {exc}"
        ) from None

    ttl_text = _identity_value(SESSION_TTL_ENV, environ)
    ttl_seconds = DEFAULT_SESSION_TTL_SECONDS

    if ttl_text is not None:
        try:
            ttl_seconds = int(ttl_text)
        except ValueError:
            raise RuntimeConfigurationError(f"{SESSION_TTL_ENV} must be an integer.") from None

    secure_cookie = _identity_bool(SESSION_COOKIE_SECURE_ENV, True, environ)

    try:
        policy = SessionPolicy(ttl_seconds=ttl_seconds, cookie_secure=secure_cookie)
    except SessionError as exc:
        if not MINIMUM_SESSION_TTL_SECONDS <= ttl_seconds <= MAXIMUM_SESSION_TTL_SECONDS:
            raise RuntimeConfigurationError(f"{SESSION_TTL_ENV} is out of range.") from None

        raise RuntimeConfigurationError(f"{SESSION_TTL_ENV} is invalid: {exc}") from None

    invitation_text = _identity_value(INVITATION_TTL_ENV, environ)
    invitation_ttl = 604800

    if invitation_text is not None:
        try:
            invitation_ttl = int(invitation_text)
        except ValueError:
            raise RuntimeConfigurationError(f"{INVITATION_TTL_ENV} must be an integer.") from None

        if invitation_ttl <= 0:
            raise RuntimeConfigurationError(f"{INVITATION_TTL_ENV} must be positive.")

    return IdentitySettings(
        oidc=oidc,
        session=policy,
        invitation_ttl_seconds=invitation_ttl,
    )


__all__ = [
    "API_HOST_ENV",
    "API_PORT_ENV",
    "DATABASE_URL_ENV",
    "OUTBOX_INTERVAL_ENV",
    "IdentitySettings",
    "INVITATION_TTL_ENV",
    "OIDC_CLIENT_ID_ENV",
    "OIDC_CLIENT_SECRET_ENV",
    "OIDC_ISSUER_ENV",
    "OIDC_REDIRECT_URI_ENV",
    "OIDC_SCOPES_ENV",
    "RuntimeConfigurationError",
    "RuntimeSettings",
    "SESSION_COOKIE_SECURE_ENV",
    "SESSION_TTL_ENV",
    "database_url_configured",
    "load_identity_settings",
    "load_settings",
    "load_worker_lease_settings",
    "WorkerLeaseSettings",
    "validate_environment",
]
