"""Shared in-memory tracing fixture for observability tests."""

from __future__ import annotations

import importlib.util

import pytest


@pytest.fixture(scope="session")
def otel_spans():
    if importlib.util.find_spec("opentelemetry.sdk") is None:
        pytest.skip(
            "opentelemetry-sdk is not installed; an in-memory span exporter "
            "cannot be created in this environment."
        )

    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    try:
        yield exporter
    finally:
        provider.shutdown()
