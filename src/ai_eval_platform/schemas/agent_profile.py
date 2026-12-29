from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ai_eval_platform.schemas.events.unregistered_events import (
    MAX_EVENT_TYPE_LENGTH,
    NAMESPACED_EVENT_TYPE_PATTERN,
)

Name = Annotated[
    str, StringConstraints(min_length=1, max_length=255, pattern=r"^\S(.*\S)?$")
]
VersionName = Annotated[
    str, StringConstraints(min_length=1, max_length=100, pattern=r"^\S(.*\S)?$")
]
EventTypeName = Annotated[
    str,
    StringConstraints(
        pattern=NAMESPACED_EVENT_TYPE_PATTERN, max_length=MAX_EVENT_TYPE_LENGTH
    ),
]


class CapabilityState(str, Enum):
    YES = "YES"
    NO = "NO"
    UNKNOWN = "UNKNOWN"


class VisibilityLevel(str, Enum):
    V0 = "V0"
    V1 = "V1"
    V2 = "V2"
    V3 = "V3"


class ToolEffect(str, Enum):
    READ = "READ"
    WRITE = "WRITE"


class WriteHandling(str, Enum):
    STAND_IN = "STAND_IN"
    ISOLATED_COPY = "ISOLATED_COPY"


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Capabilities(_Strict):
    tools: CapabilityState = CapabilityState.UNKNOWN
    retrieval: CapabilityState = CapabilityState.UNKNOWN
    planning: CapabilityState = CapabilityState.UNKNOWN
    memory: CapabilityState = CapabilityState.UNKNOWN
    multi_turn: CapabilityState = CapabilityState.UNKNOWN
    multi_agent: CapabilityState = CapabilityState.UNKNOWN


class ToolProfile(_Strict):
    name: Name
    purpose_group: Name | None = None
    effect: ToolEffect = ToolEffect.WRITE
    trust_level: Name | None = None
    max_age_seconds: int | None = Field(default=None, ge=0, strict=True)

    @field_validator("effect", mode="before")
    @classmethod
    def an_undeclared_effect_is_write(cls, value: object) -> object:
        return ToolEffect.WRITE if value is None else value


class RequiredTool(_Strict):
    name: Name
    condition: Name


class ProfileLimits(_Strict):
    max_steps: int | None = Field(default=None, ge=1, strict=True)
    max_time_seconds: float | None = Field(
        default=None, gt=0, allow_inf_nan=False, strict=True
    )
    max_events: int | None = Field(default=None, ge=1, strict=True)
    max_payload_bytes: int | None = Field(default=None, ge=1, strict=True)


class FixedRunSettings(_Strict):
    model: Name | None = None
    prompt_version: Name | None = None
    temperature: float | None = Field(
        default=None, ge=0, allow_inf_nan=False, strict=True
    )
    tool_versions: dict[Name, Name] | None = None


def _unique(names: Iterable[str], label: str) -> None:
    items = list(names)

    if len(items) != len(set(items)):
        raise ValueError(f"{label} holds a name more than once")


class AgentProfile(_Strict):
    profile_version: VersionName
    adapter_version: VersionName | None = None
    visibility_level: VisibilityLevel
    capabilities: Capabilities = Capabilities()
    tools: tuple[ToolProfile, ...] = ()
    required_tools: tuple[RequiredTool, ...] = ()
    limits: ProfileLimits = ProfileLimits()
    registered_event_types: tuple[EventTypeName, ...] = ()
    fixed_settings: FixedRunSettings = FixedRunSettings()
    write_handling: WriteHandling | None = None

    @field_validator("tools")
    @classmethod
    def tools_are_unique_and_sorted(
        cls, value: tuple[ToolProfile, ...]
    ) -> tuple[ToolProfile, ...]:
        _unique((tool.name for tool in value), "tools")
        return tuple(sorted(value, key=lambda tool: tool.name))

    @field_validator("required_tools")
    @classmethod
    def required_tools_are_unique_and_sorted(
        cls, value: tuple[RequiredTool, ...]
    ) -> tuple[RequiredTool, ...]:
        _unique((tool.name for tool in value), "required_tools")
        return tuple(sorted(value, key=lambda tool: tool.name))

    @field_validator("registered_event_types")
    @classmethod
    def event_types_are_unique_and_sorted(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        _unique(value, "registered_event_types")
        return tuple(sorted(value))

    @model_validator(mode="after")
    def required_tools_are_declared(self) -> AgentProfile:
        declared = {tool.name for tool in self.tools}

        if any(tool.name not in declared for tool in self.required_tools):
            raise ValueError("required_tools names a tool that tools does not declare")
        return self


@dataclass(frozen=True)
class StoredAgentProfile:
    profile: AgentProfile
    content_hash: str


__all__ = [
    "AgentProfile",
    "Capabilities",
    "CapabilityState",
    "FixedRunSettings",
    "ProfileLimits",
    "RequiredTool",
    "StoredAgentProfile",
    "ToolEffect",
    "ToolProfile",
    "VisibilityLevel",
    "WriteHandling",
]
