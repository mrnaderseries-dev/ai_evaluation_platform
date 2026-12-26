from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Iterable

from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.lifecycle_events import FINAL_EVENT_TYPES
from ai_eval_platform.storage.event_order import producer_of
from ai_eval_platform.storage.models import Event

from .canonical import canonical_value, dedup_steps
from .models import (
    FinalAnswer,
    HesitationKind,
    RunInput,
    RunProfile,
    RunStep,
    StopReason,
    Visibility,
)

KNOWN_EVENT_TYPES = frozenset(member.value for member in EventType)

HESITATION_KINDS = {
    EventType.VERIFICATION_ATTEMPTED.value: HesitationKind.VERIFICATION,
    EventType.COUNTER_EVIDENCE_REQUESTED.value: HesitationKind.COUNTER_EVIDENCE,
    EventType.ANSWER_REVISED.value: HesitationKind.ANSWER_REVISION,
    EventType.ABSTENTION.value: HesitationKind.ABSTENTION,
}


class MappingError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class MappedRun:
    run_input: RunInput
    limitations: list[str]
    unmapped_event_ids: list[str]


def _event_type(event: Event) -> str:
    value = getattr(event, "event_type", "")
    if isinstance(value, EventType):
        return value.value
    return str(value)


def _payload(event: Event) -> dict[str, Any]:
    value = getattr(event, "payload", None)
    return value if isinstance(value, dict) else {}


def _unknown_fields(payload: dict[str, Any]) -> set[str]:
    value = payload.get("unknown_fields")
    if not isinstance(value, (list, tuple, set, frozenset)):
        return set()
    return {item for item in value if isinstance(item, str)}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _event_id(event: Event) -> str:
    return str(getattr(event, "event_id", ""))


def _sequence(event: Event) -> int | None:
    value = getattr(event, "sequence_number", None)
    return value if isinstance(value, int) else None


def _parent(event: Event) -> str | None:
    value = getattr(event, "parent_event_id", None)
    return value if isinstance(value, str) and value else None


def _event_key(event: Event) -> tuple[Any, ...]:
    sequence = _sequence(event)
    return (
        str(getattr(event, "run_id", "")),
        str(getattr(event, "producer_id", "") or ""),
        -1 if sequence is None else sequence,
        _event_id(event),
        _parent(event) or "",
        _event_type(event),
        canonical_value(_payload(event)),
    )


def _unique_events(events: Iterable[Event]) -> tuple[Event, ...]:
    selected: dict[Any, tuple[tuple[Any, ...], Event]] = {}
    for event in events:
        identifier = getattr(event, "event_id", None)
        key = _event_key(event)
        previous = selected.get(identifier)
        if previous is None or key < previous[0]:
            selected[identifier] = (key, event)
    return tuple(
        item[1] for item in sorted(selected.values(), key=lambda item: item[0])
    )


def _step_base(event: Event, step_type: str) -> dict[str, Any]:
    return {
        "event_id": _event_id(event),
        "producer": producer_of(event),
        "sequence": _sequence(event),
        "parent": _parent(event),
        "step_type": step_type,
    }


def _call_arguments(
    event: Event,
) -> tuple[str | None, bool, Any]:
    payload = _payload(event)
    unknown = _unknown_fields(payload)
    call_id = _text(payload.get("call_id"))
    arguments = payload.get("arguments")
    reported = (
        "arguments" in payload
        and "arguments" not in unknown
        and arguments is not None
    )
    return call_id, reported, deepcopy(arguments) if reported else None


def _call_step(event: Event) -> RunStep:
    payload = _payload(event)
    unknown = _unknown_fields(payload)
    call_id, reported, arguments = _call_arguments(event)
    values = _step_base(event, _event_type(event))
    values.update(
        {
            "tool_name": (
                None
                if "tool_name" in unknown
                else _text(payload.get("tool_name"))
            ),
            "arguments": arguments if reported else None,
            "arguments_reported": reported,
            "result": None,
            "result_reported": False,
            "success": None,
            "success_reported": False,
            "error_code": None,
        }
    )
    return RunStep(**values)


def _completed_step(
    event: Event,
    call_index: dict[str, list[tuple[bool, Any]]],
    limitations: list[str],
) -> RunStep:
    payload = _payload(event)
    unknown = _unknown_fields(payload)
    call_id = _text(payload.get("call_id"))
    matches = call_index.get(call_id, []) if call_id is not None else []
    arguments_reported = False
    if not matches:
        limitations.append(
            f"{_event_id(event)}:tool_completed.arguments_missing"
        )
        arguments: Any = {}
    elif len(matches) > 1:
        limitations.append(
            f"{_event_id(event)}:tool_completed.arguments_ambiguous"
        )
        arguments = {}
    else:
        reported, matched_arguments = matches[0]
        if reported:
            arguments_reported = True
            arguments = deepcopy(matched_arguments)
        else:
            limitations.append(
                f"{_event_id(event)}:tool_completed.arguments_unreported"
            )
            arguments = {}

    result_value = payload.get("result")
    result_reported = (
        "result" in payload
        and "result" not in unknown
        and result_value is not None
    )
    success_value = payload.get("success")
    success_reported = (
        "success" in payload
        and "success" not in unknown
        and isinstance(success_value, bool)
    )
    error_value = payload.get("error_code")
    error_code = (
        error_value
        if "error_code" not in unknown
        and isinstance(error_value, str)
        and error_value
        else None
    )

    values = _step_base(event, _event_type(event))
    values.update(
        {
            "tool_name": (
                None
                if "tool_name" in unknown
                else _text(payload.get("tool_name"))
            ),
            "arguments": arguments,
            "arguments_reported": arguments_reported,
            "result": deepcopy(result_value) if result_reported else None,
            "result_reported": result_reported,
            "success": success_value if success_reported else None,
            "success_reported": success_reported,
            "error_code": error_code,
        }
    )
    return RunStep(**values)


def _hesitation_step(event: Event) -> RunStep:
    event_type = _event_type(event)
    values = _step_base(event, event_type)
    values.update(
        {
            "tool_name": None,
            "arguments": None,
            "result": None,
            "result_reported": False,
            "success": None,
            "success_reported": False,
            "error_code": None,
            "hesitation_kind": HESITATION_KINDS[event_type],
        }
    )
    return RunStep(**values)


def _citations(events: tuple[Event, ...]) -> tuple[str, ...] | None:
    present = False
    seen: set[str] = set()
    sources: list[str] = []
    for event in events:
        if _event_type(event) != EventType.CONTEXT_ASSEMBLED.value:
            continue
        payload = _payload(event)
        entries = payload.get("citations")
        if not isinstance(entries, list):
            continue
        present = True
        for entry in entries:
            source: str | None = None
            if isinstance(entry, str):
                source = entry.strip()
            elif isinstance(entry, dict):
                value = entry.get("source")
                if isinstance(value, str):
                    source = value.strip()
            if source and source not in seen:
                seen.add(source)
                sources.append(source)
    if not present:
        return None
    return tuple(sources)


def _final_answer_event_id(
    events: tuple[Event, ...], final: Event
) -> str | None:
    answers = [
        event
        for event in events
        if _event_type(event) == EventType.ANSWER_GENERATED.value
    ]
    if not answers:
        return None
    answer_ids = {_event_id(event) for event in answers}
    parent = _parent(final)
    if parent is not None and parent in answer_ids:
        return parent
    if len(answers) == 1:
        return _event_id(answers[0])
    chosen = max(
        answers,
        key=lambda event: (
            -1 if _sequence(event) is None else _sequence(event),
            _event_id(event),
        ),
    )
    return _event_id(chosen)


def _stop_reason(event: Event) -> StopReason:
    payload = _payload(event)
    if "stop_reason" not in payload or payload.get("stop_reason") is None:
        raise MappingError("MISSING_STOP_REASON")
    value = payload.get("stop_reason")
    if isinstance(value, StopReason):
        return value
    if not isinstance(value, str):
        raise MappingError("INVALID_STOP_REASON")
    try:
        return StopReason(value)
    except ValueError:
        raise MappingError("INVALID_STOP_REASON") from None


def from_events(
    events: Iterable[Event],
    *,
    profile: RunProfile,
    visibility: Visibility,
) -> MappedRun:
    unique = _unique_events(events)
    run_ids = {
        str(getattr(event, "run_id", "")) for event in unique
    }
    if len(run_ids) > 1:
        raise MappingError("MIXED_RUNS")

    finals = [
        event for event in unique if _event_type(event) in FINAL_EVENT_TYPES
    ]
    if not finals:
        raise MappingError("NO_FINAL_EVENT")
    if len(finals) > 1:
        raise MappingError("MULTIPLE_FINAL_EVENTS")
    final = finals[0]
    stop_reason = _stop_reason(final)

    unmapped_event_ids = sorted(
        {
            _event_id(event)
            for event in unique
            if _event_type(event) not in KNOWN_EVENT_TYPES
        }
    )

    call_index: dict[str, list[tuple[bool, Any]]] = {}
    for event in unique:
        if _event_type(event) != EventType.TOOL_CALLED.value:
            continue
        call_id, reported, arguments = _call_arguments(event)
        if call_id is not None:
            call_index.setdefault(call_id, []).append((reported, arguments))

    limitations: list[str] = []
    mapped_steps: list[RunStep] = []
    for event in unique:
        event_type = _event_type(event)
        if event_type == EventType.TOOL_CALLED.value:
            mapped_steps.append(_call_step(event))
        elif event_type == EventType.TOOL_COMPLETED.value:
            mapped_steps.append(
                _completed_step(event, call_index, limitations)
            )
        elif event_type in HESITATION_KINDS:
            mapped_steps.append(_hesitation_step(event))

    run_id = str(getattr(unique[0], "run_id", ""))
    cited_source_ids = _citations(unique)
    run_input = RunInput(
        run_id=run_id,
        steps=dedup_steps(tuple(mapped_steps)),
        final_answer=FinalAnswer(
            event_id=_final_answer_event_id(unique, final),
            cited_source_ids=cited_source_ids,
        ),
        stop_reason=stop_reason,
        visibility=visibility,
        profile=profile,
    )
    return MappedRun(
        run_input=run_input,
        limitations=sorted(set(limitations)),
        unmapped_event_ids=unmapped_event_ids,
    )


__all__ = ["MappedRun", "MappingError", "from_events"]
