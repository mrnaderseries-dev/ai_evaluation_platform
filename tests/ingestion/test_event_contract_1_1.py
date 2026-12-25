"""Envelope and payload rules of event schema 1.1, and schema 1.0 kept as legacy.

Contract: ``docs/contracts/agent_event_contract_v1.md`` sections 2, 4 and 5.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationFailure,
    ValidationSuccess,
)


def _event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event_id": "evt-1",
        "schema_version": "1.1",
        "system_id": "gaia-agent",
        "system_version": "1.0.0",
        "run_id": "run-1",
        "event_type": "model_called",
        "timestamp": "2026-10-04T00:00:00+00:00",
        "producer_id": "agent:agent-1",
        "evidence_basis": "CLAIMED",
        "payload": {"model_id": "m"},
    }
    event.update(overrides)
    return event


def _without(event: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in event.items() if key not in keys}


def _validate(event: dict[str, Any]):
    return EventValidator().validate(json.dumps(event).encode("utf-8"))


def _accepted(event: dict[str, Any]):
    result = _validate(event)
    assert isinstance(result, ValidationSuccess), result
    return result.event


def _refused(event: dict[str, Any]) -> ValidationFailure:
    result = _validate(event)
    assert isinstance(result, ValidationFailure), result
    return result


def _tool_completed(**payload: Any) -> dict[str, Any]:
    body = {"tool_id": "search", "tool_name": "search", "call_id": "c-1"}
    body.update(payload)
    return _event(event_type="tool_completed", payload=body)


def _context(**payload: Any) -> dict[str, Any]:
    body = {"context_id": "ctx-1", "resource_count": 0}
    body.update(payload)
    return _event(event_type="context_assembled", payload=body)


def test_schema_1_1_carries_producer_basis_trace_and_session():
    event = _accepted(
        _event(trace_id="0af7651916cd43dd8448eb211c80319c", session_id="conv-7")
    )

    assert event.producer_id == "agent:agent-1"
    assert event.evidence_basis.value == "CLAIMED"
    assert event.trace_id == "0af7651916cd43dd8448eb211c80319c"
    assert event.session_id == "conv-7"


@pytest.mark.parametrize("missing", ["producer_id", "evidence_basis"])
def test_schema_1_1_requires_producer_and_evidence_basis(missing):
    failure = _refused(_without(_event(), missing))

    assert failure.code.value == "INVALID_ENVELOPE"
    assert missing in failure.message


def test_evidence_basis_is_observed_or_claimed_only():
    assert _accepted(_event(evidence_basis="OBSERVED")).evidence_basis.value == (
        "OBSERVED"
    )
    failure = _refused(_event(evidence_basis="GUESSED"))
    assert "evidence_basis" in failure.message


def test_the_legacy_producer_name_is_reserved_in_schema_1_1():
    failure = _refused(_event(producer_id="legacy"))

    assert "producer_id" in failure.message


def test_schema_1_0_without_producer_stays_accepted_as_legacy():
    event = _accepted(
        _without(_event(schema_version="1.0"), "producer_id", "evidence_basis")
    )

    assert event.producer_id is None
    assert event.evidence_basis is None


def test_schema_1_1_tool_completed_requires_success_error_code_and_latency():
    for missing in ("success", "error_code", "latency_ms"):
        payload = {"success": True, "error_code": None, "latency_ms": 12.0}
        del payload[missing]
        failure = _refused(_tool_completed(**payload))
        assert missing in failure.message, (missing, failure.message)

    _accepted(_tool_completed(success=True, error_code=None, latency_ms=12.0))


def test_schema_1_1_an_unknown_value_must_be_declared_unknown():
    _refused(_tool_completed(success=None, error_code=None, latency_ms=None))

    event = _accepted(
        _tool_completed(
            success=None,
            error_code=None,
            latency_ms=None,
            unknown_fields=["success", "error_code", "latency_ms"],
        )
    )
    assert event.payload.success is None
    assert set(event.payload.unknown_fields) == {
        "success",
        "error_code",
        "latency_ms",
    }


def test_schema_1_1_a_failed_tool_call_needs_an_error_code_or_says_it_is_unknown():
    _refused(_tool_completed(success=False, error_code=None, latency_ms=3.0))
    _accepted(_tool_completed(success=False, error_code="E_TIMEOUT", latency_ms=3.0))
    _accepted(
        _tool_completed(
            success=False,
            error_code=None,
            latency_ms=3.0,
            unknown_fields=["error_code"],
        )
    )


def test_schema_1_1_unknown_fields_may_not_hide_a_real_value():
    failure = _refused(
        _tool_completed(
            success=True,
            error_code=None,
            latency_ms=3.0,
            unknown_fields=["success"],
        )
    )

    assert "unknown_fields" in failure.message


def test_schema_1_0_tool_completed_still_requires_a_boolean_success():
    legacy = _without(_tool_completed(success=None), "producer_id", "evidence_basis")
    legacy["schema_version"] = "1.0"

    _refused(legacy)

    legacy["payload"]["success"] = True
    _accepted(legacy)


def test_schema_1_1_context_requires_token_count_and_a_true_resource_count():
    _refused(_context())
    _accepted(_context(token_count=None, unknown_fields=["token_count"]))
    _accepted(_context(token_count=40))

    resources = [
        {"resource_id": "doc-1", "resource_type": "document"},
        {"resource_id": "doc-2", "resource_type": "document"},
    ]
    failure = _refused(
        _context(resource_count=1, resources=resources, token_count=40)
    )
    assert "resource_count" in failure.message
    _accepted(_context(resource_count=2, resources=resources, token_count=40))


def test_schema_1_1_an_unknown_resource_type_is_declared_unknown():
    _refused(
        _context(
            resource_count=1,
            token_count=40,
            resources=[{"resource_id": "doc-1", "resource_type": None}],
        )
    )
    _accepted(
        _context(
            resource_count=1,
            token_count=40,
            resources=[
                {
                    "resource_id": "doc-1",
                    "resource_type": None,
                    "unknown_fields": ["resource_type"],
                }
            ],
        )
    )


def test_schema_1_0_context_resource_still_requires_a_resource_type():
    legacy = _without(
        _context(resource_count=1, resources=[{"resource_id": "doc-1"}]),
        "producer_id",
        "evidence_basis",
    )
    legacy["schema_version"] = "1.0"

    _refused(legacy)


def test_run_started_is_a_core_lifecycle_type():
    event = _accepted(
        _event(
            event_type="run_started",
            producer_id="worker",
            evidence_basis="OBSERVED",
            payload={"agent_id": "agent-1", "agent_version_id": "av-1"},
        )
    )

    assert event.event_type.value == "run_started"


def test_run_completed_carries_last_sequence_per_producer():
    event = _accepted(
        _event(
            event_type="run_completed",
            producer_id="worker",
            evidence_basis="OBSERVED",
            payload={
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 3, "agent:agent-1": 4},
            },
        )
    )

    assert event.payload.last_sequence == {"worker": 3, "agent:agent-1": 4}


@pytest.mark.parametrize(
    "event_type,stop_reason",
    [
        ("run_completed", "COMPLETED"),
        ("run_completed", "AGENT_REFUSED"),
        ("run_failed", "STEP_LIMIT"),
        ("run_failed", "TIMEOUT"),
        ("run_failed", "AGENT_ERROR"),
        ("run_failed", "INVALID_OUTPUT"),
        ("run_failed", "CANCELLED"),
        ("run_failed", "WORKER_LOST"),
    ],
)
def test_each_stop_reason_belongs_to_one_final_event(event_type, stop_reason):
    other = "run_failed" if event_type == "run_completed" else "run_completed"

    _accepted(
        _event(
            event_type=event_type,
            producer_id="worker",
            evidence_basis="OBSERVED",
            payload={"stop_reason": stop_reason},
        )
    )
    _refused(
        _event(
            event_type=other,
            producer_id="worker",
            evidence_basis="OBSERVED",
            payload={"stop_reason": stop_reason},
        )
    )


def test_stop_reason_is_a_closed_list():
    _refused(
        _event(
            event_type="run_failed",
            producer_id="worker",
            evidence_basis="OBSERVED",
            payload={"stop_reason": "OUT_OF_COFFEE"},
        )
    )


def test_run_failed_carries_a_safe_error_type_and_never_a_message():
    _accepted(
        _event(
            event_type="run_failed",
            producer_id="worker",
            evidence_basis="OBSERVED",
            payload={"stop_reason": "AGENT_ERROR", "error_type": "RuntimeError"},
        )
    )
    _refused(
        _event(
            event_type="run_failed",
            producer_id="worker",
            evidence_basis="OBSERVED",
            payload={
                "stop_reason": "AGENT_ERROR",
                "error_type": "RuntimeError",
                "message": "token=abc leaked",
            },
        )
    )
    _refused(
        _event(
            event_type="run_failed",
            producer_id="worker",
            evidence_basis="OBSERVED",
            payload={"stop_reason": "AGENT_ERROR", "error_type": "token=abc leaked"},
        )
    )


def test_lifecycle_events_need_schema_1_1():
    legacy = _without(
        _event(event_type="run_started", payload={}),
        "producer_id",
        "evidence_basis",
    )
    legacy["schema_version"] = "1.0"

    _refused(legacy)
