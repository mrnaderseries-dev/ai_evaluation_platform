from collections.abc import Iterable
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

LEGACY_SCHEMA_VERSION = "1.0"
PRODUCER_SCHEMA_VERSION = "1.1"
LEGACY_PRODUCER = "legacy"
CONTRACT_ERROR_TYPE = "event_contract"
MAX_DERIVED_FROM = 50


def contract_error(message: str) -> PydanticCustomError:
    return PydanticCustomError(CONTRACT_ERROR_TYPE, message.replace("{", "(").replace("}", ")"))


class EventType(str, Enum):
    MODEL_CALLED = "model_called"
    MODEL_OUTPUT = "model_output"

    TOOL_CALLED = "tool_called"
    TOOL_COMPLETED = "tool_completed"

    RETRIEVAL_STARTED = "retrieval_started"
    RETRIEVAL_COMPLETED = "retrieval_completed"

    ANSWER_GENERATED = "answer_generated"

    ERROR = "error"
    RECOVERY_ATTEMPTED = "recovery_attempted"
    RECOVERY_COMPLETED = "recovery_completed"

    CONTEXT_ASSEMBLED = "context_assembled"
    CONTEXT_RESOURCE_USED = "context_resource_used"
    CONTEXT_UPDATED = "context_updated"
    EVALUATION_COMPLETED = "evaluation_completed"
    POLICY_CHECKED = "policy_checked"
    POLICY_ALLOWED = "policy_allowed"
    POLICY_BLOCKED = "policy_blocked"
    BEHAVIOR_RULE_TRIGGERED = "behavior_rule_triggered"

    HUMAN_REVIEW_REQUESTED = "human_review_requested"
    HUMAN_REVIEW_COMPLETED = "human_review_completed"

    AGENT_ACTION = "agent_action"
    VERIFICATION_ATTEMPTED = "verification_attempted"
    COUNTER_EVIDENCE_REQUESTED = "counter_evidence_requested"
    ANSWER_REVISED = "answer_revised"
    ABSTENTION = "abstention"

    BEHAVIOR_PATTERN_DETECTED = "behavior_pattern_detected"

    RUN_STARTED = "run_started"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"

    PLAN_CREATED = "plan_created"
    PLAN_CHANGED = "plan_changed"
    MEMORY_READ = "memory_read"
    MEMORY_WRITTEN = "memory_written"


class EvidenceBasis(str, Enum):
    OBSERVED = "OBSERVED"
    CLAIMED = "CLAIMED"


class TimeBasis(str, Enum):
    UNKNOWN = "UNKNOWN"


class EventPayload(BaseModel):
    time_basis: TimeBasis | None = None


def schema_version_tuple(schema_version: str) -> tuple[int, int]:
    major, minor = schema_version.split(".")
    return int(major), int(minor)


def declares_producer(schema_version: str) -> bool:
    return schema_version_tuple(schema_version) >= schema_version_tuple(
        PRODUCER_SCHEMA_VERSION
    )


def require_known_or_declared_unknown(
    payload: BaseModel,
    names: Iterable[str],
    *,
    unknown_fields: Iterable[str],
    context: str,
    may_be_null: Iterable[str] = (),
) -> None:
    provided = payload.model_fields_set
    unknown = set(unknown_fields)
    allowed_null = set(may_be_null)

    for name in names:
        if name not in provided:
            raise contract_error(
                f"{context}.{name} is required in schema "
                f"{PRODUCER_SCHEMA_VERSION}; send null and list it in "
                f"{context}.unknown_fields when it is not known"
            )

        if (
            getattr(payload, name) is None
            and name not in unknown
            and name not in allowed_null
        ):
            raise contract_error(
                f"{context}.{name} is null but not listed in "
                f"{context}.unknown_fields"
            )


def require_unknown_fields_are_null(
    payload: BaseModel, unknown_fields: Iterable[str], *, context: str
) -> None:
    for name in unknown_fields:
        if name not in type(payload).model_fields or name == "unknown_fields":
            raise contract_error(
                f"{context}.unknown_fields names a field that does not exist"
            )

        if getattr(payload, name) is not None:
            raise contract_error(
                f"{context}.unknown_fields lists {name}, which has a value"
            )


class AIEvent(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        hide_input_in_errors=True,
    )

    event_id: str = Field(..., min_length=1)
    schema_version: str = Field(..., pattern=r"^\d+\.\d+$")
    system_id: str = Field(..., min_length=1)
    system_version: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    event_type: EventType
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    payload: dict[str, Any] = Field(default_factory=dict)
    sequence_number: int | None = Field(default=None, ge=0)
    parent_event_id: str | None = Field(default=None, min_length=1)
    correlation_id: str | None = Field(default=None, min_length=1)
    causation_id: str | None = Field(default=None, min_length=1)
    step_id: str | None = Field(default=None, min_length=1)
    producer_id: str | None = Field(default=None, min_length=1, max_length=128)
    evidence_basis: EvidenceBasis | None = None
    trace_id: str | None = Field(default=None, min_length=1, max_length=128)
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    derived_from: list[Annotated[str, Field(min_length=1)]] | None = Field(
        default=None, max_length=MAX_DERIVED_FROM
    )

    @field_validator("timestamp")
    @classmethod
    def timestamp_must_be_timezone_aware(
        cls,
        value: datetime,
    ) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        return value

    @property
    def declares_producer(self) -> bool:
        return declares_producer(self.schema_version)

    @model_validator(mode="after")
    def derived_from_names_other_events_once(self) -> "AIEvent":
        if self.derived_from is None:
            return self

        if not self.declares_producer:
            raise contract_error(
                f"derived_from needs schema {PRODUCER_SCHEMA_VERSION} or later"
            )
        if len(set(self.derived_from)) != len(self.derived_from):
            raise contract_error("derived_from names an event more than once")
        if self.event_id in self.derived_from:
            raise contract_error("derived_from names the event itself")

        return self

    @model_validator(mode="after")
    def producer_is_declared_from_schema_1_1(self) -> "AIEvent":
        if not self.declares_producer:
            return self

        if self.producer_id is None:
            raise contract_error(
                f"producer_id is required in schema {PRODUCER_SCHEMA_VERSION}"
            )

        if self.producer_id == LEGACY_PRODUCER:
            raise contract_error(
                f"producer_id {LEGACY_PRODUCER!r} is reserved for events "
                "written before schema 1.1"
            )

        if self.evidence_basis is None:
            raise contract_error(
                f"evidence_basis is required in schema {PRODUCER_SCHEMA_VERSION}"
            )

        return self