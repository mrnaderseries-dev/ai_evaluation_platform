"""Optional OpenTelemetry tracing with a no-op fallback.

Tracing is enabled only when the operator configures an exporter through the
standard ``OTEL_*`` variables. Nothing connects at import time: a provider and
an exporter are created by :func:`configure_tracing`, which each runtime calls
once at startup after configuration has been validated.

When the OpenTelemetry packages are not installed, or no exporter is
configured, :func:`span` yields ``None`` and every helper is a no-op, so call
sites do not branch.

Span attributes follow the same rule as metric labels: bounded descriptive
values only. Sensitive keys are dropped and string values are truncated.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from typing import Any

try:
    from opentelemetry import trace
    from opentelemetry.trace import SpanKind, Status, StatusCode
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )

    _PROPAGATOR = TraceContextTextMapPropagator()
    HAS_OPENTELEMETRY = True
except Exception:
    _PROPAGATOR = None
    HAS_OPENTELEMETRY = False

OTEL_ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_ENDPOINT"
OTEL_TRACES_EXPORTER_ENV = "OTEL_TRACES_EXPORTER"
OTEL_SERVICE_NAME_ENV = "OTEL_SERVICE_NAME"
TRACER_NAME = "ai_eval_platform"

_ALLOWED_ATTRIBUTES = frozenset(
    {
        "component",
        "decision",
        "event_type",
        "execution_id",
        "job_id",
        "method",
        "outcome",
        "outbox_event_id",
        "partition",
        "route",
        "stage",
        "status",
        "topic",
    }
)
_SENSITIVE = ("token", "secret", "password", "key", "prompt", "payload", "answer")

_configured = False


def tracing_requested(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the environment asks for a real exporter."""
    source = os.environ if environ is None else environ
    exporter = source.get(OTEL_TRACES_EXPORTER_ENV, "").strip().lower()

    if exporter and exporter != "none":
        return True

    return bool(source.get(OTEL_ENDPOINT_ENV, "").strip())


def configure_tracing(
    service_name: str = "ai-eval-platform",
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Install an OTLP exporter once. Returns whether tracing is active."""
    global _configured

    if _configured:
        return True

    if not HAS_OPENTELEMETRY or not tracing_requested(environ):
        return False

    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
            OTLPSpanExporter,
        )

        source = os.environ if environ is None else environ
        resolved_name = (
            source.get(OTEL_SERVICE_NAME_ENV, "").strip()
            or f"{service_name}"
        )
        provider = TracerProvider(
            resource=Resource.create({"service.name": resolved_name})
        )
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
        _configured = True
        return True
    except Exception:
        return False


def _attributes(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}

    if not attributes:
        return cleaned

    for key, value in attributes.items():
        name = str(key)

        if name not in _ALLOWED_ATTRIBUTES:
            continue

        if any(marker in name.lower() for marker in _SENSITIVE):
            continue

        if isinstance(value, (bool, int, float)):
            cleaned[name] = value
        elif value is not None:
            cleaned[name] = str(value)[:200]

    return cleaned


@contextmanager
def span(
    name: str,
    *,
    attributes: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> Iterator[Any]:
    """Start a span, recording only the exception type on failure."""
    if not HAS_OPENTELEMETRY:
        yield None
        return

    try:
        tracer = trace.get_tracer(TRACER_NAME)
        parent = _PROPAGATOR.extract(dict(headers)) if headers else None
        manager = tracer.start_as_current_span(
            name,
            context=parent,
            kind=SpanKind.INTERNAL,
            attributes=_attributes(attributes),
            record_exception=False,
            set_status_on_exception=False,
        )
    except Exception:
        yield None
        return

    with manager as current_span:
        try:
            yield current_span
        except Exception as exc:
            try:
                current_span.set_attribute("error.type", type(exc).__name__)
                current_span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            except Exception:
                pass

            raise


def inject_headers(headers: MutableMapping[str, str]) -> None:
    """Add a W3C trace context to outbound headers, if tracing is active."""
    if not HAS_OPENTELEMETRY:
        return

    try:
        _PROPAGATOR.inject(headers)
    except Exception:
        pass


def current_trace_headers() -> dict[str, str]:
    """Headers that carry the active span, or an empty mapping."""
    carrier: dict[str, str] = {}
    inject_headers(carrier)
    return carrier


__all__ = [
    "HAS_OPENTELEMETRY",
    "configure_tracing",
    "current_trace_headers",
    "inject_headers",
    "span",
    "tracing_requested",
]
