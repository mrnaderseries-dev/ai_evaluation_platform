from __future__ import annotations

import copy
import threading
from datetime import datetime, timezone
from typing import Any

MAX_EVENT_ID_LENGTH = 64
SEQUENCE_DIGITS_RESERVED = 6
MAX_RUN_ID_LENGTH = MAX_EVENT_ID_LENGTH - SEQUENCE_DIGITS_RESERVED - 1


class EventRecorder:
    def __init__(self, run_id: str, started_event_id: str) -> None:
        self._run_id = run_id
        self._last_event_id = started_event_id
        self._events: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def record(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        parent_event_id: str | None = None,
        derived_from: list[str] | None = None,
    ) -> str:
        with self._lock:
            sequence_number = len(self._events) + 1
            event_id = f"{self._run_id}:{sequence_number}"
            event: dict[str, Any] = {
                "event_id": event_id,
                "event_type": event_type,
                "timestamp": datetime.now(timezone.utc).isoformat(
                    timespec="microseconds"
                ),
                "sequence_number": sequence_number,
                "parent_event_id": parent_event_id or self._last_event_id,
                "payload": copy.deepcopy(payload),
            }

            if derived_from is not None:
                event["derived_from"] = list(derived_from)

            self._events.append(event)
            self._last_event_id = event_id
            return event_id

    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._events)
