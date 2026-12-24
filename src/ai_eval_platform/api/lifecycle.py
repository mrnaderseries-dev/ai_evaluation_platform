"""Application lifespan for the API runtime.

The API owns no background runtime. The outbox relay runs as its own process
(``ai-eval-platform-outbox-relay``) and the change-trigger scheduler is started
only by whoever explicitly enables it; starting either one inside the API would
make one process publish while a second process reports the backlog.

What the lifespan does build is the request-scoped service the intake routes
need: an :class:`~ai_eval_platform.orchestration.api_trigger.ApiTriggerService`
whose transport is the configured HTTP agent endpoint. Building it performs no
I/O — the session factory is lazy and constructing the invoker only reads
``AI_EVAL_AGENT_URL`` — so importing or starting the API never opens a database
connection or contacts an agent. When no endpoint is configured the service is
``None`` and the trigger route reports 503 instead of inventing one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from ai_eval_platform.api.auth_routes import runtime_from_environment
from ai_eval_platform.entrypoints.composition import build_http_agent_invoker
from ai_eval_platform.observability.metrics import register_database_gauges
from ai_eval_platform.observability.tracing import configure_tracing
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.storage.postgres import session_scope


@asynccontextmanager
async def lifespan(app: Any) -> AsyncIterator[None]:
    """Own no background runtime; expose the intake service on ``app.state``."""
    configure_tracing("ai-eval-platform-api")
    register_database_gauges(session_scope)
    app.state.identity_runtime = runtime_from_environment()
    invoker = build_http_agent_invoker()

    app.state.api_trigger = (
        ApiTriggerService(session_factory=session_scope, invoker=invoker)
        if invoker is not None
        else None
    )

    yield


__all__ = ["lifespan"]
