"""The trigger route answers 409 and starts no job when a WRITE tool has no declared handling."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import CoverageGapOccurrence, PersistedPlanExecution

from tests.api.test_release_routes import AgentServer, _application, _coverage_metadata, _seed_dataset
from tests.release.conftest import engine, session_factory

VERSION = {
    "agent_id": "shop", "version": "1", "agent_type": "agentic_rag",
    "code_hash": "c" * 64, "config": {"policy": "1"}, "artifacts": {"code": "sha256:abc123"},
}


@pytest.mark.parametrize(("handling", "status"), [(None, 409), ("ISOLATED_COPY", 202)])
def test_the_route_refuses_until_the_profile_declares_the_handling(
    engine, session_factory, monkeypatch, handling, status
):
    with AgentServer() as agent:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        with TestClient(_application(engine, session_factory)) as client:
            client.app.state.api_trigger._session_factory = session_factory
            client.app.state.api_trigger._plans._session_factory = session_factory
            version_id = client.post("/api/v1/agents/versions", json=VERSION).json()["agent_version_id"]
            _seed_dataset(engine, coverage=_coverage_metadata())
            with session_factory() as session:
                AgentProfileRepository(session).create(version_id, AgentProfile(
                    profile_version="1", visibility_level="V2", write_handling=handling,
                    tools=[{"name": "cancel_order", "effect": "WRITE"}],
                ))
            response = client.post("/api/v1/evaluations/trigger", json={"agent_version_id": version_id})
        assert agent.requests == []

    assert response.status_code == status, response.text
    with Session(engine) as session:
        jobs = session.scalar(select(func.count()).select_from(PersistedPlanExecution))
        codes = [row.code for row in session.scalars(select(CoverageGapOccurrence))]
    if handling is None:
        assert "cancel_order" in response.json()["detail"]
        assert (jobs, codes) == (0, ["WRITE_HANDLING_MISSING"])
    else:
        assert (jobs, codes) == (1, [])
