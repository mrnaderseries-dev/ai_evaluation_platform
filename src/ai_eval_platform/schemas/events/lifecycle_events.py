import hashlib
import math
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .common import AIEvent, EventType, PRODUCER_SCHEMA_VERSION, contract_error

WORKER_PRODUCER = "worker"

ERROR_TYPE_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"

INPUT_TEXT_DATA_CLASSES = frozenset({"SYNTHETIC", "PUBLIC"})

RUN_SETTING_NAMES = frozenset(
    {
        "temperature",
        "top_p",
        "top_k",
        "max_tokens",
        "max_output_tokens",
        "max_steps",
        "step_limit",
        "seed",
        "frequency_penalty",
        "presence_penalty",
        "reasoning_effort",
    }
)

RUN_INPUT_FIELDS = (
    "input_data_class",
    "evaluation_case_id",
    "dataset_version_id",
    "requested_model_name",
    "requested_model_version",
    "requested_model_provider",
    "prompt_version",
    "code_hash",
    "run_settings",
    "tool_versions",
)

MAX_SETTING_TEXT = 256


class StopReason(str, Enum):
    COMPLETED = "COMPLETED"
    STEP_LIMIT = "STEP_LIMIT"
    TIMEOUT = "TIMEOUT"
    AGENT_ERROR = "AGENT_ERROR"
    AGENT_REFUSED = "AGENT_REFUSED"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    CANCELLED = "CANCELLED"
    WORKER_LOST = "WORKER_LOST"


class ClaimedStopCode(str, Enum):
    CONTEXT_LIMIT = "CONTEXT_LIMIT"
    INVALID_STEPS = "INVALID_STEPS"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"


COMPLETED_STOP_REASONS = frozenset({StopReason.COMPLETED, StopReason.AGENT_REFUSED})
FAILED_STOP_REASONS = frozenset(StopReason) - COMPLETED_STOP_REASONS


def input_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def payload_without_input_text(event_type: str, payload: Any) -> dict[str, Any]:
    copy = dict(payload or {})

    if event_type == EventType.RUN_STARTED.value:
        copy.pop("input_text", None)

    return copy


def _count(number: int, singular: str, plural: str) -> str:
    return f"{number} {singular if number == 1 else plural}"


def _unknown_names_are_null(
    payload: BaseModel, names: list[str] | None, allowed: tuple[str, ...]
) -> None:
    listed = list(names or ())
    outside = sum(1 for name in listed if name not in allowed)

    if outside:
        raise contract_error(
            "unknown_fields may name only "
            + ", ".join(allowed)
            + "; it holds "
            + _count(outside, "name", "names")
            + " outside that list"
        )

    with_value = sum(1 for name in listed if getattr(payload, name) is not None)

    if with_value:
        raise contract_error(
            "unknown_fields may list only fields that are null; "
            + _count(with_value, "listed field has", "listed fields have")
            + " a value"
        )


class RunStartedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str | None = Field(default=None, min_length=1)
    agent_version_id: str | None = Field(default=None, min_length=1)

    input_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    input_text: str | None = None
    input_data_class: str | None = Field(default=None, min_length=1, max_length=64)
    evaluation_case_id: str | None = Field(default=None, min_length=1)
    dataset_version_id: str | None = Field(default=None, min_length=1)
    requested_model_name: str | None = Field(default=None, min_length=1)
    requested_model_version: str | None = Field(default=None, min_length=1)
    requested_model_provider: str | None = Field(default=None, min_length=1)
    prompt_version: str | None = Field(default=None, min_length=1)
    code_hash: str | None = Field(default=None, min_length=1)
    run_settings: dict[str, Any] | None = None
    tool_versions: dict[str, str] | None = None
    unknown_fields: list[str] | None = None

    @field_validator("run_settings")
    @classmethod
    def settings_are_allowlisted_scalars(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        settings = value or {}
        outside = sum(1 for name in settings if name not in RUN_SETTING_NAMES)

        if outside:
            raise contract_error(
                "run_settings may name only "
                + ", ".join(sorted(RUN_SETTING_NAMES))
                + "; it holds "
                + _count(outside, "setting name", "setting names")
                + " outside that allowlist"
            )

        unrecordable = sum(
            1
            for setting in settings.values()
            if not run_setting_value_is_recordable(setting)
        )

        if unrecordable:
            raise contract_error(
                "run_settings values must be a boolean, a finite number or a "
                f"text of at most {MAX_SETTING_TEXT} characters; "
                + _count(unrecordable, "value is", "values are")
                + " not"
            )

        return value

    @field_validator("tool_versions", mode="before")
    @classmethod
    def tool_versions_are_names_and_versions(cls, value: Any) -> Any:
        if value is None:
            return value

        if not isinstance(value, dict):
            raise contract_error(
                "tool_versions maps a non-empty tool name to a non-empty version"
            )

        malformed = sum(
            1
            for name, version in value.items()
            if not isinstance(name, str)
            or not name.strip()
            or not isinstance(version, str)
            or not version.strip()
        )

        if malformed:
            raise contract_error(
                "tool_versions maps a non-empty tool name to a non-empty "
                "version; "
                + _count(malformed, "entry is", "entries are")
                + " not"
            )

        return value

    @model_validator(mode="after")
    def input_text_is_public_and_matches_its_hash(self) -> "RunStartedPayload":
        _unknown_names_are_null(self, self.unknown_fields, RUN_INPUT_FIELDS)

        if self.input_text is None:
            return self

        if self.input_data_class not in INPUT_TEXT_DATA_CLASSES:
            raise contract_error(
                "input_text is stored only when input_data_class is "
                + " or ".join(sorted(INPUT_TEXT_DATA_CLASSES))
            )
        if self.input_sha256 is None:
            raise contract_error("input_text needs input_sha256")
        if self.input_sha256 != input_sha256(self.input_text):
            raise contract_error("input_sha256 is not the SHA-256 of input_text")
        return self


def run_setting_value_is_recordable(value: Any) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        return 0 < len(value) <= MAX_SETTING_TEXT
    return False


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
    answering_models: list[str] | None = Field(default=None, min_length=1)
    unknown_fields: list[str] | None = None

    @field_validator("answering_models")
    @classmethod
    def answering_models_are_named(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and any(not name.strip() for name in value):
            raise contract_error("answering_models holds non-empty model names")
        return value

    @model_validator(mode="after")
    def stop_reason_is_a_result(self) -> "RunCompletedPayload":
        if self.stop_reason not in COMPLETED_STOP_REASONS:
            raise contract_error(
                "run_completed takes stop_reason COMPLETED or AGENT_REFUSED"
            )
        _unknown_names_are_null(self, self.unknown_fields, ("answering_models",))
        return self


class RunFailedPayload(_FinalPayload):
    error_type: str | None = Field(
        default=None, max_length=128, pattern=ERROR_TYPE_PATTERN
    )
    claimed_stop_code: ClaimedStopCode | None = None

    @model_validator(mode="after")
    def stop_reason_is_a_failure(self) -> "RunFailedPayload":
        if self.stop_reason not in FAILED_STOP_REASONS:
            raise contract_error(
                "run_failed takes a stop_reason other than COMPLETED and "
                "AGENT_REFUSED"
            )
        if (
            self.claimed_stop_code is not None
            and self.stop_reason is not StopReason.AGENT_ERROR
        ):
            raise contract_error("claimed_stop_code needs stop_reason AGENT_ERROR")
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
    "ClaimedStopCode",
    "COMPLETED_STOP_REASONS",
    "ERROR_TYPE_PATTERN",
    "FAILED_STOP_REASONS",
    "FINAL_EVENT_TYPES",
    "INPUT_TEXT_DATA_CLASSES",
    "RUN_INPUT_FIELDS",
    "RUN_SETTING_NAMES",
    "input_sha256",
    "payload_without_input_text",
    "run_setting_value_is_recordable",
    "RunCompletedEvent",
    "RunCompletedPayload",
    "RunFailedEvent",
    "RunFailedPayload",
    "RunStartedEvent",
    "RunStartedPayload",
    "StopReason",
    "WORKER_PRODUCER",
]
