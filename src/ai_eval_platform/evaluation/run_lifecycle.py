from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationSuccess,
)
from ai_eval_platform.schemas.events.common import (
    PRODUCER_SCHEMA_VERSION,
    EventType,
    EvidenceBasis,
)
from ai_eval_platform.schemas.events.lifecycle_events import (
    ERROR_TYPE_PATTERN,
    WORKER_PRODUCER,
    StopReason,
)
from ai_eval_platform.storage.agent_call_attempts import close_lost_attempts
from ai_eval_platform.storage.coverage_gaps import record_failed_call
from ai_eval_platform.storage.models import Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from .agent_stop import claimed_stop_code_of
from .errors import EvaluationExecutionError

PLATFORM_SYSTEM_ID = "ai-eval-platform"
RUN_STATUS_RUNNING = "running"
RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_FAILED = "failed"
EXECUTION_METADATA_KEY = "evaluation_execution_id"

_VALIDATOR = EventValidator()
_ERROR_TYPE = re.compile(ERROR_TYPE_PATTERN)
_TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")


class EventContractViolation(ValueError):
    def __init__(
        self, event_type: str, message: str, *, code: str, raw_payload: bytes
    ) -> None:
        super().__init__(f"{event_type} breaks the event contract: {message}")
        self.event_type = event_type
        self.reason = message
        self.code = code
        self.raw_payload = raw_payload


def agent_producer(agent_id: str) -> str:
    return f"agent:{agent_id}"


def started_event_id(run_id: str) -> str:
    return f"{run_id}:started"


def final_event_id(run_id: str) -> str:
    return f"{run_id}:final"


def safe_error_type(error: BaseException) -> str | None:
    name = type(error).__name__
    return name if len(name) <= 128 and _ERROR_TYPE.match(name) else None


def stop_reason_for(error: BaseException) -> StopReason:
    reason = getattr(error, "stop_reason", None)

    if isinstance(reason, StopReason):
        return reason
    if not isinstance(error, Exception):
        return StopReason.CANCELLED
    if isinstance(error, TimeoutError):
        return StopReason.TIMEOUT
    return StopReason.AGENT_ERROR


def trace_id_from(traceparent: str | None) -> str | None:
    match = _TRACEPARENT.match(traceparent or "")
    return match.group(1) if match else None


def aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def validated_event(document: Mapping[str, Any]) -> Any:
    raw = json.dumps(
        {key: value for key, value in document.items() if value is not None},
        default=str,
    ).encode("utf-8")
    result = _VALIDATOR.validate(raw)

    if not isinstance(result, ValidationSuccess):
        raise EventContractViolation(
            str(document.get("event_type")),
            result.message,
            code=result.code.value,
            raw_payload=raw,
        )

    return result.event


def envelope(
    *,
    event_id: str,
    run_id: str,
    event_type: str,
    occurred_at: datetime,
    payload: Mapping[str, Any],
    producer_id: str,
    evidence_basis: EvidenceBasis,
    system_id: str,
    system_version: str,
    sequence_number: int,
    parent_event_id: str | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "schema_version": PRODUCER_SCHEMA_VERSION,
        "system_id": system_id,
        "system_version": system_version,
        "run_id": run_id,
        "event_type": event_type,
        "timestamp": aware(occurred_at).isoformat(),
        "payload": dict(payload),
        "sequence_number": sequence_number,
        "parent_event_id": parent_event_id,
        "producer_id": producer_id,
        "evidence_basis": evidence_basis.value,
        "trace_id": trace_id,
    }


def store(
    session: Any,
    document: Mapping[str, Any],
    *,
    keep_payload: bool = False,
) -> str:
    event = validated_event(document)
    EventRepository(session).insert_from_envelope(
        event, payload=dict(document["payload"]) if keep_payload else None
    )
    return str(event.event_id)


def locked_run(session: Any, run_id: str) -> Run | None:
    return session.execute(
        select(Run)
        .where(Run.run_id == run_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def next_worker_sequence(session: Any, run_id: str) -> int:
    return EventRepository(session).next_sequence_number(run_id, WORKER_PRODUCER)


def fail_open_run(
    session: Any,
    run_id: str,
    *,
    stop_reason: StopReason,
    ended_at: datetime,
    error: BaseException | None = None,
    system_id: str | None = None,
    system_version: str | None = None,
    trace_id: str | None = None,
    report_last_sequence: bool = True,
    agent_last_sequence: Mapping[str, int] | None = None,
) -> bool:
    run = locked_run(session, run_id)

    if run is None or run.status != RUN_STATUS_RUNNING:
        return False

    started = session.get(Event, started_event_id(run_id))
    resolved_system_id = system_id or (
        started.system_id if started is not None else PLATFORM_SYSTEM_ID
    )
    resolved_version = (
        system_version
        or (started.system_version if started is not None else None)
        or run.agent_version_id
        or "unknown"
    )
    sequence = next_worker_sequence(session, run_id)
    payload: dict[str, Any] = {"stop_reason": stop_reason.value}

    if error is not None:
        payload["error_type"] = safe_error_type(error)
    claimed = claimed_stop_code_of(error)
    if claimed is not None:
        payload["claimed_stop_code"] = claimed.value
    if report_last_sequence:
        payload["last_sequence"] = {
            WORKER_PRODUCER: sequence,
            **(agent_last_sequence or {}),
        }

    run.status = RUN_STATUS_FAILED
    run.error_type = None if error is None else type(error).__name__[:255]
    run.completed_at = ended_at
    session.flush()

    store(
        session,
        envelope(
            event_id=final_event_id(run_id),
            run_id=run_id,
            event_type=EventType.RUN_FAILED.value,
            occurred_at=ended_at,
            payload=payload,
            producer_id=WORKER_PRODUCER,
            evidence_basis=EvidenceBasis.OBSERVED,
            system_id=resolved_system_id,
            system_version=resolved_version,
            sequence_number=sequence,
            parent_event_id=_last_worker_event_id(session, run_id),
            trace_id=trace_id,
        ),
    )
    return True


def _last_worker_event_id(session: Any, run_id: str) -> str | None:
    return session.scalar(
        select(Event.event_id)
        .where(Event.run_id == run_id, Event.producer_id == WORKER_PRODUCER)
        .order_by(Event.sequence_number.desc(), Event.event_id.desc())
        .limit(1)
    )


def close_lost_runs(
    session: Any, execution_ids: Iterable[str], *, now: datetime
) -> tuple[str, ...]:
    wanted = tuple(dict.fromkeys(str(item) for item in execution_ids))

    if not wanted:
        return ()

    candidates = session.scalars(
        select(Run.run_id)
        .where(
            Run.status == RUN_STATUS_RUNNING,
            Run.metadata_json[EXECUTION_METADATA_KEY].as_string().in_(wanted),
        )
        .order_by(Run.run_id)
    ).all()

    return tuple(
        str(run_id)
        for run_id in candidates
        if _close_lost_run(session, str(run_id), now=now)
    )


def _close_lost_run(session: Any, run_id: str, *, now: datetime) -> bool:
    closed = fail_open_run(
        session,
        run_id,
        stop_reason=StopReason.WORKER_LOST,
        ended_at=now,
        report_last_sequence=False,
    )

    if closed:
        close_lost_attempts(session, run_id, found_at=aware(now))
        record_failed_call(session, session.get(Run, run_id))
    return closed


def run_closed_elsewhere(run_id: str) -> EvaluationExecutionError:
    return EvaluationExecutionError(
        f"Run '{run_id}' was closed by another worker before its answer was "
        "recorded; the answer is discarded."
    )


__all__ = [
    "EXECUTION_METADATA_KEY",
    "EventContractViolation",
    "PLATFORM_SYSTEM_ID",
    "RUN_STATUS_COMPLETED",
    "RUN_STATUS_FAILED",
    "RUN_STATUS_RUNNING",
    "WORKER_PRODUCER",
    "agent_producer",
    "aware",
    "close_lost_runs",
    "envelope",
    "fail_open_run",
    "final_event_id",
    "locked_run",
    "next_worker_sequence",
    "run_closed_elsewhere",
    "safe_error_type",
    "started_event_id",
    "stop_reason_for",
    "store",
    "trace_id_from",
    "validated_event",
]
