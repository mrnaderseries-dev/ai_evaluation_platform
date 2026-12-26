from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.lifecycle_events import FINAL_EVENT_TYPES
from ai_eval_platform.storage.event_order import producer_of


class Completeness(str, Enum):
    COMPLETE = "COMPLETE"
    INCOMPLETE = "INCOMPLETE"
    CONTRADICTORY = "CONTRADICTORY"
    UNKNOWN = "UNKNOWN"


SEQUENCE_REUSED = "SEQUENCE_REUSED"
MULTIPLE_RUN_STARTED = "MULTIPLE_RUN_STARTED"
MULTIPLE_FINAL_EVENTS = "MULTIPLE_FINAL_EVENTS"
TOOL_COMPLETED_WITHOUT_CALL = "TOOL_COMPLETED_WITHOUT_CALL"
NUMBER_ABOVE_LAST = "NUMBER_ABOVE_LAST"
SEQUENCE_MISSING = "SEQUENCE_MISSING"
PRODUCER_MISSING = "PRODUCER_MISSING"
EVENTS_REFUSED_BY_LIMIT = "EVENTS_REFUSED_BY_LIMIT"


@dataclass(frozen=True)
class CompletenessAssessment:
    value: Completeness | None
    causes: frozenset[str] = frozenset()


def _call_id(event: Any) -> str | None:
    value = (getattr(event, "payload", None) or {}).get("call_id")
    return value if isinstance(value, str) and value else None


def _has_repeated_number(numbers: dict[str, dict[int, set[str]]]) -> bool:
    return any(
        len(event_ids) > 1
        for by_number in numbers.values()
        for event_ids in by_number.values()
    )


def compute_completeness(events: Iterable[Any]) -> Completeness | None:
    return assess_completeness(events).value


def assess_completeness(
    events: Iterable[Any], *, refused_by_limit: bool = False
) -> CompletenessAssessment:
    items = list(events)
    numbers: dict[str, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))

    for event in items:
        numbers[producer_of(event)][int(event.sequence_number)].add(str(event.event_id))

    contradictions: set[str] = set()
    missing: set[str] = {EVENTS_REFUSED_BY_LIMIT} if refused_by_limit else set()

    if _has_repeated_number(numbers):
        contradictions.add(SEQUENCE_REUSED)

    starts = {
        str(event.event_id)
        for event in items
        if event.event_type == EventType.RUN_STARTED.value
    }

    if len(starts) > 1:
        contradictions.add(MULTIPLE_RUN_STARTED)

    finals = [event for event in items if event.event_type in FINAL_EVENT_TYPES]

    if not finals:
        if contradictions:
            return CompletenessAssessment(
                Completeness.CONTRADICTORY, frozenset(contradictions)
            )
        return CompletenessAssessment(None)

    if len(finals) > 1:
        contradictions.add(MULTIPLE_FINAL_EVENTS)

    called = {
        _call_id(event)
        for event in items
        if event.event_type == EventType.TOOL_CALLED.value
    }
    for event in items:
        if event.event_type == EventType.TOOL_COMPLETED.value:
            call_id = _call_id(event)
            if call_id is not None and call_id not in called:
                contradictions.add(TOOL_COMPLETED_WITHOUT_CALL)

    reported = (finals[0].payload or {}).get("last_sequence") if len(finals) == 1 else None
    last_sequence = reported if isinstance(reported, dict) else {}

    unknown = False

    for producer, by_number in numbers.items():
        last = last_sequence.get(producer)

        if not isinstance(last, int) or isinstance(last, bool):
            unknown = True
            continue

        present = set(by_number)

        if any(number > last for number in present):
            contradictions.add(NUMBER_ABOVE_LAST)

        if sum(1 for number in present if 1 <= number <= last) < last:
            missing.add(SEQUENCE_MISSING)

    for producer, last in last_sequence.items():
        if producer not in numbers and isinstance(last, int) and last >= 1:
            missing.add(PRODUCER_MISSING)

    if contradictions:
        return CompletenessAssessment(
            Completeness.CONTRADICTORY, frozenset(contradictions)
        )
    if missing:
        return CompletenessAssessment(Completeness.INCOMPLETE, frozenset(missing))
    if unknown:
        return CompletenessAssessment(Completeness.UNKNOWN)
    return CompletenessAssessment(Completeness.COMPLETE)


__all__ = [
    "Completeness",
    "CompletenessAssessment",
    "EVENTS_REFUSED_BY_LIMIT",
    "MULTIPLE_RUN_STARTED",
    "SEQUENCE_REUSED",
    "assess_completeness",
    "compute_completeness",
]
