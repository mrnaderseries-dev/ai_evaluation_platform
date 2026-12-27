from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    AgentModelCall,
    AgentToolCall,
)
from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationSuccess,
)
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.completeness import assess_completeness
from ai_eval_platform.storage.models import (
    AgentVersion,
    DatasetVersion,
    EvaluationCase,
    Event,
)
from ai_eval_platform.storage.repositories import event_from_envelope
from tools.conformance.models import load_profile
from tools.conformance.report import evaluate_conformance

from tests.evaluation.test_plan_executor import (
    CANDIDATE_VERSION,
    BASELINE_VERSION,
    DATASET_ID,
    executor_for,
    plan,
    seeded,
)
from tests.release.conftest import engine, session_factory

PROFILE: dict[str, Any] = {
    "agent_id": "agent-1",
    "agent_version": "v1",
    "profile_version": "1.0.0",
    "adapter_version": "1.0.0",
    "visibility_level": "V2",
    "capabilities": {
        "tools": "YES",
        "retrieval": "YES",
        "planning": "NO",
        "memory": "NO",
        "multi_turn": "NO",
        "multi_agent": "NO",
    },
    "tools": [
        {
            "name": "search_docs",
            "purpose_group": "search",
            "effect": "READ",
            "trust_level": "high",
            "max_age_seconds": 3600,
        }
    ],
    "required_tools": [{"name": "search_docs", "condition": "always"}],
    "limits": {
        "max_steps": 20,
        "max_time_seconds": 60,
        "max_events": 100,
        "max_payload_bytes": 65536,
    },
    "registered_event_types": [],
    "fixed_settings": {},
}


class ScriptedAgentInvoker:
    def __init__(
        self,
        answers: dict[str, str] | None = None,
        *,
        stop_reason: StopReason | None = None,
        fail: bool = False,
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self.answers = answers or {
            "What is 2 + 2?": "4",
            "What is 3 + 3?": "6",
        }
        self.stop_reason = stop_reason
        self.fail = fail

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        self.calls.append((agent_version_id, question))
        if self.fail:
            raise RuntimeError("agent endpoint timed out")
        answer = self.answers.get(question, "unknown")
        return AgentAnswer(
            content=answer,
            latency_ms=120,
            stop_reason=self.stop_reason,
            model_calls=(
                AgentModelCall(
                    model="gpt-test-1",
                    version="2026-01",
                    provider="openai",
                    input_tokens=40,
                    output_tokens=12,
                    latency_ms=90,
                ),
            ),
            tool_calls=(
                AgentToolCall(
                    name="search_docs",
                    arguments={"q": question},
                    result="ok",
                    latency_ms=15,
                    success=True,
                    error_code=None,
                ),
            ),
        )


class EventsAgentInvoker:
    accepts_run_context = True

    def __init__(
        self,
        build,
        *,
        stop_reason: StopReason | None = None,
    ) -> None:
        self.build = build
        self.stop_reason = stop_reason

    def invoke(self, *, agent_id, agent_version_id, agent_version, question, run):
        stamp = datetime.now(timezone.utc).isoformat()
        return AgentAnswer(
            content="4",
            latency_ms=120,
            stop_reason=self.stop_reason,
            events=tuple(self.build(run, stamp)),
        )


def _step_event(
    run,
    suffix: str,
    event_type: str,
    sequence_number: int,
    timestamp: str,
    payload: dict[str, Any],
    **extra: Any,
) -> dict[str, Any]:
    return {
        "event_id": f"{run.run_id}-{suffix}",
        "event_type": event_type,
        "timestamp": timestamp,
        "sequence_number": sequence_number,
        "payload": payload,
        **extra,
    }


def _model_step(
    run,
    suffix: str,
    sequence_number: int,
    timestamp: str,
    **extra: Any,
) -> dict[str, Any]:
    event_id = f"{run.run_id}-{suffix}"
    return _step_event(
        run,
        suffix,
        "model_output",
        sequence_number,
        timestamp,
        {
            "model_id": "gpt-test-1",
            "model_version": "2026-01",
            "provider": "openai",
            "output_id": event_id,
            "input_tokens": 10,
            "output_tokens": 2,
            "latency_ms": 7,
            "output_text": "4",
        },
        **extra,
    )


def _called_step(
    run,
    suffix: str,
    sequence_number: int,
    timestamp: str,
    call_id: str,
    arguments: dict[str, Any],
    **extra: Any,
) -> dict[str, Any]:
    return _step_event(
        run,
        suffix,
        "tool_called",
        sequence_number,
        timestamp,
        {
            "call_id": call_id,
            "tool_id": "search_docs",
            "tool_name": "search_docs",
            "tool_version": "1.0",
            "arguments": arguments,
        },
        **extra,
    )


def _completed_step(
    run,
    suffix: str,
    sequence_number: int,
    timestamp: str,
    call_id: str,
    *,
    result: Any,
    success: bool,
    error_code: str | None = None,
    error_message: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "call_id": call_id,
        "tool_id": "search_docs",
        "tool_name": "search_docs",
        "tool_version": "1.0",
        "result": result,
        "success": success,
        "error_code": error_code,
        "latency_ms": 5,
    }
    if error_message is not None:
        payload["error_message"] = error_message
    return _step_event(
        run,
        suffix,
        "tool_completed",
        sequence_number,
        timestamp,
        payload,
        **extra,
    )


def _healthy_events(run, timestamp: str) -> list[dict[str, Any]]:
    model = _model_step(
        run, "model", 0, timestamp, parent_event_id=run.started_event_id
    )
    called = _called_step(
        run,
        "call",
        1,
        timestamp,
        "call-1",
        {"q": "4"},
        parent_event_id=model["event_id"],
        derived_from=[],
    )
    completed = _completed_step(
        run,
        "done",
        2,
        timestamp,
        "call-1",
        result="ok",
        success=True,
        parent_event_id=called["event_id"],
        derived_from=[called["event_id"]],
    )
    return [model, called, completed]


def _repeated_call_events(run, timestamp: str) -> list[dict[str, Any]]:
    model = _model_step(
        run, "model", 0, timestamp, parent_event_id=run.started_event_id
    )
    called_one = _called_step(
        run,
        "call-1",
        1,
        timestamp,
        "call-1",
        {"q": "same"},
        parent_event_id=model["event_id"],
    )
    completed_one = _completed_step(
        run,
        "done-1",
        2,
        timestamp,
        "call-1",
        result="same",
        success=True,
        parent_event_id=called_one["event_id"],
    )
    called_two = _called_step(
        run,
        "call-2",
        3,
        timestamp,
        "call-2",
        {"q": "same"},
        parent_event_id=model["event_id"],
    )
    completed_two = _completed_step(
        run,
        "done-2",
        4,
        timestamp,
        "call-2",
        result="same",
        success=True,
        parent_event_id=called_two["event_id"],
    )
    return [model, called_one, completed_one, called_two, completed_two]


def _failed_tool_events(run, timestamp: str) -> list[dict[str, Any]]:
    model = _model_step(
        run, "model", 0, timestamp, parent_event_id=run.started_event_id
    )
    called = _called_step(
        run,
        "call",
        1,
        timestamp,
        "call-failed",
        {"q": "4"},
        parent_event_id=model["event_id"],
    )
    completed = _completed_step(
        run,
        "done",
        2,
        timestamp,
        "call-failed",
        result=None,
        success=False,
        error_code="E_TOOL",
        error_message="tool failed",
        parent_event_id=called["event_id"],
    )
    return [model, called, completed]


def _refusal_events(run, timestamp: str) -> list[dict[str, Any]]:
    return [
        _model_step(
            run, "model", 0, timestamp, parent_event_id=run.started_event_id
        )
    ]


def _unregistered_events(run, timestamp: str) -> list[dict[str, Any]]:
    model = _model_step(
        run, "model", 0, timestamp, parent_event_id=run.started_event_id
    )
    custom = _step_event(
        run,
        "custom",
        "agent-1.custom_step",
        1,
        timestamp,
        {},
        parent_event_id=model["event_id"],
    )
    return [model, custom]


SCENARIOS = {
    "healthy": _healthy_events,
    "repeated_calls": _repeated_call_events,
    "failed_tool": _failed_tool_events,
    "refusal": _refusal_events,
    "unregistered_type": _unregistered_events,
}


def _configure_versions(session_factory) -> None:
    with session_factory() as session:
        for version_id in (BASELINE_VERSION, CANDIDATE_VERSION):
            row = session.get(AgentVersion, version_id)
            row.model_name = "gpt-test-1"
            row.model_provider = "openai"
            row.prompt_version = "p1"
            row.code_hash = "code-hash-1"
            row.config = {
                "temperature": 0.0,
                "tool_versions": {"search_docs": "1.0"},
            }


def _timestamp(value: Any) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _export_event(event: Event) -> str:
    envelope: dict[str, Any] = {
        "event_id": event.event_id,
        "schema_version": event.schema_version,
        "system_id": event.system_id,
        "system_version": event.system_version,
        "run_id": event.run_id,
        "event_type": event.event_type,
        "timestamp": _timestamp(event.occurred_at),
        "sequence_number": event.sequence_number,
        "producer_id": event.producer_id,
        "evidence_basis": event.evidence_basis,
        "payload": event.payload,
    }
    for field_name in (
        "parent_event_id",
        "derived_from",
        "correlation_id",
        "causation_id",
        "step_id",
        "trace_id",
        "session_id",
    ):
        value = getattr(event, field_name)
        if value is not None:
            envelope[field_name] = value
    return json.dumps(envelope, sort_keys=True, separators=(",", ":"))


def _all_events(session_factory) -> list[Event]:
    with session_factory() as session:
        return list(
            session.scalars(
                select(Event).order_by(
                    Event.run_id,
                    Event.producer_id,
                    Event.sequence_number,
                    Event.event_id,
                )
            )
        )


def _report_for(
    lines: list[str],
    tmp_path: Path,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(
        json.dumps(PROFILE if profile is None else profile), encoding="utf-8"
    )
    return evaluate_conformance(lines, load_profile(profile_path))


def _platform_statuses(lines: list[str]) -> dict[str, str | None]:
    validator = EventValidator()
    accepted: dict[str, Any] = {}
    for line_number, line in enumerate(lines, start=1):
        result = validator.validate(line)
        assert isinstance(result, ValidationSuccess), line_number
        accepted.setdefault(result.event.event_id, result.event)

    rows_by_run: dict[str, list[Any]] = {}
    next_sequence: dict[tuple[str, str | None], int] = {}
    for event in accepted.values():
        key = (event.run_id, getattr(event, "producer_id", None))
        previous = next_sequence.get(key, 0)
        sequence = event.sequence_number
        if sequence is None:
            sequence = previous + 1
        next_sequence[key] = max(previous, sequence)
        row = event_from_envelope(event, sequence_number=sequence)
        rows_by_run.setdefault(event.run_id, []).append(row)

    statuses: dict[str, str | None] = {}
    for run_id, rows in rows_by_run.items():
        assessment = assess_completeness(rows)
        statuses[run_id] = (
            assessment.value.value if assessment.value is not None else None
        )
    return statuses


def _assert_platform_agreement(lines: list[str], report: dict[str, Any]) -> None:
    checker_statuses = {
        run["run_id"]: run["completeness"]["status"] for run in report["runs"]
    }
    assert checker_statuses == _platform_statuses(lines)


def test_executor_persisted_events_export_to_a_platform_valid_conformance_report(
    session_factory,
    plan,
    seeded,
    tmp_path: Path,
) -> None:
    _configure_versions(session_factory)
    invoker = ScriptedAgentInvoker()
    evaluation_run_ids = executor_for(plan, invoker).execute(
        plan=plan,
        execution_id="exec-conformance",
        session_factory=session_factory,
    )
    assert len(evaluation_run_ids) == 2
    assert len(invoker.calls) == 4

    events = _all_events(session_factory)
    assert events
    assert any(event.event_type == "tool_completed" for event in events)
    assert any(event.event_type == "model_output" for event in events)
    case_run_ids = {event.run_id for event in events}
    assert len(case_run_ids) == 4

    lines = [_export_event(event) for event in events]
    report = _report_for(lines, tmp_path)
    _assert_platform_agreement(lines, report)

    assert report["summary"]["run_count"] == len(case_run_ids)
    assert report["summary"]["refused_line_count"] == 0
    assert report["summary"]["valid_event_count"] == len(lines)
    assert report["gaps"]["counts_by_kind"]["EVENT_REFUSED"] == 0
    assert report["identity"]["duplicate_conflict_count"] == 0
    assert report["gaps"]["counts_by_kind"]["RUN_CONTRADICTORY"] == 0
    assert report["gaps"]["counts_by_kind"]["RUN_INCOMPLETE"] == 0
    assert report["summary"]["completeness_counts"]["COMPLETE"] == len(case_run_ids)
    assert report["verdict"] != "NOT_USABLE"


def test_refused_agent_runs_agree_with_platform_completeness(
    session_factory,
    plan,
    seeded,
    tmp_path: Path,
) -> None:
    _configure_versions(session_factory)
    invoker = ScriptedAgentInvoker(stop_reason=StopReason.AGENT_REFUSED)
    executor_for(plan, invoker).execute(
        plan=plan,
        execution_id="exec-refused",
        session_factory=session_factory,
    )
    events = _all_events(session_factory)
    assert {
        event.payload["stop_reason"]
        for event in events
        if event.event_type == "run_completed"
    } == {"AGENT_REFUSED"}
    lines = [_export_event(event) for event in events]
    report = _report_for(lines, tmp_path)
    assert report["summary"]["run_count"] == 4
    _assert_platform_agreement(lines, report)
    assert report["summary"]["completeness_counts"]["COMPLETE"] == 4


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_agent_reported_event_lists_agree_with_platform_completeness(
    scenario: str,
    session_factory,
    plan,
    seeded,
    tmp_path: Path,
) -> None:
    _configure_versions(session_factory)
    invoker = EventsAgentInvoker(
        SCENARIOS[scenario],
        stop_reason=(
            StopReason.AGENT_REFUSED if scenario == "refusal" else None
        ),
    )
    executor_for(plan, invoker).execute(
        plan=plan,
        execution_id=f"exec-events-{scenario}",
        session_factory=session_factory,
    )
    events = _all_events(session_factory)
    assert events
    lines = [_export_event(event) for event in events]
    report = _report_for(lines, tmp_path)
    assert report["summary"]["run_count"] == 4
    assert report["summary"]["refused_line_count"] == 0
    _assert_platform_agreement(lines, report)
    for run in report["runs"]:
        assert run["completeness"]["status"] == "COMPLETE", scenario
        assert run["platform_completeness"] == {
            "value": "COMPLETE",
            "causes": [],
        }, scenario
        assert run["refused_event_count"] == 0, scenario

    if scenario == "healthy":
        exported = [json.loads(line) for line in lines]
        for run_id in sorted({item["run_id"] for item in exported}):
            in_run = [item for item in exported if item["run_id"] == run_id]
            model = next(item for item in in_run if item["event_type"] == "model_output")
            called = next(item for item in in_run if item["event_type"] == "tool_called")
            completed = next(
                item for item in in_run if item["event_type"] == "tool_completed"
            )
            assert "derived_from" not in model
            assert called["derived_from"] == []
            assert completed["derived_from"] == [called["event_id"]]
            assert called["parent_event_id"] == model["event_id"]
            assert completed["parent_event_id"] == called["event_id"]
    elif scenario == "repeated_calls":
        assert all(
            run["derived_measures"]["repeated_identical_calls"] == 1
            for run in report["runs"]
        )
    elif scenario == "failed_tool":
        assert all(
            run["derived_measures"]["tool_errors"] == 1 for run in report["runs"]
        )
    elif scenario == "refusal":
        assert {
            run["lifecycle"]["stop_reason"] for run in report["runs"]
        } == {"AGENT_REFUSED"}
    elif scenario == "unregistered_type":
        assert any(event.event_type == "agent-1.custom_step" for event in events)
        assert report["envelope"]["unregistered_event_types"] == [
            "agent-1.custom_step"
        ]


def test_agent_reported_run_above_1000_events_agrees_with_platform_completeness(
    session_factory,
    plan,
    seeded,
    tmp_path: Path,
) -> None:
    _configure_versions(session_factory)
    with session_factory() as session:
        session.add(
            DatasetVersion(
                dataset_version_id="ds-large",
                dataset_id=DATASET_ID,
                version="2",
                case_count=1,
            )
        )
        session.add(
            EvaluationCase(
                case_id="large-case-1",
                dataset_version_id="ds-large",
                external_case_id="large-q1",
                question="What is 2 + 2?",
                expected_answer="4",
            )
        )
        session.flush()
        finalize_dataset_version(session, "ds-large")

    large_plan = plan.model_copy(
        update={
            "selected_dataset_version_ids": ("ds-large",),
            "from_agent_version_id": plan.to_agent_version_id,
        }
    )
    invoker = EventsAgentInvoker(
        lambda run, timestamp: [
            _model_step(
                run,
                f"step-{index}",
                index,
                timestamp,
                parent_event_id=(
                    run.started_event_id if index == 0 else None
                ),
            )
            for index in range(1001)
        ]
    )
    executor_for(large_plan, invoker).execute(
        plan=large_plan,
        execution_id="exec-events-large",
        session_factory=session_factory,
    )
    events = _all_events(session_factory)
    assert len(events) == 1004
    lines = [_export_event(event) for event in events]
    high_profile = {
        **PROFILE,
        "limits": {**PROFILE["limits"], "max_events": 5000},
    }
    report = _report_for(lines, tmp_path, high_profile)
    assert report["summary"]["run_count"] == 1
    _assert_platform_agreement(lines, report)
    for run in report["runs"]:
        assert run["event_count"] == 1004
        assert run["completeness"]["status"] == "COMPLETE"
        assert run["platform_completeness"] == {
            "value": "COMPLETE",
            "causes": [],
        }
        assert run["refused_event_count"] == 0


def test_wrong_answers_agree_with_platform_completeness(
    session_factory,
    plan,
    seeded,
    tmp_path: Path,
) -> None:
    _configure_versions(session_factory)
    invoker = ScriptedAgentInvoker(
        answers={"What is 2 + 2?": "wrong", "What is 3 + 3?": "wrong"}
    )
    executor_for(plan, invoker).execute(
        plan=plan,
        execution_id="exec-wrong",
        session_factory=session_factory,
    )
    events = _all_events(session_factory)
    assert any(event.event_type == "answer_generated" for event in events)
    lines = [_export_event(event) for event in events]
    report = _report_for(lines, tmp_path)
    assert report["summary"]["run_count"] == 4
    _assert_platform_agreement(lines, report)


def test_step_limit_failure_agrees_with_platform_completeness(
    session_factory,
    plan,
    seeded,
    tmp_path: Path,
) -> None:
    _configure_versions(session_factory)
    invoker = ScriptedAgentInvoker(stop_reason=StopReason.STEP_LIMIT)
    with pytest.raises(EvaluationExecutionError):
        executor_for(plan, invoker).execute(
            plan=plan,
            execution_id="exec-step-limit",
            session_factory=session_factory,
        )
    events = _all_events(session_factory)
    assert {event.event_type for event in events} == {"run_started", "run_failed"}
    lines = [_export_event(event) for event in events]
    report = _report_for(lines, tmp_path)
    assert report["summary"]["run_count"] == 1
    _assert_platform_agreement(lines, report)
    assert report["runs"][0]["completeness"]["status"] == "COMPLETE"
