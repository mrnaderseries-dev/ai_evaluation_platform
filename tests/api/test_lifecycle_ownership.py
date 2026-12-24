"""The API process owns no background runtime.

An in-process relay would publish from the same process that reports the
outbox backlog, and an in-process change trigger would compete with the
dedicated runtimes. Both are started explicitly elsewhere, never by the API.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from ai_eval_platform.api.main import create_app


def test_the_api_lifespan_starts_no_background_runtime(monkeypatch):
    started = []

    monkeypatch.setenv("AI_EVAL_OUTBOX_RELAY", "1")
    monkeypatch.setenv("AI_EVAL_CHANGE_TRIGGER", "1")
    monkeypatch.setattr(
        "ai_eval_platform.ingestion.outbox.start_outbox_relay_from_environment",
        lambda *args, **kwargs: started.append("outbox-relay"),
    )
    monkeypatch.setattr(
        "ai_eval_platform.orchestration.change_trigger."
        "start_change_trigger_from_environment",
        lambda *args, **kwargs: started.append("change-trigger"),
    )

    with TestClient(create_app()) as client:
        assert client.get("/health/live").status_code == 200

    assert started == []
