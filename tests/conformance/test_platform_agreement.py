from __future__ import annotations

from pathlib import Path
from typing import Any

from ai_eval_platform.ingestion.event_validator import EventValidator, ValidationSuccess
from ai_eval_platform.storage.completeness import compute_completeness
from ai_eval_platform.storage.repositories import event_from_envelope
from tools.conformance.models import load_profile
from tools.conformance.report import evaluate_conformance

FIXTURES = Path(__file__).parent / "fixtures"
PROFILE = FIXTURES / "v3_profile.json"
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
