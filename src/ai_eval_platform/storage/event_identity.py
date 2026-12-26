from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel
from pydantic_core import PydanticUndefined

IDENTITY_FIELDS: tuple[str, ...] = (
    "schema_version",
    "system_id",
    "system_version",
    "run_id",
    "event_type",
    "occurred_at",
    "parent_event_id",
    "correlation_id",
    "causation_id",
    "step_id",
    "producer_id",
    "evidence_basis",
    "trace_id",
    "session_id",
    "derived_from",
    "payload",
)


class EventIdentityConflictError(Exception):
    def __init__(self, event_id: str, fields: tuple[str, ...]) -> None:
        self.event_id = event_id
        self.fields = fields
        super().__init__(
            f"Event '{event_id}' was delivered again with different content "
            f"in: {', '.join(fields)}. The same event_id is a redelivery only "
            "when its content is identical."
        )


def _utc(value: Any) -> Any:
    if not isinstance(value, datetime):
        return value
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


_MISSING = object()


def payload_model(event_type: Any) -> type[BaseModel] | None:
    from ai_eval_platform.ingestion.event_validator import EVENT_MODELS
    from ai_eval_platform.schemas.events.common import EventType

    try:
        event_class = EVENT_MODELS.get(EventType(getattr(event_type, "value", event_type)))
    except ValueError:
        return None

    if event_class is None:
        return None

    annotation = event_class.model_fields["payload"].annotation

    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _declared_default(model: type[BaseModel] | None, key: str) -> Any:
    if model is None:
        return _MISSING

    field = model.model_fields.get(key)

    if field is None:
        return _MISSING
    if field.default_factory is not None:
        return field.default_factory()
    if field.default is PydanticUndefined:
        return _MISSING
    return field.default


def payloads_differ(stored: Any, candidate: Any, event_type: Any) -> bool:
    left = stored or {}
    right = candidate or {}

    if left == right:
        return False
    if not isinstance(left, dict) or not isinstance(right, dict):
        return True

    model = payload_model(event_type)

    for key in left.keys() | right.keys():
        left_value = left.get(key, _MISSING)
        right_value = right.get(key, _MISSING)

        if left_value is _MISSING:
            left_value = _declared_default(model, key)
        if right_value is _MISSING:
            right_value = _declared_default(model, key)

        if left_value is _MISSING or right_value is _MISSING:
            return True
        if left_value != right_value:
            return True

    return False


def differing_fields(
    stored: Any,
    candidate: Any,
    *,
    compare_sequence: bool,
    compare_time: bool = True,
) -> tuple[str, ...]:
    names = IDENTITY_FIELDS + (("sequence_number",) if compare_sequence else ())
    differing: list[str] = []

    for name in names:
        left = getattr(stored, name, None)
        right = getattr(candidate, name, None)

        if name == "occurred_at":
            if not compare_time:
                continue
            left, right = _utc(left), _utc(right)
        elif name == "payload":
            event_type = getattr(stored, "event_type", None)
            if payloads_differ(left, right, event_type):
                differing.append(name)
            continue

        if left != right:
            differing.append(name)

    return tuple(differing)


def timestamp_supplied(envelope: Any) -> bool:
    if getattr(envelope, "timestamp", None) is None:
        return False

    supplied = getattr(envelope, "model_fields_set", None)

    if supplied is None:
        return True
    return "timestamp" in supplied


__all__ = [
    "EventIdentityConflictError",
    "IDENTITY_FIELDS",
    "differing_fields",
    "payload_model",
    "payloads_differ",
    "timestamp_supplied",
]
