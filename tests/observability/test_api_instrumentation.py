"""API route templates, error counters, exception logging and readiness."""

from __future__ import annotations

import io
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_eval_platform.api.observability import ObservabilityMiddleware
from ai_eval_platform.api.main import create_app
from ai_eval_platform.observability.logging import reset_logging, setup_logging

from tests.observability.helpers import sample, value


def test_instrumented_routes_appear_with_their_templates():
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        client.get("/health/live")
        client.get("/outbox/backlog")
        client.get("/runs/run-1/signals")
        client.get("/api/v1/executions/exec-1")

    with TestClient(create_app()) as client:
        body = client.get("/metrics").text

    for template in (
        "/health/live",
        "/outbox/backlog",
        "/runs/{run_id}/signals",
        "/api/v1/executions/{execution_id}",
    ):
        assert f'route="{template}"' in body, template


def test_4xx_and_5xx_are_counted_in_http_errors_total():
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        before_404 = value(
            "ai_eval_http_errors_total", route="unmatched", status="404"
        )
        client.get("/api/v1/definitely-not-a-route")
        after_404 = value(
            "ai_eval_http_errors_total", route="unmatched", status="404"
        )

    assert after_404 == before_404 + 1

    application = FastAPI()
    application.add_middleware(ObservabilityMiddleware)

    @application.get("/boom")
    def boom() -> None:
        raise RuntimeError("handler exploded")

    with TestClient(application, raise_server_exceptions=False) as failing:
        before_500 = value(
            "ai_eval_http_errors_total", route="/boom", status="500"
        )
        assert failing.get("/boom").status_code == 500
        after_500 = value(
            "ai_eval_http_errors_total", route="/boom", status="500"
        )

    assert after_500 == before_500 + 1


def test_an_exception_is_counted_as_500_logged_with_cid_and_reraised():
    application = FastAPI()
    application.add_middleware(ObservabilityMiddleware)

    @application.get("/boom")
    def boom() -> None:
        raise RuntimeError("handler exploded")

    reset_logging()
    buffer = io.StringIO()
    setup_logging("api", stream=buffer, log_format="json")

    try:
        with TestClient(application) as client:
            with pytest.raises(RuntimeError):
                client.get(
                    "/boom",
                    headers={"X-Request-ID": "exception-cid-1"},
                )
    finally:
        reset_logging()

    assert value(
        "ai_eval_http_requests_total",
        method="GET",
        route="/boom",
        status="500",
    ) >= 1
    assert "exception-cid-1" in buffer.getvalue()
    assert "handler exploded" not in buffer.getvalue()


def test_metrics_defaults_to_protected_and_can_be_made_public(monkeypatch):
    monkeypatch.setenv("EVAL_API_KEY", "test-key")
    monkeypatch.delenv("AI_EVAL_METRICS_PUBLIC", raising=False)

    with TestClient(create_app()) as client:
        assert client.get("/metrics").status_code == 401
        assert (
            client.get(
                "/metrics",
                headers={"Authorization": "Bearer test-key"},
            ).status_code
            == 200
        )
        assert client.get("/health/live").status_code == 200

        monkeypatch.setenv("AI_EVAL_METRICS_PUBLIC", "1")
        assert client.get("/metrics").status_code == 200


def test_readiness_passes_a_bounded_timeout_and_reports_degraded(monkeypatch):
    from ai_eval_platform.api import health

    captured: dict[str, float] = {}

    def check(timeout_seconds=None):
        captured["timeout_seconds"] = timeout_seconds
        return True

    monkeypatch.setattr(health, "check_connection", check)
    monkeypatch.setattr(health, "_outbox_status", lambda: "degraded")
    monkeypatch.setattr(health, "_kafka_status", lambda: "configured")

    with TestClient(create_app()) as client:
        response = client.get("/health/ready")
        body = response.text

    assert response.status_code == 200
    assert response.json()["checks"]["outbox"] == "degraded"
    assert captured["timeout_seconds"] == health.READINESS_TIMEOUT_SECONDS
    assert "postgresql://" not in body
    assert "password" not in body.lower()


def test_readiness_failure_body_contains_no_dsn(monkeypatch):
    from ai_eval_platform.api import health

    monkeypatch.setattr(
        health, "check_connection", lambda timeout_seconds=None: False
    )

    with TestClient(create_app()) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert "postgresql" not in response.text.lower()
    assert "traceback" not in response.text.lower()
