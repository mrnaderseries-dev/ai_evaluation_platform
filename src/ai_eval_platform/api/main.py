"""API application factory and composition root.

Importing this module builds the FastAPI dependency tree only: no database
connection, no Kafka consumer, no outbox relay and no change trigger. The API
process never starts a background runtime; the relay is its own console script
and the trigger scheduler is started elsewhere (see
:mod:`ai_eval_platform.api.lifecycle`). The middleware applies the single
optional API key (``EVAL_API_KEY``) to every route but the two health probes.

The console-script entry point lives in
:mod:`ai_eval_platform.entrypoints.api`, which calls :func:`create_app`.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ai_eval_platform.api.auth_routes import router as auth_router
from ai_eval_platform.api.evaluations import (
    decisions_router,
    router as evaluations_router,
)
from ai_eval_platform.api.health import router as health_router
from ai_eval_platform.api.lifecycle import lifespan
from ai_eval_platform.api.observability import (
    ObservabilityMiddleware,
    router as observability_router,
)
from ai_eval_platform.api.outbox import router as outbox_router
from ai_eval_platform.api.rca import router as rca_router
from ai_eval_platform.api.release_routes import router as release_router
from ai_eval_platform.api.runs import router as runs_router
from ai_eval_platform.api.security import ApiKeyMiddleware
from ai_eval_platform.api.tenancy_routes import router as tenancy_router
from ai_eval_platform.security.authorization import PermissionDeniedError
from ai_eval_platform.security.oidc import OIDCError, OIDCTokenError, OIDCUnavailable
from ai_eval_platform.security.session import SessionError
from ai_eval_platform.tenancy.service import TenancyError

TITLE = "AI Evaluation Platform API"
VERSION = "0.1.0"
DESCRIPTION = (
    "Agent-agnostic AI reliability API. Every persisted source event is "
    "projected into a normalized observation and a base signal; detector "
    "signals are additional findings, not prerequisites for signal creation."
)


def create_app() -> FastAPI:
    """Build the application without performing any I/O."""
    application = FastAPI(
        title=TITLE,
        version=VERSION,
        description=DESCRIPTION,
        lifespan=lifespan,
    )

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(tenancy_router)
    application.include_router(runs_router)
    application.include_router(rca_router)
    application.include_router(evaluations_router)
    application.include_router(decisions_router)
    application.include_router(outbox_router)
    application.include_router(release_router)
    application.include_router(observability_router)

    application.add_middleware(ApiKeyMiddleware)
    application.add_middleware(ObservabilityMiddleware)
    _register_error_handlers(application)

    return application


def _register_error_handlers(application: FastAPI) -> None:
    async def tenancy_error(request: Request, exc: Exception) -> JSONResponse:
        status_code = getattr(exc, "status_code", 400)
        return JSONResponse({"detail": str(exc)}, status_code=status_code)

    async def session_error(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            {"detail": "Authentication required."}, status_code=401
        )

    async def permission_error(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Forbidden."}, status_code=403)

    async def oidc_error(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, OIDCUnavailable):
            return JSONResponse(
                {"detail": "OIDC support is not installed."}, status_code=503
            )

        if isinstance(exc, OIDCTokenError):
            return JSONResponse({"detail": "Login failed."}, status_code=401)

        return JSONResponse(
            {"detail": "The identity provider is unavailable."}, status_code=502
        )

    application.add_exception_handler(TenancyError, tenancy_error)
    application.add_exception_handler(SessionError, session_error)
    application.add_exception_handler(PermissionDeniedError, permission_error)
    application.add_exception_handler(OIDCError, oidc_error)


app = create_app()

__all__ = ["app", "create_app"]
