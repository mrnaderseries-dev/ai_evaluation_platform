from collections.abc import Iterable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .common import (
    PRODUCER_SCHEMA_VERSION,
    AIEvent,
    EventPayload,
    EventType,
    contract_error,
    require_known_or_declared_unknown,
    require_unknown_fields_are_null,
)

Name = Annotated[str, StringConstraints(min_length=1, max_length=255)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class _StrictPayload(EventPayload):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    unknown_fields: list[str] = Field(default_factory=list)


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    step_id: Name
    description: Text | None = None
    unknown_fields: list[str] = Field(default_factory=list)


class PlanCreatedPayload(_StrictPayload):
    plan_id: Name
    steps: list[PlanStep] | None = None


class PlanChangedPayload(_StrictPayload):
    plan_id: Name
    added_steps: list[PlanStep] | None = None
    removed_step_ids: list[Name] | None = None
    reordered_step_ids: list[Name] | None = None
    reason: Text | None = None


class MemoryReadPayload(_StrictPayload):
    memory_key: Name | None = None
    source: Name | None = None
    age_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False, strict=True)
    found: bool | None = Field(default=None, strict=True)


class MemoryWrittenPayload(_StrictPayload):
    memory_key: Name | None = None
    source: Name | None = None
    replaced: bool | None = Field(default=None, strict=True)


def _all_known_or_declared(
    payload: BaseModel,
    names: tuple[str, ...],
    *,
    context: str = "payload",
    may_be_null: tuple[str, ...] = (),
) -> None:
    unknown = payload.unknown_fields

    if any(name not in names for name in unknown):
        raise contract_error(f"{context}.unknown_fields may name only " + ", ".join(names))

    require_unknown_fields_are_null(payload, unknown, context=context)
    require_known_or_declared_unknown(
        payload, names, unknown_fields=unknown, context=context, may_be_null=may_be_null
    )


def _unique(values: Iterable[str] | None, context: str) -> None:
    items = list(values or ())

    if len(items) != len(set(items)):
        raise contract_error(f"{context} names a step more than once")


def _steps_are_exact(steps: list[PlanStep] | None, context: str) -> None:
    for index, step in enumerate(steps or ()):
        _all_known_or_declared(step, ("description",), context=f"{context}[{index}]")
    _unique((step.step_id for step in steps or ()), context)


class _PlanOrMemoryEvent(AIEvent):
    @model_validator(mode="after")
    def needs_schema_1_1(self) -> "_PlanOrMemoryEvent":
        if not self.declares_producer:
            raise contract_error(
                f"{self.event_type.value} needs schema {PRODUCER_SCHEMA_VERSION} or later"
            )
        return self


class PlanCreatedEvent(_PlanOrMemoryEvent):
    event_type: Literal[EventType.PLAN_CREATED] = EventType.PLAN_CREATED
    payload: PlanCreatedPayload

    @model_validator(mode="after")
    def payload_is_exact(self) -> "PlanCreatedEvent":
        _all_known_or_declared(self.payload, ("steps",))
        _steps_are_exact(self.payload.steps, "payload.steps")
        return self


class PlanChangedEvent(_PlanOrMemoryEvent):
    event_type: Literal[EventType.PLAN_CHANGED] = EventType.PLAN_CHANGED
    payload: PlanChangedPayload

    @model_validator(mode="after")
    def payload_is_exact(self) -> "PlanChangedEvent":
        _all_known_or_declared(
            self.payload,
            ("added_steps", "removed_step_ids", "reordered_step_ids", "reason"),
        )
        _steps_are_exact(self.payload.added_steps, "payload.added_steps")
        _unique(self.payload.removed_step_ids, "payload.removed_step_ids")
        _unique(self.payload.reordered_step_ids, "payload.reordered_step_ids")
        return self


class MemoryReadEvent(_PlanOrMemoryEvent):
    event_type: Literal[EventType.MEMORY_READ] = EventType.MEMORY_READ
    payload: MemoryReadPayload

    @model_validator(mode="after")
    def payload_is_exact(self) -> "MemoryReadEvent":
        _all_known_or_declared(
            self.payload,
            ("memory_key", "source", "age_seconds", "found"),
            may_be_null=("source", "age_seconds") if self.payload.found is False else (),
        )
        return self


class MemoryWrittenEvent(_PlanOrMemoryEvent):
    event_type: Literal[EventType.MEMORY_WRITTEN] = EventType.MEMORY_WRITTEN
    payload: MemoryWrittenPayload

    @model_validator(mode="after")
    def payload_is_exact(self) -> "MemoryWrittenEvent":
        _all_known_or_declared(self.payload, ("memory_key", "source", "replaced"))
        return self


__all__ = [
    "MemoryReadEvent",
    "MemoryReadPayload",
    "MemoryWrittenEvent",
    "MemoryWrittenPayload",
    "PlanChangedEvent",
    "PlanChangedPayload",
    "PlanCreatedEvent",
    "PlanCreatedPayload",
    "PlanStep",
]
