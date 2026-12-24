"""The full API intake lifecycle on real PostgreSQL.

No dependency override: the application uses ``storage.postgres.session_scope``
and the database named by ``DATABASE_URL``. These tests cover the paths SQLite
cannot prove --- real transactions, foreign keys, partial unique indexes, job
persistence, discovery by a separate worker, and reading the result back from a
new application instance.

Skipped only when ``DATABASE_URL`` is unset. When it is set, a missing schema is
a failure, not a skip.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.api.main import create_app
from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.migrations import MigrationRunner
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
)
from ai_eval_platform.storage.postgres import get_engine, session_scope
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.api.test_release_routes import AgentServer, _coverage_metadata
from tests.evaluation.stub_inference_server import StubInferenceServer

DATABASE_URL = os.environ.get("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="DATABASE_URL is not configured",
)


@pytest.fixture(scope="module")
def schema():
    assert DATABASE_URL is not None
    engine = create_engine(DATABASE_URL, future=True)

    try:
        MigrationRunner(engine).upgrade()
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def unique_ids() -> dict[str, str]:
    suffix = uuid4().hex[:10]
    return {
        "agent_id": f"pg-agent-{suffix}",
        "version": "v1",
        "dataset_id": f"pg-ds-{suffix}",
        "dataset_version_id": f"pg-dsv-{suffix}",
        "case_id": f"pg-case-{suffix}",
    }


def _seed_dataset(ids: dict[str, str]) -> None:
    with session_scope() as session:
        session.add(
            Dataset(dataset_id=ids["dataset_id"], name=f"Golden {ids['dataset_id']}")
        )
        session.add(
            DatasetVersion(
                dataset_version_id=ids["dataset_version_id"],
                dataset_id=ids["dataset_id"],
                version="1",
                case_count=5,
                metadata_json=_coverage_metadata(),
            )
        )
        for index in range(1, 6):
            session.add(
                EvaluationCase(
                    case_id=f"{ids['case_id']}-{index}",
                    dataset_version_id=ids["dataset_version_id"],
                    external_case_id=f"q{index}",
                    question="What is 2 + 2?",
                    expected_answer="4",
                    metadata_json={
                        "evaluation_criteria": {
                            "expected_context_sources": ["doc-1"],
                        }
                    },
                )
            )
        session.flush()
        finalize_dataset_version(session, ids["dataset_version_id"])


def _register(client: TestClient, ids: dict[str, str]) -> str:
    response = client.post(
        "/api/v1/agents/versions",
        json={
            "agent_id": ids["agent_id"],
            "version": ids["version"],
            "agent_type": "agentic_rag",
            "capabilities": ["retrieval", "grounding"],
            "artifacts": {"system_prompt": "sha256:pg"},
            "code_hash": f"code-{ids['agent_id']}",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["agent_id"] == ids["agent_id"]
    return response.json()["agent_version_id"]


def _trigger(client: TestClient, agent_version_id: str):
    return client.post(
        "/api/v1/evaluations/trigger",
        json={"agent_version_id": agent_version_id},
    )


def _rows(ids: dict[str, str]) -> list[PersistedPlanExecution]:
    with session_scope() as session:
        plan_ids = list(
            session.scalars(
                select(PersistedEvaluationPlan.plan_id).where(
                    PersistedEvaluationPlan.agent_id == ids["agent_id"]
                )
            )
        )

        if not plan_ids:
            return []

        return list(
            session.scalars(
                select(PersistedPlanExecution).where(
                    PersistedPlanExecution.plan_id.in_(plan_ids)
                )
            )
        )


def test_pg_intake_persists_a_pending_job_before_202(
    schema, unique_ids, monkeypatch
):
    with AgentServer() as agent, StubInferenceServer(chat_reply="1.0") as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")
        _seed_dataset(unique_ids)

        with TestClient(create_app()) as client:
            agent_version_id = _register(client, unique_ids)
            response = _trigger(client, agent_version_id)

            assert response.status_code == 202, response.text
            execution_id = response.json()["execution_id"]

        queued = _rows(unique_ids)
        assert [row.execution_id for row in queued] == [execution_id]
        assert queued[0].status == "pending"
        assert queued[0].attempt_count == 0
        assert queued[0].lease_owner is None


def test_pg_a_duplicate_trigger_reuses_the_queued_job(
    schema, unique_ids, monkeypatch
):
    with AgentServer() as agent, StubInferenceServer(chat_reply="1.0") as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")
        _seed_dataset(unique_ids)

        with TestClient(create_app()) as client:
            agent_version_id = _register(client, unique_ids)
            first = _trigger(client, agent_version_id)
            second = _trigger(client, agent_version_id)

        assert first.status_code == 202
        assert second.status_code == 202
        assert first.json()["execution_id"] == second.json()["execution_id"]
        assert len(_rows(unique_ids)) == 1


def test_pg_restart_keeps_the_pending_job_then_a_worker_produces_a_decision(
    schema, unique_ids, monkeypatch
):
    with AgentServer() as agent, StubInferenceServer(chat_reply="1.0") as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")
        _seed_dataset(unique_ids)

        # First API process: accept the job, then exit.
        with TestClient(create_app()) as first_process:
            agent_version_id = _register(first_process, unique_ids)
            accepted = _trigger(first_process, agent_version_id)
            assert accepted.status_code == 202, accepted.text
            execution_id = accepted.json()["execution_id"]

        # Second API process: the job is still there and still pending.
        with TestClient(create_app()) as second_process:
            before = second_process.get(
                f"/api/v1/executions/{execution_id}"
            ).json()
            assert before["status"] == "pending"
            assert before["decision_id"] is None

            worker = EvaluationWorker(
                session_factory=session_scope,
                service=second_process.app.state.api_trigger,
            )

            # The shared database may hold jobs accepted by earlier tests in
            # this module; a real worker drains them too. Keep working until
            # this execution reaches a terminal state.
            for _ in range(10):
                worker.run_once()
                after = second_process.get(
                    f"/api/v1/executions/{execution_id}"
                ).json()

                if after["status"] in {"allowed", "blocked", "failed"}:
                    break

            assert after["status"] in {"allowed", "blocked"}, after

        assert after["decision_id"]

        # Third process: the decision is readable from storage, not memory.
        with TestClient(create_app()) as third_process:
            restarted = third_process.get(
                f"/api/v1/executions/{execution_id}"
            ).json()

        assert restarted == after


def test_pg_unknown_version_is_refused_without_writing_anything(
    schema, unique_ids
):
    with TestClient(create_app()) as client:
        response = _trigger(client, "does-not-exist")

    assert response.status_code == 404

    with session_scope() as session:
        assert session.get(Agent, unique_ids["agent_id"]) is None


def test_pg_unique_agent_version_is_reused(schema, unique_ids):
    with TestClient(create_app()) as client:
        first = _register(client, unique_ids)
        second = _register(client, unique_ids)

    assert first == second

    with session_scope() as session:
        count = session.scalar(
            select(func.count())
            .select_from(AgentVersion)
            .where(AgentVersion.agent_id == unique_ids["agent_id"])
        )

    assert count == 1


def test_pg_foreign_key_rolls_back_a_partial_execution(schema, unique_ids):
    with pytest.raises(IntegrityError):
        with session_scope() as session:
            session.add(
                PersistedPlanExecution(
                    execution_id=f"pg-orphan-{uuid4().hex[:8]}",
                    plan_id="plan-that-does-not-exist",
                    status="pending",
                )
            )

    with session_scope() as session:
        count = session.scalar(
            select(func.count())
            .select_from(PersistedPlanExecution)
            .where(PersistedPlanExecution.plan_id == "plan-that-does-not-exist")
        )

    assert count == 0


def test_pg_concurrent_intake_does_not_queue_two_jobs(
    schema, unique_ids, monkeypatch
):
    with AgentServer() as agent, StubInferenceServer(chat_reply="1.0") as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")
        _seed_dataset(unique_ids)

        with TestClient(create_app()) as client:
            agent_version_id = _register(client, unique_ids)

            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(
                    pool.map(
                        lambda _: _trigger(client, agent_version_id),
                        range(2),
                    )
                )

        assert [response.status_code for response in responses] == [202, 202]
        ids = {response.json()["execution_id"] for response in responses}
        assert len(ids) == 1
        assert len(_rows(unique_ids)) == 1
