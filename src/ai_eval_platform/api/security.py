"""The deployment credential, checked in constant time.

``EVAL_API_KEY`` authenticates a deployment, not a person. It is a system
credential: it never maps to a user, a role or a tenant membership, and this
module grants no tenant access of its own. Human logins are a separate path
(``/auth/*``) with their own session cookie.

When a key is configured, a request must present it **or** carry a session
cookie. The cookie is only a coarse gate here; the session is validated against
the database by the route that uses it. Login and callback are exempt because a
browser has neither credential before the flow starts.

With no key configured the API may bind only a loopback address, so an
accidentally public bind cannot happen by omission.

``EVAL_API_KEY`` is read per request, not at import: the check must describe the
process that is serving, and reading the environment at request time keeps the
application importable and testable without credentials.
"""

from __future__ import annotations

import hmac
import os
from collections.abc import Mapping

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ai_eval_platform.security.session import SESSION_COOKIE_NAME

API_KEY_ENV = "EVAL_API_KEY"
METRICS_PUBLIC_ENV = "AI_EVAL_METRICS_PUBLIC"
METRICS_PATH = "/metrics"

#: Paths where a session cookie replaces the deployment credential at the gate.
#: The route still validates the session; presence alone grants nothing.
SESSION_PATHS = (
    "/auth/",
    "/tenants",
    "/runs",
    "/evaluations",
    "/decisions",
    "/rca",
    "/api/v1",
)

#: Routes that must answer without a credential: a probe cannot authenticate,
#: and refusing it would make an unauthenticated deployment look dead.
EXEMPT_PATHS = frozenset({
    "/health/live",
    "/health/ready",
    "/auth/login",
    "/auth/callback",
})

_TRUTHY = frozenset({"1", "true", "yes", "on"})

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


class APIKeyConfigurationError(RuntimeError):
    """The API cannot start safely with this host and key combination."""


def api_key_from_environment(environ: Mapping[str, str] | None = None) -> str | None:
    """The configured key, or ``None`` when the deployment has none."""
    resolved = os.environ if environ is None else environ
    value = resolved.get(API_KEY_ENV)

    if value is None or not value.strip():
        return None

    return value.strip()


def metrics_public_from_environment(
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Whether ``/metrics`` was deliberately made unauthenticated.

    Default false: the scrape endpoint stays behind ``EVAL_API_KEY`` when a key
    is configured. Setting ``AI_EVAL_METRICS_PUBLIC=1`` is an explicit operator
    choice for an internal network, never an omission.
    """
    resolved = os.environ if environ is None else environ
    return resolved.get(METRICS_PUBLIC_ENV, "").strip().lower() in _TRUTHY


def is_loopback_host(host: str) -> bool:
    """True for an address that cannot be reached from another machine."""
    candidate = host.strip().strip("[]").lower()

    if candidate in _LOOPBACK_HOSTS:
        return True

    return candidate.startswith("127.")


def refuse_unauthenticated_bind(
    host: str,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Refuse a non-loopback bind when no API key is configured.

    Raises :class:`APIKeyConfigurationError` naming the variables, never the
    values, so the failure can be logged and printed.
    """
    if api_key_from_environment(environ) is not None:
        return

    if is_loopback_host(host):
        return

    raise APIKeyConfigurationError(
        f"{API_KEY_ENV} is not set, so the API refuses to bind on the "
        f"non-loopback host from API_HOST. Set {API_KEY_ENV}, or bind a "
        "loopback address."
    )


def _bearer_token(header: str | None) -> str | None:
    if not header:
        return None

    scheme, separator, token = header.partition(" ")

    if not separator or scheme.strip().lower() != "bearer":
        return None

    candidate = token.strip()

    return candidate or None


def is_authorized(
    header: str | None,
    expected: str,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Constant-time comparison of the presented bearer token."""
    token = _bearer_token(header)

    if token is None:
        return False

    return hmac.compare_digest(token, expected)


class ApiKeyMiddleware(BaseHTTPMiddleware):
    """Require ``Authorization: Bearer <EVAL_API_KEY>`` on every protected route."""

    async def dispatch(self, request: Request, call_next) -> Response:
        expected = api_key_from_environment()

        if expected is None:
            return await call_next(request)

        if request.method == "GET" and request.url.path in EXEMPT_PATHS:
            return await call_next(request)

        if (
            request.method == "GET"
            and request.url.path == METRICS_PATH
            and metrics_public_from_environment()
        ):
            return await call_next(request)

        if (
            request.cookies.get(SESSION_COOKIE_NAME)
            and request.url.path.startswith(SESSION_PATHS)
        ):
            return await call_next(request)

        if not is_authorized(request.headers.get("authorization"), expected):
            return JSONResponse(
                {"detail": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        return await call_next(request)


__all__ = [
    "API_KEY_ENV",
    "APIKeyConfigurationError",
    "ApiKeyMiddleware",
    "EXEMPT_PATHS",
    "METRICS_PATH",
    "METRICS_PUBLIC_ENV",
    "SESSION_PATHS",
    "api_key_from_environment",
    "is_authorized",
    "is_loopback_host",
    "metrics_public_from_environment",
    "refuse_unauthenticated_bind",
]
