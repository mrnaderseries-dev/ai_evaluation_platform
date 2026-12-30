from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ai_eval_platform.evaluation.agent_stop import agent_stop
from tools.conformance.models import load_profile
from tools.conformance.report import evaluate_conformance

FIXTURES = Path(__file__).parent / "fixtures"
PROFILE = load_profile(FIXTURES / "v3_profile.json")


def _started_payload() -> dict[str, Any]:
    return {
        "input_sha256": "478a1716b3792a4add9a0eecf54514c210e22a87e9061c1b83ef32afbd480e6e",
        "input_data_class": "SYNTHETIC",
        "evaluation_case_id": "case-1",
        "dataset_version_id": "ds-1",
        "requested_model_name": "gpt-test-1",
        "requested_model_version": "2026-01",
        "requested_model_provider": "openai",
        "prompt_version": "p1",
        "code_hash": "code-hash-1",
        "run_settings": {},
        "tool_versions": {"search_docs": "1.0"},
    }


def _event(
    event_id: str,
    event_type: str,
    payload: dict[str, Any],
    *,
    sequence_number: int,
    producer_id: str = "agent:demo-agent",
    timestamp: str = "2026-12-25T10:00:00Z",
    parent_event_id: str | None = None,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event_id": event_id,
        "schema_version": "1.1",
        "system_id": "demo-agent",
        "system_version": "1.0.0",
        "run_id": "run-claimed",
        "event_type": event_type,
        "timestamp": timestamp,
        "sequence_number": sequence_number,
        "producer_id": producer_id,
        "evidence_basis": "OBSERVED",
        "payload": payload,
    }
    if parent_event_id is not None:
        event["parent_event_id"] = parent_event_id
    return event


def _step(
    event_id: str,
    event_type: str,
    payload: dict[str, Any],
    number: int,
) -> dict[str, Any]:
    return _event(
        event_id,
        event_type,
        payload,
        sequence_number=number,
        timestamp=f"2026-12-25T10:00:{number + 1:02d}Z",
        parent_event_id="s",
    )


def _with_end(
    steps: list[dict[str, Any]],
    *,
    end_event_type: str = "run_failed",
    stop_reason: str = "AGENT_ERROR",
    claimed_stop_code: Any = "__absent__",
) -> list[dict[str, Any]]:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
        ),
        *steps,
    ]
    last_sequence: dict[str, int] = {"worker": 1}
    if steps:
        last_sequence["agent:demo-agent"] = len(steps) - 1
    payload: dict[str, Any] = {
        "stop_reason": stop_reason,
        "last_sequence": last_sequence,
    }
    if claimed_stop_code != "__absent__":
        payload["claimed_stop_code"] = claimed_stop_code
    events.append(
        _event(
            "end",
            end_event_type,
            payload,
            sequence_number=1,
            producer_id="worker",
            timestamp="2026-12-25T10:00:59Z",
            parent_event_id="s",
        )
    )
    return events


def _evaluate(events: list[dict[str, Any]]) -> dict[str, Any]:
    return evaluate_conformance(
        [json.dumps(event, sort_keys=True) for event in events],
        PROFILE,
    )


def _run(report: dict[str, Any]) -> dict[str, Any]:
    return report["runs"][0]


def _entries(report: dict[str, Any]) -> dict[tuple[str, str], int]:
    return {
        (entry["kind"], entry["code"]): entry["count"]
        for entry in report["gaps"]["entries"]
    }


def _stored_like(events: list[dict[str, Any]]) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            event_id=event["event_id"],
            event_type=event["event_type"],
            payload=event["payload"],
            producer_id=event["producer_id"],
            sequence_number=event.get("sequence_number"),
            parent_event_id=event.get("parent_event_id"),
            occurred_at=datetime.fromisoformat(event["timestamp"]),
        )
        for event in events
    ]


def _model_called(number: int) -> dict[str, Any]:
    return _step(
        f"m{number}",
        "model_called",
        {"model_id": "gpt-test-1", "model_version": "2026-01", "provider": "openai"},
        number,
    )


def _model_output(number: int) -> dict[str, Any]:
    return _step(
        f"o{number}",
        "model_output",
        {
            "model_id": "gpt-test-1",
            "model_version": "2026-01",
            "provider": "openai",
            "output_id": f"out-{number}",
            "output_text": "answer",
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "latency_ms": 10,
            "finish_reason": "stop",
        },
        number,
    )


def _error(
    number: int,
    *,
    component: str = "model",
    error_type: str = "UNAVAILABLE",
) -> dict[str, Any]:
    return _step(
        f"e{number}",
        "error",
        {
            "error_id": f"error-{number}",
            "error_type": error_type,
            "message": "failed",
            "component": component,
        },
        number,
    )


def _tool_called(
    event_id: str,
    number: int,
    call_id: str,
    *,
    tool: str = "search_docs",
) -> dict[str, Any]:
    return _step(
        event_id,
        "tool_called",
        {
            "tool_id": tool,
            "tool_name": tool,
            "tool_version": "1.0",
            "call_id": call_id,
            "arguments": {},
        },
        number,
    )


def _tool_completed(
    event_id: str,
    number: int,
    call_id: str,
    *,
    success: bool,
    error_code: str | None = None,
    tool: str = "search_docs",
) -> dict[str, Any]:
    return _step(
        event_id,
        "tool_completed",
        {
            "tool_id": tool,
            "tool_name": tool,
            "tool_version": "1.0",
            "call_id": call_id,
            "success": success,
            "error_code": error_code,
            "latency_ms": 5,
        },
        number,
    )


@pytest.mark.parametrize(
    ("code", "steps", "supported"),
    [
        ("CONTEXT_LIMIT", [], None),
        ("INVALID_STEPS", [], None),
        ("MODEL_UNAVAILABLE", [_model_called(0), _error(1)], True),
        (
            "TOOL_UNAVAILABLE",
            [
                _tool_called("c1", 0, "call-1"),
                _tool_completed(
                    "d1", 1, "call-1", success=False, error_code="UNAVAILABLE"
                ),
            ],
            True,
        ),
    ],
)
def test_valid_claimed_stop_code_is_accepted(
    code: str,
    steps: list[dict[str, Any]],
    supported: bool | None,
) -> None:
    report = _evaluate(_with_end(steps, claimed_stop_code=code))
    run = _run(report)

    assert report["platform_validation"]["refused_line_count"] == 0
    assert run["lifecycle"]["issues"] == []
    assert run["lifecycle"]["stop_reason"] == "AGENT_ERROR"
    assert run["lifecycle"]["claimed_stop_code"] == code
    assert run["lifecycle"]["claimed_stop_supported"] is supported
    assert run["completeness"]["status"] == "COMPLETE"
    gaps = _entries(report)
    assert ("RUN_CONTRADICTORY", "INVALID_CLAIMED_STOP_CODE") not in gaps
    assert ("RUN_CONTRADICTORY", "CLAIMED_STOP_CODE_ON_RUN_COMPLETED") not in gaps
    assert (
        "RUN_CONTRADICTORY",
        "CLAIMED_STOP_CODE_WITH_OTHER_STOP_REASON",
    ) not in gaps
    expects_unexplained = not any(
        step["event_type"] == "error"
        or (
            step["event_type"] == "tool_completed"
            and step["payload"].get("success") is False
        )
        for step in steps
    )
    assert run["lifecycle"]["unexplained_failure"] is expects_unexplained
    assert (
        ("UNEXPLAINED_FAILURE", "UNEXPLAINED_FAILURE") in gaps
    ) is expects_unexplained


def test_unknown_claimed_stop_code_is_refused() -> None:
    report = _evaluate(
        _with_end([], claimed_stop_code="OUT_OF_COFFEE")
    )
    run = _run(report)

    assert report["platform_validation"]["refused_line_count"] == 1
    assert report["platform_validation"]["refused_lines"][0]["code"] == (
        "SCHEMA_VALIDATION_ERROR"
    )
    assert "INVALID_CLAIMED_STOP_CODE" in run["lifecycle"]["issues"]
    assert (
        _entries(report)[("RUN_CONTRADICTORY", "INVALID_CLAIMED_STOP_CODE")] == 1
    )
    assert report["verdict"] == "NOT_USABLE"


def test_claimed_stop_code_on_run_completed_is_refused() -> None:
    report = _evaluate(
        _with_end(
            [],
            end_event_type="run_completed",
            stop_reason="COMPLETED",
            claimed_stop_code="CONTEXT_LIMIT",
        )
    )
    run = _run(report)

    assert report["platform_validation"]["refused_line_count"] == 1
    assert "CLAIMED_STOP_CODE_ON_RUN_COMPLETED" in run["lifecycle"]["issues"]
    assert (
        _entries(report)[
            ("RUN_CONTRADICTORY", "CLAIMED_STOP_CODE_ON_RUN_COMPLETED")
        ]
        == 1
    )
    assert report["verdict"] == "NOT_USABLE"


def test_claimed_stop_code_with_another_stop_reason_is_refused() -> None:
    report = _evaluate(
        _with_end(
            [],
            stop_reason="STEP_LIMIT",
            claimed_stop_code="CONTEXT_LIMIT",
        )
    )
    run = _run(report)

    assert report["platform_validation"]["refused_line_count"] == 1
    assert "CLAIMED_STOP_CODE_WITH_OTHER_STOP_REASON" in run["lifecycle"]["issues"]
    assert (
        _entries(report)[
            ("RUN_CONTRADICTORY", "CLAIMED_STOP_CODE_WITH_OTHER_STOP_REASON")
        ]
        == 1
    )
    assert report["verdict"] == "NOT_USABLE"


SUPPORT_CASES = [
    (
        "model supported",
        "MODEL_UNAVAILABLE",
        [_model_called(0), _error(1)],
        True,
    ),
    (
        "model no error event",
        "MODEL_UNAVAILABLE",
        [_model_called(0)],
        False,
    ),
    (
        "model later output",
        "MODEL_UNAVAILABLE",
        [_model_called(0), _error(1), _model_output(2)],
        False,
    ),
    (
        "model error without a call",
        "MODEL_UNAVAILABLE",
        [_error(0)],
        False,
    ),
    (
        "tool supported",
        "TOOL_UNAVAILABLE",
        [
            _tool_called("c1", 0, "call-1"),
            _tool_completed("d1", 1, "call-1", success=False, error_code="UNAVAILABLE"),
        ],
        True,
    ),
    (
        "tool succeeds later",
        "TOOL_UNAVAILABLE",
        [
            _tool_called("c1", 0, "call-1"),
            _tool_completed("d1", 1, "call-1", success=False, error_code="UNAVAILABLE"),
            _tool_called("c2", 2, "call-2"),
            _tool_completed("d2", 3, "call-2", success=True),
        ],
        False,
    ),
    (
        "tool failure without a call",
        "TOOL_UNAVAILABLE",
        [
            _tool_completed("d1", 0, "call-1", success=False, error_code="UNAVAILABLE"),
        ],
        False,
    ),
]


@pytest.mark.parametrize(
    ("label", "code", "steps", "expected"),
    SUPPORT_CASES,
    ids=[case[0] for case in SUPPORT_CASES],
)
def test_checker_and_agent_stop_agree_on_support(
    label: str,
    code: str,
    steps: list[dict[str, Any]],
    expected: bool,
) -> None:
    events = _with_end(steps, claimed_stop_code=code)
    report = _evaluate(events)
    stop = agent_stop(_stored_like(events))

    assert stop is not None, label
    assert stop.code == code, label
    assert stop.supported is expected, label
    assert _run(report)["lifecycle"]["claimed_stop_supported"] is expected, label


@pytest.mark.parametrize(
    ("code", "steps", "unexplained"),
    [
        ("MODEL_UNAVAILABLE", [_model_called(0)], True),
        ("CONTEXT_LIMIT", [], True),
        ("MODEL_UNAVAILABLE", [_model_called(0), _error(1)], False),
    ],
    ids=["unsupported_model", "context_limit_no_events", "supported_model"],
)
def test_claim_without_evidence_stays_unexplained_failure(
    code: str,
    steps: list[dict[str, Any]],
    unexplained: bool,
) -> None:
    report = _evaluate(_with_end(steps, claimed_stop_code=code))
    run = _run(report)

    assert report["platform_validation"]["refused_line_count"] == 0
    assert run["lifecycle"]["issues"] == []
    assert run["lifecycle"]["claimed_stop_code"] == code
    assert run["lifecycle"]["unexplained_failure"] is unexplained
    gaps = _entries(report)
    if unexplained:
        assert _entries(report)[("UNEXPLAINED_FAILURE", "UNEXPLAINED_FAILURE")] == 1
    else:
        assert ("UNEXPLAINED_FAILURE", "UNEXPLAINED_FAILURE") not in gaps
    assert ("RUN_CONTRADICTORY", "INVALID_CLAIMED_STOP_CODE") not in gaps
