from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from ai_eval_platform.evaluation.run_inputs import (
    INPUT_SHA256_METADATA_KEY,
    recorded_input_hashes,
)
from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.lifecycle_events import input_sha256

from .models import Event, Run, utc_now

MAX_DAYS = 36_500
DEFAULT_BATCH_SIZE = 500


@dataclass(frozen=True)
class StoredInputs:
    runs: int
    run_started_events: int


class InputRetention:
    """
    Removes the stored text of old agent inputs and keeps its SHA-256.

    Age is the time the platform stored the row, not a time a producer sent.
    Each batch is one transaction, so an interrupted removal can be repeated.
    """

    def __init__(
        self,
        session_factory: Callable[[], Any],
        *,
        clock: Callable[[], datetime] = utc_now,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")

        self._session_factory = session_factory
        self._clock = clock
        self._batch_size = batch_size

    def count(self, days: int) -> StoredInputs:
        before = self._before(days)

        with self._session_factory() as session:
            return StoredInputs(
                runs=self._total(session, self._runs(before)),
                run_started_events=self._total(session, self._events(before)),
            )

    def remove(self, days: int) -> StoredInputs:
        before = self._before(days)
        return StoredInputs(
            runs=self._in_batches(self._remove_from_runs, before),
            run_started_events=self._in_batches(self._remove_from_events, before),
        )

    def _before(self, days: int) -> datetime:
        if (
            isinstance(days, bool)
            or not isinstance(days, int)
            or not 1 <= days <= MAX_DAYS
        ):
            raise ValueError(f"days must be a whole number from 1 to {MAX_DAYS}")
        return self._clock() - timedelta(days=days)

    @staticmethod
    def _runs(before: datetime) -> Any:
        return select(Run).where(Run.input_text.is_not(None), Run.created_at < before)

    @staticmethod
    def _events(before: datetime) -> Any:
        return select(Event).where(
            Event.event_type == EventType.RUN_STARTED.value,
            Event.payload["input_text"].as_string().is_not(None),
            Event.recorded_at < before,
        )

    @staticmethod
    def _total(session: Any, statement: Any) -> int:
        return int(
            session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        )

    def _in_batches(self, remove: Callable[..., int], before: datetime) -> int:
        total = 0

        while True:
            with self._session_factory() as session:
                removed = remove(session, before)

            if removed == 0:
                return total
            total += removed

    def _remove_from_runs(self, session: Any, before: datetime) -> int:
        runs = session.scalars(
            self._runs(before)
            .order_by(Run.run_id)
            .limit(self._batch_size)
            .with_for_update(key_share=True)
        ).all()
        started: dict[str, list[Event]] = defaultdict(list)

        for event in session.scalars(
            select(Event).where(
                Event.run_id.in_([run.run_id for run in runs]),
                Event.event_type == EventType.RUN_STARTED.value,
            )
        ):
            started[event.run_id].append(event)

        for run in runs:
            if not recorded_input_hashes(run, started[run.run_id]):
                run.metadata_json = {
                    **(run.metadata_json or {}),
                    INPUT_SHA256_METADATA_KEY: input_sha256(run.input_text),
                }
            run.input_text = None

        session.flush()
        return len(runs)

    def _remove_from_events(self, session: Any, before: datetime) -> int:
        events = session.scalars(
            self._events(before)
            .order_by(Event.event_id)
            .limit(self._batch_size)
            .with_for_update(key_share=True)
        ).all()

        for event in events:
            payload = dict(event.payload)
            text = payload["input_text"]

            if not payload.get("input_sha256"):
                payload["input_sha256"] = input_sha256(str(text))
            event.payload = {**payload, "input_text": None}

        session.flush()
        return len(events)


__all__ = ["InputRetention", "MAX_DAYS", "StoredInputs"]
