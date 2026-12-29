from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.lifecycle_events import (
    WORKER_PRODUCER,
    ClaimedStopCode,
    StopReason,
)
from ai_eval_platform.storage.event_order import order_events, producer_of

EMPTY_ANSWER = "EMPTY_ANSWER"
UNAVAILABLE_CAUSES = frozenset({"UNAVAILABLE", "TIMEOUT", "RATE_LIMITED"})
MODEL_COMPONENT = "model"


class Responsibility(StrEnum):
    UNKNOWN = "UNKNOWN"
    OUTSIDE_AGENT_CLAIMED = "OUTSIDE_AGENT_CLAIMED"


@dataclass(frozen=True)
class AgentStop:
    code: str
    supported: bool | None
    responsibility: Responsibility


def _causes(error: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()

    while error is not None and id(error) not in seen:
        yield error
        seen.add(id(error))
        error = error.__cause__


def claimed_stop_code_of(error: BaseException | None) -> ClaimedStopCode | None:
    for cause in _causes(error):
        code = getattr(cause, "claimed_stop_code", None)

        if isinstance(code, ClaimedStopCode):
            return code

    return None


def never_repeated(error: BaseException | None) -> bool:
    return claimed_stop_code_of(error) is not None or any(
        getattr(cause, "stop_reason", None) is StopReason.STEP_LIMIT
        for cause in _causes(error)
    )


def _type(event: Any) -> Any:
    value = getattr(event, "event_type", None)
    return getattr(value, "value", value)


def _payload(event: Any) -> Mapping[str, Any]:
    payload = getattr(event, "payload", None)
    return payload if isinstance(payload, Mapping) else {}


def _model_was_unavailable(steps: Sequence[Any]) -> bool:
    called = supported = False

    for event in steps:
        kind, payload = _type(event), _payload(event)

        if kind == EventType.MODEL_CALLED.value:
            called = True
        elif kind == EventType.MODEL_OUTPUT.value:
            supported = False
        elif (
            kind == EventType.ERROR.value
            and called
            and payload.get("component") == MODEL_COMPONENT
            and payload.get("error_type") in UNAVAILABLE_CAUSES
        ):
            supported = True

    return supported


def _a_tool_was_unavailable(steps: Sequence[Any]) -> bool:
    called: set[tuple[Any, Any]] = set()
    unavailable: set[Any] = set()

    for event in steps:
        kind, payload = _type(event), _payload(event)
        tool = payload.get("tool_name")
        call = (payload.get("call_id"), tool)

        if kind == EventType.TOOL_CALLED.value:
            called.add(call)
        elif kind == EventType.TOOL_COMPLETED.value:
            if payload.get("success") is True:
                unavailable.discard(tool)
            elif (
                payload.get("success") is False
                and call in called
                and payload.get("error_code") in UNAVAILABLE_CAUSES
            ):
                unavailable.add(tool)

    return bool(unavailable)


_SUPPORT = {
    ClaimedStopCode.MODEL_UNAVAILABLE.value: _model_was_unavailable,
    ClaimedStopCode.TOOL_UNAVAILABLE.value: _a_tool_was_unavailable,
}


def _claimed(code: str, events: Sequence[Any]) -> AgentStop:
    check = _SUPPORT.get(code)

    if check is None:
        return AgentStop(code, None, Responsibility.UNKNOWN)

    order = order_events(
        event for event in events if producer_of(event) != WORKER_PRODUCER
    )
    supported = order.is_total and check(order.events)

    return AgentStop(
        code,
        supported,
        Responsibility.OUTSIDE_AGENT_CLAIMED
        if supported
        else Responsibility.UNKNOWN,
    )


def _answer_is_empty(events: Sequence[Any]) -> bool:
    answers = [
        event
        for event in order_events(events).events
        if _type(event) == EventType.ANSWER_GENERATED.value
    ]

    if not answers:
        return False

    text = _payload(answers[-1]).get("content")
    return text is None or (isinstance(text, str) and not text.strip())


def agent_stop(events: Iterable[Any]) -> AgentStop | None:
    items = list(events)

    for event in items:
        kind, payload = _type(event), _payload(event)
        code = payload.get("claimed_stop_code")

        if kind == EventType.RUN_FAILED.value and code is not None:
            return _claimed(str(code), items)

        if (
            kind == EventType.RUN_COMPLETED.value
            and payload.get("stop_reason") == StopReason.COMPLETED.value
            and _answer_is_empty(items)
        ):
            return AgentStop(EMPTY_ANSWER, None, Responsibility.UNKNOWN)

    return None


__all__ = [
    "EMPTY_ANSWER",
    "UNAVAILABLE_CAUSES",
    "AgentStop",
    "Responsibility",
    "agent_stop",
    "claimed_stop_code_of",
    "never_repeated",
]
