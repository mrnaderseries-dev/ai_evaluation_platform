from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select

from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    AgentToolCall,
    EvaluationPlanExecutor,
    default_evaluators,
)
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationSuccess,
)
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.event_order import order_events
from ai_eval_platform.storage.models import (
    Base,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    Event,
    Run,
)
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.test_plan_executor import (
    RecordingInvoker,
    StubEvaluator,
    declared_metrics,
    plan,
    seeded,
)
from tests.release.conftest import session_factory
from tests.worker.test_evaluation_worker import BASE, JobService, _job, _plan

WORKER = "worker"
AGENT = "agent:agent-1"
START = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture()
def engine(tmp_path):
    eng = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'lifecycle.db'}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()


class StepClock:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return START + timedelta(seconds=self.calls)


class AnswerInvoker(RecordingInvoker):
    def __init__(self, answer: AgentAnswer) -> None:
        super().__init__()
        self.answer = answer

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        self.calls.append((agent_version_id, question))
        return self.answer


class RaisingInvoker(RecordingInvoker):
    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self.error = error

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        self.calls.append((agent_version_id, question))
        raise self.error


def make_executor(plan, invoker, clock=None) -> EvaluationPlanExecutor:
    configured = {evaluator.metric_name for evaluator in default_evaluators()}
    extra = tuple(
        StubEvaluator(metric)
        for metric in sorted(declared_metrics(plan) - configured)
    )
    return EvaluationPlanExecutor(
        invoker=invoker,
        evaluators=default_evaluators() + extra,
        clock=clock or StepClock(),
    )


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _runs(session_factory) -> list[Run]:
    with session_factory() as session:
        return list(session.scalars(select(Run)))


def _events(session_factory, run_id: str) -> list[Event]:
    with session_factory() as session:
        return list(session.scalars(select(Event).where(Event.run_id == run_id)))


def _ordered(session_factory, run_id: str):
    return order_events(_events(session_factory, run_id))


def _shape(events) -> list[tuple]:
    return [
        (e.event_type, e.producer_id, e.evidence_basis, e.sequence_number)
        for e in events
    ]


def _evaluation_statuses(session_factory) -> list[str]:
    with session_factory() as session:
        return [row.status for row in session.scalars(select(EvaluationRun))]


def _results(session_factory) -> list[EvaluationResult]:
    with session_factory() as session:
        return list(session.scalars(select(EvaluationResult)))


def _envelope_bytes(event: Event) -> bytes:
    document = {
        "event_id": event.event_id,
        "schema_version": event.schema_version,
        "system_id": event.system_id,
        "system_version": event.system_version,
        "run_id": event.run_id,
        "event_type": event.event_type,
        "timestamp": _utc(event.occurred_at).isoformat(),
        "payload": event.payload,
        "sequence_number": event.sequence_number,
        "parent_event_id": event.parent_event_id,
        "producer_id": event.producer_id,
        "evidence_basis": event.evidence_basis,
        "trace_id": event.trace_id,
    }
    return json.dumps(
        {key: value for key, value in document.items() if value is not None}
    ).encode("utf-8")


def test_the_run_and_run_started_are_committed_before_the_agent_is_called(
    session_factory, plan
):
    seen: list[dict] = []

    class ObservingInvoker(RecordingInvoker):
        def invoke(self, **kwargs):
            with session_factory() as session:
                running = [
                    row
                    for row in session.scalars(select(Run))
                    if row.status == "running"
                ]
                (run,) = running
                events = list(
                    session.scalars(select(Event).where(Event.run_id == run.run_id))
                )
                seen.append(
                    {
                        "started_at": run.started_at,
                        "completed_at": run.completed_at,
                        "metadata": dict(run.metadata_json),
                        "events": _shape(events),
                        "parents": [event.parent_event_id for event in events],
                    }
                )
            return super().invoke(**kwargs)

    make_executor(plan, ObservingInvoker()).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    assert len(seen) == 4
    for snapshot in seen:
        assert snapshot["started_at"] is not None
        assert snapshot["completed_at"] is None
        assert snapshot["metadata"]["evaluation_execution_id"] == "exec-1"
        assert snapshot["events"] == [("run_started", WORKER, "OBSERVED", 1)]
        assert snapshot["parents"] == [None]


def test_a_successful_call_leaves_a_complete_totally_ordered_run(
    session_factory, plan
):
    make_executor(plan, RecordingInvoker()).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    runs = _runs(session_factory)
    assert len(runs) == 4

    for run in runs:
        assert run.status == "completed"
        assert run.completeness == "COMPLETE"
        order = _ordered(session_factory, run.run_id)
        assert order.is_total
        assert _shape(order.events) == [
            ("run_started", WORKER, "OBSERVED", 1),
            ("model_output", AGENT, "CLAIMED", 1),
            ("context_assembled", AGENT, "CLAIMED", 2),
            ("tool_called", AGENT, "CLAIMED", 3),
            ("tool_completed", AGENT, "CLAIMED", 4),
            ("answer_generated", WORKER, "OBSERVED", 2),
            ("run_completed", WORKER, "OBSERVED", 3),
        ]
        assert {event.schema_version for event in order.events} == {"1.1"}
        assert order.events[-1].payload == {
            "stop_reason": "COMPLETED",
            "last_sequence": {WORKER: 3, AGENT: 4},
        }


def test_start_and_end_are_measured_and_agent_step_times_are_unknown(
    session_factory, plan
):
    make_executor(plan, RecordingInvoker(), StepClock()).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    for run in _runs(session_factory):
        started = _utc(run.started_at)
        completed = _utc(run.completed_at)
        events = _ordered(session_factory, run.run_id).events
        by_type = {event.event_type: event for event in events}
        answered = _utc(by_type["answer_generated"].occurred_at)

        assert _utc(by_type["run_started"].occurred_at) == started
        assert _utc(by_type["run_completed"].occurred_at) == completed
        assert started < answered < completed

        for event in events:
            if event.producer_id == AGENT:
                assert event.payload["time_basis"] == "UNKNOWN"
                assert _utc(event.occurred_at) == started
                assert _utc(event.occurred_at) != completed
            else:
                assert "time_basis" not in event.payload


def test_tool_fields_are_real_or_declared_unknown(session_factory, plan):
    answer = AgentAnswer(
        content="4",
        latency_ms=50,
        tool_calls=(
            AgentToolCall(name="search", result="ok", latency_ms=15),
            AgentToolCall(
                name="fetch", error="boom", success=False, error_code="E_HTTP"
            ),
            AgentToolCall(name="calc", success=True, latency_ms=3),
        ),
        context_resources=("doc-1", "doc-2"),
        context_contents=("text one",),
    )
    make_executor(plan, AnswerInvoker(answer)).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    run = _runs(session_factory)[0]
    events = _ordered(session_factory, run.run_id).events
    completed = [e.payload for e in events if e.event_type == "tool_completed"]

    assert [
        (p["tool_name"], p["success"], p["error_code"], p["latency_ms"])
        for p in completed
    ] == [
        ("search", None, None, 15),
        ("fetch", False, "E_HTTP", None),
        ("calc", True, None, 3),
    ]
    assert [sorted(p.get("unknown_fields", [])) for p in completed] == [
        ["error_code", "success"],
        ["latency_ms"],
        [],
    ]
    assert completed[1]["error_message"] == "boom"

    (context,) = [e.payload for e in events if e.event_type == "context_assembled"]
    assert context["resource_count"] == len(context["resources"]) == 2
    assert context["token_count"] is None
    assert context["unknown_fields"] == ["token_count"]
    assert [r["resource_type"] for r in context["resources"]] == [None, None]
    assert [r["unknown_fields"] for r in context["resources"]] == [
        ["resource_type"],
        ["resource_type"],
    ]
    assert run.completeness == "COMPLETE"


def test_every_worker_written_event_passes_the_ingestion_validator(
    session_factory, plan
):
    make_executor(plan, RecordingInvoker()).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )
    validator = EventValidator()

    for run in _runs(session_factory):
        for event in _events(session_factory, run.run_id):
            result = validator.validate(_envelope_bytes(event))
            assert isinstance(result, ValidationSuccess), (event.event_type, result)
            assert result.event.declares_producer


def test_the_lifecycle_leaves_every_metric_input_unchanged(session_factory, plan):
    invoker = RecordingInvoker()
    make_executor(plan, invoker).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )
    builder = EvaluationTargetBuilder()
    evaluators = default_evaluators()

    for run in _runs(session_factory):
        answer = invoker.invoke(
            agent_id="agent-1",
            agent_version_id=run.agent_version_id,
            agent_version="",
            question=_question(session_factory, run),
        )
        before = builder.build(run, _pre_lifecycle_events(run, answer))
        after = builder.build(run, _events(session_factory, run.run_id))

        assert after == before
        for evaluator in evaluators:
            assert evaluator.evaluate(after) == evaluator.evaluate(before)


def _question(session_factory, run: Run) -> str:
    with session_factory() as session:
        started = session.get(Event, f"{run.run_id}:started")
        return session.get(EvaluationCase, started.payload["evaluation_case_id"]).question


def _pre_lifecycle_events(run: Run, answer: AgentAnswer) -> list[Event]:
    payloads: list[tuple[str, dict]] = [
        (
            "model_output",
            {
                "model_id": answer.model_name,
                "model_version": answer.model_version,
                "provider": answer.model_provider,
                "input_tokens": answer.input_tokens,
                "output_tokens": answer.output_tokens,
                "latency_ms": answer.latency_ms,
            },
        ),
        (
            "context_assembled",
            {
                "context_id": f"context:{run.run_id}",
                "query_text": "What is 2 + 2?",
                "resources": [{"resource_id": r} for r in answer.context_resources],
                "citations": [{"source": s} for s in answer.citations],
            },
        ),
    ]
    for index, call in enumerate(answer.tool_calls, start=1):
        call_id = f"{run.run_id}:tool:{index}"
        payloads.append(
            (
                "tool_called",
                {
                    "call_id": call_id,
                    "tool_name": call.name,
                    "arguments": dict(call.arguments),
                },
            )
        )
        payloads.append(
            (
                "tool_completed",
                {
                    "call_id": call_id,
                    "tool_name": call.name,
                    "result": call.result,
                    "latency_ms": call.latency_ms,
                    "error_message": call.error,
                },
            )
        )
    payloads.append(
        ("answer_generated", {"content": answer.content, "latency_ms": answer.latency_ms})
    )
    return [
        Event(
            event_id=f"old-{index}",
            run_id=run.run_id,
            sequence_number=index,
            event_type=event_type,
            occurred_at=START,
            payload=payload,
        )
        for index, (event_type, payload) in enumerate(payloads, start=1)
    ]


def test_a_failed_call_leaves_a_failed_run_with_a_safe_error_type(
    session_factory, plan
):
    executor = make_executor(plan, RecordingInvoker(fail=True))

    with pytest.raises(RuntimeError):
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    assert _evaluation_statuses(session_factory) == ["failed"]
    assert _results(session_factory) == []

    (run,) = _runs(session_factory)
    assert run.status == "failed"
    assert run.error_type == "RuntimeError"
    assert run.error_message is None
    assert run.final_answer is None
    assert run.completed_at is not None
    assert run.completeness == "COMPLETE"

    events = _ordered(session_factory, run.run_id).events
    assert _shape(events) == [
        ("run_started", WORKER, "OBSERVED", 1),
        ("run_failed", WORKER, "OBSERVED", 2),
    ]
    assert events[-1].payload == {
        "stop_reason": "AGENT_ERROR",
        "error_type": "RuntimeError",
        "last_sequence": {WORKER: 2},
    }
    assert _utc(events[-1].occurred_at) == _utc(run.completed_at)
    assert "timed out" not in json.dumps([event.payload for event in events])


@pytest.mark.parametrize(
    "error, stop_reason",
    [
        (
            EvaluationExecutionError("timed out after 30s", stop_reason="TIMEOUT"),
            StopReason.TIMEOUT,
        ),
        (
            EvaluationExecutionError("HTTP 500 secret-detail", stop_reason="AGENT_ERROR"),
            StopReason.AGENT_ERROR,
        ),
        (
            EvaluationExecutionError("non-JSON body", stop_reason="INVALID_OUTPUT"),
            StopReason.INVALID_OUTPUT,
        ),
        (EvaluationExecutionError("no reason given"), StopReason.AGENT_ERROR),
        (TimeoutError("socket slow"), StopReason.TIMEOUT),
        (ValueError("bad value"), StopReason.AGENT_ERROR),
    ],
)
def test_each_failure_ends_the_run_with_its_stop_reason(
    session_factory, plan, error, stop_reason
):
    executor = make_executor(plan, RaisingInvoker(error))

    with pytest.raises(type(error)) as raised:
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    assert raised.value is error
    assert _evaluation_statuses(session_factory) == ["failed"]
    (run,) = _runs(session_factory)
    final = _ordered(session_factory, run.run_id).events[-1]
    assert final.event_type == "run_failed"
    assert final.payload["stop_reason"] == stop_reason.value
    assert final.payload["error_type"] == type(error).__name__
    assert str(error) not in json.dumps(final.payload)


def test_an_interrupted_call_is_closed_as_cancelled_and_still_propagates(
    session_factory, plan
):
    executor = make_executor(plan, RaisingInvoker(KeyboardInterrupt()))

    with pytest.raises(KeyboardInterrupt):
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    (run,) = _runs(session_factory)
    assert run.status == "failed"
    final = _ordered(session_factory, run.run_id).events[-1]
    assert final.payload["stop_reason"] == "CANCELLED"
    assert final.payload["error_type"] == "KeyboardInterrupt"


def test_an_agent_step_that_breaks_the_contract_is_invalid_output(
    session_factory, plan
):
    answer = AgentAnswer(content="4", latency_ms=5, model_name="")
    executor = make_executor(plan, AnswerInvoker(answer))

    with pytest.raises(EvaluationExecutionError) as raised:
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    assert raised.value.stop_reason is StopReason.INVALID_OUTPUT
    assert _evaluation_statuses(session_factory) == ["failed"]
    (run,) = _runs(session_factory)
    assert run.status == "failed"
    events = _ordered(session_factory, run.run_id).events
    assert _shape(events) == [
        ("run_started", WORKER, "OBSERVED", 1),
        ("run_failed", WORKER, "OBSERVED", 2),
    ]
    assert events[-1].payload["stop_reason"] == "INVALID_OUTPUT"
    assert events[-1].payload["error_type"] == "EvaluationExecutionError"


def test_a_worker_whose_run_was_taken_over_cannot_finish_it(session_factory, plan):
    _plan(session_factory, "persisted-plan")
    _job(
        session_factory,
        plan_id="persisted-plan",
        execution_id="exec-1",
        status="running",
        lease_owner="this-worker",
        lease_expires_at=BASE - timedelta(minutes=1),
    )

    class TakenOverInvoker(RecordingInvoker):
        def invoke(self, **kwargs):
            EvaluationWorker(
                session_factory=session_factory,
                service=JobService(session_factory),
                clock=lambda: BASE,
                owner="next-worker",
            ).claim()
            return super().invoke(**kwargs)

    with pytest.raises(EvaluationExecutionError) as raised:
        make_executor(plan, TakenOverInvoker()).execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    assert raised.value.stop_reason is None
    assert _evaluation_statuses(session_factory) == ["failed"]
    (run,) = _runs(session_factory)
    assert run.status == "failed"
    assert run.final_answer is None
    events = _ordered(session_factory, run.run_id).events
    assert _shape(events) == [
        ("run_started", WORKER, "OBSERVED", 1),
        ("run_failed", WORKER, "OBSERVED", 2),
    ]
    assert events[-1].payload == {"stop_reason": "WORKER_LOST"}
    assert run.completeness == "UNKNOWN"
