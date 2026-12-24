"""Read-only reliability evidence route tests."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from ai_eval_platform.api.release_routes import _session, router
from ai_eval_platform.api.security import API_KEY_ENV
from ai_eval_platform.api.tenant_access import TENANT_KEY_ENV
from ai_eval_platform.release import ReleaseEvaluationService
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import EvaluationCase

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    DATASET_VERSION_ID,
    build_plan,
    engine,
    seeded,
    session_factory,
)
from tests.release.test_release_slice import correct_answers


@pytest.fixture()
def evidence_client(engine, session_factory, seeded, monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    monkeypatch.delenv(TENANT_KEY_ENV, raising=False)

    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
    )
    result = service.run(build_plan(), idempotency_key="reliability-api")

    application = FastAPI()
    application.include_router(router)

    def override_session():
        session = Session(engine, autoflush=False, expire_on_commit=False)
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[_session] = override_session

    with TestClient(application) as client:
        yield client, result, engine

    application.dependency_overrides.clear()


def test_reliability_evidence_route_returns_the_persisted_annex(evidence_client):
    client, result, _engine = evidence_client

    response = client.get(
        f"/api/v1/executions/{result.execution_id}/reliability-evidence"
    )

    assert response.status_code == 200
    body = response.json()

    assert body["execution_id"] == result.execution_id
    assert body["bundle_id"] == result.bundle_id
    assert body["reliability_evidence_hash"] == body["report"]["content_hash"]
    assert body["report"]["dataset_quality"][0]["dataset_version_id"] == (
        DATASET_VERSION_ID
    )
    assert body["report"]["statistical"]["status"] == "unavailable"
    assert body["report"]["monitoring"]["status"] == "not_applicable"


def test_reliability_evidence_route_rejects_unknown_execution(evidence_client):
    client, _result, _engine = evidence_client

    response = client.get("/api/v1/executions/does-not-exist/reliability-evidence")

    assert response.status_code == 404


def test_reliability_evidence_route_refuses_tampered_dataset(evidence_client):
    client, result, engine = evidence_client

    with Session(engine) as session:
        case = session.get(EvaluationCase, "case-1")
        case.expected_answer = "tampered"
        session.commit()

    response = client.get(
        f"/api/v1/executions/{result.execution_id}/reliability-evidence"
    )

    assert response.status_code == 409
    assert "Reliability evidence is invalid" in response.json()["detail"]
