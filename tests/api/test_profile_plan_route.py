"""The trigger route plans an unknown agent type from its profile, and the decision route shows the limitations."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from ai_eval_platform.api.evaluations import _decision_response
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import PersistedEvaluationPlan, PolicyDecision, utc_now

from tests.api.test_release_routes import AgentServer, _application, _coverage_metadata, _seed_dataset
from tests.release.conftest import engine, session_factory

VERSION = {
    "agent_id": "shop", "version": "1", "agent_type": "tool_agent",
    "code_hash": "c" * 64, "config": {"policy": "1"}, "artifacts": {"code": "sha256:abc123"},
}
NO = dict.fromkeys(("tools", "planning", "memory", "multi_turn", "multi_agent"), "NO")


@pytest.mark.parametrize(("profile", "status"), [(False, 409), (True, 202)])
def test_the_route_needs_a_profile_for_a_type_without_a_strategy(engine, session_factory, monkeypatch, profile, status):
    with AgentServer() as agent:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        with TestClient(_application(engine, session_factory)) as client:
            client.app.state.api_trigger._session_factory = session_factory
            client.app.state.api_trigger._plans._session_factory = session_factory
            version_id = client.post("/api/v1/agents/versions", json=VERSION).json()["agent_version_id"]
            _seed_dataset(engine, coverage=_coverage_metadata())
            if profile:
                with session_factory() as session:
                    AgentProfileRepository(session).create(version_id, AgentProfile(
                        profile_version="1", visibility_level="V2", capabilities={**NO, "retrieval": "YES"},
                    ))
            response = client.post("/api/v1/evaluations/trigger", json={"agent_version_id": version_id})

    assert response.status_code == status, response.text
    with Session(engine) as session:
        plans = session.query(PersistedEvaluationPlan).all()
        if profile:
            assert [plan.strategy_name for plan in plans] == ["capability_profile"]
        else:
            assert plans == []
            assert "tool_agent" in response.json()["detail"] and "profile" in response.json()["detail"]


@pytest.mark.parametrize("details", [{}, {"limitations": ["a line"], "run_evidence": {"affected": []}}])
def test_a_decision_shows_its_limitations_only_when_it_has_them(session_factory, details):
    row = PolicyDecision(
        policy_decision_id="d", policy_version_id="p", outcome="allowed", decision_semantics_version="5.0.0",
        rule_id="all_requirements_satisfied", decided_at=utc_now(), human_review_required=False, details=details,
    )
    with session_factory() as session:
        response = _decision_response(session, row)
    assert response.limitations == details.get("limitations")
    assert response.run_evidence == details.get("run_evidence")
