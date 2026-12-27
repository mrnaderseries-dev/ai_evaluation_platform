
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from ai_eval_platform.evaluation.metrics import (
    Measurability,
    classify_declaration,
)

ChangeType = Literal[
    "code",
    "model",
    "prompt",
    "retriever",
    "embedding",
    "vector_store",
    "chunking",
    "tool",
    "context",
    "policy",
    "dependency",
    "configuration",
    "unknown",
]

ChangeOperation = Literal["added", "removed", "modified", "unknown"]
ChangeSource = Literal["declared", "version_diff", "artifact_diff"]
ChangeCompleteness = Literal["complete", "partial", "unknown"]
RiskLevel = Literal["critical", "high", "medium", "low"]
PlanStatus = Literal["draft", "ready", "blocked"]
ReasonKind = Literal["change", "signal", "rca_finding", "baseline"]

_REASON_REF_PATTERN = re.compile(r"^(?P<kind>[a-z_]+):(?P<ref>[^\s:]+)$")
_REASON_KINDS: frozenset[str] = frozenset(
    {"change", "signal", "rca_finding", "baseline"}
)


def make_reason_ref(kind: str, ref: str) -> str:
    if not isinstance(kind, str) or kind.strip().lower() not in _REASON_KINDS:
        raise ValueError(
            f"kind must be one of {sorted(_REASON_KINDS)}, got {kind!r}."
        )

    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("ref must be a non-empty string.")

    return f"{kind.strip().lower()}:{ref.strip()}"


def parse_reason_ref(value: str) -> tuple[str, str]:
    """Split a ``kind:ref`` reason reference into its two parts."""
    if not isinstance(value, str):
        raise ValueError("reason reference must be a string.")

    match = _REASON_REF_PATTERN.match(value.strip())

    if match is None:
        raise ValueError(
            f"reason reference {value!r} must look like 'kind:ref'."
        )

    kind = match.group("kind")

    if kind not in _REASON_KINDS:
        raise ValueError(
            f"reason reference kind {kind!r} must be one of "
            f"{sorted(_REASON_KINDS)}."
        )

    return kind, match.group("ref")


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AgentDescriptor(_FrozenModel):
    agent_id: str = Field(min_length=1)
    agent_type: str = Field(min_length=1)
    capabilities: frozenset[str] = frozenset()
    requested_metrics: tuple[str, ...] | None = None
    agent_version_id: str | None = Field(default=None, min_length=1)
    agent_version: str | None = Field(default=None, min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("capabilities")
    @classmethod
    def capabilities_must_be_non_empty_strings(
        cls,
        value: frozenset[str],
    ) -> frozenset[str]:
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("capabilities must contain non-empty strings.")
        return value

    @field_validator("agent_type")
    @classmethod
    def agent_type_must_be_normalised(cls, value: str) -> str:
        normalised = value.strip().lower()
        if not normalised:
            raise ValueError("agent_type must not be empty.")
        return normalised


class ComponentChange(_FrozenModel):
    component: str = Field(min_length=1)
    change_type: ChangeType
    operation: ChangeOperation = "unknown"
    source: ChangeSource = "version_diff"
    evidence_refs: tuple[str, ...] = ()
    before_fingerprint: str | None = Field(default=None, min_length=1)
    after_fingerprint: str | None = Field(default=None, min_length=1)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    detail: str | None = Field(default=None, min_length=1)

    @field_validator("component")
    @classmethod
    def component_must_be_normalised(cls, value: str) -> str:
        normalised = value.strip().lower()
        if not normalised:
            raise ValueError("component must not be empty.")
        return normalised

    @field_validator("evidence_refs")
    @classmethod
    def evidence_refs_must_be_non_empty_strings(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(
                    "evidence_refs must contain non-empty strings."
                )
        return value


class ChangeDescription(_FrozenModel):
    change_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    from_agent_version_id: str = Field(min_length=1)
    to_agent_version_id: str = Field(min_length=1)
    changes: tuple[ComponentChange, ...] = ()
    completeness: ChangeCompleteness = "unknown"
    limitations: tuple[str, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("changes")
    @classmethod
    def changes_must_be_deterministically_ordered(
        cls,
        value: tuple[ComponentChange, ...],
    ) -> tuple[ComponentChange, ...]:
        keys = [
            (
                change.component,
                change.change_type,
                change.operation,
                change.source,
                change.after_fingerprint or "",
            )
            for change in value
        ]

        if keys != sorted(keys):
            raise ValueError(
                "changes must be sorted deterministically by "
                "(component, change_type, operation, source, "
                "after_fingerprint)."
            )
        return value


class DatasetDescriptor(_FrozenModel):
    dataset_version_id: str = Field(min_length=1)
    dataset_id: str | None = Field(default=None, min_length=1)
    capabilities_covered: frozenset[str] = frozenset()
    requirement_types_covered: frozenset[str] = frozenset()
    metrics_covered: frozenset[str] = frozenset()
    agent_types_supported: frozenset[str] | None = None
    quality_status: str = Field(default="unknown", min_length=1)
    validation_evidence_refs: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    is_active: bool = True
    estimated_cost: float | None = Field(default=None, ge=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator(
        "capabilities_covered", "requirement_types_covered", "metrics_covered"
    )
    @classmethod
    def coverage_must_be_non_empty_strings(
        cls,
        value: frozenset[str],
    ) -> frozenset[str]:
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(
                    "coverage declarations must be non-empty strings."
                )
        return value

    @field_validator("quality_status")
    @classmethod
    def quality_status_must_be_normalised(cls, value: str) -> str:
        normalised = value.strip().lower()
        if not normalised:
            raise ValueError("quality_status must not be empty.")
        return normalised


class EvaluationRequirement(_FrozenModel):
    requirement_id: str = Field(min_length=1)
    requirement_type: str = Field(min_length=1)
    priority: RiskLevel = "medium"
    reason_refs: tuple[str, ...] = Field(min_length=1)
    required_capabilities: frozenset[str] = frozenset()
    required_metrics: tuple[str, ...] = ()

    # Conservative default: release requirements must explicitly opt out.
    required_for_release: bool = True

    #: Whether this requirement is supposed to yield a measurement at all.
    #: A requirement that genuinely needs no metric (a policy gate, say) must
    #: say so, otherwise an empty ``required_metrics`` is read as "nothing
    #: measures this yet" — an instrumentation hole, which is the opposite of
    #: a satisfied requirement. Defaulting to ``True`` keeps the conservative
    #: reading: silence is a gap, never a licence to skip measurement.
    requires_measurement: bool = True

    @property
    def measurability(self) -> Measurability:
        """What this requirement's metric declaration actually promises."""
        return classify_declaration(
            self.required_metrics,
            requires_measurement=self.requires_measurement,
        ).status

    @property
    def measurability_reason(self) -> str | None:
        """Why the measurability status is what it is (``None`` if measured)."""
        return classify_declaration(
            self.required_metrics,
            requires_measurement=self.requires_measurement,
        ).reason

    acceptance_criteria: dict[str, Any] = Field(default_factory=dict)
    policy_ref: str | None = Field(default=None, min_length=1)

    @field_validator("reason_refs")
    @classmethod
    def reason_refs_must_be_well_formed(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        for item in value:
            parse_reason_ref(item)
        return value

    @field_validator("requirement_type")
    @classmethod
    def requirement_type_must_be_normalised(cls, value: str) -> str:
        normalised = value.strip().lower()
        if not normalised:
            raise ValueError("requirement_type must not be empty.")
        return normalised

    @field_serializer("required_capabilities", when_used="json")
    def _serialize_required_capabilities(
        self, value: frozenset[str]
    ) -> list[str]:
        return sorted(value)


class DatasetMatch(_FrozenModel):
    requirement_id: str = Field(min_length=1)
    dataset_version_id: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    coverage_score: float = Field(ge=0.0, le=1.0)
    quality_status: str = Field(min_length=1)
    matched_capabilities: frozenset[str] = frozenset()

    @field_validator("rationale")
    @classmethod
    def rationale_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("rationale must not be blank.")
        return value.strip()

    @field_serializer("matched_capabilities", when_used="json")
    def _serialize_matched_capabilities(
        self, value: frozenset[str]
    ) -> list[str]:
        return sorted(value)


class CoverageGap(_FrozenModel):
    requirement_id: str = Field(min_length=1)
    requirement_type: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    considered_dataset_version_ids: tuple[str, ...] = ()

    @field_validator("reason")
    @classmethod
    def reason_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason must not be blank.")
        return value.strip()


class EvaluationPlan(_FrozenModel):
    plan_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    agent_type: str = Field(min_length=1)
    from_agent_version_id: str = Field(min_length=1)
    to_agent_version_id: str = Field(min_length=1)
    requirements: tuple[EvaluationRequirement, ...] = ()
    dataset_matches: tuple[DatasetMatch, ...] = ()
    coverage_gaps: tuple[CoverageGap, ...] = ()
    selected_dataset_version_ids: tuple[str, ...] = ()
    selection_rationale: tuple[str, ...] = ()
    strategy_name: str = Field(min_length=1)
    strategy_version: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)
    change_completeness: ChangeCompleteness = "unknown"
    status: PlanStatus = "draft"
    limitations: tuple[str, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("agent_type")
    @classmethod
    def agent_type_must_be_normalised(cls, value: str) -> str:
        normalised = value.strip().lower()
        if not normalised:
            raise ValueError("agent_type must not be empty.")
        return normalised

    @model_validator(mode="after")
    def validate_consistency(self) -> "EvaluationPlan":
        requirement_ids = {item.requirement_id for item in self.requirements}

        if len(requirement_ids) != len(self.requirements):
            raise ValueError("requirement_id values must be unique.")

        for match in self.dataset_matches:
            if match.requirement_id not in requirement_ids:
                raise ValueError(
                    "dataset match references unknown requirement "
                    f"{match.requirement_id!r}."
                )

        for gap in self.coverage_gaps:
            if gap.requirement_id not in requirement_ids:
                raise ValueError(
                    "coverage gap references unknown requirement "
                    f"{gap.requirement_id!r}."
                )

        matched_requirements = {
            match.requirement_id for match in self.dataset_matches
        }
        gapped_requirements = {
            gap.requirement_id for gap in self.coverage_gaps
        }
        overlap = matched_requirements.intersection(gapped_requirements)

        if overlap:
            raise ValueError(
                "requirements cannot be both covered and uncovered: "
                + ", ".join(sorted(overlap))
            )

        return self


class RiskEvidence(_FrozenModel):
    evidence_id: str = Field(min_length=1)
    kind: ReasonKind
    requirement_type: str = Field(min_length=1)
    agent_id: str | None = Field(default=None, min_length=1)
    capability: str | None = Field(default=None, min_length=1)
    priority: RiskLevel = "medium"
    rationale: str = Field(min_length=1)
    recurrence_count: int = Field(default=1, ge=1)

    @field_validator("requirement_type")
    @classmethod
    def requirement_type_must_be_normalised(cls, value: str) -> str:
        normalised = value.strip().lower()
        if not normalised:
            raise ValueError("requirement_type must not be empty.")
        return normalised