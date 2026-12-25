from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import AIEvent, EventType, PRODUCER_SCHEMA_VERSION, contract_error

ERROR_TYPE_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"


class StopReason(str, Enum):
    COMPLETED = "COMPLETED"
    STEP_LIMIT = "STEP_LIMIT"
    TIMEOUT = "TIMEOUT"
    AGENT_ERROR = "AGENT_ERROR"
    AGENT_REFUSED = "AGENT_REFUSED"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    CANCELLED = "CANCELLED"
    WORKER_LOST = "WORKER_LOST"


COMPLETED_STOP_REASONS = frozenset({StopReason.COMPLETED, StopReason.AGENT_REFUSED})
FAILED_STOP_REASONS = frozenset(StopReason) - COMPLETED_STOP_REASONS


class RunStartedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str | None = Field(default=None, min_length=1)
    agent_version_id: str | None = Field(default=None, min_length=1)


class _FinalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stop_reason: StopReason
    last_sequence: dict[str, int] | None = None

    @model_validator(mode="after")
    def last_sequence_is_non_negative(self) -> "_FinalPayload":
        for producer, number in (self.last_sequence or {}).items():
            if not producer or number < 0:
                raise contract_error(
                    "last_sequence maps a non-empty producer_id to a "
                    "non-negative number"
                )
        return self


class RunCompletedPayload(_FinalPayload):
    @model_validator(mode="after")
    def stop_reason_is_a_result(self) -> "RunCompletedPayload":
        if self.stop_reason not in COMPLETED_STOP_REASONS:
            raise contract_error(
                "run_completed takes stop_reason COMPLETED or AGENT_REFUSED"
            )
        return self


class RunFailedPayload(_FinalPayload):
    error_type: str | None = Field(
        default=None, max_length=128, pattern=ERROR_TYPE_PATTERN
    )

    @model_validator(mode="after")
    def stop_reason_is_a_failure(self) -> "RunFailedPayload":
        if self.stop_reason not in FAILED_STOP_REASONS:
            raise contract_error(
                "run_failed takes a stop_reason other than COMPLETED and "
                "AGENT_REFUSED"
            )
        return self


class _LifecycleEvent(AIEvent):
    @model_validator(mode="after")
    def lifecycle_needs_schema_1_1(self) -> "_LifecycleEvent":
        if not self.declares_producer:
            raise contract_error(
                f"{self.event_type.value} needs schema {PRODUCER_SCHEMA_VERSION} "
                "or later"
            )
        return self


class RunStartedEvent(_LifecycleEvent):
    event_type: Literal[EventType.RUN_STARTED] = EventType.RUN_STARTED
    payload: RunStartedPayload


class RunCompletedEvent(_LifecycleEvent):
    event_type: Literal[EventType.RUN_COMPLETED] = EventType.RUN_COMPLETED
    payload: RunCompletedPayload


class RunFailedEvent(_LifecycleEvent):
    event_type: Literal[EventType.RUN_FAILED] = EventType.RUN_FAILED
    payload: RunFailedPayload


FINAL_EVENT_TYPES = frozenset({EventType.RUN_COMPLETED.value, EventType.RUN_FAILED.value})


__all__ = [
    "COMPLETED_STOP_REASONS",
    "ERROR_TYPE_PATTERN",
    "FAILED_STOP_REASONS",
    "FINAL_EVENT_TYPES",
    "RunCompletedEvent",
    "RunCompletedPayload",
    "RunFailedEvent",
    "RunFailedPayload",
    "RunStartedEvent",
    "RunStartedPayload",
    "StopReason",
]
