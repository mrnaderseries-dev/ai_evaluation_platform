"""The three intake routes, driven by the transport the lifespan builds.

The decision test starts two real HTTP servers — an agent that answers the
agent contract and an OpenAI-compatible judge — points ``AI_EVAL_AGENT_URL`` and
the judge variables at them, and lets the API lifespan build the invoker. The
only thing the test replaces is the persistence factory: the lifespan wires
``session_scope`` (PostgreSQL), and these route tests run on the shared
in-memory SQLite fixture.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from ai_eval_platform.api.main import create_app
from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.api.release_routes import _session, _session_factory
from ai_eval_platform.evaluation.engines.http_invoker import HttpAgentInvoker
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.planning.strategies import AGENTIC_RAG_REQUIREMENT_METRICS
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
)
from ai_eval_platform.storage.repositories import (
    AgentVersionArtifactRepository,
    AgentVersionRepository,
)
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.stub_inference_server import StubInferenceServer
from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
)

AGENT_ID = "agent-1"
VERSION = "v1"
DATASET_ID = "ds"
DATASET_VERSION_ID = "ds-1"

ANSWER = "4"
RETRIEVED_TEXT = "The answer to the question is 4."


class AgentServer:
    """A loopback agent endpoint: ``POST {question, context}``, JSON back."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True
        )

    def __enter__(self) -> "AgentServer":
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/evaluate"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802 - http.server's API
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                server.requests.append(payload)

                body = json.dumps(
                    {
                        "content": ANSWER,
                        "tool_calls": [
                            {
                                "name": "calculator",
                                "arguments": {"expression": "2 + 2"},
                                "result": ANSWER,
                            }
                        ],
                        "citations": ["doc-1"],
                        "context_resources": ["doc-1"],
                        "context_contents": [RETRIEVED_TEXT],
                    }
                ).encode("utf-8")

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


def _application(engine, session_factory) -> FastAPI:
    application = create_app()

    def _override_session():
        session = Session(engine, autoflush=False, expire_on_commit=False)
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[_session] = _override_session
    application.dependency_overrides[_session_factory] = lambda: session_factory
    return application


def _service(app: FastAPI) -> ApiTriggerService:
    """The lifespan's invoker, over this test's persistence."""
    return ApiTriggerService(
        session_factory=app.dependency_overrides[_session_factory](),
        invoker=app.state.api_trigger.invoker,
    )


@pytest.fixture()
def client(engine, session_factory):
    with TestClient(_application(engine, session_factory)) as test_client:
        yield test_client


@pytest.fixture()
def registered(client):
    response = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "agent_type": "agentic_rag",
            "capabilities": ["retrieval", "grounding"],
            "artifacts": {"system_prompt": "sha256:abc123"},
        },
    )
    assert response.status_code == 201
    return response.json()


def _coverage_metadata() -> dict[str, Any]:
    requirement_types = sorted(AGENTIC_RAG_REQUIREMENT_METRICS)
    return {
        "capabilities_covered": ["retrieval", "grounding"],
        "requirement_types_covered": requirement_types,
        "metrics_covered": sorted(
            {
                metric
                for requirement_type in requirement_types
                for metric in AGENTIC_RAG_REQUIREMENT_METRICS[requirement_type]
            }
        ),
        "quality_status": "validated",
        "is_active": True,
    }


def _seed_dataset(
    engine, *, coverage: dict[str, Any] | None = None, case_count: int = 1
) -> None:
    with Session(engine) as session:
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden"))
        session.add(
            DatasetVersion(
                dataset_version_id=DATASET_VERSION_ID,
                dataset_id=DATASET_ID,
                version="1",
                case_count=case_count,
                metadata_json=coverage if coverage is not None else {},
            )
        )
        for index in range(1, case_count + 1):
            session.add(
                EvaluationCase(
                    case_id=f"case-{index}",
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=f"q{index}",
                    question="What is 2 + 2?",
                    expected_answer=ANSWER,
                    metadata_json={
                        "evaluation_criteria": {
                            "expected_context_sources": ["doc-1"],
                        }
                    },
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)
        session.commit()


def _poll(client: TestClient, execution_id: str) -> dict[str, Any]:
    body: dict[str, Any] = {}

    for _ in range(100):
        body = client.get(f"/api/v1/executions/{execution_id}").json()

        if body.get("status") in {
            "allowed",
            "blocked",
            "review",
            "inconclusive",
            "failed",
        }:
            return body

        time.sleep(0.05)

    return body


def test_registration_creates_agent_version_and_artifact_digest(
    client, registered, engine
):
    assert registered["agent_id"] == AGENT_ID
    assert registered["version"] == VERSION
    assert registered["artifacts"] == {"system_prompt": "sha256:abc123"}

    with Session(engine) as session:
        agent = session.get(Agent, AGENT_ID)
        assert agent is not None
        assert agent.metadata_json["agent_type"] == "agentic_rag"
        assert agent.metadata_json["capabilities"] == ["retrieval", "grounding"]

        version = AgentVersionRepository(session).get(
            registered["agent_version_id"]
        )
        assert version is not None
        assert version.agent_id == AGENT_ID
        assert version.version == VERSION
        assert AgentVersionArtifactRepository(session).fingerprints_for(
            registered["agent_version_id"]
        ) == {"system_prompt": "sha256:abc123"}


def test_registering_the_same_version_twice_reuses_the_row(client, registered):
    again = client.post(
        "/api/v1/agents/versions",
        json={"agent_id": AGENT_ID, "version": VERSION},
    )

    assert again.status_code == 201
    assert again.json()["agent_version_id"] == registered["agent_version_id"]


def test_registration_rejects_unknown_fields(client):
    response = client.post(
        "/api/v1/agents/versions",
        json={"agent_id": AGENT_ID, "version": VERSION, "tenant_id": "t-1"},
    )

    assert response.status_code == 422


def test_trigger_returns_404_for_an_unknown_version(client):
    response = client.post(
        "/api/v1/evaluations/trigger",
        json={"agent_version_id": "nope"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Agent version not found"


def test_trigger_returns_503_when_no_agent_endpoint_is_configured(client, registered):
    response = client.post(
        "/api/v1/evaluations/trigger",
        json={"agent_version_id": registered["agent_version_id"]},
    )

    assert response.status_code == 503
    assert "AI_EVAL_AGENT_URL" in response.json()["detail"]


def test_reading_an_unknown_execution_returns_404(client):
    response = client.get("/api/v1/executions/does-not-exist")

    assert response.status_code == 404


def test_execution_status_mapping(client, engine):
    with Session(engine) as session:
        session.add(
            PersistedEvaluationPlan(
                plan_id="plan-1",
                agent_id=AGENT_ID,
                agent_type="agentic_rag",
                from_agent_version_id="v0",
                to_agent_version_id=VERSION,
                change_id="change-1",
                strategy_name="agentic_rag",
                strategy_version="1.0",
                policy_version="1.0.0",
                status="executing",
                content_hash="hash",
                plan_payload={},
            )
        )
        session.add(
            PersistedPlanExecution(
                execution_id="exec-pending",
                plan_id="plan-1",
                status="running",
                evaluation_run_ids=[],
            )
        )
        session.add(
            PersistedEvaluationPlan(
                plan_id="plan-2",
                agent_id=AGENT_ID,
                agent_type="agentic_rag",
                from_agent_version_id="v0",
                to_agent_version_id=VERSION,
                change_id="change-2",
                strategy_name="agentic_rag",
                strategy_version="1.0",
                policy_version="1.0.0",
                status="executing",
                content_hash="hash-2",
                plan_payload={},
            )
        )
        session.add(
            PersistedPlanExecution(
                execution_id="exec-running",
                plan_id="plan-2",
                status="running",
                evaluation_run_ids=["run-1"],
            )
        )
        session.add(
            PersistedPlanExecution(
                execution_id="exec-failed",
                plan_id="plan-1",
                status="failed",
                evaluation_run_ids=[],
            )
        )
        session.commit()

    assert client.get("/api/v1/executions/exec-pending").json()["status"] == "pending"
    assert client.get("/api/v1/executions/exec-running").json()["status"] == "running"

    failed = client.get("/api/v1/executions/exec-failed").json()
    assert failed["status"] == "failed"
    assert failed["decision_id"] is None


def test_the_lifespan_builds_citations_and_context_into_a_decision(
    engine, session_factory, monkeypatch
):
    with AgentServer() as agent, StubInferenceServer(
        chat_reply="1.0"
    ) as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")

        app = _application(engine, session_factory)

        with TestClient(app) as client:
            lifespan_service = app.state.api_trigger
            assert isinstance(lifespan_service.invoker, HttpAgentInvoker)
            assert lifespan_service.invoker.endpoint == agent.url

            app.state.api_trigger = _service(app)

            _seed_dataset(
                engine,
                coverage=_coverage_metadata(),
                case_count=5,
            )

            registered = client.post(
                "/api/v1/agents/versions",
                json={
                    "agent_id": AGENT_ID,
                    "version": VERSION,
                    "agent_type": "agentic_rag",
                    "capabilities": ["retrieval", "grounding"],
                    "artifacts": {"system_prompt": "sha256:abc123"},
                    "code_hash": "code-abc123",
                },
            )
            assert registered.status_code == 201

            response = client.post(
                "/api/v1/evaluations/trigger",
                json={"agent_version_id": registered.json()["agent_version_id"]},
            )

            assert response.status_code == 202, response.text
            execution_id = response.json()["execution_id"]

            with Session(engine) as session:
                queued = session.get(PersistedPlanExecution, execution_id)
                assert queued.status == "pending"
                assert queued.lease_owner is None

            worker = EvaluationWorker(
                session_factory=session_factory,
                service=app.state.api_trigger,
            )
            report = worker.run_once()
            assert report.completed == 1, report
            reported = client.get(
                f"/api/v1/executions/{execution_id}"
            ).json()

        assert agent.requests, "the agent endpoint was never called"
        assert judge.payloads_for("/chat/completions"), "the judge was never asked"

    assert reported["execution_id"] == execution_id
    assert reported["status"] == "allowed", reported
    assert reported["decision_id"]


def test_a_covered_dataset_in_the_database_reaches_202(
    engine, session_factory, monkeypatch
):
    with AgentServer() as agent, StubInferenceServer(
        chat_reply="1.0"
    ) as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")

        app = _application(engine, session_factory)

        with TestClient(app) as client:
            app.state.api_trigger = _service(app)
            _seed_dataset(engine, coverage=_coverage_metadata())

            registered = client.post(
                "/api/v1/agents/versions",
                json={
                    "agent_id": AGENT_ID,
                    "version": VERSION,
                    "agent_type": "agentic_rag",
                    "capabilities": ["retrieval", "grounding"],
                    "artifacts": {"system_prompt": "sha256:abc123"},
                    "code_hash": "code-abc123",
                },
            )
            assert registered.status_code == 201

            response = client.post(
                "/api/v1/evaluations/trigger",
                json={"agent_version_id": registered.json()["agent_version_id"]},
            )

            assert response.status_code == 202, response.text
            execution_id = response.json()["execution_id"]

        with Session(engine) as session:
            assert session.get(PersistedPlanExecution, execution_id) is not None


def test_an_empty_database_is_refused_with_the_planners_reason(
    engine, session_factory, monkeypatch
):
    with AgentServer() as agent, StubInferenceServer(
        chat_reply="1.0"
    ) as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")

        app = _application(engine, session_factory)

        with TestClient(app) as client:
            app.state.api_trigger = _service(app)

            registered = client.post(
                "/api/v1/agents/versions",
                json={
                    "agent_id": AGENT_ID,
                    "version": VERSION,
                    "agent_type": "agentic_rag",
                    "capabilities": ["retrieval", "grounding"],
                    "artifacts": {"system_prompt": "sha256:abc123"},
                    "code_hash": "code-abc123",
                },
            )
            assert registered.status_code == 201

            response = client.post(
                "/api/v1/evaluations/trigger",
                json={"agent_version_id": registered.json()["agent_version_id"]},
            )

        assert response.status_code == 409, response.text
        assert "dataset" in response.json()["detail"].lower()


def test_a_judge_that_does_not_answer_with_json_leaves_the_execution_failed(
    engine, session_factory, monkeypatch
):
    with AgentServer() as agent, StubInferenceServer(
        chat_reply="1.0", chat_body="not json at all"
    ) as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")

        app = _application(engine, session_factory)

        with TestClient(app) as client:
            app.state.api_trigger = _service(app)
            _seed_dataset(engine, coverage=_coverage_metadata())

            registered = client.post(
                "/api/v1/agents/versions",
                json={
                    "agent_id": AGENT_ID,
                    "version": VERSION,
                    "agent_type": "agentic_rag",
                    "capabilities": ["retrieval", "grounding"],
                    "artifacts": {"system_prompt": "sha256:abc123"},
                    "code_hash": "code-abc123",
                },
            )
            assert registered.status_code == 201

            response = client.post(
                "/api/v1/evaluations/trigger",
                json={"agent_version_id": registered.json()["agent_version_id"]},
            )

            assert response.status_code == 202, response.text
            execution_id = response.json()["execution_id"]

            worker = EvaluationWorker(
                session_factory=session_factory,
                service=app.state.api_trigger,
            )
            report = worker.run_once()
            assert report.completed + report.retried + report.failed == 1, report
            reported = client.get(
                f"/api/v1/executions/{execution_id}"
            ).json()

        assert reported["status"] == "failed", reported
        assert reported["decision_id"] is None


def test_reregistration_with_a_different_code_hash_returns_409_and_keeps_the_row(
    client, engine
):
    first = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "code_hash": "original-code-hash",
            "artifacts": {"system_prompt": "sha256:abc123"},
        },
    )
    assert first.status_code == 201
    version_id = first.json()["agent_version_id"]

    with Session(engine) as session:
        before = session.get(AgentVersion, version_id)
        assert before is not None
        before_code_hash = before.code_hash
        before_updated_at = before.updated_at
        before_artifacts = AgentVersionArtifactRepository(session).fingerprints_for(
            version_id
        )

    second = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "code_hash": "replacement-code-hash",
            "artifacts": {"system_prompt": "sha256:abc123"},
        },
    )

    assert second.status_code == 409
    detail = second.json()["detail"]
    assert "code_hash" in detail
    assert "original-code-hash" not in detail
    assert "replacement-code-hash" not in detail

    with Session(engine) as session:
        after = session.get(AgentVersion, version_id)
        assert after is not None
        assert after.code_hash == before_code_hash == "original-code-hash"
        assert after.updated_at == before_updated_at
        assert AgentVersionArtifactRepository(session).fingerprints_for(
            version_id
        ) == before_artifacts


def test_identical_reregistration_is_idempotent_and_changes_nothing(client, engine):
    parent = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": "v0",
            "agent_type": "agentic_rag",
            "capabilities": ["retrieval", "grounding"],
            "code_hash": "parent-code",
            "config": {"temperature": 0},
            "prompt_version": "p1",
            "model_provider": "openai",
            "model_name": "gpt-parent",
        },
    )
    assert parent.status_code == 201

    body = {
        "agent_id": AGENT_ID,
        "version": VERSION,
        "agent_type": "agentic_rag",
        "capabilities": ["retrieval", "grounding"],
        "code_hash": "candidate-code",
        "config": {"temperature": 0, "tools": ["search"]},
        "prompt_version": "p2",
        "model_provider": "openai",
        "model_name": "gpt-candidate",
        "parent_version_id": parent.json()["agent_version_id"],
        "artifacts": {"system_prompt": "raw prompt text"},
    }
    first = client.post("/api/v1/agents/versions", json=body)
    assert first.status_code == 201
    version_id = first.json()["agent_version_id"]
    assert first.json()["artifacts"]["system_prompt"].startswith("sha256:")

    with Session(engine) as session:
        row = session.get(AgentVersion, version_id)
        assert row is not None
        assert row.code_hash == "candidate-code"
        assert row.config == {"temperature": 0, "tools": ["search"]}
        assert row.prompt_version == "p2"
        assert row.model_provider == "openai"
        assert row.model_name == "gpt-candidate"
        assert row.parent_version_id == parent.json()["agent_version_id"]
        snapshot = {
            "code_hash": row.code_hash,
            "config": dict(row.config or {}),
            "prompt_version": row.prompt_version,
            "model_provider": row.model_provider,
            "model_name": row.model_name,
            "parent_version_id": row.parent_version_id,
            "status": row.status,
            "updated_at": row.updated_at,
        }
        artifacts_before = AgentVersionArtifactRepository(session).fingerprints_for(
            version_id
        )

    again = client.post("/api/v1/agents/versions", json=body)

    assert again.status_code == 201
    assert again.json()["agent_version_id"] == version_id
    assert again.json()["artifacts"]["system_prompt"] == artifacts_before[
        "system_prompt"
    ]

    with Session(engine) as session:
        row = session.get(AgentVersion, version_id)
        assert row is not None
        assert {
            "code_hash": row.code_hash,
            "config": dict(row.config or {}),
            "prompt_version": row.prompt_version,
            "model_provider": row.model_provider,
            "model_name": row.model_name,
            "parent_version_id": row.parent_version_id,
            "status": row.status,
            "updated_at": row.updated_at,
        } == snapshot
        assert AgentVersionArtifactRepository(session).fingerprints_for(
            version_id
        ) == artifacts_before


def test_reregistration_with_a_different_config_returns_409_naming_the_field(client):
    first = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "config": {"temperature": 0},
        },
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "config": {"temperature": 0.7},
        },
    )

    assert second.status_code == 409
    assert "config" in second.json()["detail"]
    assert "0.7" not in second.json()["detail"]


def test_reregistration_with_a_different_artifact_digest_returns_409(client):
    first = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "artifacts": {"system_prompt": "sha256:aaa"},
        },
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "artifacts": {"system_prompt": "sha256:bbb"},
        },
    )

    assert second.status_code == 409
    detail = second.json()["detail"]
    assert "artifacts" in detail
    assert "sha256:aaa" not in detail
    assert "sha256:bbb" not in detail


def test_an_artifact_failure_rolls_back_the_version_row(
    client, engine, monkeypatch
):
    def fail_artifacts(*args, **kwargs):
        raise RuntimeError("artifact storage unavailable")

    monkeypatch.setattr(
        "ai_eval_platform.api.release_routes.record_version_artifacts",
        fail_artifacts,
    )

    with pytest.raises(RuntimeError, match="artifact storage unavailable"):
        client.post(
            "/api/v1/agents/versions",
            json={
                "agent_id": "agent-failed-artifact",
                "version": VERSION,
                "artifacts": {"system_prompt": "sha256:abc123"},
            },
        )

    with Session(engine) as session:
        assert (
            AgentVersionRepository(session).get_by_version(
                "agent-failed-artifact", VERSION
            )
            is None
        )
        assert session.get(Agent, "agent-failed-artifact") is None


def test_a_blank_artifact_name_failure_rolls_back_the_version_row(client, engine):
    with pytest.raises(ValueError, match="artifact name"):
        client.post(
            "/api/v1/agents/versions",
            json={
                "agent_id": "agent-blank-artifact",
                "version": VERSION,
                "artifacts": {"": "sha256:abc123"},
            },
        )

    with Session(engine) as session:
        assert (
            AgentVersionRepository(session).get_by_version(
                "agent-blank-artifact", VERSION
            )
            is None
        )


def test_a_parent_from_another_agent_is_refused_like_not_found(client, engine):
    agent_a = client.post(
        "/api/v1/agents/versions",
        json={"agent_id": "agent-a", "version": "v1"},
    )
    assert agent_a.status_code == 201
    agent_b = client.post(
        "/api/v1/agents/versions",
        json={"agent_id": "agent-b", "version": "v1"},
    )
    assert agent_b.status_code == 201

    foreign = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": "agent-a",
            "version": "v2",
            "parent_version_id": agent_b.json()["agent_version_id"],
        },
    )
    missing = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": "agent-a",
            "version": "v3",
            "parent_version_id": "missing-version-id",
        },
    )

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json() == {"detail": "Not found."}

    with Session(engine) as session:
        assert (
            AgentVersionRepository(session).get_by_version("agent-a", "v2")
            is None
        )
        assert (
            AgentVersionRepository(session).get_by_version("agent-a", "v3")
            is None
        )


def test_trigger_uses_the_declared_parent_even_when_other_versions_exist(
    client, session_factory
):
    parent = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": "v1",
            "agent_type": "agentic_rag",
            "capabilities": ["retrieval", "grounding"],
            "code_hash": "code-1",
            "prompt_version": "p1",
        },
    )
    assert parent.status_code == 201
    middle = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": "v2",
            "code_hash": "code-2",
            "prompt_version": "p2",
        },
    )
    assert middle.status_code == 201
    candidate = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": "v3",
            "code_hash": "code-3",
            "prompt_version": "p3",
            "parent_version_id": parent.json()["agent_version_id"],
        },
    )
    assert candidate.status_code == 201

    from tests.release.conftest import build_dataset

    service = ApiTriggerService(
        session_factory=session_factory,
        invoker=object(),
        datasets=(build_dataset(),),
    )
    plan = service.plan_for(candidate.json()["agent_version_id"])

    assert plan.from_agent_version_id == parent.json()["agent_version_id"]
    assert plan.to_agent_version_id == candidate.json()["agent_version_id"]
    assert plan.from_agent_version_id != middle.json()["agent_version_id"]
    assert plan.metadata["predecessor_selection"] == "parent_version_id"
    assert not any(
        "inferred by registration time" in item
        for item in plan.metadata.get("limitations", ())
    )


def test_trigger_records_the_inferred_predecessor_limitation(client, session_factory):
    first = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": "v1",
            "agent_type": "agentic_rag",
            "capabilities": ["retrieval", "grounding"],
            "code_hash": "code-1",
            "prompt_version": "p1",
        },
    )
    assert first.status_code == 201
    second = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": "v2",
            "code_hash": "code-2",
            "prompt_version": "p2",
        },
    )
    assert second.status_code == 201

    from tests.release.conftest import build_dataset
    from ai_eval_platform.storage.models import AgentVersion

    with session_factory() as session:
        first_row = session.get(
            AgentVersion, first.json()["agent_version_id"]
        )
        second_row = session.get(
            AgentVersion, second.json()["agent_version_id"]
        )
        assert first_row is not None and second_row is not None
        first_row.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        second_row.created_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
        session.commit()

    service = ApiTriggerService(
        session_factory=session_factory,
        invoker=object(),
        datasets=(build_dataset(),),
    )
    plan = service.plan_for(second.json()["agent_version_id"])

    assert plan.from_agent_version_id == first.json()["agent_version_id"]
    assert plan.metadata["predecessor_selection"] == (
        "inferred_by_registration_time"
    )
    assert any(
        "inferred by registration time" in item
        for item in plan.metadata["limitations"]
    )
    assert "inferred by registration time" in plan.metadata[
        "predecessor_limitation"
    ]


def test_reregistration_with_an_omitted_artifact_returns_409(client):
    first = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "artifacts": {
                "system_prompt": "sha256:aaa",
                "tool_schemas": "sha256:bbb",
            },
        },
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": AGENT_ID,
            "version": VERSION,
            "artifacts": {"system_prompt": "sha256:aaa"},
        },
    )

    assert second.status_code == 409
    detail = second.json()["detail"]
    assert "artifacts.tool_schemas" in detail
    assert "sha256:bbb" not in detail
