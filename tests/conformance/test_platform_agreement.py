from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationCode,
    ValidationFailure,
    ValidationSuccess,
)
from ai_eval_platform.schemas.events.common import PRODUCER_SCHEMA_VERSION
from ai_eval_platform.storage.completeness import compute_completeness
from ai_eval_platform.storage.repositories import event_from_envelope
from tools.conformance.models import load_profile
from tools.conformance.report import evaluate_conformance

FIXTURES = Path(__file__).parent / "fixtures"
PROFILE = FIXTURES / "v3_profile.json"
KNOWN_UNSUPPORTED_READY_EVENT_TYPES: dict[str, frozenset[str]] = {
    "defect_unknown_event_type.jsonl": frozenset({"demo-agent.mystery_event"}),
}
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
        "platform_duplicate_start.jsonl",
        "run-platform-duplicate-start",
    ): ("COMPLETE", "CONTRADICTORY"),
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
    "defect_unknown_event_type.jsonl": [
        {"line_number": 4, "code": "UNREGISTERED_NOT_YET_SUPPORTED"}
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


def _platform_statuses(events: list[Any]) -> dict[str, str | None]:
    rows_by_run: dict[str, list[Any]] = {}
    next_sequence: dict[tuple[str, str | None], int] = {}
    for event in events:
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
        computed = compute_completeness(rows)
        statuses[run_id] = computed.value if computed is not None else None
    return statuses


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
        blocking = sum(
            1 for item in expected if item["code"] != "UNREGISTERED_NOT_YET_SUPPORTED"
        )
        assert (
            report["platform_validation"]["blocking_refused_line_count"] == blocking
        ), path.name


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
