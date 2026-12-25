from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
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
    items = list(events)
    numbers: dict[str, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))

    for event in items:
        numbers[producer_of(event)][int(event.sequence_number)].add(str(event.event_id))

    contradictory = _has_repeated_number(numbers)
    finals = [event for event in items if event.event_type in FINAL_EVENT_TYPES]

    if not finals:
        return Completeness.CONTRADICTORY if contradictory else None

    if len(finals) > 1:
        contradictory = True

    called = {
        _call_id(event)
        for event in items
        if event.event_type == EventType.TOOL_CALLED.value
    }
    for event in items:
        if event.event_type == EventType.TOOL_COMPLETED.value:
            call_id = _call_id(event)
            if call_id is not None and call_id not in called:
                contradictory = True

    reported = (finals[0].payload or {}).get("last_sequence") if len(finals) == 1 else None
    last_sequence = reported if isinstance(reported, dict) else {}

    incomplete = False
    unknown = False

    for producer, by_number in numbers.items():
        last = last_sequence.get(producer)

        if not isinstance(last, int) or isinstance(last, bool):
            unknown = True
            continue

        present = set(by_number)

        if any(number > last for number in present):
            contradictory = True

        if set(range(1, last + 1)) - present:
            incomplete = True

    for producer, last in last_sequence.items():
        if producer not in numbers and isinstance(last, int) and last >= 1:
            incomplete = True

    if contradictory:
        return Completeness.CONTRADICTORY
    if incomplete:
        return Completeness.INCOMPLETE
    if unknown:
        return Completeness.UNKNOWN
    return Completeness.COMPLETE


__all__ = ["Completeness", "compute_completeness"]
