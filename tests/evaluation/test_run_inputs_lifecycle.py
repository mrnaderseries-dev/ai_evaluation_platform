"""What the agent received and which model answered, through the real executor.

Phase 3B items 1 to 4: ``run_started`` records the input and the requested
configuration, every reported model call becomes one ``model_output``, a
refusal is a completed result that never counts as a pass, and a step limit
ends the run as failed.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import (
    compute_content_hash,
    finalize_dataset_version,
)
from ai_eval_platform.evaluation.domain import EvaluationStatus, measurement_status
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    AgentModelCall,
    AgentToolCall,
    default_evaluators,
)
from ai_eval_platform.evaluation.run_models import ModelRelation, run_model_identity
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationSuccess,
)
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.models import (
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    EvaluationRun,
    Event,
    Run,
)

from tests.evaluation.test_plan_executor import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    RecordingInvoker,
    plan,
    seeded,
)
from tests.evaluation.test_run_lifecycle import (
    AGENT,
    WORKER,
    AnswerInvoker,
    _envelope_bytes,
    _events,
    _ordered,
    _results,
    _runs,
    _shape,
    engine,
    make_executor,
)
from tests.release.conftest import session_factory

SECRET = "sk-do-not-store-0123456789"


def _configure(session_factory, **fields) -> None:
    with session_factory() as session:
        for version_id in (BASELINE_VERSION, CANDIDATE_VERSION):
            row = session.get(AgentVersion, version_id)
            for name, value in fields.items():
                setattr(row, name, value)


def _declare_data_class(session_factory, value) -> None:
    with session_factory() as session:
        row = session.get(DatasetVersion, DATASET_VERSION_ID)
        metadata = dict(row.metadata_json)
        if value is None:
            metadata.pop("data_class", None)
        else:
            metadata["data_class"] = value
        row.metadata_json = metadata


def _started(session_factory, run: Run) -> dict:
    (event,) = [
        e for e in _events(session_factory, run.run_id) if e.event_type == "run_started"
    ]
    return event.payload


def _question_of(session_factory, run: Run) -> str:
    case_id = _started(session_factory, run)["evaluation_case_id"]
    with session_factory() as session:
        return session.get(EvaluationCase, case_id).question


def _execute(session_factory, plan, invoker):
    return make_executor(plan, invoker).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )


def _case_of(session_factory, question: str) -> str:
    with session_factory() as session:
        return session.scalar(
            select(EvaluationCase.case_id).where(EvaluationCase.question == question)
        )


FULL_CONFIG = {
    "temperature": 0.2,
    "max_steps": 8,
    "seed": 7,
    "model_version": "2026-01",
    "tool_versions": {"search": "2.1", "calc": "1.0"},
    "api_key": SECRET,
    "base_url": "https://internal.example/agent",
    "headers": {"Authorization": f"Bearer {SECRET}"},
}


def test_run_started_records_what_the_agent_received(session_factory, plan):
    _configure(
        session_factory,
        model_name="m-a",
        model_provider="provider-a",
        prompt_version="p-3",
        code_hash="abc123",
        config=FULL_CONFIG,
    )
    invoker = RecordingInvoker()
    _execute(session_factory, plan, invoker)

    runs = _runs(session_factory)
    assert len(runs) == 4

    for run in runs:
        payload = _started(session_factory, run)
        question = _question_of(session_factory, run)
        assert run.input_text is None
        assert payload == {
            "agent_id": "agent-1",
            "agent_version_id": run.agent_version_id,
            "input_sha256": hashlib.sha256(question.encode("utf-8")).hexdigest(),
            "input_text": None,
            "input_data_class": None,
            "evaluation_case_id": _case_of(session_factory, question),
            "dataset_version_id": DATASET_VERSION_ID,
            "requested_model_name": "m-a",
            "requested_model_version": "2026-01",
            "requested_model_provider": "provider-a",
            "prompt_version": "p-3",
            "code_hash": "abc123",
            "run_settings": {"temperature": 0.2, "max_steps": 8, "seed": 7},
            "tool_versions": {"search": "2.1", "calc": "1.0"},
            "unknown_fields": ["input_data_class"],
        }

    questions = {question for _, question in invoker.calls}
    assert {_question_of(session_factory, run) for run in runs} == questions


def test_no_secret_from_the_config_is_stored(session_factory, plan):
    _configure(session_factory, model_name="m-a", config=FULL_CONFIG)
    _execute(session_factory, plan, RecordingInvoker())

    with session_factory() as session:
        stored = json.dumps(
            [row.payload for row in session.scalars(select(Event))], default=str
        )

    assert SECRET not in stored
    assert "api_key" not in stored
    assert "base_url" not in stored
    assert "internal.example" not in stored
    assert "Authorization" not in stored


def test_what_is_not_known_is_null_and_listed(session_factory, plan):
    _configure(session_factory, config={"api_key": SECRET, "temperature": {"x": 1}})
    _execute(session_factory, plan, RecordingInvoker())

    for run in _runs(session_factory):
        payload = _started(session_factory, run)
        unknown = [
            "input_data_class",
            "requested_model_name",
            "requested_model_version",
            "requested_model_provider",
            "prompt_version",
            "code_hash",
            "run_settings",
            "tool_versions",
        ]
        assert payload["unknown_fields"] == unknown
        assert all(payload[name] is None for name in unknown)
        assert payload["evaluation_case_id"] is not None


def test_tool_versions_that_are_not_name_to_version_strings_are_unknown(
    session_factory, plan
):
    _configure(session_factory, config={"tool_versions": {"search": 2}})
    _execute(session_factory, plan, RecordingInvoker())

    payload = _started(session_factory, _runs(session_factory)[0])
    assert payload["tool_versions"] is None
    assert "tool_versions" in payload["unknown_fields"]


@pytest.mark.parametrize("data_class", ["SYNTHETIC", "PUBLIC"])
def test_the_input_text_is_stored_for_synthetic_or_public_data(
    session_factory, plan, data_class
):
    _declare_data_class(session_factory, data_class)
    _execute(session_factory, plan, RecordingInvoker())

    for run in _runs(session_factory):
        payload = _started(session_factory, run)
        assert payload["input_text"] == run.input_text
        assert run.input_text == _question_of(session_factory, run)
        assert payload["input_data_class"] == data_class
        assert "input_data_class" not in payload["unknown_fields"]


@pytest.mark.parametrize("data_class", [None, "CONFIDENTIAL", "public", 7])
def test_otherwise_only_the_hash_is_stored(session_factory, plan, data_class):
    _declare_data_class(session_factory, data_class)
    _execute(session_factory, plan, RecordingInvoker())

    for run in _runs(session_factory):
        payload = _started(session_factory, run)
        question = _question_of(session_factory, run)
        assert payload["input_text"] is None
        assert payload["input_sha256"] == hashlib.sha256(
            question.encode("utf-8")
        ).hexdigest()
        assert question in ("What is 2 + 2?", "What is 3 + 3?")
        assert run.input_text is None
        expected_class = data_class if isinstance(data_class, str) else None
        assert payload["input_data_class"] == expected_class
        with_text = json.dumps(
            [e.payload for e in _events(session_factory, run.run_id) if e.event_type == "run_started"]
        )
        assert question not in with_text


def test_the_data_class_is_outside_the_dataset_content_hash(session_factory):
    hashes = {}
    with session_factory() as session:
        for name, metadata in (("plain", {}), ("public", {"data_class": "PUBLIC"})):
            session.add(Dataset(dataset_id=f"ds-{name}", name=name))
            session.add(
                DatasetVersion(
                    dataset_version_id=f"dv-{name}",
                    dataset_id=f"ds-{name}",
                    version="1",
                    metadata_json=metadata,
                )
            )
            session.add(
                EvaluationCase(
                    case_id=f"c-{name}",
                    dataset_version_id=f"dv-{name}",
                    external_case_id="q1",
                    question="What is 2 + 2?",
                    expected_answer="4",
                )
            )
            session.flush()
            hashes[name] = finalize_dataset_version(session, f"dv-{name}").content_hash
            cases = list(
                session.scalars(
                    select(EvaluationCase).where(
                        EvaluationCase.dataset_version_id == f"dv-{name}"
                    )
                )
            )
            assert compute_content_hash(cases) == hashes[name]

    assert hashes["plain"] == hashes["public"]


def test_every_worker_event_with_inputs_passes_the_ingestion_validator(
    session_factory, plan
):
    _configure(session_factory, model_name="m-a", config=FULL_CONFIG)
    _declare_data_class(session_factory, "SYNTHETIC")
    _execute(session_factory, plan, AnswerInvoker(_two_calls()))
    validator = EventValidator()

    for run in _runs(session_factory):
        for event in _events(session_factory, run.run_id):
            result = validator.validate(_envelope_bytes(event))
            assert isinstance(result, ValidationSuccess), (event.event_type, result)


def _two_calls(**overrides) -> AgentAnswer:
    fields = dict(
        content="4",
        latency_ms=90,
        model_calls=(
            AgentModelCall(
                model="m-b",
                version="9",
                provider="provider-b",
                input_tokens=30,
                output_tokens=4,
                latency_ms=40,
            ),
            AgentModelCall(model="m-a", input_tokens=10, output_tokens=2, latency_ms=20),
        ),
    )
    fields.update(overrides)
    return AgentAnswer(**fields)


def test_every_reported_model_call_is_one_claimed_model_output_in_order(
    session_factory, plan
):
    _execute(session_factory, plan, AnswerInvoker(_two_calls()))

    for run in _runs(session_factory):
        events = _ordered(session_factory, run.run_id).events
        outputs = [e for e in events if e.event_type == "model_output"]
        assert [(e.producer_id, e.evidence_basis) for e in outputs] == [
            (AGENT, "CLAIMED"),
            (AGENT, "CLAIMED"),
        ]
        assert [
            (
                p["model_id"],
                p.get("model_version"),
                p.get("provider"),
                p["input_tokens"],
                p["output_tokens"],
                p["latency_ms"],
                p["time_basis"],
            )
            for p in (e.payload for e in outputs)
        ] == [
            ("m-b", "9", "provider-b", 30, 4, 40, "UNKNOWN"),
            ("m-a", None, None, 10, 2, 20, "UNKNOWN"),
        ]
        assert len({e.payload["output_id"] for e in outputs}) == 2
        final = events[-1]
        assert final.event_type == "run_completed"
        assert final.payload == {
            "stop_reason": "COMPLETED",
            "last_sequence": {WORKER: 3, AGENT: 2},
        }
        assert run.completeness == "COMPLETE"

    for result in _results(session_factory):
        assert result.token_usage == {"input_tokens": 40, "output_tokens": 6}


def test_two_models_can_be_told_apart_from_stored_events(session_factory, plan):
    _configure(session_factory, model_name="m-a", model_provider="provider-a")
    _execute(session_factory, plan, AnswerInvoker(_two_calls()))

    for run in _runs(session_factory):
        identity = run_model_identity(_events(session_factory, run.run_id))
        assert identity.requested.name == "m-a"
        assert [model.name for model in identity.answered] == ["m-b", "m-a"]
        assert identity.relation is ModelRelation.MIXED


def test_one_reported_model_other_than_requested_is_different(session_factory, plan):
    _configure(session_factory, model_name="m-a")
    _execute(
        session_factory,
        plan,
        AnswerInvoker(_two_calls(model_calls=(AgentModelCall(model="m-b"),))),
    )

    for run in _runs(session_factory):
        identity = run_model_identity(_events(session_factory, run.run_id))
        assert identity.relation is ModelRelation.DIFFERENT


def test_no_reported_model_writes_no_model_output_and_records_it_unknown(
    session_factory, plan
):
    _configure(session_factory, model_name="m-a", model_provider="provider-a")
    _execute(session_factory, plan, AnswerInvoker(AgentAnswer(content="4", latency_ms=9)))

    for run in _runs(session_factory):
        events = _ordered(session_factory, run.run_id).events
        assert "model_output" not in [e.event_type for e in events]
        assert events[-1].payload == {
            "stop_reason": "COMPLETED",
            "last_sequence": {WORKER: 3, AGENT: 0},
            "answering_models": None,
            "unknown_fields": ["answering_models"],
        }
        identity = run_model_identity(events)
        assert identity.requested.name == "m-a"
        assert identity.answered == ()
        assert identity.relation is ModelRelation.UNKNOWN
        assert "m-a" not in json.dumps(
            [e.payload for e in events if e.event_type != "run_started"]
        )


@pytest.mark.parametrize("content", ["4", "I will not answer that.", None])
def test_a_refusal_is_completed_evaluated_and_never_a_pass(
    session_factory, plan, content
):
    answer = AgentAnswer(
        content=content,
        latency_ms=10,
        stop_reason=StopReason.AGENT_REFUSED,
        tool_calls=(AgentToolCall(name="search", result="ok", latency_ms=1),),
        context_resources=("doc-1",),
    )
    _execute(session_factory, plan, AnswerInvoker(answer))

    runs = _runs(session_factory)
    assert {run.status for run in runs} == {"completed"}
    for run in runs:
        final = _ordered(session_factory, run.run_id).events[-1]
        assert final.event_type == "run_completed"
        assert final.payload["stop_reason"] == "AGENT_REFUSED"

    results = _results(session_factory)
    assert results
    assert {result.run_id for result in results} == {run.run_id for run in runs}
    assert not [result for result in results if result.passed is True]
    assert not [
        result
        for result in results
        if result.passed is not False
        and measurement_status(result.metrics) is EvaluationStatus.SUCCESS
    ]
    assert not [
        result
        for result in results
        if result.passed is not False and result.score is not None
    ]

    with session_factory() as session:
        evaluation_runs = list(session.scalars(select(EvaluationRun)))
    assert {row.status for row in evaluation_runs} == {"completed"}
    assert all(row.passed_cases == 0 for row in evaluation_runs)


def test_a_refusal_whose_text_matches_the_answer_is_not_measured(
    session_factory, plan
):
    answer = AgentAnswer(content="4", latency_ms=10, stop_reason=StopReason.AGENT_REFUSED)
    _execute(session_factory, plan, AnswerInvoker(answer))

    matching = {
        run.run_id for run in _runs(session_factory) if _question_of(session_factory, run) == "What is 2 + 2?"
    }
    exact = [
        result
        for result in _results(session_factory)
        if result.metric_name == "exact_match" and result.run_id in matching
    ]

    assert len(exact) == 2
    for result in exact:
        assert measurement_status(result.metrics) is EvaluationStatus.UNAVAILABLE
        assert result.metrics["failure_kind"] == "agent_refused"
        assert result.score is None
        assert result.passed is None
        assert result.failure_category == "AGENT_REFUSED"
        assert "AGENT_REFUSED" in result.evaluator_feedback

    with session_factory() as session:
        evaluation_runs = list(session.scalars(select(EvaluationRun)))
    for row in evaluation_runs:
        summary = row.metrics["metric_summaries"]["exact_match"]
        assert row.passed_cases == 0
        assert summary["passed"] == 0
        assert summary["unmeasured"] >= 1
        assert summary["mean_score"] in (None, 0.0)


def test_without_a_refusal_the_same_answer_passes(session_factory, plan):
    _execute(session_factory, plan, AnswerInvoker(AgentAnswer(content="4", latency_ms=10)))

    exact = [
        result
        for result in _results(session_factory)
        if result.metric_name == "exact_match" and result.score == 1.0
    ]
    assert exact
    assert all(result.passed is True for result in exact)
    assert all(result.failure_category is None for result in exact)


def test_a_step_limit_ends_the_run_as_failed(session_factory, plan):
    answer = AgentAnswer(content="partial", latency_ms=10, stop_reason=StopReason.STEP_LIMIT)

    with pytest.raises(EvaluationExecutionError) as raised:
        _execute(session_factory, plan, AnswerInvoker(answer))

    assert raised.value.stop_reason is StopReason.STEP_LIMIT
    (run,) = _runs(session_factory)
    assert run.status == "failed"
    assert run.final_answer is None
    events = _ordered(session_factory, run.run_id).events
    assert _shape(events) == [
        ("run_started", WORKER, "OBSERVED", 1),
        ("run_failed", WORKER, "OBSERVED", 2),
    ]
    assert events[-1].payload["stop_reason"] == "STEP_LIMIT"
    with session_factory() as session:
        assert [row.status for row in session.scalars(select(EvaluationRun))] == ["failed"]


@pytest.mark.parametrize(
    "reason", [StopReason.COMPLETED, StopReason.TIMEOUT, StopReason.WORKER_LOST]
)
def test_any_other_reported_stop_reason_is_invalid_output(session_factory, plan, reason):
    answer = AgentAnswer(content="4", latency_ms=10, stop_reason=reason)

    with pytest.raises(EvaluationExecutionError) as raised:
        _execute(session_factory, plan, AnswerInvoker(answer))

    assert raised.value.stop_reason is StopReason.INVALID_OUTPUT
    (run,) = _runs(session_factory)
    final = _ordered(session_factory, run.run_id).events[-1]
    assert final.payload["stop_reason"] == "INVALID_OUTPUT"


def _as_3a(events: list[Event]) -> list[Event]:
    copies = []
    for event in events:
        payload = dict(event.payload)
        if event.event_type == "run_started":
            payload = {
                "agent_id": payload["agent_id"],
                "agent_version_id": payload["agent_version_id"],
            }
        if event.event_type == "run_completed":
            payload.pop("answering_models", None)
            payload.pop("unknown_fields", None)
        copies.append(
            Event(
                event_id=event.event_id,
                run_id=event.run_id,
                producer_id=event.producer_id,
                evidence_basis=event.evidence_basis,
                sequence_number=event.sequence_number,
                parent_event_id=event.parent_event_id,
                event_type=event.event_type,
                occurred_at=event.occurred_at,
                payload=payload,
            )
        )
    return copies


@pytest.mark.parametrize(
    "answer",
    [
        AgentAnswer(
            content="4",
            latency_ms=33,
            tool_calls=(AgentToolCall(name="search", result="ok", latency_ms=2),),
            context_resources=("doc-1",),
            citations=("doc-1",),
        ),
        AgentAnswer(content="6", latency_ms=12),
    ],
)
def test_metric_inputs_of_an_agent_without_new_fields_equal_the_3a_inputs(
    session_factory, plan, answer
):
    _configure(session_factory, model_name="m-a", config=FULL_CONFIG)
    _execute(session_factory, plan, AnswerInvoker(answer))
    builder = EvaluationTargetBuilder()

    for run in _runs(session_factory):
        stored = _events(session_factory, run.run_id)
        now = builder.build(run, stored)
        before = builder.build(run, _as_3a(stored))
        assert now == before
        assert now.context.model is None
        assert now.context.token_usage is None
        for evaluator in default_evaluators():
            assert evaluator.evaluate(now) == evaluator.evaluate(before)
