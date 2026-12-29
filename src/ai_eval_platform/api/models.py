from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ai_eval_platform.planning.requested_metrics import (
    REQUESTED_METRICS_KEY,
    checked_metrics,
)


class AgentVersionRegistration(BaseModel):
    """Register one version: its label, its artifacts, and its planning keys.

    ``artifacts`` maps an artifact name to its content or an already-computed
    ``sha256:`` digest, exactly what ``planning.artifact_registry`` records.
    ``agent_type`` and ``capabilities`` are the documented ``agents.metadata``
    keys the planner reads; they are optional because a registration that only
    adds a version to an existing agent does not have to repeat them.
    ``requested_metrics`` lists the metrics an evaluation of this version must
    measure. It is stored under the same name in the version's ``config``.
    """

    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=100)
    artifacts: dict[str, str] = {}
    code_hash: str | None = Field(default=None, max_length=128)
    agent_type: str | None = None
    capabilities: list[str] = []
    config: dict[str, Any] = {}
    requested_metrics: list[str] | None = None
    prompt_version: str | None = Field(default=None, max_length=100)
    model_provider: str | None = Field(default=None, max_length=100)
    model_name: str | None = Field(default=None, max_length=255)
    parent_version_id: str | None = Field(default=None, max_length=64)

    @field_validator("requested_metrics")
    @classmethod
    def _known_metrics(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else list(checked_metrics(value))

    @field_validator("config")
    @classmethod
    def _one_place_for_the_metrics(cls, value: dict[str, Any]) -> dict[str, Any]:
        if REQUESTED_METRICS_KEY in value:
            raise ValueError(
                f"config must not contain {REQUESTED_METRICS_KEY}; "
                "send it as its own field"
            )
        return value

    def stored_config(self) -> dict[str, Any]:
        if self.requested_metrics is None:
            return dict(self.config)
        return {**self.config, REQUESTED_METRICS_KEY: self.requested_metrics}


class AgentVersionRegistered(BaseModel):
    """The ids the registration created or reused."""

    agent_id: str
    agent_version_id: str
    version: str
    artifacts: dict[str, str] = {}


class TriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_version_id: str = Field(min_length=1, max_length=64)


class TriggerAccepted(BaseModel):
    execution_id: str


class ExecutionResponse(BaseModel):
    """Persisted orchestration status, plus the decision when one exists.

    ``status`` is one of ``pending`` (row exists, nothing evaluated yet),
    ``running``, ``allowed`` / ``blocked`` / ``review`` / ``inconclusive`` (the policy's own outcome) or
    ``failed``. ``decision_id`` is null until the policy has decided.
    """

    execution_id: str
    plan_id: str
    status: str
    decision_id: str | None = None


class ReliabilityEvidenceResponse(BaseModel):
    """The persisted reliability annex for one execution.

    The annex is evidence, not the release verdict; ``decision_id`` and the
    policy outcome remain available from the execution route.
    """

    execution_id: str
    bundle_id: str
    evidence_bundle_content_hash: str
    reliability_evidence_hash: str
    report: dict[str, Any]


class ObservationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    observation_id: str
    source_event_id: str
    projection_version: str
    agent_id: str
    run_id: str
    event_type: str
    system_id: str
    system_version: str | None
    occurred_at: datetime
    observed_at: datetime
    sequence_number: int
    parent_event_id: str | None
    correlation_id: str | None
    causation_id: str | None
    step_id: str | None
    attributes: dict[str, Any]


class SignalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    signal_id: str
    origin: str
    source_event_id: str | None
    source_observation_id: str | None
    projection_version: str | None
    agent_id: str
    signal_type: str
    scope: str
    run_id: str | None
    evaluation_run_id: str | None
    window_start: datetime | None
    window_end: datetime | None
    detected_at: datetime
    payload: dict[str, Any]
    payload_type: str
    detector_name: str | None


class ComparisonMetricResponse(BaseModel):
    """One metric inside a persisted comparison.

    ``status`` is the comparison's own verdict (``improved`` / ``regressed`` /
    ``no_clear_difference`` / ``insufficient_evidence``). ``None`` fields are"
    genuinely absent: an ``insufficient_evidence`` metric has no p-value, and
    that absence must survive serialization rather than be filled in.
    """

    metric_name: str
    observation_unit: str | None = None
    design: str | None = None
    method: str | None = None
    metric_direction: str | None = None
    direction: str | None = None
    status: str | None = None
    baseline_sample_size: int | None = None
    candidate_sample_size: int | None = None
    compared_pair_count: int | None = None
    baseline_median: float | None = None
    candidate_median: float | None = None
    median_difference: float | None = None
    rank_biserial_correlation: float | None = None
    raw_p_value: float | None = None
    adjusted_p_value: float | None = None
    decision_p_value: float | None = None
    statistically_significant: bool = False
    insufficient_evidence_reasons: list[str] = []
    limitations: list[str] = []


class ComparisonResponse(BaseModel):
    differential_analysis_id: str
    analysis_id: str
    baseline_evaluation_run_id: str
    candidate_evaluation_run_id: str
    baseline_agent_version_id: str | None = None
    candidate_agent_version_id: str | None = None
    dataset_lineage_status: str = "unknown"
    alpha: float | None = None
    confidence_level: float | None = None
    metrics: list[ComparisonMetricResponse] = []
    regressed_metrics: list[str] = []
    limitations: list[str] = []
    created_at: datetime | None = None


class RegressionResponse(BaseModel):
    """A significant regression the release gate acts on.

    ``adjusted_p_value`` is compared against ``alpha`` — the alpha the
    comparison itself recorded. This record introduces no cutoff of its own,
    and ``rule_id`` names the policy rule that consumes it.
    """

    metric_name: str
    differential_analysis_id: str
    rule_id: str = "statistical_metric_regression"
    adjusted_p_value: float
    alpha: float
    median_difference: float | None = None
    rank_biserial_correlation: float | None = None
    baseline_median: float | None = None
    candidate_median: float | None = None
    baseline_evaluation_run_id: str | None = None
    candidate_evaluation_run_id: str | None = None


class DecisionResponse(BaseModel):
    """A persisted release decision, with the rule and evidence behind it."""

    decision_id: str
    outcome: str
    decision_semantics_version: str | None = None
    rule_category: str | None = None
    rule_id: str | None = None
    reasons: list[str] = []
    missing_requirements: list[str] = []
    execution_id: str | None = None
    plan_id: str | None = None
    evidence_bundle_id: str | None = None
    candidate_version_id: str | None = None
    baseline_version_id: str | None = None
    policy_version: str | None = None
    policy_content_hash: str | None = None
    evidence_bundle_content_hash: str | None = None
    human_review_required: bool = False
    decided_at: datetime
    metric_thresholds: dict[str, float] = {}
    metric_measurements: list[dict[str, Any]] = []
    comparison_regressions: list[dict[str, Any]] = []
    block_on_statistical_regression: bool | None = None
    unvalidated_judge_metrics: list[dict[str, Any]] | None = None
    limitations: list[str] | None = None
    run_evidence: dict[str, Any] | None = None


class OutboxBacklogResponse(BaseModel):
    """What is waiting to be published, and what has stopped publishing.

    ``exhausted`` rows are still ``pending`` in the table but will not be
    retried until an operator intervenes; reporting them separately is what
    keeps an undeliverable event from looking like an empty queue.
    """

    pending: int
    exhausted: int
    oldest_pending_at: datetime | None
    max_attempts: int
    relay_enabled: bool


class RCAReportResponse(BaseModel):
    investigation_id: str
    trigger_type: str
    status: str
    conclusion_level: str
    conclusion_type: str
    schema_version: str
    algorithm_name: str
    algorithm_version: str
    evidence_fingerprint: str
    hypotheses: list[dict[str, Any]]
    scope: dict[str, Any]
    limitations: list[str]
    analysis_id: str
    created_at: datetime
    updated_at: datetime


class MembershipSummary(BaseModel):
    tenant_id: str
    tenant_slug: str
    tenant_name: str
    role: str
    status: str


class CurrentUserResponse(BaseModel):
    user_id: str
    display_name: str | None
    email: str | None
    memberships: list[MembershipSummary]


class MemberResponse(BaseModel):
    membership_id: str
    user_id: str
    display_name: str | None
    email: str | None
    role: str
    status: str
    created_at: datetime


class InvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    role: str = Field(pattern="^(owner|admin|editor|viewer)$")


class InvitationCreated(BaseModel):
    invitation_id: str
    tenant_id: str
    email: str
    role: str
    expires_at: datetime
    token: str


class InvitationAccepted(BaseModel):
    tenant_id: str
    role: str
    membership_id: str


class RoleChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(pattern="^(owner|admin|editor|viewer)$")


class MembershipChanged(BaseModel):
    user_id: str
    role: str
    status: str
