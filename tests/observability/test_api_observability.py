"""API correlation ids, scrape output, label cardinality and readiness."""

from __future__ import annotations

import io
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from ai_eval_platform.api.main import create_app
from ai_eval_platform.observability import metrics
from ai_eval_platform.observability.logging import reset_logging, setup_logging


@pytest.fixture
def client():
    with TestClient(create_app()) as test_client:
        yield test_client


def _http_request_series(body: str) -> int:
    return sum(
        1
        for line in body.splitlines()
        if line.startswith("ai_eval_http_requests_total{")
    )


def test_metrics_exposes_the_catalogue_and_route_templates(client):
    client.get("/health/live")
    response = client.get("/metrics")

    assert response.status_code == 200
    body = response.text

    for name in (
        "ai_eval_jobs_claimed_total",
        "ai_eval_jobs_completed_total",
        "ai_eval_job_duration_seconds",
        "ai_eval_outbox_backlog",
        "ai_eval_events_processed_total",
        "ai_eval_http_requests_total",
        "ai_eval_judge_calls_total",
        "ai_eval_policy_decisions_total",
    ):
        assert name in body

    assert 'route="/health/live"' in body


def test_unknown_paths_do_not_become_label_values(client):
    identifier = str(uuid.uuid4())

    client.get(f"/api/v1/does-not-exist/{identifier}")
    body = client.get("/metrics").text

    assert identifier not in body
    assert 'route="unmatched"' in body


def test_series_count_does_not_grow_with_identifiers(client):
    client.get(f"/api/v1/does-not-exist/{uuid.uuid4()}")
    before = _http_request_series(client.get("/metrics").text)

    for _ in range(100):
        client.get(f"/api/v1/does-not-exist/{uuid.uuid4()}")

    after = _http_request_series(client.get("/metrics").text)

    assert after == before


def test_valid_request_id_is_adopted_and_echoed(client):
    response = client.get(
        "/health/live",
        headers={"X-Request-ID": "req-abc.123"},
    )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-abc.123"


def test_invalid_request_id_is_replaced(client):
    response = client.get(
        "/health/live",
        headers={"X-Request-ID": "not a valid id with spaces"},
    )

    generated = response.headers["X-Request-ID"]

    assert generated != "not a valid id with spaces"
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", generated)


def test_correlation_id_appears_in_request_logs():
    reset_logging()
    buffer = io.StringIO()
    setup_logging("api", stream=buffer, log_format="json")

    try:
        with TestClient(create_app()) as test_client:
            test_client.get(
                "/api/v1/route-that-does-not-exist",
                headers={"X-Request-ID": "corr-42-abcdef"},
            )
    finally:
        reset_logging()

    assert "corr-42-abcdef" in buffer.getvalue()


def test_broken_metrics_backend_does_not_break_a_request(client, monkeypatch):
    class BrokenMetric:
        def labels(self, **kwargs):
            raise RuntimeError("metrics backend is down")

    monkeypatch.setattr(metrics, "HTTP_REQUESTS", BrokenMetric())

    assert client.get("/health/live").status_code == 200


def test_readiness_reports_an_unavailable_database(monkeypatch):
    from ai_eval_platform.api import health

    monkeypatch.setattr(
        health,
        "check_connection",
        lambda timeout_seconds=None: False,
    )

    with TestClient(create_app()) as test_client:
        response = test_client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["database"] == "unavailable"


def test_readiness_reports_checks_without_leaking_details(monkeypatch):
    from ai_eval_platform.api import health

    monkeypatch.setattr(
        health,
        "check_connection",
        lambda timeout_seconds=None: True,
    )
    monkeypatch.setattr(health, "_outbox_status", lambda: "ok")
    monkeypatch.setattr(health, "_kafka_status", lambda: "configured")

    with TestClient(create_app()) as test_client:
        response = test_client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {
            "database": "ok",
            "outbox": "ok",
            "kafka": "configured",
        },
    }
