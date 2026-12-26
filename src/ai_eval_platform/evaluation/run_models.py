from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.storage.event_order import order_events


class ModelRelation(str, Enum):
    SAME = "SAME"
    DIFFERENT = "DIFFERENT"
    MIXED = "MIXED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ModelRef:
    name: str
    version: str | None = None
    provider: str | None = None

    def matches(self, other: "ModelRef") -> bool:
        if self.name != other.name:
            return False
        for mine, theirs in (
            (self.version, other.version),
            (self.provider, other.provider),
        ):
            if mine is not None and theirs is not None and mine != theirs:
                return False
        return True


@dataclass(frozen=True)
class RunModelIdentity:
    requested: ModelRef | None
    answered: tuple[ModelRef, ...]
    relation: ModelRelation


def _text(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    return value if isinstance(value, str) and value else None


def _payload(event: Any) -> dict[str, Any]:
    payload = getattr(event, "payload", None)
    return payload if isinstance(payload, dict) else {}


def _requested(events: Iterable[Any]) -> ModelRef | None:
    for event in events:
        if getattr(event, "event_type", None) != EventType.RUN_STARTED.value:
            continue
        payload = _payload(event)
        name = _text(payload, "requested_model_name")
        if name is None:
            return None
        return ModelRef(
            name=name,
            version=_text(payload, "requested_model_version"),
            provider=_text(payload, "requested_model_provider"),
        )
    return None


def _answered(events: Iterable[Any]) -> tuple[ModelRef, ...]:
    seen: list[ModelRef] = []
    for event in events:
        if getattr(event, "event_type", None) != EventType.MODEL_OUTPUT.value:
            continue
        payload = _payload(event)
        name = _text(payload, "model_id")
        if name is None:
            continue
        model = ModelRef(
            name=name,
            version=_text(payload, "model_version"),
            provider=_text(payload, "provider"),
        )
        if model not in seen:
            seen.append(model)
    return tuple(seen)


def run_model_identity(events: Iterable[Any]) -> RunModelIdentity:
    ordered = order_events(list(events)).events
    requested = _requested(ordered)
    answered = _answered(ordered)

    if not answered:
        relation = ModelRelation.UNKNOWN
    elif len(answered) > 1:
        relation = ModelRelation.MIXED
    elif requested is None:
        relation = ModelRelation.UNKNOWN
    elif requested.matches(answered[0]):
        relation = ModelRelation.SAME
    else:
        relation = ModelRelation.DIFFERENT

    return RunModelIdentity(requested=requested, answered=answered, relation=relation)


__all__ = ["ModelRef", "ModelRelation", "RunModelIdentity", "run_model_identity"]
