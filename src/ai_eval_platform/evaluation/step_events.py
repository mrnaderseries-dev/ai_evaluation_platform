from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from ai_eval_platform.ingestion.event_validator import ValidationCode
from ai_eval_platform.schemas.events.common import EventType, TimeBasis
from ai_eval_platform.schemas.events.unregistered_events import is_namespaced_event_type
from ai_eval_platform.storage.coverage_gaps import (
    STAGE_AGENT_OUTPUT,
    GapKind,
    GapOccurrence,
)
from ai_eval_platform.storage.models import Event

from .run_lifecycle import EventContractViolation, aware, validated_event

ALLOWED_STEP_TYPES = frozenset(
    {
        EventType.MODEL_CALLED,
        EventType.MODEL_OUTPUT,
        EventType.TOOL_CALLED,
        EventType.TOOL_COMPLETED,
        EventType.RETRIEVAL_STARTED,
        EventType.RETRIEVAL_COMPLETED,
        EventType.ERROR,
        EventType.RECOVERY_ATTEMPTED,
        EventType.RECOVERY_COMPLETED,
        EventType.CONTEXT_ASSEMBLED,
        EventType.CONTEXT_RESOURCE_USED,
        EventType.CONTEXT_UPDATED,
        EventType.AGENT_ACTION,
        EventType.VERIFICATION_ATTEMPTED,
        EventType.COUNTER_EVIDENCE_REQUESTED,
        EventType.ANSWER_REVISED,
        EventType.ABSTENTION,
        EventType.BEHAVIOR_PATTERN_DETECTED,
        EventType.PLAN_CREATED,
        EventType.PLAN_CHANGED,
        EventType.MEMORY_READ,
        EventType.MEMORY_WRITTEN,
    }
)
AGENT_FIELDS = frozenset(
    {
        "event_id",
        "event_type",
        "timestamp",
        "sequence_number",
        "parent_event_id",
        "derived_from",
        "payload",
    }
)
PLATFORM_FIELDS = (
    "run_id",
    "producer_id",
    "evidence_basis",
    "system_id",
    "system_version",
    "schema_version",
    "trace_id",
)
TIME_TOLERANCE = timedelta(seconds=5)
MAX_SEQUENCE_NUMBER = 2**31 - 1
MAX_EVENT_ID_LENGTH = Event.__table__.c.event_id.type.length

TYPE_NOT_ALLOWED = "EVENT_TYPE_NOT_ALLOWED"
PLATFORM_FIELD = "FIELD_SET_BY_PLATFORM"
UNKNOWN_FIELD = "UNKNOWN_FIELD"
EVENT_ID_REUSED = "EVENT_ID_REUSED"
PARENT_NOT_FOUND = "PARENT_NOT_FOUND"
PARENT_CYCLE = "PARENT_CYCLE"
BEFORE_REQUEST = "timestamp.BEFORE_REQUEST"
AFTER_ANSWER = "timestamp.AFTER_ANSWER"
INVALID_ENVELOPE = ValidationCode.INVALID_ENVELOPE.value

_ALLOWED_NAMES = frozenset(item.value for item in ALLOWED_STEP_TYPES)


def _raw(entry: Any) -> bytes:
    try:
        return json.dumps(entry, default=str).encode("utf-8")
    except (ValueError, RecursionError):
        return b""


def _refuse(index: int, entry: Any, code: str, message: str) -> EventContractViolation:
    return EventContractViolation(
        f"events[{index}]", message, code=code, raw_payload=_raw(entry)
    )


def _is_event_id(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_EVENT_ID_LENGTH
        and value.isprintable()
    )


def _checked_time(index: int, entry: Mapping[str, Any], started_at: datetime) -> str:
    value = entry.get("timestamp")
    payload = entry.get("payload")

    if value is None:
        if (
            isinstance(payload, Mapping)
            and payload.get("time_basis") == TimeBasis.UNKNOWN.value
        ):
            return aware(started_at).isoformat()
        raise _refuse(
            index,
            entry,
            INVALID_ENVELOPE,
            "timestamp is missing; send payload.time_basis UNKNOWN when the time "
            "is not known",
        )

    try:
        moment = datetime.fromisoformat(value)
        moment.astimezone(timezone.utc)
        known = moment.utcoffset() is not None
    except (TypeError, ValueError, OverflowError):
        known = False

    if not known:
        raise _refuse(
            index,
            entry,
            INVALID_ENVELOPE,
            "timestamp must be an ISO 8601 text with a timezone",
        )
    return value


def _document(
    index: int, entry: Any, base: Mapping[str, Any], started_at: datetime
) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise _refuse(
            index, entry, ValidationCode.NOT_A_JSON_OBJECT.value, "it is not an object"
        )

    if set(entry) - AGENT_FIELDS - set(PLATFORM_FIELDS):
        raise _refuse(
            index,
            entry,
            UNKNOWN_FIELD,
            "it has a field other than " + ", ".join(sorted(AGENT_FIELDS)),
        )

    for name in PLATFORM_FIELDS:
        if entry.get(name) is not None and entry[name] != base[name]:
            raise _refuse(
                index,
                entry,
                PLATFORM_FIELD,
                f"{name} is set by the platform and was sent with another value",
            )

    name = entry.get("event_type")

    if not isinstance(name, str) or (
        name not in _ALLOWED_NAMES
        and (name.endswith("\n") or not is_namespaced_event_type(name))
    ):
        raise _refuse(
            index, entry, TYPE_NOT_ALLOWED, "event_type is not a step an agent may report"
        )

    try:
        json.dumps(entry, allow_nan=False)
    except (ValueError, RecursionError):
        raise _refuse(
            index,
            entry,
            ValidationCode.INVALID_JSON.value,
            "it holds a value that JSON cannot carry",
        ) from None

    if not _is_event_id(entry.get("event_id")):
        raise _refuse(
            index,
            entry,
            INVALID_ENVELOPE,
            f"event_id must be a printable text of 1 to {MAX_EVENT_ID_LENGTH} characters",
        )

    parent = entry.get("parent_event_id")

    if parent is not None and not _is_event_id(parent):
        raise _refuse(index, entry, INVALID_ENVELOPE, "parent_event_id is not an event id")

    number = entry.get("sequence_number")

    if (
        isinstance(number, bool)
        or not isinstance(number, int)
        or not 0 <= number <= MAX_SEQUENCE_NUMBER
    ):
        raise _refuse(
            index,
            entry,
            INVALID_ENVELOPE,
            f"sequence_number must be a whole number from 0 to {MAX_SEQUENCE_NUMBER}",
        )

    payload = entry.get("payload")
    document = {
        **base,
        "event_id": entry["event_id"],
        "event_type": name,
        "timestamp": _checked_time(index, entry, started_at),
        "sequence_number": number,
        "parent_event_id": parent,
        "derived_from": entry.get("derived_from"),
        "payload": {} if payload is None else payload,
    }

    try:
        validated_event(document)
    except EventContractViolation as exc:
        raise EventContractViolation(
            f"events[{index}]", exc.reason, code=exc.code, raw_payload=exc.raw_payload
        ) from None
    return document


def step_documents(
    entries: Sequence[Any],
    *,
    base: Mapping[str, Any],
    started_at: datetime,
    reserved_ids: Collection[str],
    stored_ids: Collection[str],
) -> list[dict[str, Any]]:
    documents: dict[str, dict[str, Any]] = {}
    positions: dict[str, int] = {}

    for index, entry in enumerate(entries):
        document = _document(index, entry, base, started_at)
        event_id = document["event_id"]

        if event_id in reserved_ids or documents.get(event_id, document) != document:
            raise _refuse(
                index, entry, EVENT_ID_REUSED, "event_id already names another event"
            )
        documents[event_id] = document
        positions.setdefault(event_id, index)

    children: dict[str, list[str]] = {}
    ready: list[str] = []

    for event_id, document in documents.items():
        parent = document["parent_event_id"]

        if parent in documents:
            children.setdefault(parent, []).append(event_id)
        elif parent is None or parent in stored_ids:
            ready.append(event_id)
        else:
            raise _refuse(
                positions[event_id],
                entries[positions[event_id]],
                PARENT_NOT_FOUND,
                "parent_event_id names no event of this run",
            )

    ordered: list[dict[str, Any]] = []

    while ready:
        event_id = ready.pop()
        ordered.append(documents[event_id])
        ready.extend(children.get(event_id, ()))

    if len(ordered) != len(documents):
        placed = {document["event_id"] for document in ordered}
        index = min(positions[key] for key in documents if key not in placed)
        raise _refuse(
            index, entries[index], PARENT_CYCLE, "parent_event_id leads back to the event"
        )
    return ordered


def time_gaps(
    documents: Iterable[Mapping[str, Any]],
    *,
    requested_at: datetime,
    answered_at: datetime,
) -> list[GapOccurrence]:
    earliest = aware(requested_at) - TIME_TOLERANCE
    latest = aware(answered_at) + TIME_TOLERANCE
    gaps: list[GapOccurrence] = []

    for document in documents:
        moment = datetime.fromisoformat(document["timestamp"])

        if earliest <= moment <= latest:
            continue
        gaps.append(
            GapOccurrence(
                kind=GapKind.FIELD_MISSING,
                code=BEFORE_REQUEST if moment < earliest else AFTER_ANSWER,
                stage=STAGE_AGENT_OUTPUT,
                source_key=document["event_id"],
            )
        )
    return gaps


def _counts(documents: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    counts = {"tool_calls": 0, "model_calls": 0}
    resources: set[str] = set()
    sources: set[str] = set()

    for document in documents:
        name, payload = document["event_type"], document["payload"]

        if name == EventType.TOOL_CALLED.value:
            counts["tool_calls"] += 1
        elif name == EventType.MODEL_OUTPUT.value:
            counts["model_calls"] += 1
        elif name == EventType.CONTEXT_ASSEMBLED.value:
            resources.update(
                item["resource_id"] for item in payload.get("resources") or ()
            )
            citations = payload.get("citations")

            for item in citations if isinstance(citations, list) else ():
                source = item.get("source") if isinstance(item, Mapping) else item

                if isinstance(source, str):
                    sources.add(source)

    return {
        **counts,
        "context_resources": len(resources),
        "citations": len(sources),
    }


def total_gaps(
    documents: Iterable[Mapping[str, Any]],
    sent: Mapping[str, Sequence[Any]],
    *,
    run_id: str,
) -> list[GapOccurrence]:
    counts = _counts(documents)
    distinct = {"context_resources", "citations"}
    return [
        GapOccurrence(
            kind=GapKind.TOTALS_MISMATCH,
            code=f"{name.upper()}_DIFFER",
            stage=STAGE_AGENT_OUTPUT,
            source_key=run_id,
        )
        for name, items in sent.items()
        if (len(set(items)) if name in distinct else len(items)) != counts[name]
    ]


__all__ = [
    "ALLOWED_STEP_TYPES",
    "EVENT_ID_REUSED",
    "TIME_TOLERANCE",
    "step_documents",
    "time_gaps",
    "total_gaps",
]
