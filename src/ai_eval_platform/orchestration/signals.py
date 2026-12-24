"""Durable, idempotent persistence of detector signals.

Stage A is only complete when its signals are readable through the established
repository interface, so this module writes through
:class:`PersistedSignalRepository` and returns the *canonical* persisted ids for
each detected signal. A replayed detector run therefore yields the same ids
instead of duplicating signals, and a crash after persistence can be retried
without inventing a second detection.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.monitoring.persistence import (
    signal_dedupe_key,
    signal_to_record,
)
from ai_eval_platform.monitoring.signals.models import Signal
from ai_eval_platform.storage.models import PersistedSignal
from ai_eval_platform.storage.repositories import PersistedSignalRepository


class SignalScopeError(ValueError):
    """A detector returned a signal outside the scope it was executed for."""


def persist_detector_signals(
    session: Session,
    *,
    detector_name: str,
    agent_id: str,
    signals: Sequence[Signal],
    evaluation_run_id: str | None = None,
    run_id: str | None = None,
) -> tuple[str, ...]:
    """Persist ``signals`` and return their canonical persisted ids.

    Every signal must belong to ``agent_id`` and, when the detector ran against
    an evaluation run, must be scoped to that run. Signals that violate either
    boundary are rejected before anything is written: a cross-agent signal is
    an error, not evidence.
    """
    if not isinstance(detector_name, str) or not detector_name.strip():
        raise ValueError("detector_name must be a non-empty string.")

    if not signals:
        return ()

    for signal in signals:
        if signal.agent_id != agent_id:
            raise SignalScopeError(
                f"Detector '{detector_name}' returned signal "
                f"'{signal.signal_id}' for agent '{signal.agent_id}' during a "
                f"run for agent '{agent_id}'."
            )

        if evaluation_run_id is not None and (
            signal.evaluation_run_id != evaluation_run_id
        ):
            raise SignalScopeError(
                f"Detector '{detector_name}' returned signal "
                f"'{signal.signal_id}' scoped to "
                f"{signal.evaluation_run_id!r}, expected evaluation run "
                f"'{evaluation_run_id}'."
            )

        if run_id is not None and signal.run_id != run_id:
            raise SignalScopeError(
                f"Detector '{detector_name}' returned signal "
                f"'{signal.signal_id}' scoped to run {signal.run_id!r}, "
                f"expected '{run_id}'."
            )

    repository = PersistedSignalRepository(session)
    rows: list[PersistedSignal] = []

    for signal in signals:
        record = signal_to_record(signal, detector_name=detector_name)
        rows.append(
            PersistedSignal(
                signal_id=record.signal_id,
                origin=record.origin,
                source_event_id=record.source_event_id,
                source_observation_id=record.source_observation_id,
                projection_version=record.projection_version,
                agent_id=record.agent_id,
                signal_type=record.signal_type,
                scope=record.scope,
                run_id=record.run_id,
                evaluation_run_id=record.evaluation_run_id,
                window_start=record.window_start,
                window_end=record.window_end,
                detected_at=record.detected_at,
                payload=dict(record.payload),
                payload_type=record.payload_type,
                detector_name=detector_name,
                dedupe_key=signal_dedupe_key(record),
            )
        )

    repository.insert_ignore_duplicates(rows)
    canonical = repository.resolve_canonical_rows(rows)

    return tuple(row.signal_id for row in canonical)


def load_signals(
    session: Session,
    signal_ids: Sequence[str],
) -> tuple[Any, ...]:
    """Read signals back through the repository (never from memory)."""
    repository = PersistedSignalRepository(session)
    loaded = []
    for signal_id in signal_ids:
        row = repository.get(str(signal_id))
        if row is not None:
            loaded.append(row)
    return tuple(loaded)


__all__ = [
    "SignalScopeError",
    "load_signals",
    "persist_detector_signals",
]
