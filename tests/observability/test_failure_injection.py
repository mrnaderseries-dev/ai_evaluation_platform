"""Observability failures must never change business behaviour."""

from __future__ import annotations

import io
import logging
import sys

import pytest
from fastapi.testclient import TestClient

from ai_eval_platform.api.main import create_app
from ai_eval_platform.ingestion.outbox import OutboxDispatcher
from ai_eval_platform.observability import metrics, tracing
from ai_eval_platform.observability.logging import (
    _StdoutHandler,
    log_event,
    reset_logging,
)
from ai_eval_platform.storage.models import OutboxEvent
from ai_eval_platform.storage.repositories import OutboxEventRepository

from tests.ingestion.conftest import RecordingProducer
from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
)


class BrokenMetric:
    def labels(self, **kwargs):
        raise RuntimeError("metrics labels are down")

    def inc(self, *args, **kwargs):
        raise RuntimeError("metrics increments are down")

    def set(self, *args, **kwargs):
        raise RuntimeError("metrics sets are down")

    def observe(self, *args, **kwargs):
        raise RuntimeError("metrics observations are down")


def test_request_is_identical_when_metrics_are_broken(monkeypatch):
    with TestClient(create_app()) as client:
        baseline = client.get("/health/live")

        monkeypatch.setattr(metrics, "HTTP_REQUESTS", BrokenMetric())
        monkeypatch.setattr(metrics, "HTTP_REQUEST_DURATION", BrokenMetric())
        monkeypatch.setattr(metrics, "HTTP_ERRORS", BrokenMetric())
        broken = client.get("/health/live")

    assert broken.status_code == baseline.status_code
    assert broken.content == baseline.content


def test_outbox_publish_succeeds_when_metrics_are_broken(
    session_factory, monkeypatch
):
    with session_factory() as session:
        row, _ = OutboxEventRepository(session).enqueue(
            event_id="evt-broken-metrics",
            aggregate_type="release_decision",
            aggregate_id="decision-1",
            topic="release-decisions",
            message_key="run-1",
            payload={
                "event_id": "evt-broken-metrics",
                "schema_version": "1.0",
            },
        )
        outbox_event_id = row.outbox_event_id

    monkeypatch.setattr(metrics, "OUTBOX_PUBLISHED", BrokenMetric())
    monkeypatch.setattr(metrics, "OUTBOX_PUBLISH_FAILURES", BrokenMetric())

    producer = RecordingProducer()
    dispatcher = OutboxDispatcher(
        session_factory, producer, batch_size=10, owner="relay-broken"
    )

    report = dispatcher.dispatch_once()

    assert report.published == 1
    assert producer.call_count == 1

    with session_factory() as session:
        assert session.get(OutboxEvent, outbox_event_id).status == "published"


def test_log_event_swallows_a_raising_handler():
    class RaisingHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            raise RuntimeError("log handler is down")

    logger = logging.getLogger("failure.handler")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    handler = RaisingHandler()
    logger.addHandler(handler)

    try:
        log_event(logger, logging.INFO, "job finished", outcome="completed")
    finally:
        logger.removeHandler(handler)


def test_closed_stdout_does_not_break_logging(monkeypatch):
    closed = io.StringIO()
    closed.close()
    replacement = io.StringIO()
    monkeypatch.setattr(sys, "stdout", replacement)

    handler = _StdoutHandler(closed)
    handler.setLevel(logging.INFO)
    logger = logging.getLogger("failure.stdout")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    try:
        logger.info("still logged")
        handler.flush()
    finally:
        logger.removeHandler(handler)

    assert "still logged" in replacement.getvalue()


def test_span_body_runs_when_the_tracer_raises(monkeypatch):
    class RaisingTrace:
        def get_tracer(self, *args, **kwargs):
            raise RuntimeError("tracer is down")

    monkeypatch.setattr(tracing, "trace", RaisingTrace())
    reached = False

    with tracing.span("request") as current:
        reached = True

    assert reached is True
    assert current is None


def test_injection_failure_does_not_raise(monkeypatch):
    class RaisingPropagator:
        def inject(self, *args, **kwargs):
            raise RuntimeError("propagator is down")

    monkeypatch.setattr(tracing, "_PROPAGATOR", RaisingPropagator())

    headers: dict[str, str] = {}
    tracing.inject_headers(headers)

    assert headers == {}


def test_tracing_is_a_noop_when_the_sdk_is_missing(monkeypatch):
    monkeypatch.setattr(tracing, "HAS_OPENTELEMETRY", False)

    with tracing.span("request") as current:
        assert current is None

    assert tracing.configure_tracing(environ={}) is False


def test_tracing_without_an_exporter_is_disabled():
    assert tracing.configure_tracing(environ={}) is False


def test_metrics_render_failure_returns_a_comment(monkeypatch):
    class RaisingRegistry:
        def render(self, lines):
            raise RuntimeError("registry is down")

    monkeypatch.setattr(metrics, "_FALLBACK_METRICS", [RaisingRegistry()])
    monkeypatch.setattr(metrics, "HAS_PROMETHEUS_CLIENT", False)

    assert metrics.render().startswith(b"# ai_eval metrics rendering failed")
