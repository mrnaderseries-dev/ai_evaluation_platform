"""The outbox backlog endpoint distinguishes "empty" from "not publishing"."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from ai_eval_platform.api.main import app
from ai_eval_platform.api.outbox import _session
from ai_eval_platform.storage.models import OutboxEvent
from ai_eval_platform.storage.repositories import OutboxEventRepository

from tests.release.conftest import engine  # noqa: F401  (pytest fixture)


@pytest.fixture()
def client(engine):
    def _override():
        session = Session(engine, autoflush=False, expire_on_commit=False)
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[_session] = _override

    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(_session, None)


@pytest.fixture()
def seeded_outbox(engine):
    with Session(engine, autoflush=False, expire_on_commit=False) as session:
        repository = OutboxEventRepository(session)

        repository.enqueue(
            event_id="release-decision:dec-1",
            aggregate_type="policy_decision",
            aggregate_id="dec-1",
            topic="release-decisions",
            message_key="exec-1",
            payload={"decision_id": "dec-1"},
        )

        stuck, _ = repository.enqueue(
            event_id="release-decision:dec-2",
            aggregate_type="policy_decision",
            aggregate_id="dec-2",
            topic="release-decisions",
            message_key="exec-2",
            payload={"decision_id": "dec-2"},
        )
        stuck.attempts = 99

        published, _ = repository.enqueue(
            event_id="release-decision:dec-3",
            aggregate_type="policy_decision",
            aggregate_id="dec-3",
            topic="release-decisions",
            message_key="exec-3",
            payload={"decision_id": "dec-3"},
        )
        session.flush()
        repository.mark_published(str(published.outbox_event_id))

        session.commit()

    return True


def test_backlog_reports_pending_and_exhausted_separately(
    client, seeded_outbox, monkeypatch
):
    monkeypatch.delenv("AI_EVAL_OUTBOX_RELAY", raising=False)

    response = client.get("/outbox/backlog")

    assert response.status_code == 200
    body = response.json()

    assert body["pending"] == 2  # the published row is not pending
    assert body["exhausted"] == 1
    assert body["oldest_pending_at"] is not None
    assert body["relay_enabled"] is False
    assert body["max_attempts"] >= 1


def test_backlog_is_empty_when_nothing_is_queued(client, monkeypatch):
    monkeypatch.setenv("AI_EVAL_OUTBOX_RELAY", "1")
    monkeypatch.setenv("AI_EVAL_OUTBOX_MAX_ATTEMPTS", "3")

    body = client.get("/outbox/backlog").json()

    assert body == {
        "pending": 0,
        "exhausted": 0,
        "oldest_pending_at": None,
        "max_attempts": 3,
        "relay_enabled": False,
    }
