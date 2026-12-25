"""The worker's ``evaluation.job`` span continues the API request's trace.

API and worker are separate processes whose only link is the
``plan_executions`` row, so the W3C ``traceparent`` of the request is stored
on the pending job and read back by the claim. Every job here is created
through the real ``POST /api/v1/evaluations/trigger`` route and executed by
the real ``EvaluationWorker`` against a loopback agent and a stub judge.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from ai_eval_platform.observability import tracing
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.storage.models import PersistedPlanExecution
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.api.test_release_routes import (
    AgentServer,
    _application,
    _coverage_metadata,
    _seed_dataset,
)
from tests.evaluation.stub_inference_server import StubInferenceServer
from tests.release import conftest as release_fixtures

engine = release_fixtures.engine
session_factory = release_fixtures.session_factory


class FailFirstAttempt(ApiTriggerService):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.calls = 0

    def execute(self, execution_id: str):
        self.calls += 1

        if self.calls == 1:
            raise RuntimeError("transient failure on the first attempt")

        return super().execute(execution_id)


class Harness:
    def __init__(self, app, client: TestClient, engine, session_factory, spans):
        self.app = app
        self.client = client
        self.engine = engine
        self.session_factory = session_factory
        self.spans = spans

    def service(self, cls: type[ApiTriggerService] = ApiTriggerService):
        return cls(
            session_factory=self.session_factory,
            invoker=self.app.state.api_trigger.invoker,
        )

    def register(self, agent_id: str) -> str:
        response = self.client.post(
            "/api/v1/agents/versions",
            json={
                "agent_id": agent_id,
                "version": "v1",
                "agent_type": "agentic_rag",
                "capabilities": ["retrieval", "grounding"],
                "artifacts": {"system_prompt": "sha256:abc123"},
                "code_hash": f"code-{agent_id}",
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["agent_version_id"]

    def trigger(self, agent_version_id: str) -> tuple[str, Any]:
        response = self.client.post(
            "/api/v1/evaluations/trigger",
            json={"agent_version_id": agent_version_id},
        )
        assert response.status_code == 202, response.text
        requests = self.finished("http.request")
        assert requests, "the API recorded no http.request span"
        return response.json()["execution_id"], requests[-1]

    def worker(self, service=None, **kwargs: Any) -> EvaluationWorker:
        return EvaluationWorker(
            session_factory=self.session_factory,
            service=service or self.app.state.api_trigger,
            **kwargs,
        )

    def finished(self, name: str) -> list[Any]:
        return [span for span in self.spans.get_finished_spans() if span.name == name]

    def job_spans(self, execution_id: str) -> list[Any]:
        return [
            span
            for span in self.finished("evaluation.job")
            if span.attributes.get("execution_id") == execution_id
        ]

    def stored_traceparent(self, execution_id: str) -> str | None:
        with Session(self.engine) as session:
            return session.get(PersistedPlanExecution, execution_id).traceparent

    def set_traceparent(self, execution_id: str, value: str | None) -> None:
        with Session(self.engine) as session:
            session.execute(
                update(PersistedPlanExecution)
                .where(PersistedPlanExecution.execution_id == execution_id)
                .values(traceparent=value)
            )
            session.commit()


@contextmanager
def harness(engine, session_factory, monkeypatch, spans) -> Iterator[Harness]:
    with AgentServer() as agent, StubInferenceServer(chat_reply="1.0") as judge:
        monkeypatch.setenv("AI_EVAL_AGENT_URL", agent.url)
        monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", judge.base_url)
        monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")
        app = _application(engine, session_factory)

        with TestClient(app) as client:
            built = Harness(app, client, engine, session_factory, spans)
            app.state.api_trigger = built.service()
            _seed_dataset(engine, coverage=_coverage_metadata())
            spans.clear()
            yield built


@pytest.fixture()
def h(engine, session_factory, monkeypatch, otel_spans):
    with harness(engine, session_factory, monkeypatch, otel_spans) as built:
        yield built


def _hex_trace(span: Any) -> str:
    return format(span.context.trace_id, "032x")


def test_the_job_span_is_a_child_of_the_request_span(h):
    execution_id, request = h.trigger(h.register("agent-1"))

    stored = h.stored_traceparent(execution_id)
    assert stored is not None
    assert stored.split("-")[1] == _hex_trace(request)

    report = h.worker().run_once()
    assert report.completed == 1, report

    (job,) = h.job_spans(execution_id)
    assert job.context.trace_id == request.context.trace_id
    assert job.parent is not None
    assert job.parent.span_id == request.context.span_id


def test_a_job_without_traceparent_runs_and_starts_a_new_trace(h):
    execution_id, request = h.trigger(h.register("agent-1"))
    h.set_traceparent(execution_id, None)

    report = h.worker().run_once()
    assert report.completed == 1, report

    (job,) = h.job_spans(execution_id)
    assert job.parent is None
    assert job.context.trace_id != request.context.trace_id


@pytest.mark.parametrize(
    "malformed",
    [
        "not-a-traceparent",
        "00-zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz-zzzzzzzzzzzzzzzz-01",
        "00-00000000000000000000000000000000-0000000000000000-01",
        "",
    ],
)
def test_a_malformed_traceparent_never_stops_the_job(h, malformed):
    execution_id, request = h.trigger(h.register("agent-1"))
    h.set_traceparent(execution_id, malformed)

    report = h.worker().run_once()
    assert report.completed == 1, report

    (job,) = h.job_spans(execution_id)
    assert job.parent is None
    assert job.context.trace_id != request.context.trace_id


def test_a_retry_is_a_new_span_in_the_same_trace_with_the_same_parent(h):
    execution_id, request = h.trigger(h.register("agent-1"))
    service = h.service(FailFirstAttempt)
    worker = h.worker(service, retry_delay_seconds=0)

    first = worker.run_once()
    assert first.retried == 1, first
    second = worker.run_once()
    assert second.completed == 1, second

    jobs = h.job_spans(execution_id)
    assert len(jobs) == 2
    assert jobs[0].context.span_id != jobs[1].context.span_id
    for job in jobs:
        assert job.context.trace_id == request.context.trace_id
        assert job.parent.span_id == request.context.span_id


def test_a_duplicate_trigger_keeps_the_stored_traceparent(h):
    version = h.register("agent-1")
    execution_id, first_request = h.trigger(version)
    stored = h.stored_traceparent(execution_id)

    again, second_request = h.trigger(version)

    assert again == execution_id
    assert second_request.context.trace_id != first_request.context.trace_id
    assert h.stored_traceparent(execution_id) == stored
    assert stored.split("-")[1] == _hex_trace(first_request)


def test_two_jobs_claimed_together_keep_their_own_traces(h):
    first_id, first_request = h.trigger(h.register("agent-1"))
    second_id, second_request = h.trigger(h.register("agent-2"))
    assert first_request.context.trace_id != second_request.context.trace_id

    report = h.worker(batch_size=2).run_once()
    assert set(report.claimed) == {first_id, second_id}
    assert report.completed == 2, report

    (first_job,) = h.job_spans(first_id)
    (second_job,) = h.job_spans(second_id)
    assert first_job.context.trace_id == first_request.context.trace_id
    assert first_job.parent.span_id == first_request.context.span_id
    assert second_job.context.trace_id == second_request.context.trace_id
    assert second_job.parent.span_id == second_request.context.span_id


def test_claimed_traceparents_do_not_leak_between_jobs(h):
    execution_id, _ = h.trigger(h.register("agent-1"))
    worker = h.worker()

    assert worker.claim() == (execution_id,)
    assert worker.release_claim(execution_id) is True
    assert execution_id not in worker._claim_traceparents

    report = worker.run_once()
    assert report.completed == 1, report
    assert worker._claim_traceparents == {}


def test_without_opentelemetry_the_api_stores_null_and_the_worker_runs(
    h, monkeypatch
):
    version = h.register("agent-1")
    monkeypatch.setattr(tracing, "HAS_OPENTELEMETRY", False)
    response = h.client.post(
        "/api/v1/evaluations/trigger",
        json={"agent_version_id": version},
    )
    assert response.status_code == 202, response.text
    execution_id = response.json()["execution_id"]

    assert h.stored_traceparent(execution_id) is None

    report = h.worker().run_once()
    assert report.completed == 1, report
    assert h.job_spans(execution_id) == []
