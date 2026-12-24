"""HTTP correlation, metrics and the scrape endpoint.

The middleware is the outermost layer so it observes the response the client
actually receives, including a 401 from the API-key check and a 500 from an
unhandled error. It adopts a valid ``X-Request-ID`` or generates one, echoes it
in the response header, and records the request under the **route template**
(``/api/v1/release/executions/{execution_id}``), never the raw path, so a
client cannot create a new metric series by inventing an identifier.

``GET /metrics`` renders the shared registry. When ``EVAL_API_KEY`` is set the
endpoint requires the same bearer token as every other non-health route; a
deployment that scrapes it must supply the credential.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from ai_eval_platform.observability.logging import (
    correlation_scope,
    get_correlation_id,
    log_event,
    new_correlation_id,
    valid_request_id,
)
from ai_eval_platform.observability.metrics import (
    CONTENT_TYPE,
    record_http_request,
    render,
)
from ai_eval_platform.observability.tracing import span

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"
METRICS_PATH = "/metrics"

router = APIRouter(tags=["observability"])


def _route_template(request: Request) -> Any:
    route = request.scope.get("route")
    return getattr(route, "path", None)


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """Bind a correlation id and record one HTTP series per request."""

    async def dispatch(self, request: Request, call_next) -> Response:
        incoming = request.headers.get(REQUEST_ID_HEADER)
        correlation_id = (
            incoming.strip()
            if valid_request_id(incoming)
            else new_correlation_id()
        )
        started = time.perf_counter()
        status = 500
        response: Response | None = None

        with correlation_scope(correlation_id):
            try:
                with span(
                    "http.request",
                    attributes={
                        "method": request.method,
                        "component": "api",
                    },
                    headers=request.headers,
                ):
                    response = await call_next(request)
                    status = response.status_code
            except Exception:
                template = _route_template(request)
                record_http_request(
                    method=request.method,
                    route=template,
                    status=500,
                    duration_seconds=time.perf_counter() - started,
                )
                log_event(
                    logger,
                    logging.ERROR,
                    "http request failed",
                    method=request.method,
                    route=template,
                    status=500,
                )
                raise
            finally:
                if response is not None:
                    response.headers[REQUEST_ID_HEADER] = correlation_id
                    record_http_request(
                        method=request.method,
                        route=_route_template(request),
                        status=status,
                        duration_seconds=time.perf_counter() - started,
                    )

                    if status >= 400:
                        log_event(
                            logger,
                            logging.WARNING,
                            "http request returned an error status",
                            method=request.method,
                            route=_route_template(request),
                            status=status,
                            component="api",
                        )

        return response


@router.get(METRICS_PATH, include_in_schema=False)
def metrics() -> Response:
    """Prometheus text exposition, computed without touching the database."""
    return Response(content=render(), media_type=CONTENT_TYPE)


__all__ = [
    "METRICS_PATH",
    "ObservabilityMiddleware",
    "REQUEST_ID_HEADER",
    "get_correlation_id",
    "router",
]
