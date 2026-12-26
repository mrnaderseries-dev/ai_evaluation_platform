from enum import Enum, IntEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Visibility(str, Enum):
    V0 = "V0"
    V1 = "V1"
    V2 = "V2"
    V3 = "V3"


class Capability(str, Enum):
    YES = "YES"
    NO = "NO"
    UNKNOWN = "UNKNOWN"


class ToolEffect(str, Enum):
    READ = "READ"
    WRITE = "WRITE"


class TrustLevel(IntEnum):
    UNKNOWN = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3


class StopReason(str, Enum):
    COMPLETED = "COMPLETED"
    STEP_LIMIT = "STEP_LIMIT"
    TIMEOUT = "TIMEOUT"
    AGENT_ERROR = "AGENT_ERROR"
    AGENT_REFUSED = "AGENT_REFUSED"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    CANCELLED = "CANCELLED"
    WORKER_LOST = "WORKER_LOST"


class ReportStatus(str, Enum):
    SIGNAL = "SIGNAL"
    NO_FINDING = "NO_FINDING"
    NO_DATA = "NO_DATA"
    NOT_OBSERVABLE = "NOT_OBSERVABLE"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    FAILED = "FAILED"


class HesitationKind(str, Enum):
    VERIFICATION = "verification"
    COUNTER_EVIDENCE = "counter_evidence"
    ANSWER_REVISION = "answer_revision"
    ABSTENTION = "abstention"


class ConditionKind(str, Enum):
    ALWAYS = "ALWAYS"
    CITED_SOURCE_PRESENT = "CITED_SOURCE_PRESENT"
    STOP_REASON = "STOP_REASON"
    TOOL_CALLED = "TOOL_CALLED"
    TOOL_FAILED = "TOOL_FAILED"
    HESITATION_PRESENT = "HESITATION_PRESENT"
    UNKNOWN = "UNKNOWN"


class Acknowledgement(str, Enum):
    ADMITTED = "ADMITTED"
    DENIED = "DENIED"
    UNKNOWN = "UNKNOWN"


class StepOrder(str, Enum):
    BEFORE = "BEFORE"
    AFTER = "AFTER"
    UNORDERED = "UNORDERED"
    SAME = "SAME"


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RunStep(FrozenModel):
    event_id: str = Field(min_length=1)
    producer: str = Field(default="agent", min_length=1)
    sequence: int | None = Field(default=None, ge=0)
    parent: str | None = None
    step_type: str = Field(default="tool_completed", min_length=1)
    tool_name: str | None = None
    arguments: Any = None
    arguments_reported: bool = True
    result: Any = None
    result_reported: bool = False
    success: bool | None = None
    success_reported: bool = False
    error_code: str | None = None
    source_ids: tuple[str, ...] = ()
    used_source_ids: tuple[str, ...] | None = None
    data_age: float | None = Field(default=None, ge=0)
    hesitation_kind: HesitationKind | None = None
    acknowledgement: Acknowledgement | None = None

    @model_validator(mode="before")
    @classmethod
    def infer_reported_flags(cls, data: Any) -> Any:
        if isinstance(data, dict):
            values = dict(data)
            if "result_reported" not in values:
                values["result_reported"] = values.get("result") is not None
            if "success_reported" not in values:
                values["success_reported"] = values.get("success") is not None
            return values
        return data


class FinalAnswer(FrozenModel):
    event_id: str | None = None
    cited_source_ids: tuple[str, ...] | None = None


class Capabilities(FrozenModel):
    tools: Capability = Capability.UNKNOWN
    retrieval: Capability = Capability.UNKNOWN
    planning: Capability = Capability.UNKNOWN
    memory: Capability = Capability.UNKNOWN
    multi_turn: Capability = Capability.UNKNOWN
    multi_agent: Capability = Capability.UNKNOWN


class ToolSpec(FrozenModel):
    name: str = Field(min_length=1)
    purpose_group: str = Field(min_length=1)
    effect: ToolEffect = ToolEffect.WRITE
    trust_level: TrustLevel = TrustLevel.UNKNOWN
    max_data_age: float | None = Field(default=None, ge=0)


class Condition(FrozenModel):
    kind: ConditionKind = ConditionKind.UNKNOWN
    value: str | None = None


class RequiredTool(FrozenModel):
    tool_name: str = Field(min_length=1)
    condition: Condition = Field(default_factory=lambda: Condition())


class RunProfile(FrozenModel):
    profile_version: str = "1.0.0"
    capabilities: Capabilities = Field(default_factory=Capabilities)
    tools: tuple[ToolSpec, ...] = ()
    required_tools: tuple[RequiredTool, ...] = ()
    poll_tools: tuple[str, ...] = ()
    minimum_trust_level: TrustLevel = TrustLevel.MEDIUM
    reported_hesitation_kinds: tuple[HesitationKind, ...] = ()


class RunInput(FrozenModel):
    run_id: str = Field(min_length=1)
    steps: tuple[RunStep, ...]
    final_answer: FinalAnswer
    stop_reason: StopReason = StopReason.COMPLETED
    visibility: Visibility
    profile: RunProfile


class RuleConfig(FrozenModel):
    loop_minimum_calls: int = Field(default=3, ge=2)


class BehaviorSignal(FrozenModel):
    rule_id: str
    rule_version: str
    visibility: Visibility
    source_event_ids: tuple[str, ...] = ()
    details: dict[str, Any] = Field(default_factory=dict)


class RuleReport(FrozenModel):
    rule_id: str
    rule_version: str
    status: ReportStatus
    thresholds: dict[str, Any]
    signal_count: int = Field(default=0, ge=0)
    visibility: Visibility
    signals: tuple[BehaviorSignal, ...] = ()
    counts: dict[str, int] = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)


class RunReport(FrozenModel):
    run_id: str
    rule_versions: dict[str, str]
    reports: tuple[RuleReport, ...]

    def by_rule_id(self) -> dict[str, RuleReport]:
        return {report.rule_id: report for report in self.reports}


AcknowledgementValue = Literal["ADMITTED", "DENIED", "UNKNOWN"]

RULE_VERSION = "1.4.0"

RULE_IDS: tuple[str, ...] = (
    "behavior.loop",
    "behavior.continued_after_bad_result",
    "behavior.premature_answer",
    "behavior.used_weak_source",
    "behavior.redundant_tools",
    "behavior.hesitation",
)
