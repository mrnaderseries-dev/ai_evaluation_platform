from typing import Any, Literal

from pydantic import BaseModel, Field

from .common import AIEvent, EventType


class ContextResource(BaseModel):
    resource_id: str = Field(..., min_length=1)
    resource_type: str = Field(..., min_length=1)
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
    metadata: dict[str, Any] = Field(default_factory=dict)


class ContextAssembledPayload(BaseModel):
    context_id: str = Field(..., min_length=1)
    resource_count: int = Field(..., ge=0)
    resources: list[ContextResource] = Field(default_factory=list)
    token_count: int | None = Field(default=None, ge=0)


class ContextResourceUsedPayload(BaseModel):
    context_id: str = Field(..., min_length=1)
    resource_id: str = Field(..., min_length=1)
    resource_type: str = Field(..., min_length=1)
    usage_type: str = Field(..., min_length=1)


class ContextUpdatedPayload(BaseModel):
    context_id: str = Field(..., min_length=1)
    previous_resource_count: int = Field(..., ge=0)
    current_resource_count: int = Field(..., ge=0)
    reason: str | None = None


class ContextAssembledEvent(AIEvent):
    event_type: Literal[EventType.CONTEXT_ASSEMBLED] = EventType.CONTEXT_ASSEMBLED
    payload: ContextAssembledPayload


class ContextResourceUsedEvent(AIEvent):
    event_type: Literal[EventType.CONTEXT_RESOURCE_USED] = EventType.CONTEXT_RESOURCE_USED
    payload: ContextResourceUsedPayload


class ContextUpdatedEvent(AIEvent):
    event_type: Literal[EventType.CONTEXT_UPDATED] = EventType.CONTEXT_UPDATED
    payload: ContextUpdatedPayload