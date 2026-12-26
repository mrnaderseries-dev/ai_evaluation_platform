from __future__ import annotations

import json
from datetime import timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    AgentModelCall,
    AgentToolCall,
)
from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationSuccess,
)
from ai_eval_platform.storage.models import AgentVersion, Event
from tools.conformance.models import load_profile
from tools.conformance.report import evaluate_conformance

from tests.evaluation.test_plan_executor import (
    CANDIDATE_VERSION,
    BASELINE_VERSION,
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
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        self.calls.append((agent_version_id, question))
        answer = "4" if question == "What is 2 + 2?" else "6"
        return AgentAnswer(
            content=answer,
            latency_ms=120,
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

    with session_factory() as session:
        events = list(
            session.scalars(
                select(Event).order_by(
                    Event.run_id,
                    Event.producer_id,
                    Event.sequence_number,
                    Event.event_id,
                )
            )
        )
    assert events
    assert any(event.event_type == "tool_completed" for event in events)
    assert any(event.event_type == "model_output" for event in events)
    case_run_ids = {event.run_id for event in events}
    assert len(case_run_ids) == 4

    lines = [_export_event(event) for event in events]
    validator = EventValidator()
    for line_number, line in enumerate(lines, start=1):
        assert isinstance(validator.validate(line), ValidationSuccess), line_number

    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps(PROFILE), encoding="utf-8")
    report = evaluate_conformance(lines, load_profile(profile_path))

    assert report["summary"]["run_count"] == len(case_run_ids)
    assert report["summary"]["refused_line_count"] == 0
    assert report["summary"]["valid_event_count"] == len(lines)
    assert report["gaps"]["counts_by_kind"]["EVENT_REFUSED"] == 0
    assert report["identity"]["duplicate_conflict_count"] == 0
    assert report["gaps"]["counts_by_kind"]["RUN_CONTRADICTORY"] == 0
    assert report["gaps"]["counts_by_kind"]["RUN_INCOMPLETE"] == 0
    assert report["summary"]["completeness_counts"]["COMPLETE"] == len(case_run_ids)
    assert report["verdict"] != "NOT_USABLE"
