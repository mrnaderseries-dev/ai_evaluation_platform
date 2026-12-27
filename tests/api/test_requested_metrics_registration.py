"""The metric list of an agent version: checked at registration, stored, compared and used by the plan."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai_eval_platform.orchestration.change_trigger import ACTION_REFUSED, build_change_trigger
from ai_eval_platform.storage.models import Agent, AgentVersion, CoverageGapOccurrence, PersistedEvaluationPlan

from tests.api.test_release_routes import AgentServer, _application, _coverage_metadata, _seed_dataset, client
from tests.release.conftest import engine, session_factory

NEW = ["answer_text", "expected_actions"]
URL = "/api/v1/agents/versions"
VERSION = {
    "agent_id": "shop", "version": "1", "agent_type": "agentic_rag",
    "code_hash": "c" * 64, "config": {"policy": "1"}, "artifacts": {"tool_schema": "sha256:abc123"},
}


def rows(engine):
    with Session(engine) as session:
        return [(row.version, row.config) for row in session.scalars(select(AgentVersion).order_by(AgentVersion.version))]


@pytest.mark.parametrize(("names", "message"), [
    (["answer_txt"], "'answer_txt' is not a known metric"),
    (["Exact_Match"], "'Exact_Match' is not a known metric"),
    (["answer_text", "expected_actions", "answer_text"], "names 'answer_text' twice"),
    ([""], "entry 1 is empty"),
    (["answer_text", "  "], "entry 2 is empty"),
    ([], "must name at least one metric"),
])
def test_a_wrong_list_is_refused_with_its_reason(client, engine, names, message):
    response = client.post(URL, json={**VERSION, "requested_metrics": names})
    assert response.status_code == 422
    assert message in response.text
    assert rows(engine) == []


def test_an_unknown_name_is_answered_with_the_known_ones(client):
    text = client.post(URL, json={**VERSION, "requested_metrics": ["answer_txt"]}).text
    assert all(name in text for name in (*NEW, "exact_match"))


def test_the_list_has_one_place(client, engine):
    response = client.post(URL, json={**VERSION, "config": {"requested_metrics": NEW}})
    assert response.status_code == 422
    assert "config must not contain requested_metrics" in response.text
    assert rows(engine) == []


def test_the_list_is_stored_with_the_version_and_nothing_is_stored_without_it(client, engine):
    assert client.post(URL, json={**VERSION, "requested_metrics": NEW[::-1]}).status_code == 201
    assert client.post(URL, json={**VERSION, "version": "2"}).status_code == 201
    assert rows(engine) == [("1", {"policy": "1", "requested_metrics": NEW}), ("2", {"policy": "1"})]


def test_the_same_version_again_is_compared_with_the_stored_list(client, engine):
    first = client.post(URL, json={**VERSION, "requested_metrics": NEW})
    assert first.status_code == 201
    for again in ({**VERSION, "requested_metrics": NEW[::-1]}, VERSION, {"agent_id": "shop", "version": "1"}):
        response = client.post(URL, json=again)
        assert response.status_code == 201, response.text
        assert response.json()["agent_version_id"] == first.json()["agent_version_id"]
    response = client.post(URL, json={**VERSION, "requested_metrics": NEW[:1]})
    assert response.status_code == 409
    assert response.json()["detail"].endswith("differing fields: requested_metrics")
    assert len(rows(engine)) == 1


@pytest.fixture()
def service(engine, session_factory, monkeypatch):
    with AgentServer() as agent:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        with TestClient(_application(engine, session_factory)) as running:
            trigger = running.app.state.api_trigger
            trigger._session_factory = session_factory
            trigger._plans._session_factory = session_factory
            coverage = _coverage_metadata()
            coverage["requirement_types_covered"] = [*coverage["requirement_types_covered"], *NEW]
            coverage["metrics_covered"] = [*coverage["metrics_covered"], *NEW]
            _seed_dataset(engine, coverage=coverage)
            yield running


def required(plan):
    return {metric for item in plan.requirements for metric in item.required_metrics}


def test_the_list_reaches_the_plan_and_is_not_a_change_of_the_agent(service):
    def register(version, **fields):
        body = {**VERSION, "version": version, "code_hash": version * 64, **fields}
        return service.post(URL, json=body).json()["agent_version_id"]

    first = register("1")
    second = register("2", parent_version_id=first, requested_metrics=NEW)
    third = register("3", parent_version_id=second)
    plan_for = service.app.state.api_trigger.plan_for
    plans = [plan_for(version) for version in (first, second, third)]
    assert [required(plan) for plan in plans] == [{"exact_match"}, set(NEW), {"exact_match"}]
    assert [plan.status for plan in plans] == ["ready"] * 3
    assert not any("requested_metrics" in line for plan in plans for line in plan.limitations)
    response = service.post("/api/v1/evaluations/trigger", json={"agent_version_id": second})
    assert response.status_code == 202, response.text


def test_only_another_list_is_not_a_change(service):
    first = service.post(URL, json=VERSION).json()["agent_version_id"]
    second = service.post(URL, json={
        **VERSION, "version": "2", "parent_version_id": first, "requested_metrics": NEW,
    }).json()["agent_version_id"]
    response = service.post("/api/v1/evaluations/trigger", json={"agent_version_id": second})
    assert response.status_code == 409
    assert "No change was detected" in response.json()["detail"]


def store_wrong_version(engine, stored):
    with Session(engine) as session:
        session.add(Agent(agent_id="shop", name="shop", metadata_json={"agent_type": "agentic_rag"}))
        session.flush()
        for number, config in (("1", {"policy": "1"}), ("2", {"policy": "1", "requested_metrics": stored})):
            session.add(AgentVersion(
                agent_version_id=f"shop-{number}", agent_id="shop", version=number, code_hash=number * 64,
                config=config, parent_version_id=None if number == "1" else "shop-1",
            ))
            session.flush()
        session.commit()


@pytest.mark.parametrize("stored", [["answer_txt"], "answer_text", None, [5]])
def test_a_wrong_stored_list_is_refused_at_the_trigger(service, engine, stored):
    store_wrong_version(engine, stored)
    response = service.post("/api/v1/evaluations/trigger", json={"agent_version_id": "shop-2"})
    assert response.status_code == 409
    assert "requested_metrics" in response.json()["detail"]
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(PersistedEvaluationPlan)) == 0
        assert list(session.scalars(select(CoverageGapOccurrence.code))) == ["METRIC_NOT_AVAILABLE"]


def test_the_change_trigger_refuses_a_wrong_stored_list(engine, session_factory):
    store_wrong_version(engine, ["answer_txt"])
    (outcome,) = build_change_trigger(session_factory, object(), datasets=()).poll_once().outcomes
    assert outcome.action == ACTION_REFUSED
    assert "'answer_txt' is not a known metric" in outcome.reason


def test_the_change_trigger_plans_the_stored_list(engine, session_factory):
    store_wrong_version(engine, NEW)
    build_change_trigger(session_factory, object(), datasets=()).poll_once()
    with Session(engine) as session:
        (plan,) = session.scalars(select(PersistedEvaluationPlan))
        assert {metric for item in plan.plan_payload["requirements"]
                for metric in item["required_metrics"]} == set(NEW)
