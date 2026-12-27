from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from tools.conformance import checks
from tools.conformance.models import load_profile
from tools.conformance.report import evaluate_conformance

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture_events(name: str) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _clean_events() -> list[dict[str, Any]]:
    events = _fixture_events("v3_clean.jsonl")
    _find(events, "e2")["event_type"] = "plan_created"
    _find(events, "e2")["payload"] = {
        "plan_id": "plan-1",
        "steps": [
            {"step_id": "search", "description": "Search the documents"},
            {"step_id": "answer", "description": "Write the answer"},
        ],
    }
    _find(events, "e3")["event_type"] = "memory_read"
    _find(events, "e3")["payload"] = {
        "memory_key": "user_pref",
        "age_seconds": 10,
        "source": "session",
        "found": True,
    }
    return events


def _find(events: list[dict[str, Any]], event_id: str) -> dict[str, Any]:
    return next(event for event in events if event["event_id"] == event_id)


def _lines(events: list[dict[str, Any]] | None = None) -> list[str]:
    if events is None:
        events = _clean_events()
    return [json.dumps(event) for event in events]


def _profile(**changes: Any) -> Any:
    return replace(load_profile(FIXTURES / "v3_profile.json"), **changes)


def _capabilities(**changes: str) -> dict[str, str]:
    values = dict(_profile().capabilities)
    values.update(changes)
    return values


def _evaluate(
    events: list[dict[str, Any]] | None = None,
    profile: Any | None = None,
) -> dict[str, Any]:
    return evaluate_conformance(_lines(events), profile or _profile())


def _entries(report: dict[str, Any]) -> dict[tuple[str, str], int]:
    return {
        (entry["kind"], entry["code"]): entry["count"]
        for entry in report["gaps"]["entries"]
    }


def _codes(report: dict[str, Any]) -> set[str]:
    return {entry["code"] for entry in report["gaps"]["entries"]}


def _run(report: dict[str, Any], index: int = 0) -> dict[str, Any]:
    return report["runs"][index]


def _signal(report: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in report["signals"] if item["signal"] == name)


def _started_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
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
    payload.update(overrides)
    return payload


def _without(mapping: dict[str, Any], key: str) -> dict[str, Any]:
    result = dict(mapping)
    result.pop(key, None)
    return result


def _event(
    event_id: str,
    event_type: str,
    payload: Any | None = None,
    *,
    sequence_number: int | None = 0,
    producer_id: str = "agent:demo-agent",
    timestamp: str = "2026-12-25T10:00:00Z",
    run_id: str = "run-test",
    parent_event_id: str | None = None,
    schema_version: str = "1.1",
    evidence_basis: str = "OBSERVED",
    **extra: Any,
) -> dict[str, Any]:
    event = {
        "event_id": event_id,
        "schema_version": schema_version,
        "system_id": "demo-agent",
        "system_version": "1.0.0",
        "run_id": run_id,
        "event_type": event_type,
        "timestamp": timestamp,
        "sequence_number": sequence_number,
        "producer_id": producer_id,
        "evidence_basis": evidence_basis,
        "payload": {} if payload is None else payload,
    }
    if parent_event_id is not None:
        event["parent_event_id"] = parent_event_id
    event.update(extra)
    return event


def _clean_without_tool_completion() -> list[dict[str, Any]]:
    events = [event for event in _clean_events() if event["event_id"] != "e5"]
    _find(events, "e6")["parent_event_id"] = "e4"
    return events


def _complete_custom_run(payload: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "c1",
            "demo-agent.cache_hit",
            {} if payload is None else payload,
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:02Z",
        ),
    ]


def _guarded_call(function: Any, max_lines: int = 200) -> Any:
    hits = 0
    code = checks._detect_parent_cycle.__code__

    def tracer(frame: Any, event: str, arg: Any) -> Any:
        nonlocal hits
        if event == "line" and frame.f_code is code:
            hits += 1
            if hits > max_lines:
                raise RuntimeError("parent cycle guard tripped")
        return tracer

    previous = sys.gettrace()
    sys.settrace(tracer)
    try:
        return function()
    finally:
        sys.settrace(previous)


def test_003_registered_namespaced_event_is_registered_custom() -> None:
    events = [_event("custom-1", "demo-agent.cache_hit", {})]
    report = _evaluate(events)
    assert report["envelope"]["unregistered_event_types"] == []
    assert "EVENT_UNREGISTERED" not in _codes(report)


def test_005_non_object_json_is_refused() -> None:
    report = evaluate_conformance(["[]"], _profile())
    assert _entries(report)[("EVENT_REFUSED", "NOT_A_JSON_OBJECT")] == 1


def test_010_invalid_required_string_field_is_refused() -> None:
    event = _event("e1", "run_started", {}, producer_id="worker")
    event["run_id"] = ""
    report = _evaluate([event])
    assert _entries(report)[("EVENT_REFUSED", "INVALID_ENVELOPE")] == 1


def test_011_invalid_schema_version_is_refused() -> None:
    event = _event("e1", "run_started", {}, producer_id="worker", schema_version="1")
    report = _evaluate([event])
    assert _entries(report)[("EVENT_REFUSED", "INVALID_ENVELOPE")] == 1


def test_014_non_object_payload_is_refused() -> None:
    event = _event("e1", "run_started", ["bad"], producer_id="worker")
    report = _evaluate([event])
    assert _entries(report)[("EVENT_REFUSED", "INVALID_ENVELOPE")] == 1


def test_015_invalid_sequence_number_is_refused() -> None:
    event = _event("e1", "run_started", {}, sequence_number=-1, producer_id="worker")
    report = _evaluate([event])
    assert _entries(report)[("EVENT_REFUSED", "INVALID_ENVELOPE")] == 1


def test_016_invalid_optional_field_is_refused() -> None:
    event = _event("e1", "run_started", {}, producer_id="worker", parent_event_id="")
    report = _evaluate([event])
    assert _entries(report)[("EVENT_REFUSED", "INVALID_ENVELOPE")] == 1


def _optional_field_conflict(code: str) -> None:
    payload = {"answer_id": "a1", "answer_type": "final"}
    events = [
        _event("same", "answer_generated", payload, sequence_number=0, **{code: "one"}),
        _event("same", "answer_generated", payload, sequence_number=0, **{code: "two"}),
        _event(
            "end",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"agent:demo-agent": 0}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert report["identity"]["duplicate_conflict_count"] == 1
    assert _entries(report)[("EVENT_REFUSED", "EVENT_ID_CONFLICT")] >= 1


def test_023_correlation_id_is_normalized_for_conflict_detection() -> None:
    _optional_field_conflict("correlation_id")


def test_024_causation_id_is_normalized_for_conflict_detection() -> None:
    _optional_field_conflict("causation_id")


def test_025_step_id_is_normalized_for_conflict_detection() -> None:
    _optional_field_conflict("step_id")


def test_026_trace_id_is_normalized_for_conflict_detection() -> None:
    _optional_field_conflict("trace_id")


def test_027_session_id_is_normalized_for_conflict_detection() -> None:
    _optional_field_conflict("session_id")


def test_031_non_object_last_sequence_is_contradictory() -> None:
    events = [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": []},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["completeness"]["status"] == "CONTRADICTORY"
    assert _entries(report)[("RUN_CONTRADICTORY", "INVALID_LAST_SEQUENCE")] == 1


def test_032_invalid_last_sequence_value_is_contradictory() -> None:
    events = [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": -1}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _entries(report)[("RUN_CONTRADICTORY", "INVALID_LAST_SEQUENCE")] == 1


def test_033_conflicting_last_sequence_across_end_events_is_reported() -> None:
    events = [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "c1",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"agent:demo-agent": 1}},
            sequence_number=1,
            producer_id="worker",
        ),
        _event(
            "c2",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"agent:demo-agent": 2}},
            sequence_number=2,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _entries(report)[("RUN_CONTRADICTORY", "CONFLICTING_LAST_SEQUENCE")] == 1


def test_034_unsequenced_event_is_counted() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=None,
            producer_id="worker",
        ),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["sequence"]["unsequenced_counts"] == {"worker": 1}


def test_035_unsequenced_counts_skip_producers_without_missing_sequences() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=None,
            producer_id="worker",
        ),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["sequence"]["unsequenced_counts"] == {"worker": 1}


def _sequence_exceeds_last_sequence_events() -> list[dict[str, Any]]:
    return [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "a",
            "agent_action",
            {},
            sequence_number=5,
            parent_event_id="s",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 3},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]


def test_039_sequence_above_declared_last_sequence_is_listed() -> None:
    report = _evaluate(_sequence_exceeds_last_sequence_events())
    assert _run(report)["sequence"]["exceeds_last_sequence"] == {
        "agent:demo-agent": [5]
    }
    assert ("RUN_CONTRADICTORY", "SEQUENCE_EXCEEDS_LAST_SEQUENCE") in _entries(report)


def test_040_nonempty_exceeds_list_marks_run_contradictory() -> None:
    report = _evaluate(_sequence_exceeds_last_sequence_events())
    assert _entries(report)[("RUN_CONTRADICTORY", "SEQUENCE_EXCEEDS_LAST_SEQUENCE")] == 1
    assert _run(report)["completeness"]["status"] == "CONTRADICTORY"


def test_041_declared_producer_with_no_events_starts_at_zero() -> None:
    events = [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 1, "ghost": 0}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["sequence"]["gaps"] == {"ghost": [0]}
    assert _run(report)["completeness"]["status"] == "INCOMPLETE"


def _internal_gap_events() -> list[dict[str, Any]]:
    return [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event("a1", "agent_action", {}, sequence_number=0),
        _event("a2", "agent_action", {}, sequence_number=2),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]


def test_045_internal_sequence_gap_detected_with_multiple_observed_sequences() -> None:
    report = _evaluate(_internal_gap_events())
    assert _run(report)["completeness"]["status"] == "INCOMPLETE"
    assert _run(report)["sequence"]["gaps"] == {"agent:demo-agent": [1]}


def test_046_missing_internal_sequence_is_collected() -> None:
    report = _evaluate(_internal_gap_events())
    assert _run(report)["sequence"]["gaps"] == {"agent:demo-agent": [1]}
    assert ("RUN_INCOMPLETE", "SEQUENCE_GAP") in _entries(report)


def test_047_internal_missing_sequence_marks_run_incomplete() -> None:
    report = _evaluate(_internal_gap_events())
    assert _run(report)["completeness"]["status"] == "INCOMPLETE"
    assert _entries(report)[("RUN_INCOMPLETE", "SEQUENCE_GAP")] == 1


def test_048_parent_cycle_is_detected_without_unbounded_loop() -> None:
    events = [
        _event(
            "a",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            parent_event_id="b",
        ),
        _event(
            "b",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
            parent_event_id="a",
        ),
    ]
    report = _guarded_call(lambda: _evaluate(events))
    assert "PARENT_CYCLE" in _run(report)["lifecycle"]["issues"]
    assert _entries(report)[("RUN_CONTRADICTORY", "PARENT_CYCLE")] == 1


def test_052_missing_run_started_is_reported() -> None:
    events = [
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
        )
    ]
    report = _evaluate(events)
    assert _run(report)["lifecycle"]["issues"] == ["MISSING_RUN_STARTED"]
    assert _entries(report)[("RUN_INCOMPLETE", "MISSING_RUN_STARTED")] == 1


def test_055_multiple_run_ends_are_reported() -> None:
    events = [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "c",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 2}},
            sequence_number=1,
            producer_id="worker",
        ),
        _event(
            "f",
            "run_failed",
            {"stop_reason": "TIMEOUT", "last_sequence": {"worker": 2}},
            sequence_number=2,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["lifecycle"]["issues"] == ["MULTIPLE_RUN_ENDS"]
    assert _entries(report)[("RUN_CONTRADICTORY", "MULTIPLE_RUN_ENDS")] == 2


def test_056_missing_stop_reason_is_reported() -> None:
    events = [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "e",
            "run_completed",
            {"last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["lifecycle"]["issues"] == ["MISSING_STOP_REASON"]
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:run_end.stop_reason")] == 1


def test_057_invalid_stop_reason_is_contradictory() -> None:
    events = [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "BOGUS", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["lifecycle"]["issues"] == ["INVALID_STOP_REASON"]
    assert _entries(report)[("RUN_CONTRADICTORY", "INVALID_STOP_REASON")] == 1


def test_058_stop_reason_incompatible_with_run_completed_is_contradictory() -> None:
    events = [
        _event("s", "run_started", {}, sequence_number=0, producer_id="worker"),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "TIMEOUT", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["lifecycle"]["issues"] == ["INVALID_STOP_REASON_FOR_END_TYPE"]
    assert (
        _entries(report)[("RUN_CONTRADICTORY", "INVALID_STOP_REASON_FOR_END_TYPE")]
        == 1
    )


def _event_before_start_events() -> list[dict[str, Any]]:
    return [
        _event(
            "early",
            "error",
            {"error_id": "er1", "error_type": "X", "message": "m"},
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=1,
            producer_id="worker",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 2}},
            sequence_number=2,
            producer_id="worker",
            timestamp="2026-12-25T10:00:02Z",
        ),
    ]


def test_060_start_ordering_check_requires_single_sequenced_start() -> None:
    report = _evaluate(_event_before_start_events())
    assert "LIFECYCLE_ORDER_CONTRADICTION" in _run(report)["lifecycle"]["issues"]
    assert ("RUN_CONTRADICTORY", "LIFECYCLE_ORDER_CONTRADICTION") in _entries(report)


def test_061_event_before_start_from_same_producer_contradicts_lifecycle() -> None:
    report = _evaluate(_event_before_start_events())
    assert _entries(report)[("RUN_CONTRADICTORY", "LIFECYCLE_ORDER_CONTRADICTION")] == 1
    assert _run(report)["completeness"]["status"] == "CONTRADICTORY"


def _event_after_end_events() -> list[dict[str, Any]]:
    return [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "e",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 2}},
            sequence_number=1,
            producer_id="worker",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "late",
            "error",
            {"error_id": "er1", "error_type": "X", "message": "m"},
            sequence_number=2,
            producer_id="worker",
            timestamp="2026-12-25T10:00:02Z",
        ),
    ]


def test_062_end_ordering_check_requires_single_sequenced_end() -> None:
    report = _evaluate(_event_after_end_events())
    assert "LIFECYCLE_ORDER_CONTRADICTION" in _run(report)["lifecycle"]["issues"]
    assert ("RUN_CONTRADICTORY", "LIFECYCLE_ORDER_CONTRADICTION") in _entries(report)


def test_063_event_after_end_from_same_producer_contradicts_lifecycle() -> None:
    report = _evaluate(_event_after_end_events())
    assert _entries(report)[("RUN_CONTRADICTORY", "LIFECYCLE_ORDER_CONTRADICTION")] == 1
    assert _run(report)["completeness"]["status"] == "CONTRADICTORY"


def _pairing_events(start_type: str, end_type: str, id_key: str, value: str) -> list[dict[str, Any]]:
    return [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event("a1", start_type, {id_key: value}, sequence_number=0, parent_event_id="s"),
        _event("a2", end_type, {id_key: value}, sequence_number=1, parent_event_id="a1"),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 1},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]


def test_067_retrieval_started_records_retrieval_id() -> None:
    report = _evaluate(
        _pairing_events("retrieval_started", "retrieval_completed", "retrieval_id", "r1")
    )
    assert "RETRIEVAL_COMPLETED_WITHOUT_START" not in _run(report)["lifecycle"]["issues"]
    assert _run(report)["completeness"]["status"] == "INCOMPLETE"
    assert _run(report)["refused_event_count"] == 2


def test_068_recovery_attempted_records_recovery_id() -> None:
    report = _evaluate(
        _pairing_events("recovery_attempted", "recovery_completed", "recovery_id", "rec1")
    )
    assert "RECOVERY_COMPLETED_WITHOUT_ATTEMPT" not in _run(report)["lifecycle"]["issues"]
    assert _run(report)["completeness"]["status"] == "INCOMPLETE"
    assert _run(report)["refused_event_count"] == 2


def test_069_human_review_requested_records_review_id() -> None:
    report = _evaluate(
        _pairing_events("human_review_requested", "human_review_completed", "review_id", "rev1")
    )
    assert (
        "HUMAN_REVIEW_COMPLETED_WITHOUT_REQUEST" not in _run(report)["lifecycle"]["issues"]
    )
    assert _run(report)["completeness"]["status"] == "INCOMPLETE"
    assert _run(report)["refused_event_count"] == 2


def test_070_duplicate_tool_completion_is_contradictory() -> None:
    call_payload = {
        "tool_id": "t1",
        "tool_name": "search_docs",
        "call_id": "c1",
        "arguments": {"q": "x"},
    }
    completion_payload = {
        "tool_id": "t1",
        "tool_name": "search_docs",
        "call_id": "c1",
        "success": True,
        "error_code": None,
        "latency_ms": 1,
        "result": "ok",
    }
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event("c", "tool_called", call_payload, sequence_number=0, parent_event_id="s"),
        _event("t1", "tool_completed", completion_payload, sequence_number=1, parent_event_id="c"),
        _event("t2", "tool_completed", completion_payload, sequence_number=2, parent_event_id="c"),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 2},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["lifecycle"]["issues"] == ["DUPLICATE_TOOL_COMPLETION"]
    assert _entries(report)[("RUN_CONTRADICTORY", "DUPLICATE_TOOL_COMPLETION")] == 2


def test_072_tool_completed_before_call_is_impossible_order() -> None:
    call_payload = {
        "tool_id": "t1",
        "tool_name": "search_docs",
        "call_id": "c1",
        "arguments": {"q": "x"},
    }
    completion_payload = {
        "tool_id": "t1",
        "tool_name": "search_docs",
        "call_id": "c1",
        "success": True,
        "error_code": None,
        "latency_ms": 1,
        "result": "ok",
    }
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "p",
            "plan_created",
            {"plan_id": "plan-1", "steps": []},
            sequence_number=0,
            parent_event_id="s",
        ),
        _event("t", "tool_completed", completion_payload, sequence_number=1, parent_event_id="p"),
        _event("c", "tool_called", call_payload, sequence_number=2, parent_event_id="p"),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 2},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert "IMPOSSIBLE_ORDER" in _run(report)["lifecycle"]["issues"]
    assert _entries(report)[("RUN_CONTRADICTORY", "IMPOSSIBLE_ORDER")] == 1


def test_073_retrieval_completed_without_start_is_reported() -> None:
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "r",
            "retrieval_completed",
            {"retrieval_id": "r1"},
            sequence_number=0,
            parent_event_id="s",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert "RETRIEVAL_COMPLETED_WITHOUT_START" in _run(report)["lifecycle"]["issues"]
    assert _entries(report)[("RUN_CONTRADICTORY", "RETRIEVAL_COMPLETED_WITHOUT_START")] == 1


def test_074_missing_or_unmatched_retrieval_id_is_reported() -> None:
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "r",
            "retrieval_completed",
            {"retrieval_id": "r1"},
            sequence_number=0,
            parent_event_id="s",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert _entries(report)[("RUN_CONTRADICTORY", "RETRIEVAL_COMPLETED_WITHOUT_START")] == 1


def test_075_recovery_completed_without_attempt_is_reported() -> None:
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "r",
            "recovery_completed",
            {"recovery_id": "rec1"},
            sequence_number=0,
            parent_event_id="s",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert "RECOVERY_COMPLETED_WITHOUT_ATTEMPT" in _run(report)["lifecycle"]["issues"]
    assert _entries(report)[("RUN_CONTRADICTORY", "RECOVERY_COMPLETED_WITHOUT_ATTEMPT")] == 1


def test_076_missing_or_unmatched_recovery_id_is_reported() -> None:
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "r",
            "recovery_completed",
            {"recovery_id": "rec1"},
            sequence_number=0,
            parent_event_id="s",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert (
        _entries(report)[("RUN_CONTRADICTORY", "RECOVERY_COMPLETED_WITHOUT_ATTEMPT")]
        == 1
    )


def test_077_human_review_completed_without_request_is_reported() -> None:
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "r",
            "human_review_completed",
            {"review_id": "rev1"},
            sequence_number=0,
            parent_event_id="s",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert "HUMAN_REVIEW_COMPLETED_WITHOUT_REQUEST" in _run(report)["lifecycle"]["issues"]
    assert (
        _entries(report)[("RUN_CONTRADICTORY", "HUMAN_REVIEW_COMPLETED_WITHOUT_REQUEST")]
        == 1
    )


def test_078_missing_or_unmatched_review_id_is_reported() -> None:
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "r",
            "human_review_completed",
            {"review_id": "rev1"},
            sequence_number=0,
            parent_event_id="s",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert (
        _entries(report)[("RUN_CONTRADICTORY", "HUMAN_REVIEW_COMPLETED_WITHOUT_REQUEST")]
        == 1
    )


def test_079_parent_cycle_marks_lifecycle_contradictory() -> None:
    events = [
        _event(
            "a",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            parent_event_id="b",
        ),
        _event(
            "b",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
            parent_event_id="a",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["lifecycle"]["issues"] == ["PARENT_CYCLE"]
    assert _entries(report)[("RUN_CONTRADICTORY", "PARENT_CYCLE")] == 1


def test_080_max_events_limit_marks_run_incomplete() -> None:
    base = _profile()
    limits = dict(base.limits)
    limits["max_events"] = 5
    report = _evaluate(_clean_events(), replace(base, limits=limits))
    assert "EVENT_LIMIT_EXCEEDED" in _run(report)["lifecycle"]["issues"]
    assert _entries(report)[("RUN_INCOMPLETE", "EVENT_LIMIT_EXCEEDED")] == 1


def test_084_max_payload_size_alias_is_used() -> None:
    profile = _profile(limits={"max_payload_size": 10, "max_events": 100})
    report = _evaluate(_clean_events(), profile)
    assert _run(report)["payload"]["payload_limit_exceeded"] is True
    assert ("RUN_INCOMPLETE", "PAYLOAD_LIMIT_EXCEEDED") in _entries(report)


def test_085_max_payload_bytes_limit_is_enforced() -> None:
    profile = _profile(limits={"max_payload_bytes": 10, "max_events": 100})
    report = _evaluate(_clean_events(), profile)
    assert _run(report)["payload"]["payload_limit_exceeded"] is True
    assert ("RUN_INCOMPLETE", "PAYLOAD_LIMIT_EXCEEDED") in _entries(report)


def test_089_invalid_tool_error_code_is_missing_field() -> None:
    events = _clean_events()
    _find(events, "e5")["payload"]["error_code"] = ""
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:tool_completed.error_code")] == 1
    assert "FIELD_MISSING:tool_completed.error_code" in _run(report)["payload"]["missing_section5_fields"]


def test_095_legacy_model_name_does_not_substitute_for_model_id() -> None:
    events = _clean_events()
    payload = _find(events, "e8")["payload"]
    payload.pop("model_id", None)
    payload["model_name"] = "gpt-test-1"
    report = _evaluate(events)
    assert _run(report)["payload"]["answering_model_named"] is False
    assert "FIELD_MISSING:model_output.model_id" in _codes(report)


def test_100_plan_created_payload_fields_are_checked() -> None:
    events = _clean_events()
    _find(events, "e2")["payload"] = {"steps": []}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:plan_created.plan_id")] == 1


def test_101_plan_created_plan_id_must_be_non_empty() -> None:
    events = _clean_events()
    _find(events, "e2")["payload"] = {"steps": []}
    report = _evaluate(events)
    assert "FIELD_MISSING:plan_created.plan_id" in _run(report)["payload"]["missing_section5_fields"]


def test_102_plan_created_steps_must_be_list() -> None:
    events = _clean_events()
    _find(events, "e2")["payload"] = {"plan_id": "plan-1", "steps": "bad"}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:plan_created.steps")] == 1


def test_103_plan_changed_payload_fields_are_checked() -> None:
    events = _clean_events()
    event = _find(events, "e2")
    event["event_type"] = "plan_changed"
    event["payload"] = {}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:plan_changed.plan_id")] == 1


def test_104_plan_changed_plan_id_must_be_non_empty() -> None:
    events = _clean_events()
    event = _find(events, "e2")
    event["event_type"] = "plan_changed"
    event["payload"] = {"reason": "why", "steps_added": ["x"]}
    report = _evaluate(events)
    assert _run(report)["payload"]["missing_section5_fields"] == [
        "FIELD_MISSING:plan_changed.added_steps",
        "FIELD_MISSING:plan_changed.plan_id",
        "FIELD_MISSING:plan_changed.removed_step_ids",
        "FIELD_MISSING:plan_changed.reordered_step_ids",
    ]


def test_105_plan_changed_requires_step_changes() -> None:
    events = _clean_events()
    event = _find(events, "e2")
    event["event_type"] = "plan_changed"
    event["payload"] = {"plan_id": "plan-1", "reason": "why"}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:plan_changed.added_steps")] == 1
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:plan_changed.removed_step_ids")] == 1
    assert (
        _entries(report)[("FIELD_MISSING", "FIELD_MISSING:plan_changed.reordered_step_ids")]
        == 1
    )


def test_106_plan_changed_requires_known_reason() -> None:
    events = _clean_events()
    event = _find(events, "e2")
    event["event_type"] = "plan_changed"
    event["payload"] = {"plan_id": "plan-1", "steps_added": ["x"]}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:plan_changed.reason")] == 1


def test_107_memory_read_payload_fields_are_checked() -> None:
    events = _clean_events()
    _find(events, "e3")["payload"] = {}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:memory_read.memory_key")] == 1


def test_109_memory_read_key_must_be_non_empty() -> None:
    events = _clean_events()
    _find(events, "e3")["payload"] = {
        "age_seconds": 10,
        "source": "session",
        "found": True,
    }
    report = _evaluate(events)
    assert _run(report)["payload"]["missing_section5_fields"] == [
        "FIELD_MISSING:memory_read.memory_key"
    ]


def test_110_memory_read_requires_age() -> None:
    events = _clean_events()
    _find(events, "e3")["payload"] = {
        "memory_key": "k",
        "source": "session",
        "found": True,
    }
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:memory_read.age_seconds")] == 1


def test_111_memory_read_requires_known_source() -> None:
    events = _clean_events()
    _find(events, "e3")["payload"] = {
        "memory_key": "k",
        "age_seconds": 1,
        "found": True,
    }
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:memory_read.source")] == 1


def test_112_memory_read_requires_boolean_found() -> None:
    events = _clean_events()
    _find(events, "e3")["payload"] = {
        "memory_key": "k",
        "age_seconds": 1,
        "source": "session",
    }
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:memory_read.found")] == 1


def test_113_memory_written_payload_fields_are_checked() -> None:
    events = _clean_events()
    event = _find(events, "e3")
    event["event_type"] = "memory_written"
    event["payload"] = {}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:memory_written.memory_key")] == 1


def test_114_memory_written_prefers_memory_key_over_key() -> None:
    events = _clean_events()
    event = _find(events, "e3")
    event["event_type"] = "memory_written"
    event["payload"] = {"memory_key": "k", "source": "session", "replaced": True}
    report = _evaluate(events)
    assert "FIELD_MISSING:memory_written.memory_key" not in _codes(report)
    assert _run(report)["payload"]["missing_section5_fields"] == []


def test_115_memory_written_key_must_be_non_empty() -> None:
    events = _clean_events()
    event = _find(events, "e3")
    event["event_type"] = "memory_written"
    event["payload"] = {"source": "session", "replaced": True}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:memory_written.memory_key")] == 1


def test_116_memory_written_requires_known_source() -> None:
    events = _clean_events()
    event = _find(events, "e3")
    event["event_type"] = "memory_written"
    event["payload"] = {"memory_key": "k", "replaced": True}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:memory_written.source")] == 1


def test_117_memory_written_requires_boolean_replaced() -> None:
    events = _clean_events()
    event = _find(events, "e3")
    event["event_type"] = "memory_written"
    event["payload"] = {"memory_key": "k", "source": "session"}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:memory_written.replaced")] == 1


def test_118_run_started_payload_fields_are_checked() -> None:
    events = _clean_events()
    _find(events, "e1")["payload"] = {}
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:run_started.input_sha256")] == 1


def test_119_run_started_input_sha256_is_required_and_legacy_input_is_not_used() -> None:
    events = _clean_events()
    payload = _without(_started_payload(), "input_sha256")
    payload["input"] = "p"
    _find(events, "e1")["payload"] = payload
    report = _evaluate(events)
    assert "FIELD_MISSING:run_started.input_sha256" in _run(report)["payload"]["missing_section41_fields"]


def test_120_run_started_requested_model_name_does_not_fall_back_to_model_id() -> None:
    events = _clean_events()
    payload = _without(_started_payload(), "requested_model_name")
    payload["model_id"] = "gpt-test-1"
    _find(events, "e1")["payload"] = payload
    report = _evaluate(events)
    assert "FIELD_MISSING:run_started.requested_model_name" in _codes(report)


def test_121_run_started_requested_model_name_does_not_fall_back_to_model_name() -> None:
    events = _clean_events()
    payload = _without(_started_payload(), "requested_model_name")
    payload["model_name"] = "gpt-test-1"
    _find(events, "e1")["payload"] = payload
    report = _evaluate(events)
    assert "FIELD_MISSING:run_started.requested_model_name" in _codes(report)


def test_122_run_started_requested_model_name_must_be_known() -> None:
    events = _clean_events()
    _find(events, "e1")["payload"] = _started_payload(
        requested_model_name="UNKNOWN"
    )
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:run_started.requested_model_name")] == 1


def test_123_run_started_prompt_version_does_not_fall_back_to_prompt_hash() -> None:
    events = _clean_events()
    payload = _without(_started_payload(), "prompt_version")
    payload["prompt_hash"] = "p1"
    _find(events, "e1")["payload"] = payload
    report = _evaluate(events)
    assert "FIELD_MISSING:run_started.prompt_version" in _codes(report)


def test_124_run_started_prompt_version_must_be_known() -> None:
    events = _clean_events()
    _find(events, "e1")["payload"] = _started_payload(prompt_version="UNKNOWN")
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:run_started.prompt_version")] == 1


def test_125_run_started_run_settings_must_be_object() -> None:
    events = _clean_events()
    payload = _without(_started_payload(), "run_settings")
    payload["settings"] = {}
    _find(events, "e1")["payload"] = payload
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:run_started.run_settings")] == 1


def test_126_run_started_tool_versions_must_be_object() -> None:
    events = _clean_events()
    _find(events, "e1")["payload"] = _without(_started_payload(), "tool_versions")
    report = _evaluate(events)
    assert _entries(report)[("FIELD_MISSING", "FIELD_MISSING:run_started.tool_versions")] == 1


def test_127_run_started_input_text_is_optional() -> None:
    events = _clean_events()
    payload = _started_payload()
    payload["input_text"] = None
    _find(events, "e1")["payload"] = payload
    report = _evaluate(events)
    assert "FIELD_MISSING:run_started.input_text" not in _codes(report)
    assert _run(report)["payload"]["missing_section41_fields"] == []


def test_128_run_started_memory_snapshot_is_not_required_by_platform() -> None:
    events = _clean_events()
    _find(events, "e1")["payload"] = _without(_started_payload(), "memory_snapshot")
    report = _evaluate(
        events,
        _profile(capabilities=_capabilities(planning="YES", memory="YES")),
    )
    assert "FIELD_MISSING:run_started.memory_snapshot" not in _codes(report)
    assert _run(report)["payload"]["missing_section41_fields"] == []


def test_200_declared_unknown_run_started_field_is_gap_not_error() -> None:
    events = _clean_events()
    payload = _without(_started_payload(), "requested_model_version")
    payload["unknown_fields"] = ["requested_model_version"]
    _find(events, "e1")["payload"] = payload
    report = _evaluate(events)
    assert _entries(report)[
        ("FIELD_MISSING", "FIELD_MISSING:run_started.requested_model_version")
    ] == 1
    assert report["summary"]["error_count"] == 0
    assert report["verdict"] == "USABLE_WITH_GAPS"


def test_129_derived_tool_calls_count_observed_tool_called_events() -> None:
    report = _evaluate(_clean_events())
    assert _run(report)["derived_measures"]["tool_calls"] == 1


def test_130_derived_tool_errors_use_tool_completed_events() -> None:
    events = _clean_events()
    _find(events, "e5")["payload"]["success"] = False
    _find(events, "e5")["payload"]["error_code"] = "E1"
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["tool_errors"] == 1


def test_131_derived_distinct_tools_uses_non_empty_tool_name() -> None:
    report = _evaluate(_clean_events())
    assert _run(report)["derived_measures"]["distinct_tools"] == 1


def test_132_repeated_identical_tool_calls_are_counted() -> None:
    events = [
        _event(
            "start",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
        ),
        _event(
            "call-1",
            "tool_called",
            {"tool_name": "search_docs", "arguments": {"query": "x"}},
            sequence_number=0,
            timestamp="2026-12-25T10:00:01Z",
            parent_event_id="start",
        ),
        _event(
            "call-2",
            "tool_called",
            {"tool_name": "search_docs", "arguments": {"query": "x"}},
            sequence_number=1,
            timestamp="2026-12-25T10:00:02Z",
            parent_event_id="start",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["repeated_identical_calls"] == 1


def test_133_derived_tool_errors_count_failed_completions() -> None:
    events = _clean_events()
    _find(events, "e5")["payload"]["success"] = False
    _find(events, "e5")["payload"]["error_code"] = "E1"
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["tool_errors"] == 1


def test_134_derived_model_calls_count_model_output_events() -> None:
    report = _evaluate(_clean_events())
    assert _run(report)["derived_measures"]["model_calls"] == 1


def test_135_derived_tokens_prefers_total_tokens() -> None:
    events = _clean_events()
    _find(events, "e8")["payload"]["total_tokens"] = 20
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["tokens"] == 20


def test_136_derived_tokens_adds_input_tokens_when_total_missing() -> None:
    events = _clean_events()
    payload = _find(events, "e8")["payload"]
    payload.pop("total_tokens", None)
    payload["input_tokens"] = 7
    payload.pop("output_tokens", None)
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["tokens"] == 7


def test_137_derived_tokens_adds_output_tokens_when_total_missing() -> None:
    events = _clean_events()
    payload = _find(events, "e8")["payload"]
    payload.pop("total_tokens", None)
    payload.pop("input_tokens", None)
    payload["output_tokens"] = 9
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["tokens"] == 9


def test_138_derived_context_resources_sum_resource_counts() -> None:
    report = _evaluate(_clean_events())
    assert _run(report)["derived_measures"]["context_resources"] == 1


def test_139_reported_totals_only_checked_on_final_events() -> None:
    events = _clean_events()
    _find(events, "e10")["payload"]["reported_totals"] = {"tool_calls": 99}
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["totals_mismatches"] == ["tool_calls"]


def test_140_reported_totals_must_be_object_to_report_mismatches() -> None:
    events = _clean_events()
    _find(events, "e10")["payload"]["reported_totals"] = {"tool_calls": 99}
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["totals_mismatches"] == ["tool_calls"]


def test_141_reported_total_mismatch_requires_known_derived_key() -> None:
    events = _clean_events()
    _find(events, "e10")["payload"]["reported_totals"] = {
        "tool_calls": 99,
        "bogus": 123,
    }
    report = _evaluate(events)
    assert _run(report)["derived_measures"]["totals_mismatches"] == ["tool_calls"]


def test_142_no_answer_observed_visibility_is_none() -> None:
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "f",
            "run_failed",
            {"stop_reason": "TIMEOUT", "last_sequence": {"worker": 1}},
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "NONE"
    assert _run(report)["visibility"]["reasons"] == [
        "no final answer or completed run observed"
    ]


def test_143_tool_called_events_contribute_to_visibility() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "t",
            "tool_called",
            {
                "tool_id": "t1",
                "tool_name": "search_docs",
                "call_id": "c1",
                "arguments": {"q": "x"},
            },
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "a",
            "answer_generated",
            {"answer_id": "a1", "answer_type": "final", "content": "ans"},
            sequence_number=1,
            parent_event_id="t",
            timestamp="2026-12-25T10:00:02Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 1},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:03Z",
        ),
    ]
    report = _evaluate(
        events,
        _profile(capabilities=_capabilities(planning="YES", memory="YES")),
    )
    assert _run(report)["visibility"]["observed"] == "V2"


def test_144_tool_completed_events_contribute_to_visibility() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "t",
            "tool_completed",
            {
                "tool_id": "t1",
                "tool_name": "search_docs",
                "call_id": "orphan",
                "success": True,
                "error_code": None,
                "latency_ms": 1,
                "result": "ok",
            },
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "a",
            "answer_generated",
            {"answer_id": "a1", "answer_type": "final", "content": "ans"},
            sequence_number=1,
            parent_event_id="t",
            timestamp="2026-12-25T10:00:02Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 1},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:03Z",
        ),
    ]
    report = _evaluate(
        events,
        _profile(capabilities=_capabilities(planning="YES", memory="YES")),
    )
    assert _run(report)["visibility"]["observed"] == "V2"


def test_148_missing_v1_details_caps_visibility_at_v1() -> None:
    events = [
        _event("s", "run_started", _started_payload(), sequence_number=0, producer_id="worker"),
        _event(
            "t",
            "tool_called",
            {"tool_id": "t1", "tool_name": "search_docs", "call_id": "c1"},
            sequence_number=0,
            parent_event_id="s",
        ),
        _event(
            "a",
            "answer_generated",
            {"answer_id": "a1", "answer_type": "final", "content": "ans"},
            sequence_number=1,
            parent_event_id="t",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 1},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "V1"


def test_149_unordered_step_events_are_reported_in_visibility_reasons() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "t",
            "tool_called",
            {
                "tool_id": "t1",
                "tool_name": "search_docs",
                "call_id": "c1",
                "arguments": {"q": "x"},
            },
            sequence_number=None,
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "a",
            "answer_generated",
            {"answer_id": "a1", "answer_type": "final", "content": "ans"},
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:02Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:03Z",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "V1"
    assert _run(report)["visibility"]["reasons"] == ["step events lack ordering fields"]


def test_150_unstructured_tool_arguments_are_reported_in_visibility_reasons() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "t",
            "tool_called",
            {"tool_id": "t1", "tool_name": "search_docs", "call_id": "c1"},
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "a",
            "answer_generated",
            {"answer_id": "a1", "answer_type": "final", "content": "ans"},
            sequence_number=1,
            parent_event_id="t",
            timestamp="2026-12-25T10:00:02Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 1},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:03Z",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "V1"
    assert _run(report)["visibility"]["reasons"] == [
        "tool_called events lack structured arguments"
    ]


def test_151_missing_tool_result_details_are_reported_in_visibility_reasons() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "c",
            "tool_called",
            {
                "tool_id": "t1",
                "tool_name": "search_docs",
                "call_id": "c1",
                "arguments": {"q": "x"},
            },
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "t",
            "tool_completed",
            {
                "tool_id": "t1",
                "tool_name": "search_docs",
                "call_id": "c1",
                "error_code": None,
                "latency_ms": 1,
            },
            sequence_number=1,
            parent_event_id="c",
            timestamp="2026-12-25T10:00:02Z",
        ),
        _event(
            "a",
            "answer_generated",
            {"answer_id": "a1", "answer_type": "final", "content": "ans"},
            sequence_number=2,
            parent_event_id="t",
            timestamp="2026-12-25T10:00:03Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 2},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:04Z",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "V1"
    assert _run(report)["visibility"]["reasons"] == [
        "tool_completed events lack result or error fields"
    ]


def test_152_missing_model_details_are_reported_in_visibility_reasons() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "m",
            "model_output",
            {"output_id": "o1"},
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "a",
            "answer_generated",
            {"answer_id": "a1", "answer_type": "final", "content": "ans"},
            sequence_number=1,
            parent_event_id="m",
            timestamp="2026-12-25T10:00:02Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 1},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:03Z",
        ),
    ]
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "V1"
    assert _run(report)["visibility"]["reasons"] == [
        "model_output events lack model identity or output details"
    ]


def test_153_model_name_does_not_substitute_for_model_id_in_visibility() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "m",
            "model_output",
            {"model_name": "gpt-test-1", "output_text": "ans"},
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "a",
            "answer_generated",
            {"answer_id": "a1", "answer_type": "final", "content": "ans"},
            sequence_number=1,
            parent_event_id="m",
            timestamp="2026-12-25T10:00:02Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 1},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:03Z",
        ),
    ]
    report = _evaluate(
        events,
        _profile(capabilities=_capabilities(planning="NO", memory="NO")),
    )
    assert _run(report)["visibility"]["observed"] == "V1"
    assert _run(report)["visibility"]["reasons"] == [
        "model_output events lack model identity or output details"
    ]


def test_154_unknown_time_basis_is_reported_in_visibility_reasons() -> None:
    events = _clean_events()
    _find(events, "e1")["payload"]["time_basis"] = "UNKNOWN"
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "V2"
    assert _run(report)["visibility"]["reasons"] == [
        "time_basis is UNKNOWN on at least one event"
    ]


def test_155_shared_step_timestamps_are_reported_in_visibility_reasons() -> None:
    events = _clean_events()
    for event in events:
        if event["event_type"] not in {"run_started", "run_completed", "run_failed"}:
            event["timestamp"] = "2026-12-25T10:00:01Z"
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "V2"
    assert _run(report)["visibility"]["reasons"] == [
        "all step events share one timestamp"
    ]


def test_156_invalid_parent_link_is_reported_in_visibility_reasons() -> None:
    events = _clean_events()
    _find(events, "e4")["parent_event_id"] = "missing-event"
    report = _evaluate(events)
    assert _run(report)["visibility"]["observed"] == "V2"
    assert _run(report)["visibility"]["reasons"] == [
        "step events lack valid parent_event_id links"
    ]


def test_157_missing_plan_or_memory_events_reported_in_visibility_reasons() -> None:
    events = _clean_events()
    _find(events, "e2")["event_type"] = "agent_action"
    _find(events, "e3")["event_type"] = "agent_action"
    report = _evaluate(
        events,
        _profile(capabilities=_capabilities(planning="YES", memory="YES")),
    )
    assert _run(report)["visibility"]["observed"] == "V2"
    assert _run(report)["visibility"]["reasons"] == [
        "expected plan or memory events are absent"
    ]


def test_162_under_declared_visibility_direction_is_reported() -> None:
    report = _evaluate(_clean_events(), _profile(visibility_level="V0"))
    assert report["visibility"]["mismatch"] is True
    assert report["visibility"]["mismatch_direction"] == "UNDER_DECLARED"


def test_164_tool_id_fallback_is_used_when_tool_name_missing() -> None:
    events = _clean_events()
    _find(events, "e4")["payload"].pop("tool_name", None)
    _find(events, "e5")["payload"].pop("tool_name", None)
    report = _evaluate(events)
    assert report["tools"]["used_tools"] == ["t1"]


def test_168_invalid_tool_effect_is_reported() -> None:
    base = _profile()
    tool = replace(
        base.tools["search_docs"],
        declared_effect=None,
        effective_effect="WRITE",
        defaulted_to_write=True,
        invalid_effect=True,
    )
    tools = dict(base.tools)
    tools["search_docs"] = tool
    report = _evaluate(_clean_events(), replace(base, tools=tools))
    assert report["tools"]["tools_with_invalid_effect"] == ["search_docs"]


def test_169_declared_tool_effect_is_preserved() -> None:
    report = _evaluate(_clean_events())
    assert report["tools"]["effective_effects"]["search_docs"] == "READ"


def test_171_required_tool_not_seen_is_reported() -> None:
    report = _evaluate(_clean_events(), _profile(required_tools=("send_email",)))
    assert report["tools"]["required_tools_not_seen"] == ["send_email"]


def test_172_tools_capability_no_makes_loop_not_applicable() -> None:
    profile = _profile(capabilities=_capabilities(tools="NO"))
    report = _evaluate(_clean_events(), profile)
    item = _signal(report, "loop")
    assert item["status"] == "NOT_APPLICABLE"
    assert item["reason"] == "profile declares tools=NO"


def test_174_loop_without_tool_called_events_has_no_data() -> None:
    events = _clean_events()
    _find(events, "e4")["event_type"] = "agent_action"
    report = _evaluate(events)
    item = _signal(report, "loop")
    assert item["status"] == "NO_DATA"
    assert item["reason"] == "no tool_called events present"


def test_175_tools_capability_no_makes_continued_signal_not_applicable() -> None:
    profile = _profile(capabilities=_capabilities(tools="NO"))
    report = _evaluate(_clean_events(), profile)
    item = _signal(report, "continued_after_bad_result")
    assert item["status"] == "NOT_APPLICABLE"
    assert item["reason"] == "profile declares tools=NO"


def test_176_continued_signal_requires_v2() -> None:
    report = _evaluate(_fixture_events("v0_answer_only.jsonl"))
    item = _signal(report, "continued_after_bad_result")
    assert item["status"] == "NOT_OBSERVABLE"
    assert item["reason"] == "requires visibility V2"
    assert (
        _entries(report)[
            ("NOT_OBSERVABLE", "SIGNAL_NOT_OBSERVABLE:continued_after_bad_result")
        ]
        == 1
    )


def test_177_continued_signal_without_tool_completion_has_no_data() -> None:
    report = _evaluate(_clean_without_tool_completion())
    item = _signal(report, "continued_after_bad_result")
    assert item["status"] == "NO_DATA"
    assert item["reason"] == "no tool_completed events present"


def test_178_no_required_tools_makes_premature_signal_not_applicable() -> None:
    report = _evaluate(_clean_events(), _profile(required_tools=()))
    item = _signal(report, "premature_answer")
    assert item["status"] == "NOT_APPLICABLE"
    assert item["reason"] == "no required tools declared or profile declares tools=NO"


def test_179_premature_signal_requires_v1() -> None:
    report = _evaluate(_fixture_events("v0_answer_only.jsonl"))
    item = _signal(report, "premature_answer")
    assert item["status"] == "NOT_OBSERVABLE"
    assert item["reason"] == "requires visibility V1"
    assert (
        _entries(report)[("NOT_OBSERVABLE", "SIGNAL_NOT_OBSERVABLE:premature_answer")]
        == 1
    )


def test_180_premature_signal_without_answer_has_no_data() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "t",
            "tool_called",
            {
                "tool_id": "t1",
                "tool_name": "search_docs",
                "call_id": "c1",
                "arguments": {"q": "x"},
            },
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:02Z",
        ),
    ]
    report = _evaluate(events)
    item = _signal(report, "premature_answer")
    assert item["status"] == "NO_DATA"
    assert item["reason"] == "no answer events present"


def test_181_tools_and_retrieval_no_make_weak_source_not_applicable() -> None:
    profile = _profile(capabilities=_capabilities(tools="NO", retrieval="NO"))
    report = _evaluate(_clean_events(), profile)
    item = _signal(report, "used_weak_source")
    assert item["status"] == "NOT_APPLICABLE"
    assert item["reason"] == "profile declares tools=NO and retrieval=NO"


def test_182_weak_source_signal_requires_v2() -> None:
    report = _evaluate(_fixture_events("v0_answer_only.jsonl"))
    item = _signal(report, "used_weak_source")
    assert item["status"] == "NOT_OBSERVABLE"
    assert item["reason"] == "requires visibility V2"
    assert (
        _entries(report)[("NOT_OBSERVABLE", "SIGNAL_NOT_OBSERVABLE:used_weak_source")]
        == 1
    )


def test_183_weak_source_signal_needs_trust_or_age_rule() -> None:
    report = _evaluate(_clean_events(), _profile(tools={}, required_tools=()))
    item = _signal(report, "used_weak_source")
    assert item["status"] == "NO_DATA"
    assert item["reason"] == "no tool trust_level or max_age declared in profile"


def test_184_weak_source_signal_without_source_event_has_no_data() -> None:
    report = _evaluate(_clean_without_tool_completion())
    item = _signal(report, "used_weak_source")
    assert item["status"] == "NO_DATA"
    assert item["reason"] == "no source-bearing events present"


def test_185_tools_capability_no_makes_redundant_tools_not_applicable() -> None:
    profile = _profile(capabilities=_capabilities(tools="NO"))
    report = _evaluate(_clean_events(), profile)
    item = _signal(report, "redundant_tools")
    assert item["status"] == "NOT_APPLICABLE"
    assert item["reason"] == "profile declares tools=NO"


def test_187_redundant_tools_signal_needs_purpose_group() -> None:
    base = _profile()
    tools = {
        name: replace(tool, purpose_group=None)
        for name, tool in base.tools.items()
    }
    report = _evaluate(_clean_events(), replace(base, tools=tools))
    item = _signal(report, "redundant_tools")
    assert item["status"] == "NO_DATA"
    assert item["reason"] == "no tool purpose_group declared in profile"


def test_188_redundant_tools_signal_without_tool_completion_has_no_data() -> None:
    report = _evaluate(_clean_without_tool_completion())
    item = _signal(report, "redundant_tools")
    assert item["status"] == "NO_DATA"
    assert item["reason"] == "no tool_completed events present"


def test_190_hesitation_signal_without_events_has_no_data() -> None:
    events = [
        _event(
            "s",
            "run_started",
            _started_payload(),
            sequence_number=0,
            producer_id="worker",
            timestamp="2026-12-25T10:00:00Z",
        ),
        _event(
            "t",
            "tool_called",
            {
                "tool_id": "t1",
                "tool_name": "search_docs",
                "call_id": "c1",
                "arguments": {"q": "x"},
            },
            sequence_number=0,
            parent_event_id="s",
            timestamp="2026-12-25T10:00:01Z",
        ),
        _event(
            "e",
            "run_completed",
            {
                "stop_reason": "COMPLETED",
                "last_sequence": {"worker": 1, "agent:demo-agent": 0},
            },
            sequence_number=1,
            producer_id="worker",
            parent_event_id="s",
            timestamp="2026-12-25T10:00:02Z",
        ),
    ]
    report = _evaluate(events)
    item = _signal(report, "hesitation")
    assert item["status"] == "NO_DATA"
    assert item["reason"] == "no answer or verification events present"


def test_unregistered_namespaced_event_schema_1_1_is_a_gap_but_accepted() -> None:
    report = _evaluate([_event("u1", "other-agent.extra", {})])
    assert report["platform_validation"]["refused_line_count"] == 0
    assert report["envelope"]["unregistered_event_types"] == ["other-agent.extra"]
    assert _entries(report)[("EVENT_UNREGISTERED", "EVENT_UNREGISTERED:other-agent.extra")] == 1


def test_unregistered_namespaced_event_schema_1_0_is_refused_without_unregistered_gap() -> None:
    report = _evaluate([_event("u1", "other-agent.extra", {}, schema_version="1.0")])
    assert _entries(report)[("EVENT_REFUSED", "INVALID_ENVELOPE")] == 1
    assert report["envelope"]["unregistered_event_types"] == []
    assert "EVENT_UNREGISTERED" not in _codes(report)


def test_namespaced_unregistered_event_type_accepts_150_chars_and_refuses_151() -> None:
    prefix = "demo-agent."
    accepted_name = prefix + "a" * (150 - len(prefix))
    refused_name = prefix + "a" * (151 - len(prefix))
    accepted = _evaluate([_event("u1", accepted_name, {})])
    refused = _evaluate([_event("u2", refused_name, {})])
    assert len(accepted_name) == 150
    assert len(refused_name) == 151
    assert _entries(accepted)[("EVENT_UNREGISTERED", f"EVENT_UNREGISTERED:{accepted_name}")] == 1
    assert accepted["platform_validation"]["refused_line_count"] == 0
    assert _entries(refused)[("EVENT_REFUSED", "INVALID_ENVELOPE")] == 1
    assert "EVENT_UNREGISTERED" not in _codes(refused)


def test_plan_changed_current_payload_fields_are_accepted() -> None:
    events = _clean_events()
    event = _find(events, "e2")
    event["event_type"] = "plan_changed"
    event["payload"] = {
        "plan_id": "plan-1",
        "added_steps": [{"step_id": "answer", "description": "Answer"}],
        "removed_step_ids": ["old"],
        "reordered_step_ids": ["search"],
        "reason": "adjusted",
    }
    report = _evaluate(events)
    assert _run(report)["payload"]["missing_section5_fields"] == []
    assert report["platform_validation"]["refused_line_count"] == 0


def test_memory_read_found_false_allows_null_source_and_age() -> None:
    events = _clean_events()
    _find(events, "e3")["payload"] = {
        "memory_key": "user_pref",
        "source": None,
        "age_seconds": None,
        "found": False,
    }
    report = _evaluate(events)
    assert _run(report)["payload"]["missing_section5_fields"] == []
    assert report["platform_validation"]["refused_line_count"] == 0


def test_memory_read_null_fields_need_unknown_fields_declaration() -> None:
    events = _clean_events()
    _find(events, "e3")["payload"] = {
        "memory_key": "user_pref",
        "source": None,
        "age_seconds": None,
        "found": True,
    }
    undeclared = _evaluate(events)
    assert "FIELD_MISSING:memory_read.source" in _codes(undeclared)
    assert "FIELD_MISSING:memory_read.age_seconds" in _codes(undeclared)
    _find(events, "e3")["payload"]["unknown_fields"] = ["source", "age_seconds"]
    declared = _evaluate(events)
    assert _run(declared)["payload"]["missing_section5_fields"] == []
    assert declared["platform_validation"]["refused_line_count"] == 0


def test_plan_changed_null_fields_need_unknown_fields_declaration() -> None:
    events = _clean_events()
    event = _find(events, "e2")
    event["event_type"] = "plan_changed"
    event["payload"] = {
        "plan_id": "plan-1",
        "added_steps": None,
        "removed_step_ids": None,
        "reordered_step_ids": None,
        "reason": None,
    }
    undeclared = _evaluate(events)
    assert _run(undeclared)["payload"]["missing_section5_fields"] == [
        "FIELD_MISSING:plan_changed.added_steps",
        "FIELD_MISSING:plan_changed.reason",
        "FIELD_MISSING:plan_changed.removed_step_ids",
        "FIELD_MISSING:plan_changed.reordered_step_ids",
    ]
    event["payload"]["unknown_fields"] = [
        "added_steps",
        "removed_step_ids",
        "reordered_step_ids",
        "reason",
    ]
    declared = _evaluate(events)
    assert _run(declared)["payload"]["missing_section5_fields"] == []
    assert declared["platform_validation"]["refused_line_count"] == 0


def _derived_conflict(first: Any, second: Any) -> dict[str, Any]:
    payload = {"answer_id": "a1", "answer_type": "final"}
    events = [
        _event("same", "answer_generated", payload, derived_from=first),
        _event("same", "answer_generated", payload, derived_from=second),
    ]
    return _evaluate(events)


def test_derived_from_difference_is_event_id_conflict() -> None:
    report = _derived_conflict(["e2"], ["e3"])
    assert report["identity"]["duplicate_conflict_count"] == 1


def test_derived_from_order_is_event_id_conflict() -> None:
    report = _derived_conflict(["e2", "e3"], ["e3", "e2"])
    assert report["identity"]["duplicate_conflict_count"] == 1


def test_derived_from_absent_and_null_are_equal_for_identity() -> None:
    payload = {"answer_id": "a1", "answer_type": "final"}
    events = [
        _event("same", "answer_generated", payload),
        _event("same", "answer_generated", payload, derived_from=None),
    ]
    report = _evaluate(events)
    assert report["identity"]["duplicate_exact_count"] == 1
    assert report["identity"]["duplicate_conflict_count"] == 0


def test_derived_from_null_and_empty_list_are_not_equal_for_identity() -> None:
    payload = {"answer_id": "a1", "answer_type": "final"}
    events = [
        _event("same", "answer_generated", payload, derived_from=None),
        _event("same", "answer_generated", payload, derived_from=[]),
    ]
    report = _evaluate(events)
    assert report["identity"]["duplicate_conflict_count"] == 1


def test_derived_from_limit_and_invalid_forms_are_refused() -> None:
    payload = {"answer_id": "a1", "answer_type": "final"}
    accepted = _evaluate(
        [
            _event(
                "same",
                "answer_generated",
                payload,
                derived_from=[f"d{index}" for index in range(50)],
            )
        ]
    )
    assert accepted["platform_validation"]["refused_line_count"] == 0
    assert "EVENT_REFUSED" not in _codes(accepted)
    invalid_variants = [
        {"derived_from": [f"d{index}" for index in range(51)]},
        {"derived_from": ["same"]},
        {"derived_from": ["d1", "d1"]},
        {"schema_version": "1.0", "derived_from": ["d1"]},
    ]
    for extra in invalid_variants:
        report = _evaluate([_event("same", "answer_generated", payload, **extra)])
        assert _entries(report)[("EVENT_REFUSED", "INVALID_ENVELOPE")] == 1
        assert report["platform_validation"]["refused_line_count"] == 1


def test_derived_from_dependencies_are_diagnostics_only() -> None:
    events = _clean_events()
    _find(events, "e2")["derived_from"] = ["e1"]
    _find(events, "e3")["derived_from"] = ["missing"]
    _find(events, "e4")["derived_from"] = ["e5"]
    _find(events, "e5")["derived_from"] = ["e4"]
    _find(events, "e7")["derived_from"] = []
    report = _evaluate(events)
    assert _run(report)["completeness"]["status"] == "COMPLETE"
    assert _run(report)["dependencies"] == {
        "links": [
            {"event_id": "e2", "source_event_id": "e1"},
            {"event_id": "e4", "source_event_id": "e5"},
            {"event_id": "e5", "source_event_id": "e4"},
        ],
        "not_found": [{"event_id": "e3", "source_event_id": "missing"}],
        "cycles": [["e4", "e5"]],
        "not_reported": ["e1", "e10", "e6", "e8", "e9"],
        "used_nothing": ["e7"],
    }
    assert ("RUN_CONTRADICTORY", "DERIVED_FROM_NOT_FOUND") not in _entries(report)
    assert ("RUN_CONTRADICTORY", "DERIVED_FROM_CYCLE") not in _entries(report)
    assert _entries(report) == {}


def test_max_events_boundary_excludes_worker_lifecycle() -> None:
    base = _profile()
    limits = dict(base.limits)
    limits["max_events"] = 1
    at_limit = _evaluate(_complete_custom_run(), replace(base, limits=limits))
    assert ("RUN_INCOMPLETE", "EVENT_LIMIT_EXCEEDED") not in _entries(at_limit)
    limits["max_events"] = 0
    over_limit = _evaluate(_complete_custom_run(), replace(base, limits=limits))
    assert _entries(over_limit)[("RUN_INCOMPLETE", "EVENT_LIMIT_EXCEEDED")] == 1


def test_payload_limit_boundary_excludes_worker_lifecycle() -> None:
    base = _profile()
    limits = dict(base.limits)
    limits["max_payload_bytes"] = 2
    at_limit = _evaluate(_complete_custom_run(), replace(base, limits=limits))
    assert _run(at_limit)["payload"]["payload_limit_exceeded"] is False
    assert ("RUN_INCOMPLETE", "PAYLOAD_LIMIT_EXCEEDED") not in _entries(at_limit)
    limits["max_payload_bytes"] = 1
    over_limit = _evaluate(_complete_custom_run(), replace(base, limits=limits))
    assert _run(over_limit)["payload"]["payload_limit_exceeded"] is True
    assert _entries(over_limit)[("RUN_INCOMPLETE", "PAYLOAD_LIMIT_EXCEEDED")] == 1


def test_max_events_handles_more_than_1000_events_without_truncation() -> None:
    def event(index: int) -> dict[str, Any]:
        return _event(
            f"e{index}",
            "demo-agent.cache_hit",
            {},
            sequence_number=index,
            timestamp="2026-12-25T10:00:00Z",
        )

    base = _profile()
    limits = dict(base.limits)
    limits["max_events"] = 1001
    at_limit = _evaluate([event(index) for index in range(1001)], replace(base, limits=limits))
    assert ("RUN_INCOMPLETE", "EVENT_LIMIT_EXCEEDED") not in _entries(at_limit)
    over_limit = _evaluate(
        [event(index) for index in range(1002)],
        replace(base, limits={**limits, "max_events": 1001}),
    )
    assert _entries(over_limit)[("RUN_INCOMPLETE", "EVENT_LIMIT_EXCEEDED")] == 1
