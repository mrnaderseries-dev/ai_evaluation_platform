"""Cardinality, identifier and secret-canary guards on final output."""

from __future__ import annotations

import io
import json
import logging
import re
import uuid

from fastapi.testclient import TestClient

from ai_eval_platform.api.main import create_app
from ai_eval_platform.observability.logging import (
    log_event,
    reset_logging,
    setup_logging,
)

from tests.observability.helpers import sample, series_count, samples

IDENTIFIER = re.compile(
    r"(?i)([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|[0-9a-f]{16,}"
    r"|[^/@\s]+@[^/@\s]+\.[a-z]{2,}"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b)"
)
FORBIDDEN_LABELS = ("execution_id", "run_id", "event_id", "owner")


def test_wide_traffic_stays_inside_series_and_identifier_budgets():
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        for _ in range(80):
            client.get(f"/api/v1/random/{uuid.uuid4()}")
            client.get(
                f"/api/v1/random/{uuid.uuid4()}/detail",
                headers={"X-Request-ID": f"req-{uuid.uuid4()}"},
            )

        body = client.get("/metrics").text

    assert series_count(body) < 800

    for _, labels, _ in samples(body):
        for name, label_value in labels.items():
            assert name not in FORBIDDEN_LABELS, name
            assert not IDENTIFIER.search(label_value), (name, label_value)

    assert 'route="unmatched"' in body
    assert sample(
        "ai_eval_http_errors_total", route="unmatched", status="404"
    )


def test_no_secret_canary_reaches_the_log_stream():
    reset_logging()
    buffer = io.StringIO()
    setup_logging("canary", stream=buffer, log_format="json")
    logger = logging.getLogger("canary.check")

    try:
        log_event(
            logger,
            logging.INFO,
            "prompt=CANARY-SECRET-123 api_key=CANARY-KEY-456",
            prompt="CANARY-SECRET-123",
            api_key="CANARY-KEY-456",
        )
        logger.warning(
            "Authorization: Bearer CANARY-TOKEN-789 postgresql://u:CANARY-DB@h/d"
        )
    finally:
        reset_logging()

    output = buffer.getvalue()

    assert "CANARY-SECRET-123" not in output
    assert "CANARY-KEY-456" not in output
    assert "CANARY-TOKEN-789" not in output
    assert "CANARY-DB" not in output
    json.loads(output.splitlines()[0])


def test_metric_names_never_embed_identifiers():
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        client.get(f"/api/v1/random/{uuid.uuid4()}")
        body = client.get("/metrics").text

    for metric_name, _, _ in samples(body):
        assert not IDENTIFIER.search(metric_name), metric_name
