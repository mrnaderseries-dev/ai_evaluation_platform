from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationCode,
    ValidationFailure,
    ValidationSuccess,
)
from ai_eval_platform.schemas.events.common import PRODUCER_SCHEMA_VERSION
from ai_eval_platform.storage.completeness import assess_completeness
from ai_eval_platform.storage.repositories import event_from_envelope
from tools.conformance.models import load_profile
from tools.conformance.report import evaluate_conformance

FIXTURES = Path(__file__).parent / "fixtures"
PROFILE = FIXTURES / "v3_profile.json"
KNOWN_UNSUPPORTED_READY_EVENT_TYPES: dict[str, frozenset[str]] = {}
PLATFORM_FIXTURES = frozenset(
    {
        "platform_complete.jsonl",
        "platform_incomplete.jsonl",
        "platform_unknown.jsonl",
        "platform_contradictory_sequence.jsonl",
        "platform_duplicate_start.jsonl",
        "platform_duplicate_end.jsonl",
        "platform_failed.jsonl",
        "platform_orphan_completion.jsonl",
    }
)
EXPECTED_DISAGREEMENTS: dict[tuple[str, str], tuple[str | None, str | None]] = {
    (
        "defect_lifecycle_missing_end.jsonl",
        "run-noend",
    ): (None, "INCOMPLETE"),
}
EXPECTED_PLATFORM_REFUSALS: dict[str, list[dict[str, Any]]] = {
    "defect_envelope.jsonl": [
        {"line_number": 1, "code": "INVALID_JSON"},
        {"line_number": 2, "code": "INVALID_ENVELOPE"},
        {"line_number": 3, "code": "INVALID_ENVELOPE"},
        {"line_number": 4, "code": "INVALID_ENVELOPE"},
    ],
    "defect_lifecycle_invalid_stop_reason.jsonl": [
        {"line_number": 3, "code": "SCHEMA_VALIDATION_ERROR"}
    ],
    "defect_payload_missing_fields.jsonl": [
        {"line_number": 3, "code": "SCHEMA_VALIDATION_ERROR"},
        {"line_number": 4, "code": "SCHEMA_VALIDATION_ERROR"},
        {"line_number": 5, "code": "SCHEMA_VALIDATION_ERROR"},
    ],
    "defect_unnamespaced_event_type.jsonl": [
        {"line_number": 2, "code": "INVALID_ENVELOPE"}
    ],
}


def _lines(path: Path) -> list[str]:
    return [
        line
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]


def _validated_events(path: Path) -> list[Any] | None:
    validator = EventValidator()
    results = [validator.validate(line) for line in _lines(path)]
    if not all(isinstance(result, ValidationSuccess) for result in results):
        return None
    return [result.event for result in results]


def _platform_assessments(
    events: list[Any],
) -> dict[str, tuple[str | None, list[str]]]:
    accepted: dict[str, Any] = {}
    for event in events:
        accepted.setdefault(event.event_id, event)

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

    assessments: dict[str, tuple[str | None, list[str]]] = {}
    for run_id, rows in rows_by_run.items():
        assessment = assess_completeness(rows)
        value = assessment.value.value if assessment.value is not None else None
        assessments[run_id] = (value, sorted(assessment.causes))
    return assessments


def _platform_statuses(events: list[Any]) -> dict[str, str | None]:
    return {
        run_id: assessment[0]
        for run_id, assessment in _platform_assessments(events).items()
    }


def _checker_statuses(lines: list[str]) -> dict[str, str]:
    report = evaluate_conformance(lines, load_profile(PROFILE))
    return {
        run["run_id"]: run["completeness"]["status"]
        for run in report["runs"]
    }


def test_platform_completeness_agrees_with_checker_except_known_disagreements() -> None:
    accepted_names: set[str] = set()
    observed_disagreements: dict[
        tuple[str, str], tuple[str | None, str | None]
    ] = {}

    for path in sorted(FIXTURES.glob("*.jsonl")):
        events = _validated_events(path)
        if events is None:
            continue
        accepted_names.add(path.name)
        platform_statuses = _platform_statuses(events)
        checker_statuses = _checker_statuses(_lines(path))
        for run_id in sorted(set(platform_statuses) | set(checker_statuses)):
            platform_status = platform_statuses.get(run_id)
            checker_status = checker_statuses.get(run_id)
            if platform_status != checker_status:
                observed_disagreements[(path.name, run_id)] = (
                    platform_status,
                    checker_status,
                )

    assert PLATFORM_FIXTURES <= accepted_names
    assert observed_disagreements == EXPECTED_DISAGREEMENTS


ALLOWED_STRICTER_REASONS = frozenset(
    {
        "MISSING_RUN_STARTED",
        "MISSING_RUN_END",
        "PARENT_CYCLE",
        "RETRIEVAL_COMPLETED_WITHOUT_START",
    }
)
STATUS_ORDER = {
    "COMPLETE": 0,
    "UNKNOWN": 1,
    "INCOMPLETE": 2,
    "CONTRADICTORY": 2,
    None: 2,
}


def _mutation_cases() -> list[tuple[str, list[str]]]:
    base = [json.loads(line) for line in _lines(FIXTURES / "v3_clean.jsonl")]
    cases: list[tuple[str, list[str]]] = []

    def add(label: str, events: list[dict[str, Any]]) -> None:
        cases.append(
            (label, [json.dumps(event, sort_keys=True) for event in events])
        )

    for index, event in enumerate(base):
        event_id = event["event_id"]
        removed = copy.deepcopy(base)
        removed.pop(index)
        add(f"remove {event_id}", removed)
        if any(
            other.get("parent_event_id") == event_id
            for other in base
            if other["event_id"] != event_id
        ):
            add(f"remove referenced parent {event_id}", copy.deepcopy(removed))

        repeated = copy.deepcopy(base)
        repeated.insert(index + 1, copy.deepcopy(event))
        add(f"repeat exact {event_id}", repeated)

        renamed = copy.deepcopy(base)
        renamed_event = copy.deepcopy(event)
        renamed_event["event_id"] = f"{event_id}-repeat"
        renamed.insert(index + 1, renamed_event)
        add(f"repeat new id {event_id}", renamed)

        changed_sequence = copy.deepcopy(base)
        changed_sequence[index]["sequence_number"] += 1
        add(f"change sequence {event_id}", changed_sequence)

        other = next(
            candidate
            for candidate in base
            if candidate["producer_id"] == event["producer_id"]
            and candidate["event_id"] != event_id
        )
        reused_sequence = copy.deepcopy(base)
        reused_sequence[index]["sequence_number"] = other["sequence_number"]
        add(f"reuse sequence {event_id}", reused_sequence)

        changed_producer = copy.deepcopy(base)
        changed_producer[index]["producer_id"] = (
            "agent:demo-agent" if event["producer_id"] == "worker" else "worker"
        )
        add(f"change producer {event_id}", changed_producer)

        naive_timestamp = copy.deepcopy(base)
        naive_timestamp[index]["timestamp"] = event["timestamp"].removesuffix("Z")
        add(f"naive timestamp {event_id}", naive_timestamp)

        cycle = copy.deepcopy(base)
        child = next(
            (
                candidate
                for candidate in base
                if candidate.get("parent_event_id") == event_id
                and candidate["event_id"] != event_id
            ),
            None,
        )
        cycle[index]["parent_event_id"] = child["event_id"] if child else event_id
        add(f"parent cycle {event_id}", cycle)

        missing_parent = copy.deepcopy(base)
        missing_parent[index]["parent_event_id"] = "missing-parent"
        add(f"missing parent {event_id}", missing_parent)

        missing_derived = copy.deepcopy(base)
        missing_derived[index]["derived_from"] = ["missing-derived"]
        add(f"missing derived_from {event_id}", missing_derived)

        self_derived = copy.deepcopy(base)
        self_derived[index]["derived_from"] = [event_id]
        add(f"self derived_from {event_id}", self_derived)

        unregistered = copy.deepcopy(base)
        unregistered[index]["event_type"] = "demo-agent.unregistered_step"
        add(f"unregistered type {event_id}", unregistered)

        for field_name in sorted(event["payload"]):
            payload_removed = copy.deepcopy(base)
            del payload_removed[index]["payload"][field_name]
            add(f"remove payload {event_id}.{field_name}", payload_removed)

    return cases


def _platform_view_for_mutations(
    lines: list[str],
) -> tuple[dict[str, tuple[str | None, list[str]]], dict[str, int]]:
    validator = EventValidator()
    accepted = []
    refused_counts: dict[str, int] = defaultdict(int)
    for line in lines:
        result = validator.validate(line)
        if isinstance(result, ValidationSuccess):
            accepted.append(result.event)
        else:
            raw = json.loads(line)
            run_id = raw.get("run_id")
            if isinstance(run_id, str) and run_id.strip():
                refused_counts[run_id.strip()] += 1
    return _platform_assessments(accepted), dict(refused_counts)


def test_exhaustive_single_change_mutations_never_make_checker_softer_than_platform() -> None:
    profile = load_profile(PROFILE)
    cases = _mutation_cases()
    assert cases

    for label, lines in cases:
        report = evaluate_conformance(lines, profile)
        platform, refused_counts = _platform_view_for_mutations(lines)
        checker = {run["run_id"]: run for run in report["runs"]}
        assert set(checker) == set(platform), label

        for run_id, run in checker.items():
            platform_status, platform_causes = platform[run_id]
            assert run["platform_completeness"] == {
                "value": platform_status,
                "causes": platform_causes,
            }, label
            assert run["refused_event_count"] == refused_counts.get(run_id, 0), label
            if run["refused_event_count"] > 0:
                assert run["completeness"]["status"] not in {
                    "COMPLETE",
                    "UNKNOWN",
                }, label
                assert run["completeness"]["counts_as_passed"] is False, label

            checker_status = run["completeness"]["status"]
            assert (
                STATUS_ORDER[checker_status] >= STATUS_ORDER[platform_status]
            ), (label, platform_status, checker_status)
            if checker_status != platform_status:
                allowed = run["refused_event_count"] > 0 or bool(
                    set(run["lifecycle"]["issues"]) & ALLOWED_STRICTER_REASONS
                )
                assert allowed, (
                    label,
                    platform_status,
                    checker_status,
                    run["lifecycle"]["issues"],
                )


def test_platform_completeness_assigns_missing_sequences_like_storage() -> None:
    profile = load_profile(PROFILE)
    base = [json.loads(line) for line in _lines(FIXTURES / "v3_clean.jsonl")]
    for event_id, value, causes in (
        ("e7", "COMPLETE", []),
        ("e1", "CONTRADICTORY", ["SEQUENCE_REUSED"]),
    ):
        events = copy.deepcopy(base)
        next(event for event in events if event["event_id"] == event_id).pop(
            "sequence_number"
        )
        report = evaluate_conformance(
            [json.dumps(event, sort_keys=True) for event in events], profile
        )
        run = report["runs"][0]
        assert run["platform_completeness"] == {
            "value": value,
            "causes": causes,
        }, event_id
        assert run["refused_event_count"] == 0, event_id


def test_platform_fixtures_cover_every_completeness_value() -> None:
    values: set[str] = set()
    for name in sorted(PLATFORM_FIXTURES):
        events = _validated_events(FIXTURES / name)
        assert events is not None, name
        for status in _platform_statuses(events).values():
            if status is not None:
                values.add(status)

    assert values == {"COMPLETE", "INCOMPLETE", "CONTRADICTORY", "UNKNOWN"}


def test_every_ready_fixture_line_is_platform_valid_except_known_event_types() -> None:
    validator = EventValidator()
    ready_files = []
    for path in sorted(FIXTURES.glob("*.jsonl")):
        lines = _lines(path)
        if not lines:
            continue
        report = evaluate_conformance(lines, load_profile(PROFILE))
        if report["verdict"] == "READY":
            ready_files.append(path.name)

    assert {"v3_clean.jsonl", "defect_duplicate_equal.jsonl"} <= set(ready_files)
    for name in ready_files:
        allowed_custom = KNOWN_UNSUPPORTED_READY_EVENT_TYPES.get(name, frozenset())
        for line_number, line in enumerate(_lines(FIXTURES / name), start=1):
            event_type = json.loads(line)["event_type"]
            result = validator.validate(line)
            if event_type in allowed_custom:
                assert isinstance(result, ValidationFailure), (name, line_number)
                assert result.code in {
                    ValidationCode.INVALID_ENVELOPE,
                    ValidationCode.UNKNOWN_EVENT_TYPE,
                }
                continue
            assert isinstance(result, ValidationSuccess), (
                name,
                line_number,
                event_type,
                result,
            )


def test_all_fixture_lines_are_schema_1_1_and_only_named_rules_are_refused() -> None:
    profile = load_profile(PROFILE)
    for path in sorted(FIXTURES.glob("*.jsonl")):
        for line_number, line in enumerate(_lines(path), start=1):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            assert isinstance(event, dict), (path.name, line_number)
            assert event["schema_version"] == "1.1", (path.name, line_number)
        report = evaluate_conformance(_lines(path), profile)
        expected = EXPECTED_PLATFORM_REFUSALS.get(path.name, [])
        assert report["platform_validation"]["refused_lines"] == expected, path.name
        assert report["platform_validation"]["refused_line_count"] == len(expected), path.name
        assert (
            report["platform_validation"]["blocking_refused_line_count"] == len(expected)
        ), path.name


def _large_run_lines(agent_event_count: int) -> list[str]:
    clean_lines = _lines(FIXTURES / "v3_clean.jsonl")
    start = json.loads(clean_lines[0])
    end = json.loads(clean_lines[-1])
    start.update(
        event_id="large-start",
        run_id="run-large",
        sequence_number=0,
        timestamp="2026-12-25T10:00:00Z",
    )
    end.update(
        event_id="large-end",
        run_id="run-large",
        sequence_number=1,
        parent_event_id="large-start",
        timestamp="2026-12-25T10:00:02Z",
        payload={
            "stop_reason": "COMPLETED",
            "last_sequence": {
                "worker": 1,
                "agent:demo-agent": agent_event_count - 1,
            },
        },
    )
    custom = [
        {
            "event_id": f"large-{index}",
            "schema_version": "1.1",
            "system_id": "demo-agent",
            "system_version": "1.0.0",
            "run_id": "run-large",
            "event_type": "demo-agent.cache_hit",
            "timestamp": "2026-12-25T10:00:01Z",
            "sequence_number": index,
            "producer_id": "agent:demo-agent",
            "evidence_basis": "OBSERVED",
            "payload": {},
        }
        for index in range(agent_event_count)
    ]
    return [json.dumps(event) for event in [start, *custom, end]]


def test_more_than_1000_event_run_agrees_with_platform_completeness() -> None:
    lines = _large_run_lines(1001)
    validator = EventValidator()
    results = [validator.validate(line) for line in lines]
    assert all(isinstance(result, ValidationSuccess) for result in results)
    events = [result.event for result in results]
    assert _platform_statuses(events) == {"run-large": "COMPLETE"}

    base = load_profile(PROFILE)
    high_limit = replace(base, limits={**base.limits, "max_events": 2000})
    report = evaluate_conformance(lines, high_limit)
    run = report["runs"][0]
    assert run["event_count"] == 1003
    assert run["completeness"]["status"] == "COMPLETE"

    limited = evaluate_conformance(lines, base)
    limited_run = limited["runs"][0]
    assert limited_run["event_count"] == 1003
    assert limited_run["completeness"]["status"] == "INCOMPLETE"
    assert any(
        entry["kind"] == "RUN_INCOMPLETE" and entry["code"] == "EVENT_LIMIT_EXCEEDED"
        for entry in limited["gaps"]["entries"]
    )


def test_event_validator_import_opens_no_database_or_network_connection() -> None:
    repository = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repository / "src") + os.pathsep + env.get("PYTHONPATH", "")
    script = (
        "import json, sys\n"
        "audit = []\n"
        "def hook(event, args):\n"
        "    if event in {'socket.connect', 'socket.bind', 'socket.getaddrinfo', "
        "'socket.gethostbyname', 'sqlite3.connect'}:\n"
        "        audit.append(event)\n"
        "sys.addaudithook(hook)\n"
        "from ai_eval_platform.ingestion.event_validator import EventValidator\n"
        "EventValidator()\n"
        "roots = {'sqlalchemy', 'psycopg', 'psycopg2', 'kafka', 'confluent_kafka', "
        "'redis', 'pymongo', 'asyncpg', 'sqlite3', 'aiosqlite', 'httpx', "
        "'requests', 'urllib3'}\n"
        "loaded = sorted({name.split('.')[0] for name in sys.modules} & roots)\n"
        "print(json.dumps({'audit': audit, 'loaded': loaded}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repository),
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload == {"audit": [], "loaded": []}
