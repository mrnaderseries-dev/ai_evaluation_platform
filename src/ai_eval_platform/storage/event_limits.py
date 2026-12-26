from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.lifecycle_events import (
    FINAL_EVENT_TYPES,
    WORKER_PRODUCER,
)

EVENT_LIMIT_CODE = "EVENT_LIMIT_EXCEEDED"
PAYLOAD_LIMIT_CODE = "PAYLOAD_LIMIT_EXCEEDED"

WORKER_LIFECYCLE_TYPES = FINAL_EVENT_TYPES | {EventType.RUN_STARTED.value}


@dataclass(frozen=True)
class RunLimits:
    max_events: int | None = None
    max_payload_bytes: int | None = None

    @property
    def is_set(self) -> bool:
        return self.max_events is not None or self.max_payload_bytes is not None


class EventLimitExceededError(Exception):
    def __init__(self, run_id: str, *, code: str, message: str) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.code = code


def is_worker_lifecycle(event: Any) -> bool:
    return (
        event.producer_id == WORKER_PRODUCER
        and event.event_type in WORKER_LIFECYCLE_TYPES
    )


def payload_size(payload: Any) -> int:
    text = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))
    return len(text.encode("utf-8", errors="surrogatepass"))


def sent_payload(envelope: Any, payload: Any = None) -> Any:
    if payload is not None:
        return payload

    sent = getattr(envelope, "payload", None)

    if hasattr(sent, "model_dump"):
        return sent.model_dump(mode="json", exclude_unset=True)
    return sent


def refuse_large_payload(run_id: str, payload: Any, limits: RunLimits) -> None:
    if limits.max_payload_bytes is None:
        return

    size = payload_size(payload)

    if size > limits.max_payload_bytes:
        raise EventLimitExceededError(
            run_id,
            code=PAYLOAD_LIMIT_CODE,
            message=(
                f"The payload has {size} bytes; the agent profile allows "
                f"{limits.max_payload_bytes}."
            ),
        )


def refuse_event_above_count(run_id: str, limits: RunLimits, stored: int) -> None:
    if limits.max_events is not None and stored >= limits.max_events:
        raise EventLimitExceededError(
            run_id,
            code=EVENT_LIMIT_CODE,
            message=(
                f"The run already has {stored} events; the agent profile allows "
                f"{limits.max_events}."
            ),
        )


__all__ = [
    "EVENT_LIMIT_CODE",
    "EventLimitExceededError",
    "PAYLOAD_LIMIT_CODE",
    "RunLimits",
    "is_worker_lifecycle",
    "payload_size",
    "refuse_event_above_count",
    "refuse_large_payload",
    "sent_payload",
]
