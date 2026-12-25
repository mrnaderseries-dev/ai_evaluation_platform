from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .common import (
    AIEvent,
    EventPayload,
    contract_error,
    EventType,
    require_known_or_declared_unknown,
    require_unknown_fields_are_null,
)


class ContextResource(BaseModel):
    resource_id: str = Field(..., min_length=1)
    resource_type: str | None = Field(..., min_length=1)
    source: str | None = None
    relevance_score: float | None = None
    #: The retrieved text itself, when the producer can supply it.
    #:
    #: ``resource_id`` identifies a chunk; it does not say what the chunk says.
    #: A groundedness judgement needs the latter, so the content is carried
    #: here rather than inferred from an identifier. Optional because not every
    #: producer has the text (or is allowed to persist it), and because
    #: ``resource_id`` alone is still enough for retrieval recall. Consumers
    #: must treat its absence as "cannot measure", never as "not grounded".
    content: str | None = None
    unknown_fields: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ContextAssembledPayload(EventPayload):
    context_id: str = Field(..., min_length=1)
    resource_count: int = Field(..., ge=0)
    resources: list[ContextResource] = Field(default_factory=list)
    token_count: int | None = Field(default=None, ge=0)
    unknown_fields: list[str] = Field(default_factory=list)


class ContextResourceUsedPayload(EventPayload):
    context_id: str = Field(..., min_length=1)
    resource_id: str = Field(..., min_length=1)
    resource_type: str = Field(..., min_length=1)
    usage_type: str = Field(..., min_length=1)


class ContextUpdatedPayload(EventPayload):
    context_id: str = Field(..., min_length=1)
    previous_resource_count: int = Field(..., ge=0)
    current_resource_count: int = Field(..., ge=0)
    reason: str | None = None


class ContextAssembledEvent(AIEvent):
    event_type: Literal[EventType.CONTEXT_ASSEMBLED] = EventType.CONTEXT_ASSEMBLED
    payload: ContextAssembledPayload

    @model_validator(mode="after")
    def counts_and_resource_types_are_real(self) -> "ContextAssembledEvent":
        payload = self.payload

        if not self.declares_producer:
            for index, resource in enumerate(payload.resources):
                if resource.resource_type is None:
                    raise contract_error(
                        f"payload.resources[{index}].resource_type is required"
                    )
            return self

        require_unknown_fields_are_null(
            payload, payload.unknown_fields, context="payload"
        )
        require_known_or_declared_unknown(
            payload,
            ("token_count",),
            unknown_fields=payload.unknown_fields,
            context="payload",
        )

        if payload.resources and payload.resource_count != len(payload.resources):
            raise contract_error(
                "payload.resource_count must equal the number of "
                "payload.resources when resources are listed"
            )

        for index, resource in enumerate(payload.resources):
            context = f"payload.resources[{index}]"
            require_unknown_fields_are_null(
                resource, resource.unknown_fields, context=context
            )
            require_known_or_declared_unknown(
                resource,
                ("resource_type",),
                unknown_fields=resource.unknown_fields,
                context=context,
            )

        return self


class ContextResourceUsedEvent(AIEvent):
    event_type: Literal[EventType.CONTEXT_RESOURCE_USED] = EventType.CONTEXT_RESOURCE_USED
    payload: ContextResourceUsedPayload


class ContextUpdatedEvent(AIEvent):
    event_type: Literal[EventType.CONTEXT_UPDATED] = EventType.CONTEXT_UPDATED
    payload: ContextUpdatedPayload