from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def new_id() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class TenantOwnedMixin:
    """Nullable ownership for a row that predates or now belongs to a tenant.

    ``NULL`` means *unowned*, never *everyone's*. A tenant-scoped query filters
    on equality and therefore cannot see it; only the explicit legacy path may
    read or write unowned rows. Ownership is never inferred from a name or a
    client-supplied id.
    """

    tenant_id: Mapped[str | None] = mapped_column(
        ForeignKey("tenants.tenant_id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )


class Agent(TenantOwnedMixin, Base, TimestampMixin):
    __tablename__ = "agents"

    agent_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, nullable=False, default=dict)

    versions: Mapped[list[AgentVersion]] = relationship(back_populates="agent", cascade="all, delete-orphan")
    runs: Mapped[list[Run]] = relationship(back_populates="agent")
    policy_bindings: Mapped[list[AgentPolicy]] = relationship(back_populates="agent", cascade="all, delete-orphan")


class AgentVersion(TenantOwnedMixin, Base, TimestampMixin):
    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version", name="uq_agent_version"),)

    agent_version_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.agent_id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    code_hash: Mapped[str | None] = mapped_column(String(128))
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    prompt_version: Mapped[str | None] = mapped_column(String(100))
    model_provider: Mapped[str | None] = mapped_column(String(100))
    model_name: Mapped[str | None] = mapped_column(String(255))
    parent_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")

    agent: Mapped[Agent] = relationship(back_populates="versions")
    runs: Mapped[list[Run]] = relationship(back_populates="agent_version")
    artifacts: Mapped[list[AgentVersionArtifact]] = relationship(
        back_populates="agent_version", cascade="all, delete-orphan"
    )


class AgentVersionArtifact(Base, TimestampMixin):
    """The content digest of one artifact belonging to an agent version.

    A version string is a label; this row is the content behind it. Recording
    the digest is what lets a prompt rewrite, an edited tool schema or a
    re-indexed corpus be detected *without* anyone bumping ``prompt_version``.

    One row per (version, artifact name): re-recording the same name replaces
    the digest instead of appending history, because change analysis compares
    the two versions' current content, not a log of past content.
    """
    __tablename__ = "agent_version_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "agent_version_id",
            "artifact_name",
            name="uq_agent_version_artifact",
        ),
        Index("ix_agent_version_artifacts_fingerprint", "fingerprint"),
    )

    artifact_record_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    agent_version_id: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    artifact_name: Mapped[str] = mapped_column(String(255), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int | None] = mapped_column(Integer)

    agent_version: Mapped[AgentVersion] = relationship(back_populates="artifacts")


class Run(TenantOwnedMixin, Base, TimestampMixin):
    __tablename__ = "runs"
    __table_args__ = (
        Index("ix_runs_agent_started", "agent_id", "started_at"),
        Index("ix_runs_status_started", "status", "started_at"),
        CheckConstraint(
            "completeness IS NULL OR completeness IN "
            "('COMPLETE', 'INCOMPLETE', 'CONTRADICTORY', 'UNKNOWN')",
            name="ck_runs_completeness",
        ),
        CheckConstraint("event_count >= 0", name="ck_runs_event_count"),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.agent_id", ondelete="RESTRICT"), nullable=False, index=True)
    agent_version_id: Mapped[str | None] = mapped_column(ForeignKey("agent_versions.agent_version_id", ondelete="SET NULL"), index=True)
    external_run_id: Mapped[str | None] = mapped_column(String(255), index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running", index=True)
    input_text: Mapped[str | None] = mapped_column(Text)
    final_answer: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    monitoring_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    monitoring_claim_id: Mapped[str | None] = mapped_column(String(64))
    monitoring_claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error_type: Mapped[str | None] = mapped_column(String(255))
    error_message: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(String(128), index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, nullable=False, default=dict)
    completeness: Mapped[str | None] = mapped_column(String(16))
    event_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    events_refused_by_limit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    agent: Mapped[Agent] = relationship(back_populates="runs")
    agent_version: Mapped[AgentVersion | None] = relationship(back_populates="runs")
    events: Mapped[list[Event]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by=lambda: (
            func.coalesce(Event.producer_id, ""),
            Event.sequence_number,
            Event.event_id,
        ),
    )
    evaluation_results: Mapped[list[EvaluationResult]] = relationship(back_populates="run")

class Policy(Base, TimestampMixin):
    __tablename__ = "policies"

    policy_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    policy_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    owner: Mapped[str | None] = mapped_column(String(255))

    versions: Mapped[list[PolicyVersion]] = relationship(back_populates="policy", cascade="all, delete-orphan")


class PolicyVersion(Base, TimestampMixin):
    __tablename__ = "policy_versions"
    __table_args__ = (UniqueConstraint("policy_id", "version", name="uq_policy_version"),)

    policy_version_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    policy_id: Mapped[str] = mapped_column(ForeignKey("policies.policy_id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    rules: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    content_hash: Mapped[str | None] = mapped_column(String(128))
    change_summary: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    policy: Mapped[Policy] = relationship(back_populates="versions")
    bindings: Mapped[list[AgentPolicy]] = relationship(back_populates="policy_version")
    decisions: Mapped[list[PolicyDecision]] = relationship(back_populates="policy_version")


class AgentPolicy(Base, TimestampMixin):
    """An effective-dated binding between an agent and a specific policy version."""
    __tablename__ = "agent_policies"
    __table_args__ = (
        UniqueConstraint("agent_id", "policy_version_id", "effective_from", name="uq_agent_policy_binding"),
        Index("ix_agent_policies_effective", "agent_id", "effective_from", "effective_to"),
    )

    agent_policy_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.agent_id", ondelete="CASCADE"), nullable=False)
    policy_version_id: Mapped[str] = mapped_column(ForeignKey("policy_versions.policy_version_id", ondelete="RESTRICT"), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    configuration_override: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    agent: Mapped[Agent] = relationship(back_populates="policy_bindings")
    policy_version: Mapped[PolicyVersion] = relationship(back_populates="bindings")

class Event(TenantOwnedMixin, Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_run_producer_sequence", "run_id", "producer_id", "sequence_number"),
        CheckConstraint(
            "evidence_basis IS NULL OR evidence_basis IN ('OBSERVED', 'CLAIMED')",
            name="ck_events_evidence_basis",
        ),
        CheckConstraint(
            "registration IS NULL OR registration = 'UNREGISTERED'",
            name="ck_events_registration",
        ),
        Index(
            "ix_events_run_started",
            "run_id",
            postgresql_where=text("event_type = 'run_started'"),
            sqlite_where=text("event_type = 'run_started'"),
        ),
        Index("ix_events_run_time", "run_id", "occurred_at"),
        Index("ix_events_type_time", "event_type", "occurred_at"),
        Index("ix_events_correlation", "correlation_id"),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0")
    system_id: Mapped[str] = mapped_column(String(255), nullable=False, default="gaia-agent")
    system_version: Mapped[str | None] = mapped_column(String(100))
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    parent_event_id: Mapped[str | None] = mapped_column(ForeignKey("events.event_id", ondelete="SET NULL"), index=True)
    correlation_id: Mapped[str | None] = mapped_column(String(128))
    causation_id: Mapped[str | None] = mapped_column(String(64))
    step_id: Mapped[str | None] = mapped_column(String(128), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    producer_id: Mapped[str | None] = mapped_column(String(128))
    evidence_basis: Mapped[str | None] = mapped_column(String(16))
    trace_id: Mapped[str | None] = mapped_column(String(128))
    session_id: Mapped[str | None] = mapped_column(String(128))
    registration: Mapped[str | None] = mapped_column(String(16))
    derived_from: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))

    run: Mapped[Run] = relationship(back_populates="events")
    parent_event: Mapped[Event | None] = relationship(remote_side=[event_id], back_populates="child_events")
    child_events: Mapped[list[Event]] = relationship(back_populates="parent_event")
    behavior_detail: Mapped[AgentBehaviorEvent | None] = relationship(back_populates="event", cascade="all, delete-orphan", uselist=False)
    context_detail: Mapped[ContextEvent | None] = relationship(back_populates="event", cascade="all, delete-orphan", uselist=False)
    execution_detail: Mapped[ExecutionEvent | None] = relationship(back_populates="event", cascade="all, delete-orphan", uselist=False)
    policy_decisions: Mapped[list[PolicyDecision]] = relationship(back_populates="event")


class AgentProfileRecord(TenantOwnedMixin, Base):
    __tablename__ = "agent_profiles"
    __table_args__ = (
        UniqueConstraint("agent_version_id", "profile_version", name="uq_agent_profiles_version"),
        CheckConstraint("length(content_hash) = 64", name="ck_agent_profiles_content_hash"),
        Index("ix_agent_profiles_newest", "agent_version_id", "created_at", "profile_version"),
    )

    profile_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    agent_version_id: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="RESTRICT"), nullable=False
    )
    profile_version: Mapped[str] = mapped_column(String(100), nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class CoverageGapOccurrence(TenantOwnedMixin, Base):
    __tablename__ = "coverage_gap_occurrences"
    __table_args__ = (
        UniqueConstraint("kind", "code", "source_key", name="uq_coverage_gap_occurrences_source"),
        CheckConstraint(
            "kind IN ('EVENT_REFUSED', 'EVENT_UNREGISTERED', 'FIELD_MISSING', 'NOT_OBSERVABLE', "
            "'RUN_INCOMPLETE', 'EVALUATION_REFUSED', 'RUN_CONTRADICTORY', 'UNEXPLAINED_FAILURE', "
            "'TOOL_UNDECLARED', 'TOTALS_MISMATCH', 'AGENT_CALL_FAILED')",
            name="ck_coverage_gap_occurrences_kind",
        ),
        Index("ix_coverage_gap_occurrences_totals", "tenant_id", "kind", "code"),
        Index("ix_coverage_gap_occurrences_run_id", "run_id"),
        Index("ix_coverage_gap_occurrences_states", "agent_version_id", "kind", "code", "occurred_at"),
    )

    gap_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    code: Mapped[str] = mapped_column(String(128), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_version_id: Mapped[str | None] = mapped_column(String(64))
    profile_version: Mapped[str | None] = mapped_column(String(100))
    adapter_version: Mapped[str | None] = mapped_column(String(100))
    run_id: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    source_key: Mapped[str] = mapped_column(String(64), nullable=False)


class CoverageGapResolution(TenantOwnedMixin, Base):
    __tablename__ = "coverage_gap_resolutions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('EVENT_REFUSED', 'EVENT_UNREGISTERED', 'FIELD_MISSING', 'NOT_OBSERVABLE', "
            "'RUN_INCOMPLETE', 'EVALUATION_REFUSED', 'RUN_CONTRADICTORY', 'UNEXPLAINED_FAILURE', "
            "'TOOL_UNDECLARED', 'TOTALS_MISMATCH', 'AGENT_CALL_FAILED')",
            name="ck_coverage_gap_resolutions_kind",
        ),
        CheckConstraint(
            "resolution IN ('FIX_AGENT', 'FIX_ADAPTER', 'EXTEND_CONTRACT', 'CORRECT_REFUSAL', 'NOT_NOW')",
            name="ck_coverage_gap_resolutions_resolution",
        ),
        Index("ix_coverage_gap_resolutions_latest", "agent_version_id", "kind", "code", "resolved_at"),
    )

    resolution_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    agent_version_id: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    code: Mapped[str] = mapped_column(String(128), nullable=False)
    resolution: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    resolved_by: Mapped[str] = mapped_column(String(255), nullable=False)
    resolved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class AgentCallAttempt(TenantOwnedMixin, Base):
    __tablename__ = "agent_call_attempts"
    __table_args__ = (
        UniqueConstraint(
            "execution_id", "agent_version_id", "case_id", "attempt_number",
            name="uq_agent_call_attempts_number",
        ),
        CheckConstraint("attempt_number >= 1", name="ck_agent_call_attempts_number"),
        CheckConstraint("cause IN ('FIRST', 'HTTP', 'JOB', 'RECLAIM', 'PERSON')", name="ck_agent_call_attempts_cause"),
        CheckConstraint("ended_at IS NULL OR ended_at >= started_at", name="ck_agent_call_attempts_times"),
        CheckConstraint(
            "ended_at IS NOT NULL OR (failure_code IS NULL AND http_status IS NULL AND reached_agent "
            "IS NULL AND detail_code IS NULL AND detail_field IS NULL)",
            name="ck_agent_call_attempts_open",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code IN ('CONNECTION_FAILED', 'CONNECTION_LOST', "
            "'AUTH_REJECTED', 'ENDPOINT_NOT_FOUND', 'RATE_LIMITED', 'SERVICE_UNAVAILABLE', "
            "'SERVER_ERROR', 'REQUEST_REJECTED', 'PLATFORM_TIMEOUT', 'INVALID_RESPONSE', 'UNKNOWN', "
            "'WORKER_LOST')",
            name="ck_agent_call_attempts_failure_code",
        ),
        CheckConstraint("http_status IS NULL OR (http_status >= 100 AND http_status <= 999)", name="ck_agent_call_attempts_http_status"),
        CheckConstraint("reached_agent IS NULL OR reached_agent IN ('NO', 'MAYBE', 'YES')", name="ck_agent_call_attempts_reached_agent"),
        CheckConstraint(
            "detail_code IS NULL OR detail_code IN ('EMPTY_BODY', 'NOT_UTF8', 'NOT_JSON', "
            "'NOT_AN_OBJECT', 'WRONG_TYPE', 'EMPTY_VALUE', 'MISSING_FIELD', 'OUT_OF_RANGE', "
            "'UNKNOWN_VALUE', 'CONFLICTING_FIELDS', 'STEP_REFUSED')",
            name="ck_agent_call_attempts_detail_code",
        ),
        CheckConstraint(
            "(detail_code IS NULL OR failure_code IS NOT NULL) AND (detail_field IS NULL OR "
            "detail_code IS NOT NULL)",
            name="ck_agent_call_attempts_detail",
        ),
        Index("ix_agent_call_attempts_run_id", "run_id"),
    )

    attempt_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    execution_id: Mapped[str] = mapped_column(
        ForeignKey("plan_executions.execution_id", ondelete="RESTRICT"), nullable=False
    )
    case_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_cases.case_id", ondelete="RESTRICT"), nullable=False
    )
    agent_version_id: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="RESTRICT"), nullable=False
    )
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.run_id", ondelete="RESTRICT"), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    cause: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(32))
    http_status: Mapped[int | None] = mapped_column(Integer)
    reached_agent: Mapped[str | None] = mapped_column(String(8))
    detail_code: Mapped[str | None] = mapped_column(String(32))
    detail_field: Mapped[str | None] = mapped_column(String(64))


class CaseInvestigation(TenantOwnedMixin, Base):
    __tablename__ = "case_investigations"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_case_investigations_run"),
        CheckConstraint(
            "failing_version IN ('NEW', 'OLD')",
            name="ck_case_investigations_failing_version",
        ),
        CheckConstraint(
            "other_version_id IS NULL OR other_version_id <> failing_version_id",
            name="ck_case_investigations_versions",
        ),
        CheckConstraint(
            "control_kind IN ('ANSWERED_BEFORE', 'NOT_ASKED_BEFORE', 'NONE')",
            name="ck_case_investigations_control_kind",
        ),
        CheckConstraint(
            "(control_kind = 'NONE') = (control_case_id IS NULL) AND (control_case_id IS NULL OR "
            "control_case_id <> case_id)",
            name="ck_case_investigations_control_case",
        ),
        CheckConstraint(
            "cases_asked >= 1 AND cases_answered >= 0 AND cases_answered <= cases_asked AND "
            "(control_kind = 'ANSWERED_BEFORE') = (cases_answered > 0)",
            name="ck_case_investigations_counts",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code IN ('CONNECTION_FAILED', 'CONNECTION_LOST', "
            "'AUTH_REJECTED', 'ENDPOINT_NOT_FOUND', 'RATE_LIMITED', 'SERVICE_UNAVAILABLE', "
            "'SERVER_ERROR', 'REQUEST_REJECTED', 'PLATFORM_TIMEOUT', 'INVALID_RESPONSE', 'UNKNOWN')",
            name="ck_case_investigations_failure_code",
        ),
        CheckConstraint(
            "stop_reason IS NULL OR stop_reason IN ('STEP_LIMIT', 'TIMEOUT', 'AGENT_ERROR', "
            "'INVALID_OUTPUT', 'CANCELLED', 'WORKER_LOST')",
            name="ck_case_investigations_stop_reason",
        ),
        CheckConstraint(
            "claimed_stop_code IS NULL OR claimed_stop_code IN ('CONTEXT_LIMIT', 'INVALID_STEPS', "
            "'MODEL_UNAVAILABLE', 'TOOL_UNAVAILABLE')",
            name="ck_case_investigations_claimed_stop_code",
        ),
        CheckConstraint(
            "detail_code IS NULL OR detail_code IN ('EMPTY_BODY', 'NOT_UTF8', 'NOT_JSON', "
            "'NOT_AN_OBJECT', 'WRONG_TYPE', 'EMPTY_VALUE', 'MISSING_FIELD', 'OUT_OF_RANGE', "
            "'UNKNOWN_VALUE', 'CONFLICTING_FIELDS', 'STEP_REFUSED')",
            name="ck_case_investigations_detail_code",
        ),
        CheckConstraint(
            "state IN ('WAITING', 'RUNNING', 'FINISHED', 'NOT_INVESTIGATED')",
            name="ck_case_investigations_state",
        ),
        CheckConstraint(
            "not_investigated_reason IS NULL OR not_investigated_reason IN ('ACCESS_OR_ADDRESS', "
            "'RATE_LIMITED', 'CAUSE_NOT_NAMED', 'AGENT_ANSWERED', 'PLATFORM_STOPPED', 'STEP_REFUSED', "
            "'CONTRADICTORY_CODES', 'CODE_WITHOUT_DECISION', 'NOT_PROVEN_HARMLESS_FAILING_VERSION', "
            "'NOT_PROVEN_HARMLESS_OTHER_VERSION', 'UNDECLARED_TOOL_USED', 'CASE_LIMIT_REACHED', "
            "'JOB_LIMIT_REACHED')",
            name="ck_case_investigations_reason",
        ),
        CheckConstraint(
            "verdict_code IS NULL OR verdict_code IN ('SUSPECT_ENVIRONMENT', 'SUSPECT_NEW_VERSION', "
            "'SUSPECT_OLD_VERSION', 'SUSPECT_VERSION_NEVER_WORKED', 'SUSPECT_OLD_DEFECT_OR_CASE', "
            "'SUSPECT_UNSTABLE', 'NOT_REPRODUCED', 'UNKNOWN')",
            name="ck_case_investigations_verdict_code",
        ),
        CheckConstraint(
            "origin IS NULL OR origin IN ('SAID', 'SAID_WITH_STEPS', 'OBSERVED')",
            name="ck_case_investigations_origin",
        ),
        CheckConstraint(
            "(state = 'FINISHED') = (verdict_code IS NOT NULL) AND (state = 'FINISHED') = (origin IS "
            "NOT NULL) AND (state = 'NOT_INVESTIGATED') = (not_investigated_reason IS NOT NULL)",
            name="ck_case_investigations_result",
        ),
        CheckConstraint(
            "(state = 'RUNNING') = (lease_owner IS NOT NULL) AND (state = 'RUNNING') = "
            "(lease_expires_at IS NOT NULL) AND lease_token >= 0",
            name="ck_case_investigations_lease",
        ),
        CheckConstraint(
            "(state IN ('FINISHED', 'NOT_INVESTIGATED')) = (ended_at IS NOT NULL) AND (state IN "
            "('WAITING', 'NOT_INVESTIGATED') OR started_at IS NOT NULL) AND (state <> 'WAITING' OR "
            "started_at IS NULL) AND (ended_at IS NULL OR started_at IS NULL OR ended_at >= "
            "started_at)",
            name="ck_case_investigations_times",
        ),
        Index("ix_case_investigations_execution_id", "execution_id"),
        Index("ix_case_investigations_claimable", "state", "created_at"),
    )

    investigation_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    execution_id: Mapped[str] = mapped_column(
        ForeignKey("plan_executions.execution_id", ondelete="RESTRICT"), nullable=False
    )
    run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.run_id", ondelete="RESTRICT"), nullable=False
    )
    case_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_cases.case_id", ondelete="RESTRICT"), nullable=False
    )
    dataset_version_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_versions.dataset_version_id", ondelete="RESTRICT"), nullable=False
    )
    failing_version_id: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="RESTRICT"), nullable=False
    )
    other_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="RESTRICT"), nullable=True
    )
    failing_version: Mapped[str] = mapped_column(String(8), nullable=False)
    control_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    control_case_id: Mapped[str | None] = mapped_column(
        ForeignKey("evaluation_cases.case_id", ondelete="RESTRICT"), nullable=True
    )
    cases_asked: Mapped[int] = mapped_column(Integer, nullable=False)
    cases_answered: Mapped[int] = mapped_column(Integer, nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(32))
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    claimed_stop_code: Mapped[str | None] = mapped_column(String(32))
    detail_code: Mapped[str | None] = mapped_column(String(32))
    steps_agree: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    not_investigated_reason: Mapped[str | None] = mapped_column(String(64))
    verdict_code: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[str | None] = mapped_column(String(32))
    lease_owner: Mapped[str | None] = mapped_column(String(255))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InvestigationRequest(TenantOwnedMixin, Base):
    __tablename__ = "investigation_requests"
    __table_args__ = (
        UniqueConstraint("investigation_id", "experiment", "request_number", name="uq_investigation_requests_number"),
        CheckConstraint(
            "experiment IN ('CONTROL_CASE', 'SAME_CASE', 'OTHER_VERSION')",
            name="ck_investigation_requests_experiment",
        ),
        CheckConstraint(
            "request_number >= 1 AND ((experiment = 'CONTROL_CASE' AND request_number <= 1) OR "
            "(experiment = 'SAME_CASE' AND request_number <= 3) OR (experiment = 'OTHER_VERSION' AND "
            "request_number <= 2))",
            name="ck_investigation_requests_number",
        ),
        CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at",
            name="ck_investigation_requests_times",
        ),
        CheckConstraint(
            "outcome IS NULL OR outcome IN ('PASSED', 'FAILED', 'NO_RESULT')",
            name="ck_investigation_requests_outcome",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code IN ('CONNECTION_FAILED', 'CONNECTION_LOST', "
            "'AUTH_REJECTED', 'ENDPOINT_NOT_FOUND', 'RATE_LIMITED', 'SERVICE_UNAVAILABLE', "
            "'SERVER_ERROR', 'REQUEST_REJECTED', 'PLATFORM_TIMEOUT', 'INVALID_RESPONSE', 'UNKNOWN')",
            name="ck_investigation_requests_failure_code",
        ),
        CheckConstraint(
            "stop_reason IS NULL OR stop_reason IN ('STEP_LIMIT', 'TIMEOUT', 'AGENT_ERROR', "
            "'INVALID_OUTPUT', 'CANCELLED', 'WORKER_LOST')",
            name="ck_investigation_requests_stop_reason",
        ),
        CheckConstraint(
            "claimed_stop_code IS NULL OR claimed_stop_code IN ('CONTEXT_LIMIT', 'INVALID_STEPS', "
            "'MODEL_UNAVAILABLE', 'TOOL_UNAVAILABLE')",
            name="ck_investigation_requests_claimed_stop_code",
        ),
        CheckConstraint(
            "detail_code IS NULL OR detail_code IN ('EMPTY_BODY', 'NOT_UTF8', 'NOT_JSON', "
            "'NOT_AN_OBJECT', 'WRONG_TYPE', 'EMPTY_VALUE', 'MISSING_FIELD', 'OUT_OF_RANGE', "
            "'UNKNOWN_VALUE', 'CONFLICTING_FIELDS', 'STEP_REFUSED')",
            name="ck_investigation_requests_detail_code",
        ),
        CheckConstraint(
            "(ended_at IS NULL) = (outcome IS NULL)",
            name="ck_investigation_requests_closed",
        ),
        CheckConstraint(
            "(outcome IS NOT NULL AND outcome = 'FAILED') = (failure_code IS NOT NULL OR stop_reason "
            "IS NOT NULL OR claimed_stop_code IS NOT NULL)",
            name="ck_investigation_requests_failed",
        ),
        CheckConstraint(
            "(outcome IS NOT NULL AND outcome = 'FAILED') OR (detail_code IS NULL AND NOT "
            "steps_agree)",
            name="ck_investigation_requests_details",
        ),
        Index(
            "uq_investigation_requests_open", "investigation_id", unique=True,
            postgresql_where=text("ended_at IS NULL"), sqlite_where=text("ended_at IS NULL"),
        ),
    )

    request_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("case_investigations.investigation_id", ondelete="RESTRICT"), nullable=False
    )
    experiment: Mapped[str] = mapped_column(String(16), nullable=False)
    request_number: Mapped[int] = mapped_column(Integer, nullable=False)
    case_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_cases.case_id", ondelete="RESTRICT"), nullable=False
    )
    agent_version_id: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="RESTRICT"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(String(16))
    failure_code: Mapped[str | None] = mapped_column(String(32))
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    claimed_stop_code: Mapped[str | None] = mapped_column(String(32))
    detail_code: Mapped[str | None] = mapped_column(String(32))
    steps_agree: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class EventObservation(TenantOwnedMixin, Base):
    """Versioned normalized projection of a source event, never an anomaly finding."""
    __tablename__ = "event_observations"
    __table_args__ = (
        UniqueConstraint("source_event_id", "projection_version", name="uq_observation_source_projection"),
        Index("ix_observations_agent_time", "agent_id", "observed_at"),
        Index("ix_observations_run_sequence", "run_id", "sequence_number"),
        Index("ix_observations_type_time", "event_type", "occurred_at"),
    )

    observation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True)
    projection_version: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.agent_id", ondelete="RESTRICT"), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(150), nullable=False)
    system_id: Mapped[str] = mapped_column(String(255), nullable=False)
    system_version: Mapped[str | None] = mapped_column(String(100))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_event_id: Mapped[str | None] = mapped_column(String(64))
    correlation_id: Mapped[str | None] = mapped_column(String(128))
    causation_id: Mapped[str | None] = mapped_column(String(64))
    step_id: Mapped[str | None] = mapped_column(String(128))
    attributes: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class AgentBehaviorEvent(Base):
    __tablename__ = "agent_behavior_events"

    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True)
    behavior_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    action: Mapped[str | None] = mapped_column(String(255))
    decision_summary: Mapped[str | None] = mapped_column(Text)
    rationale: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    outcome: Mapped[str | None] = mapped_column(String(100))
    related_event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    event: Mapped[Event] = relationship(back_populates="behavior_detail")


class ContextEvent(Base):
    __tablename__ = "context_events"

    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True)
    context_type: Mapped[str] = mapped_column(String(100), nullable=False, default="assembled")
    query_text: Mapped[str | None] = mapped_column(Text)
    resource_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    selected_resource_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    included_resource_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_count: Mapped[int | None] = mapped_column(Integer)
    context_hash: Mapped[str | None] = mapped_column(String(128))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    event: Mapped[Event] = relationship(back_populates="context_detail")
    resources: Mapped[list[ContextResource]] = relationship(back_populates="context_event", cascade="all, delete-orphan")


class ContextResource(Base):
    """One resource considered for a context; distinguishes retrieved from actually included."""
    __tablename__ = "context_resources"
    __table_args__ = (
        Index("ix_context_resource_identity", "resource_type", "resource_id", "resource_version"),
        CheckConstraint("rank IS NULL OR rank >= 0", name="ck_context_resource_rank_nonnegative"),
    )

    context_resource_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    context_event_id: Mapped[str] = mapped_column(ForeignKey("context_events.event_id", ondelete="CASCADE"), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(512), nullable=False)
    resource_version: Mapped[str | None] = mapped_column(String(255))
    source: Mapped[str | None] = mapped_column(String(255))
    rank: Mapped[int | None] = mapped_column(Integer)
    relevance_score: Mapped[float | None] = mapped_column(Float)
    retrieved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    included_in_prompt: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    content_hash: Mapped[str | None] = mapped_column(String(128))
    token_count: Mapped[int | None] = mapped_column(Integer)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, nullable=False, default=dict)

    context_event: Mapped[ContextEvent] = relationship(back_populates="resources")


class ExecutionEvent(Base):
    __tablename__ = "execution_events"
    __table_args__ = (Index("ix_execution_tool_time", "tool_name", "started_at"),)

    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True)
    execution_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    tool_name: Mapped[str | None] = mapped_column(String(255), index=True)
    operation: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str | None] = mapped_column(String(32), index=True)
    attempt_number: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    input_hash: Mapped[str | None] = mapped_column(String(128))
    output_hash: Mapped[str | None] = mapped_column(String(128))
    error_type: Mapped[str | None] = mapped_column(String(255))
    error_message: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    event: Mapped[Event] = relationship(back_populates="execution_detail")


class PersistedSignal(TenantOwnedMixin, Base):
    __tablename__ = "persisted_signals"
    __table_args__ = (
        CheckConstraint("scope IN ('run', 'evaluation', 'window')", name="ck_persisted_signal_scope"),
        CheckConstraint(
            "(scope <> 'run' OR (run_id IS NOT NULL AND evaluation_run_id IS NULL AND window_start IS NULL AND window_end IS NULL)) AND "
            "(scope <> 'evaluation' OR (evaluation_run_id IS NOT NULL AND run_id IS NULL AND window_start IS NULL AND window_end IS NULL)) AND "
            "(scope <> 'window' OR (window_start IS NOT NULL AND window_end IS NOT NULL AND window_start < window_end AND run_id IS NULL))",
            name="ck_persisted_signal_shape",
        ),
        Index("ix_persisted_signals_agent_time", "agent_id", "detected_at"),
        Index("ix_persisted_signals_type_time", "signal_type", "detected_at"),
        Index("uq_persisted_signals_dedupe_key", "dedupe_key", unique=True),
        Index("uq_persisted_signal_source_projection", "source_event_id", "origin", "projection_version", unique=True),
    )

    signal_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    origin: Mapped[str] = mapped_column(String(32), nullable=False, default="detector", server_default="detector", index=True)
    source_event_id: Mapped[str | None] = mapped_column(ForeignKey("events.event_id", ondelete="CASCADE"), index=True)
    source_observation_id: Mapped[str | None] = mapped_column(ForeignKey("event_observations.observation_id", ondelete="CASCADE"), index=True)
    projection_version: Mapped[str | None] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.agent_id", ondelete="RESTRICT"), nullable=False, index=True)
    signal_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.run_id", ondelete="CASCADE"), index=True)
    evaluation_run_id: Mapped[str | None] = mapped_column(ForeignKey("evaluation_runs.evaluation_run_id", ondelete="CASCADE"), index=True)
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    payload_type: Mapped[str] = mapped_column(String(100), nullable=False)
    detector_name: Mapped[str | None] = mapped_column(String(255))
    dedupe_key: Mapped[str | None] = mapped_column(String(64))

class PersistedEvidenceRecord(Base):
    """Durable, agent-agnostic evidence registry."""

    __tablename__ = "evidence_records"
    __table_args__ = (
        Index("ix_evidence_domain_observed", "domain", "observed_at"),
        Index("ix_evidence_subject_observed",
              "subject_type", "subject_id", "observed_at"),
        Index("ix_evidence_agent_observed", "agent_id", "observed_at"),
        Index("ix_evidence_system_observed", "system_id", "observed_at"),
        Index("ix_evidence_run", "run_id"),
        Index("ix_evidence_evaluation_run", "evaluation_run_id"),
    )

    evidence_id: Mapped[str] = mapped_column(
        String(64), primary_key=True
    )

    # Polymorphic source: signal, event, trace, metric, log, etc.
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence_kind: Mapped[str] = mapped_column(String(100), nullable=False)
    domain: Mapped[str] = mapped_column(String(100), nullable=False)

    # Evidence may describe an agent, service, model, component, or system.
    subject_type: Mapped[str] = mapped_column(String(100), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(255), nullable=False)
    agent_id: Mapped[str | None] = mapped_column(String(64), index=True)

    system_id: Mapped[str | None] = mapped_column(String(255))
    system_version: Mapped[str | None] = mapped_column(String(100))
    run_id: Mapped[str | None] = mapped_column(String(64))
    evaluation_run_id: Mapped[str | None] = mapped_column(String(64))

    trace_id: Mapped[str | None] = mapped_column(String(128))
    span_id: Mapped[str | None] = mapped_column(String(128))
    parent_span_id: Mapped[str | None] = mapped_column(String(128))
    component_id: Mapped[str | None] = mapped_column(String(255))

    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    attributes: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    limitations: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    source_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PersistedRelationship(Base):
    """A versioned analytical relationship; never assumed causal by default."""

    __tablename__ = "persisted_relationships"
    __table_args__ = (
        CheckConstraint(
            "status IN ('candidate', 'validated', 'rejected')",
            name="ck_persisted_relationship_status",
        ),
        UniqueConstraint(
            "analysis_id", "relationship_key",
            name="uq_relationship_analysis_key",
        ),
        Index("ix_relationship_status_discovered", "status", "discovered_at"),
        Index("ix_relationship_type_discovered",
              "relationship_type", "discovered_at"),
    )

    relationship_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=new_id
    )

    # Analysis provenance: re-analysis creates a distinct historical result.
    analysis_id: Mapped[str] = mapped_column(
        ForeignKey("analyses.analysis_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    relationship_key: Mapped[str] = mapped_column(
        String(128), nullable=False
    )

    relationship_type: Mapped[str] = mapped_column(
        String(100), nullable=False
    )
    basis: Mapped[str] = mapped_column(String(100), nullable=False)

    # Detection produces candidates; validation must be an explicit action.
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="candidate", server_default="candidate"
    )

    algorithm_name: Mapped[str] = mapped_column(
        String(255), nullable=False
    )
    algorithm_version: Mapped[str] = mapped_column(
        String(100), nullable=False
    )

    # Only common scope belongs here. Per-evidence scope stays on each record.
    scope: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    attributes: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    limitations: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )

    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    validated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    validated_by: Mapped[str | None] = mapped_column(String(255))
    validation_notes: Mapped[str | None] = mapped_column(Text)


class RelationshipEvidence(Base):
    """Explicit, ordered evidence links for a persisted relationship."""

    __tablename__ = "relationship_evidence"
    __table_args__ = (
        CheckConstraint(
            "role IN ('supporting', 'counter', 'context')",
            name="ck_relationship_evidence_role",
        ),
        UniqueConstraint(
            "relationship_id", "evidence_id", "role",
            name="uq_relationship_evidence_role",
        ),
        Index("ix_relationship_evidence_evidence", "evidence_id"),
    )

    relationship_evidence_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=new_id
    )
    relationship_id: Mapped[str] = mapped_column(
        ForeignKey(
            "persisted_relationships.relationship_id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    evidence_id: Mapped[str] = mapped_column(
        ForeignKey("evidence_records.evidence_id", ondelete="RESTRICT"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(
        String(32), nullable=False
    )
    evidence_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
class PolicyDecision(TenantOwnedMixin, Base):
    __tablename__ = "policy_decisions"
    __table_args__ = (
        Index("ix_policy_decisions_policy_time", "policy_version_id", "decided_at"),
        Index("ix_policy_decisions_outcome_time", "outcome", "decided_at"),
        Index("ix_policy_decisions_plan", "plan_id"),
        Index(
            "uq_policy_decision_bundle_version",
            "evidence_bundle_id",
            "policy_version_id",
            unique=True,
            postgresql_where=text("evidence_bundle_id IS NOT NULL"),
            sqlite_where=text("evidence_bundle_id IS NOT NULL"),
        ),
    )

    policy_decision_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    event_id: Mapped[str | None] = mapped_column(ForeignKey("events.event_id", ondelete="SET NULL"), index=True)
    # A decision may concern a single observed run OR a whole change-release
    # evaluation. Exactly one of ``run_id`` / ``plan_id`` identifies its scope.
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=True, index=True)
    plan_id: Mapped[str | None] = mapped_column(String(64), index=True)
    evidence_bundle_id: Mapped[str | None] = mapped_column(
        ForeignKey("evidence_bundles.bundle_id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    policy_version_id: Mapped[str] = mapped_column(ForeignKey("policy_versions.policy_version_id", ondelete="RESTRICT"), nullable=False, index=True)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    decision_semantics_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0", server_default="1.0.0")
    rule_id: Mapped[str | None] = mapped_column(String(255))
    reason: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str | None] = mapped_column(String(255))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    human_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    human_review_outcome: Mapped[str | None] = mapped_column(String(100))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    event: Mapped[Event | None] = relationship(back_populates="policy_decisions")
    policy_version: Mapped[PolicyVersion] = relationship(back_populates="decisions")


class Dataset(TenantOwnedMixin, Base, TimestampMixin):
    __tablename__ = "datasets"

    dataset_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(512))
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, nullable=False, default=dict)

    versions: Mapped[list[DatasetVersion]] = relationship(back_populates="dataset", cascade="all, delete-orphan")


class DatasetVersion(TenantOwnedMixin, Base, TimestampMixin):
    __tablename__ = "dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "version", name="uq_dataset_version"),)

    dataset_version_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.dataset_id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    content_hash: Mapped[str | None] = mapped_column(String(128))
    case_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    storage_uri: Mapped[str | None] = mapped_column(String(1024))
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, nullable=False, default=dict)

    dataset: Mapped[Dataset] = relationship(back_populates="versions")
    cases: Mapped[list[EvaluationCase]] = relationship(back_populates="dataset_version", cascade="all, delete-orphan")
    evaluation_runs: Mapped[list[EvaluationRun]] = relationship(back_populates="dataset_version")


class EvaluationCase(TenantOwnedMixin, Base, TimestampMixin):
    __tablename__ = "evaluation_cases"
    __table_args__ = (UniqueConstraint("dataset_version_id", "external_case_id", name="uq_case_external_id_per_version"),)

    case_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    dataset_version_id: Mapped[str] = mapped_column(ForeignKey("dataset_versions.dataset_version_id", ondelete="CASCADE"), nullable=False, index=True)
    external_case_id: Mapped[str | None] = mapped_column(String(255))
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_answer: Mapped[str | None] = mapped_column(Text)
    task_type: Mapped[str | None] = mapped_column(String(100), index=True)
    difficulty: Mapped[str | None] = mapped_column(String(50))
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, nullable=False, default=dict)

    dataset_version: Mapped[DatasetVersion] = relationship(back_populates="cases")
    results: Mapped[list[EvaluationResult]] = relationship(back_populates="evaluation_case")


class EvaluationRun(TenantOwnedMixin, Base, TimestampMixin):
    __tablename__ = "evaluation_runs"
    __table_args__ = (Index("ix_evaluation_runs_status_created", "status", "created_at"),)

    evaluation_run_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    dataset_version_id: Mapped[str | None] = mapped_column(ForeignKey("dataset_versions.dataset_version_id", ondelete="RESTRICT"), index=True)
    agent_version_id: Mapped[str] = mapped_column(ForeignKey("agent_versions.agent_version_id", ondelete="RESTRICT"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    evaluator_version: Mapped[str | None] = mapped_column(String(100))
    evaluator_set_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    total_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    dataset_version: Mapped[DatasetVersion] = relationship(back_populates="evaluation_runs")
    results: Mapped[list[EvaluationResult]] = relationship(back_populates="evaluation_run", cascade="all, delete-orphan")


class EvaluationResult(TenantOwnedMixin, Base):
    __tablename__ = "evaluation_results"
    __table_args__ = (
        Index(
            "uq_evaluation_result_online",
            "run_id",
            "metric_name",
            unique=True,
            postgresql_where=text("evaluation_run_id IS NULL AND case_id IS NULL"),
            sqlite_where=text("evaluation_run_id IS NULL AND case_id IS NULL"),
        ),
        Index(
            "uq_evaluation_result_offline",
            "evaluation_run_id",
            "run_id",
            "metric_name",
            unique=True,
            postgresql_where=text("evaluation_run_id IS NOT NULL AND case_id IS NULL"),
            sqlite_where=text("evaluation_run_id IS NOT NULL AND case_id IS NULL"),
        ),
        Index(
            "uq_evaluation_result_benchmark",
            "evaluation_run_id",
            "case_id",
            "metric_name",
            unique=True,
            postgresql_where=text("evaluation_run_id IS NOT NULL AND case_id IS NOT NULL"),
            sqlite_where=text("evaluation_run_id IS NOT NULL AND case_id IS NOT NULL"),
        ),
        CheckConstraint(
            "evaluation_run_id IS NOT NULL OR case_id IS NULL",
            name="ck_evaluation_result_case_requires_run",
        ),
    )

    evaluation_result_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    evaluation_run_id: Mapped[str | None] = mapped_column(ForeignKey("evaluation_runs.evaluation_run_id", ondelete="CASCADE"), index=True)
    case_id: Mapped[str | None] = mapped_column(ForeignKey("evaluation_cases.case_id", ondelete="RESTRICT"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False, index=True)
    metric_name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    predicted_answer: Mapped[str | None] = mapped_column(Text)
    passed: Mapped[bool | None] = mapped_column(Boolean, index=True)
    score: Mapped[float | None] = mapped_column(Float)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    token_usage: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    evaluator_feedback: Mapped[str | None] = mapped_column(Text)
    failure_category: Mapped[str | None] = mapped_column(String(100), index=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    evaluator_manifest_hash: Mapped[str | None] = mapped_column(ForeignKey("evaluator_manifests.manifest_hash", ondelete="RESTRICT"), index=True)

    evaluation_run: Mapped[EvaluationRun] = relationship(back_populates="results")
    evaluation_case: Mapped[EvaluationCase] = relationship(back_populates="results")
    run: Mapped[Run | None] = relationship(back_populates="evaluation_results")



class EvaluatorManifestRecord(Base):
    __tablename__ = "evaluator_manifests"

    manifest_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    metric_name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    implementation_version: Mapped[str] = mapped_column(String(100), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class StatisticalGateEvidenceRecord(TenantOwnedMixin, Base):
    __tablename__ = "statistical_gate_evidence"
    __table_args__ = (UniqueConstraint("execution_id"),)

    statistical_gate_evidence_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_id: Mapped[str] = mapped_column(ForeignKey("plan_executions.execution_id", ondelete="RESTRICT"), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(100), nullable=False)
    policy_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    method_version: Mapped[str] = mapped_column(String(32), nullable=False)
    candidate_version_id: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evaluation_run_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PersistedCaseOutcome(TenantOwnedMixin, Base):
    __tablename__ = "case_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "evidence_bundle_id", "evaluation_run_id", "case_id", "revision",
            name="uq_case_outcomes_bundle_run_case_revision",
        ),
        CheckConstraint("revision >= 1", name="ck_case_outcomes_revision_positive"),
        CheckConstraint("risk IN ('LOW', 'MEDIUM', 'HIGH')", name="ck_case_outcomes_risk"),
        CheckConstraint(
            "outcome IN ('PASS', 'FAIL', 'REVIEW_REQUIRED', 'INCONCLUSIVE')",
            name="ck_case_outcomes_outcome",
        ),
        CheckConstraint(
            "judge_risk_level IS NULL OR judge_risk_level IN ('LOW', 'MEDIUM', 'HIGH')",
            name="ck_case_outcomes_judge_risk_level",
        ),
        CheckConstraint(
            "NOT judge_validated OR (judge_record_id IS NOT NULL AND judge_record_content_hash IS NOT NULL"
            " AND length(judge_record_content_hash) = 64)",
            name="ck_case_outcomes_validated_has_record",
        ).ddl_if(dialect="sqlite"),
        CheckConstraint(
            "judge_validated = FALSE OR (judge_record_id IS NOT NULL AND judge_record_content_hash ~ '^[0-9a-f]{64}$')",
            name="ck_case_outcomes_validated_has_record",
        ).ddl_if(dialect="postgresql"),
        Index("ix_case_outcomes_evidence_bundle_id", "evidence_bundle_id"),
        Index("ix_case_outcomes_run_case", "evaluation_run_id", "case_id"),
        Index("ix_case_outcomes_content_hash", "content_hash"),
    )

    case_outcome_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    evidence_bundle_id: Mapped[str] = mapped_column(ForeignKey("evidence_bundles.bundle_id", ondelete="RESTRICT"), nullable=False)
    evaluation_run_id: Mapped[str] = mapped_column(ForeignKey("evaluation_runs.evaluation_run_id", ondelete="RESTRICT"), nullable=False)
    case_id: Mapped[str] = mapped_column(ForeignKey("evaluation_cases.case_id", ondelete="RESTRICT"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    dataset_version_id: Mapped[str] = mapped_column(ForeignKey("dataset_versions.dataset_version_id", ondelete="RESTRICT"), nullable=False)
    case_outcome_version: Mapped[str] = mapped_column(String(32), nullable=False)
    risk: Mapped[str] = mapped_column(String(8), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome_rule: Mapped[str] = mapped_column(String(64), nullable=False)
    reason_codes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    judge_manifest_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    judge_metric_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    judge_risk_level: Mapped[str | None] = mapped_column(String(8), nullable=True)
    judge_validated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    judge_reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    judge_record_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    judge_record_content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    judge_resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    judge_tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JudgeValidationItemSetRecord(TenantOwnedMixin, Base):
    __tablename__ = "judge_validation_item_sets"
    __table_args__ = (
        CheckConstraint("item_count >= 1", name="ck_judge_validation_item_sets_item_count"),
        Index("ix_judge_validation_item_sets_content_hash", "item_set_content_hash"),
    )

    item_set_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    item_set_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    item_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    source_document_content_hashes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    dataset_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("dataset_versions.dataset_version_id", ondelete="RESTRICT"), nullable=True
    )
    item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JudgeValidationLabelSetRecord(TenantOwnedMixin, Base):
    __tablename__ = "judge_validation_label_sets"
    __table_args__ = (
        CheckConstraint("label_origin = 'human'", name="ck_judge_validation_label_sets_human"),
        CheckConstraint("annotator_count >= 2", name="ck_judge_validation_label_sets_annotators"),
        CheckConstraint("annotation_isolation_attested = TRUE", name="ck_judge_validation_label_sets_isolation"),
        CheckConstraint(
            "percent_agreement >= 0 AND percent_agreement <= 1", name="ck_judge_validation_label_sets_agreement"
        ),
        CheckConstraint(
            "(cohen_kappa_status = 'DEFINED' AND cohen_kappa IS NOT NULL AND cohen_kappa >= -1 AND cohen_kappa <= 1)"
            " OR (cohen_kappa_status = 'UNDEFINED_EXPECTED_AGREEMENT_ONE' AND cohen_kappa IS NULL)",
            name="ck_judge_validation_label_sets_kappa",
        ),
        CheckConstraint("disagreement_count >= 0", name="ck_judge_validation_label_sets_disagreements"),
        Index("ix_judge_validation_label_sets_item_set_id", "item_set_id"),
        Index("ix_judge_validation_label_sets_label_content_hash", "label_content_hash"),
    )

    label_set_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    item_set_id: Mapped[str] = mapped_column(
        ForeignKey("judge_validation_item_sets.item_set_id", ondelete="RESTRICT"), nullable=False
    )
    item_set_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    label_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    label_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    label_origin: Mapped[str] = mapped_column(String(16), nullable=False)
    annotator_count: Mapped[int] = mapped_column(Integer, nullable=False)
    annotation_isolation_attested: Mapped[bool] = mapped_column(Boolean, nullable=False)
    percent_agreement: Mapped[float] = mapped_column(Float, nullable=False)
    cohen_kappa: Mapped[float | None] = mapped_column(Float, nullable=True)
    cohen_kappa_status: Mapped[str] = mapped_column(String(40), nullable=False)
    disagreement_count: Mapped[int] = mapped_column(Integer, nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JudgeValidationStudyRecord(TenantOwnedMixin, Base):
    __tablename__ = "judge_validation_studies"
    __table_args__ = (
        UniqueConstraint("item_set_id", "attempt_ordinal", name="uq_judge_validation_studies_item_set_attempt"),
        CheckConstraint("study_kind IN ('PILOT', 'CONFIRMATORY')", name="ck_judge_validation_studies_kind"),
        CheckConstraint("planned_answer_count >= 1", name="ck_judge_validation_studies_planned"),
        CheckConstraint("confidence_level = 0.95", name="ck_judge_validation_studies_confidence"),
        CheckConstraint("false_reject_limit = 0.15", name="ck_judge_validation_studies_false_reject_limit"),
        CheckConstraint(
            "attempt_ordinal >= 1 AND earlier_attempt_count = attempt_ordinal - 1",
            name="ck_judge_validation_studies_attempts",
        ),
        CheckConstraint(
            "model_binding_kind IN ('IMMUTABLE_MODEL_ID', 'PINNED_PROVIDER_REVISION', 'LOCAL_WEIGHTS_DIGEST', 'MUTABLE_ALIAS')",
            name="ck_judge_validation_studies_binding",
        ),
        Index("ix_judge_validation_studies_manifest_hash", "manifest_hash"),
    )

    study_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    item_set_id: Mapped[str] = mapped_column(
        ForeignKey("judge_validation_item_sets.item_set_id", ondelete="RESTRICT"), nullable=False
    )
    study_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    manifest_hash: Mapped[str] = mapped_column(
        ForeignKey("evaluator_manifests.manifest_hash", ondelete="RESTRICT"), nullable=False
    )
    metric_name: Mapped[str] = mapped_column(String(100), nullable=False)
    item_set_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_assignment: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    risk_assignment_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    planned_answer_count: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence_level: Mapped[float] = mapped_column(Float, nullable=False)
    false_accept_limits: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    false_reject_limit: Mapped[float] = mapped_column(Float, nullable=False)
    attempt_ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    earlier_attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    model_binding_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    model_binding_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    tuning_content_hashes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    provenance_attestation: Mapped[str] = mapped_column(Text, nullable=False)
    registered_by: Mapped[str] = mapped_column(String(255), nullable=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class JudgeValidationExposureRecord(TenantOwnedMixin, Base):
    __tablename__ = "judge_validation_item_set_exposures"
    __table_args__ = (
        UniqueConstraint("study_id", "judge_outputs_content_hash", name="uq_judge_validation_exposures_study_outputs"),
        CheckConstraint("unresolved_error_count >= 0", name="ck_judge_validation_exposures_errors"),
        Index("ix_judge_validation_exposures_item_set_id", "item_set_id"),
    )

    exposure_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    study_id: Mapped[str] = mapped_column(
        ForeignKey("judge_validation_studies.study_id", ondelete="RESTRICT"), nullable=False
    )
    item_set_id: Mapped[str] = mapped_column(
        ForeignKey("judge_validation_item_sets.item_set_id", ondelete="RESTRICT"), nullable=False
    )
    item_set_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    judge_outputs_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    unresolved_error_count: Mapped[int] = mapped_column(Integer, nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class JudgeValidationRegistryRecord(TenantOwnedMixin, Base):
    __tablename__ = "judge_validation_records"
    __table_args__ = (
        UniqueConstraint("prior_record_id", name="uq_judge_validation_records_prior"),
        CheckConstraint(
            "record_type IN ('PILOT', 'VALIDATION', 'CORRECTION', 'REVOCATION')", name="ck_judge_validation_records_type"
        ),
        CheckConstraint(
            "status IN ('PILOT_REJECTED', 'PILOT_INCONCLUSIVE', 'VALIDATED', 'REJECTED', 'INCONCLUSIVE', 'REVOKED')",
            name="ck_judge_validation_records_status",
        ),
        CheckConstraint(
            "(record_type = 'REVOCATION') = (status = 'REVOKED')"
            " AND NOT (record_type = 'PILOT' AND status NOT IN ('PILOT_REJECTED', 'PILOT_INCONCLUSIVE'))"
            " AND NOT (record_type = 'VALIDATION' AND status NOT IN ('VALIDATED', 'REJECTED', 'INCONCLUSIVE'))",
            name="ck_judge_validation_records_type_status",
        ),
        CheckConstraint(
            "(record_type = 'REVOCATION') = (study_id IS NULL AND label_set_id IS NULL)",
            name="ck_judge_validation_records_revocation_shape",
        ),
        CheckConstraint("risk_level IN ('LOW', 'MEDIUM', 'HIGH')", name="ck_judge_validation_records_risk_level"),
        CheckConstraint(
            "model_binding_kind IN ('IMMUTABLE_MODEL_ID', 'PINNED_PROVIDER_REVISION', 'LOCAL_WEIGHTS_DIGEST', 'MUTABLE_ALIAS')",
            name="ck_judge_validation_records_binding",
        ),
        CheckConstraint(
            "status <> 'VALIDATED' OR (valid_until IS NOT NULL AND valid_until > valid_from"
            " AND model_binding_kind <> 'MUTABLE_ALIAS')",
            name="ck_judge_validation_records_validated",
        ),
        CheckConstraint("status = 'VALIDATED' OR valid_until IS NULL", name="ck_judge_validation_records_unvalidated"),
        CheckConstraint(
            "valid_until IS NULL OR valid_until <= valid_from + INTERVAL '180 days'",
            name="ck_judge_validation_records_validity_window",
        ).ddl_if(dialect="postgresql"),
        Index("ix_judge_validation_records_identity", "tenant_id", "manifest_hash", "metric_name", "risk_level"),
        Index("ix_judge_validation_records_content_hash", "content_hash"),
        Index(
            "ux_judge_validation_records_root",
            func.coalesce(text("tenant_id"), text("''")),
            "manifest_hash",
            "metric_name",
            "risk_level",
            unique=True,
            sqlite_where=text("prior_record_id IS NULL"),
            postgresql_where=text("prior_record_id IS NULL"),
        ),
    )

    validation_record_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    record_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    prior_record_id: Mapped[str | None] = mapped_column(
        ForeignKey("judge_validation_records.validation_record_id", ondelete="RESTRICT"), nullable=True
    )
    study_id: Mapped[str | None] = mapped_column(
        ForeignKey("judge_validation_studies.study_id", ondelete="RESTRICT"), nullable=True
    )
    label_set_id: Mapped[str | None] = mapped_column(
        ForeignKey("judge_validation_label_sets.label_set_id", ondelete="RESTRICT"), nullable=True
    )
    item_set_id: Mapped[str] = mapped_column(
        ForeignKey("judge_validation_item_sets.item_set_id", ondelete="RESTRICT"), nullable=False
    )
    manifest_hash: Mapped[str] = mapped_column(
        ForeignKey("evaluator_manifests.manifest_hash", ondelete="RESTRICT"), nullable=False
    )
    metric_name: Mapped[str] = mapped_column(String(100), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(8), nullable=False)
    model_binding_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    model_binding_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    item_set_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    record_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    evidence_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(255), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MLModel(Base, TimestampMixin):
    __tablename__ = "ml_models"

    ml_model_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    model_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    task: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)

    versions: Mapped[list[ModelVersion]] = relationship(back_populates="model", cascade="all, delete-orphan")


class ModelVersion(Base, TimestampMixin):
    __tablename__ = "model_versions"
    __table_args__ = (UniqueConstraint("ml_model_id", "version", name="uq_ml_model_version"),)

    model_version_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    ml_model_id: Mapped[str] = mapped_column(ForeignKey("ml_models.ml_model_id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    artifact_uri: Mapped[str | None] = mapped_column(String(1024))
    artifact_hash: Mapped[str | None] = mapped_column(String(128))
    framework: Mapped[str | None] = mapped_column(String(100))
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    stage: Mapped[str] = mapped_column(String(50), nullable=False, default="development", index=True)

    model: Mapped[MLModel] = relationship(back_populates="versions")
    training_runs: Mapped[list[TrainingRun]] = relationship(back_populates="model_version")


class PipelineVersion(Base, TimestampMixin):
    __tablename__ = "pipeline_versions"
    __table_args__ = (UniqueConstraint("name", "version", name="uq_pipeline_version"),)

    pipeline_version_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    code_hash: Mapped[str | None] = mapped_column(String(128))

    components: Mapped[list[PipelineComponent]] = relationship(back_populates="pipeline_version", cascade="all, delete-orphan")
    training_runs: Mapped[list[TrainingRun]] = relationship(back_populates="pipeline_version")


class PipelineComponent(Base):
    __tablename__ = "pipeline_components"
    __table_args__ = (UniqueConstraint("pipeline_version_id", "component_key", name="uq_pipeline_component_key"),)

    pipeline_component_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    pipeline_version_id: Mapped[str] = mapped_column(ForeignKey("pipeline_versions.pipeline_version_id", ondelete="CASCADE"), nullable=False, index=True)
    component_key: Mapped[str] = mapped_column(String(255), nullable=False)
    component_type: Mapped[str] = mapped_column(String(100), nullable=False)
    component_version: Mapped[str | None] = mapped_column(String(100))
    configuration: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    input_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    output_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    pipeline_version: Mapped[PipelineVersion] = relationship(back_populates="components")


class Experiment(Base, TimestampMixin):
    __tablename__ = "experiments"

    experiment_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    hypothesis: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    training_runs: Mapped[list[TrainingRun]] = relationship(back_populates="experiment")


class TrainingRun(Base, TimestampMixin):
    __tablename__ = "training_runs"
    __table_args__ = (Index("ix_training_runs_status_started", "status", "started_at"),)

    training_run_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    experiment_id: Mapped[str | None] = mapped_column(ForeignKey("experiments.experiment_id", ondelete="SET NULL"), index=True)
    model_version_id: Mapped[str | None] = mapped_column(ForeignKey("model_versions.model_version_id", ondelete="SET NULL"), index=True)
    pipeline_version_id: Mapped[str | None] = mapped_column(ForeignKey("pipeline_versions.pipeline_version_id", ondelete="SET NULL"), index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    logs_uri: Mapped[str | None] = mapped_column(String(1024))

    experiment: Mapped[Experiment | None] = relationship(back_populates="training_runs")
    model_version: Mapped[ModelVersion | None] = relationship(back_populates="training_runs")
    pipeline_version: Mapped[PipelineVersion | None] = relationship(back_populates="training_runs")



class Analysis(Base, TimestampMixin):
    __tablename__ = "analyses"

    analysis_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    analysis_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    source_evaluation_run_id: Mapped[str | None] = mapped_column(ForeignKey("evaluation_runs.evaluation_run_id", ondelete="SET NULL"), index=True)
    summary: Mapped[str | None] = mapped_column(Text)
    findings: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class DifferentialAnalysis(TenantOwnedMixin, Base):
    __tablename__ = "differential_analyses"

    differential_analysis_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.analysis_id", ondelete="CASCADE"), nullable=False, unique=True)
    baseline_evaluation_run_id: Mapped[str] = mapped_column(ForeignKey("evaluation_runs.evaluation_run_id", ondelete="RESTRICT"), nullable=False)
    candidate_evaluation_run_id: Mapped[str] = mapped_column(ForeignKey("evaluation_runs.evaluation_run_id", ondelete="RESTRICT"), nullable=False)
    metric_deltas: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    slice_deltas: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    statistical_tests: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class DriftAnalysis(Base):
    __tablename__ = "drift_analyses"

    drift_analysis_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.analysis_id", ondelete="CASCADE"), nullable=False, unique=True)
    drift_type: Mapped[str] = mapped_column(String(100), nullable=False)
    reference_window: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    current_window: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    drift_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    detected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class RootCauseAnalysis(TenantOwnedMixin, Base, TimestampMixin):
    __tablename__ = "root_cause_analyses"
    __table_args__ = (
        Index(
            "uq_root_cause_analyses_investigation",
            "investigation_id",
            unique=True,
        ),
        Index("ix_root_cause_analyses_fingerprint", "evidence_fingerprint"),
    )

    root_cause_analysis_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.analysis_id", ondelete="CASCADE"), nullable=False, unique=True)
    investigation_id: Mapped[str | None] = mapped_column(String(64))
    trigger_type: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str | None] = mapped_column(String(32))
    conclusion_type: Mapped[str | None] = mapped_column(String(64))
    conclusion_level: Mapped[str | None] = mapped_column(String(64))
    schema_version: Mapped[str | None] = mapped_column(String(8))
    algorithm_name: Mapped[str | None] = mapped_column(String(255))
    algorithm_version: Mapped[str | None] = mapped_column(String(100))
    evidence_fingerprint: Mapped[str | None] = mapped_column(String(128))
    summary: Mapped[str | None] = mapped_column(Text)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    suspected_causes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    evidence_event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    affected_slices: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    confidence: Mapped[float | None] = mapped_column(Float)
    conclusion: Mapped[str | None] = mapped_column(Text)


class Artifact(Base, TimestampMixin):
    __tablename__ = "artifacts"
    __table_args__ = (Index("ix_artifacts_type_created", "artifact_type", "created_at"),)

    artifact_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    artifact_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    uri: Mapped[str] = mapped_column(String(2048), nullable=False)
    content_hash: Mapped[str | None] = mapped_column(String(128), index=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    media_type: Mapped[str | None] = mapped_column(String(255))
    created_by_run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.run_id", ondelete="SET NULL"), index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, nullable=False, default=dict)

    lineage_as_output: Mapped[list[Lineage]] = relationship(foreign_keys="Lineage.output_artifact_id", back_populates="output_artifact", cascade="all, delete-orphan")
    lineage_as_input: Mapped[list[Lineage]] = relationship(foreign_keys="Lineage.input_artifact_id", back_populates="input_artifact", cascade="all, delete-orphan")


class Lineage(Base):
    __tablename__ = "lineage"
    __table_args__ = (
        UniqueConstraint("input_artifact_id", "output_artifact_id", "transformation", name="uq_lineage_edge"),
        Index("ix_lineage_output", "output_artifact_id"),
    )

    lineage_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    input_artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.artifact_id", ondelete="CASCADE"), nullable=False)
    output_artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.artifact_id", ondelete="CASCADE"), nullable=False)
    transformation: Mapped[str] = mapped_column(String(255), nullable=False)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.run_id", ondelete="SET NULL"), index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, nullable=False, default=dict)

    input_artifact: Mapped[Artifact] = relationship(foreign_keys=[input_artifact_id], back_populates="lineage_as_input")
    output_artifact: Mapped[Artifact] = relationship(foreign_keys=[output_artifact_id], back_populates="lineage_as_output")


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        Index("ix_outbox_status_created", "status", "created_at"),
        Index("ix_outbox_aggregate", "aggregate_type", "aggregate_id"),
        Index("ix_outbox_claim_expiry", "status", "claim_expires_at"),
    )

    outbox_event_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    aggregate_type: Mapped[str] = mapped_column(String(100), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    topic: Mapped[str] = mapped_column(String(255), nullable=False)
    message_key: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    #: Relay that claimed the row. Only this owner may acknowledge it while the
    #: lease is live; ``None`` means the claim predates ownership or was
    #: released.
    claim_owner: Mapped[str | None] = mapped_column(String(128))
    #: When the claim lapses. ``None`` on a claimed row means abandoned.
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )


class PersistedEvaluationPlan(TenantOwnedMixin, Base, TimestampMixin):
    """A durable, reproducible evaluation plan.

    The plan is the output of the deterministic planner. It is stored as the
    exact serialized plan plus the hash of that payload, so re-reading yields
    the same requirements, matches and gaps the planner produced. There is no
    update path for the payload: a changed plan is a new ``plan_id``.
    """

    __tablename__ = "evaluation_plans"
    __table_args__ = (
        CheckConstraint(
            "status IN ('planned', 'executing', 'executed', 'failed')",
            name="ck_evaluation_plan_status",
        ),
        Index("ix_evaluation_plans_agent_created", "agent_id", "created_at"),
        Index("ix_evaluation_plans_change", "change_id"),
    )

    plan_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    agent_type: Mapped[str] = mapped_column(String(100), nullable=False)
    from_agent_version_id: Mapped[str] = mapped_column(String(64), nullable=False)
    to_agent_version_id: Mapped[str] = mapped_column(String(64), nullable=False)
    change_id: Mapped[str] = mapped_column(String(128), nullable=False)
    strategy_name: Mapped[str] = mapped_column(String(255), nullable=False)
    strategy_version: Mapped[str] = mapped_column(String(100), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="planned", server_default="planned", index=True
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class PersistedPlanExecution(TenantOwnedMixin, Base, TimestampMixin):
    """One attempt to execute a persisted plan.

    ``idempotency_key`` is unique so a retried request with the same key reuses
    the existing execution record instead of producing a second one. It stays
    nullable: a caller that does not supply a key still gets an execution, and
    several key-less executions are distinct attempts.

    ``uq_plan_executions_running`` is the concurrency invariant: at most one
    *running* execution per plan. Completed and failed executions are not
    covered, so re-running an already evaluated plan remains allowed.

    ``lease_owner`` / ``lease_expires_at`` make an abandoned run
    distinguishable from a live one. A row that is still ``running`` while its
    lease has expired is held by a worker that is gone, so a reconciler may
    take it over; a live lease must not be stolen. Terminal executions carry no
    lease. The columns are nullable on purpose: rows written before this
    mechanism existed have no lease and are treated as abandoned once observed.
    """

    __tablename__ = "plan_executions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'retry_pending', "
            "'completed', 'failed')",
            name="ck_plan_execution_status",
        ),
        Index("ix_plan_executions_plan", "plan_id", "created_at"),
        Index("uq_plan_executions_idempotency_key", "idempotency_key", unique=True),
        Index(
            "uq_plan_executions_running",
            "plan_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
            sqlite_where=text("status = 'running'"),
        ),
        Index(
            "uq_plan_executions_active",
            "plan_id",
            unique=True,
            postgresql_where=text(
                "status IN ('pending', 'retry_pending', 'running')"
            ),
            sqlite_where=text(
                "status IN ('pending', 'retry_pending', 'running')"
            ),
        ),
        Index(
            "ix_plan_executions_expired_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
            sqlite_where=text("status = 'running'"),
        ),
        Index(
            "ix_plan_executions_claimable",
            "status",
            "available_at",
        ),
    )

    execution_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    plan_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_plans.plan_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default="pending",
        index=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    #: Attempts that actually ran. Incremented when about to retry or fail.
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    #: Retry budget for this execution row.
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    #: A ``retry_pending`` row is not claimable before this instant.
    available_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evaluation_run_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    error_type: Mapped[str | None] = mapped_column(String(255))
    error_message: Mapped[str | None] = mapped_column(Text)
    #: Identity of the worker that may still be executing this attempt.
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    #: When the current owner's claim lapses. ``None`` with ``status='running'``
    #: means an attempt from before leasing existed (treated as abandoned).
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    #: Monotonic fencing token incremented on every claim/takeover. A stale
    #: worker holds an older token and its writes are refused.
    lease_token: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    traceparent: Mapped[str | None] = mapped_column(String(64), nullable=True)


class PersistedEvidenceBundle(TenantOwnedMixin, Base, TimestampMixin):
    """Immutable snapshot of the evidence references used for one decision.

    Only stable references are stored (id, type, artifact, subject version,
    content hash), never a duplicated copy of the evidence payload. Rows are
    insert-only: no repository method updates or deletes a bundle, and
    ``content_hash`` over ``evidence_refs`` + ``context`` lets a reader detect
    out-of-band mutation.
    """

    __tablename__ = "evidence_bundles"
    __table_args__ = (
        Index("ix_evidence_bundles_plan", "plan_id", "created_at"),
        Index("ix_evidence_bundles_execution", "execution_id"),
    )

    bundle_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False, default="1.0")
    plan_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_plans.plan_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        ForeignKey("plan_executions.execution_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    system_id: Mapped[str] = mapped_column(String(255), nullable=False)
    candidate_version_id: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_version_id: Mapped[str | None] = mapped_column(String(64))
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    context: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class PersistedEvaluationMatrix(Base, TimestampMixin):
    """The expected-evaluation components declared before execution.

    Written before the executor runs, so a later stage cannot redefine what
    "complete" means for an execution. ``content_hash`` covers the plan and
    execution identity plus every declared component.
    """

    __tablename__ = "expected_evaluation_matrices"
    __table_args__ = (
        Index("ix_expected_matrices_plan", "plan_id", "created_at"),
        Index("ix_expected_matrices_execution", "execution_id"),
    )

    matrix_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plan_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_plans.plan_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    execution_id: Mapped[str] = mapped_column(
        ForeignKey("plan_executions.execution_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    candidate_version_id: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_version_id: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(100), nullable=False)
    # SHA-256 of the ruleset pinned *before* the executor runs. Nullable so the
    # column is backward compatible; a NULL pin fails the completion barrier.
    policy_content_hash: Mapped[str | None] = mapped_column(String(64))
    components: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class EvaluationComponentState(Base, TimestampMixin):
    """Observed state of one expected component for one execution.

    Evaluation components are derived from persisted evaluation runs; external
    components (CI/CD, RCA, analysis) are recorded through the release service.
    The barrier re-derives evaluation facts and never trusts this row's status
    on its own.
    """

    __tablename__ = "evaluation_component_states"
    __table_args__ = (
        UniqueConstraint(
            "matrix_id", "component_id", name="uq_component_state_per_matrix"
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', "
            "'succeeded_no_findings', 'failed', 'skipped', 'blocked', "
            "'missing')",
            name="ck_component_state_status",
        ),
        Index("ix_component_states_matrix", "matrix_id"),
    )

    component_state_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=new_id
    )
    matrix_id: Mapped[str] = mapped_column(
        ForeignKey("expected_evaluation_matrices.matrix_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    component_id: Mapped[str] = mapped_column(String(255), nullable=False)
    component_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", server_default="pending"
    )
    result_ref: Mapped[str | None] = mapped_column(String(255))
    metric_names: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    evidence_hash: Mapped[str | None] = mapped_column(String(64))
    # Phase 8: what a stage produced, kept per component so one component's
    # output never replaces another's.
    output_signal_ids: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    evidence_references: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    input_fingerprint: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_category: Mapped[str | None] = mapped_column(String(64))
    error_type: Mapped[str | None] = mapped_column(String(255))
    error_message: Mapped[str | None] = mapped_column(Text)


class DeploymentArtifact(Base, TimestampMixin):
    """An immutable, digest-identified artefact for one agent version."""

    __tablename__ = "deployment_artifacts"

    artifact_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    agent_version_id: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.agent_version_id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
        index=True,
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class DeploymentEnvironment(Base, TimestampMixin):
    """A named deployment target and the artefact currently serving on it."""

    __tablename__ = "deployment_environments"

    environment_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    current_artifact_id: Mapped[str | None] = mapped_column(
        ForeignKey("deployment_artifacts.artifact_id", ondelete="RESTRICT")
    )


class DeploymentAuthorization(Base):
    """An ``allowed`` policy decision turned into a deployable authorization.

    Only a decision whose evidence snapshot still verifies can create one, and
    one decision can authorize at most one deployment per environment.
    """

    __tablename__ = "deployment_authorizations"
    __table_args__ = (
        UniqueConstraint(
            "policy_decision_id",
            "environment_id",
            name="uq_authorization_decision_environment",
        ),
        Index("ix_deployment_authorizations_plan", "plan_id"),
    )

    authorization_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    policy_decision_id: Mapped[str] = mapped_column(
        ForeignKey("policy_decisions.policy_decision_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    plan_id: Mapped[str | None] = mapped_column(String(128), index=True)
    evidence_bundle_id: Mapped[str | None] = mapped_column(
        ForeignKey("evidence_bundles.bundle_id", ondelete="RESTRICT")
    )
    policy_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_id: Mapped[str] = mapped_column(
        ForeignKey("deployment_artifacts.artifact_id", ondelete="RESTRICT"),
        nullable=False,
    )
    environment_id: Mapped[str] = mapped_column(
        ForeignKey("deployment_environments.environment_id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class Deployment(Base):
    """One recorded execution of a deployment authorization."""

    __tablename__ = "deployments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'in_progress', 'deployed', 'failed', "
            "'rolled_back')",
            name="ck_deployment_status",
        ),
        Index("ix_deployments_environment_time", "environment_id", "started_at"),
        Index("ix_deployments_authorization", "authorization_id"),
        # At most one *active* rollout per authorization and per environment;
        # terminal rows (deployed / failed / rolled_back) are unconstrained so
        # history stays append-only.
        Index(
            "uq_active_deployment_per_authorization",
            "authorization_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'in_progress')"),
            sqlite_where=text("status IN ('pending', 'in_progress')"),
        ),
        Index(
            "uq_active_deployment_per_environment",
            "environment_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'in_progress')"),
            sqlite_where=text("status IN ('pending', 'in_progress')"),
        ),
    )

    deployment_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    authorization_id: Mapped[str] = mapped_column(
        ForeignKey("deployment_authorizations.authorization_id", ondelete="RESTRICT"),
        nullable=False,
    )
    environment_id: Mapped[str] = mapped_column(
        ForeignKey("deployment_environments.environment_id", ondelete="RESTRICT"),
        nullable=False,
    )
    artifact_id: Mapped[str] = mapped_column(
        ForeignKey("deployment_artifacts.artifact_id", ondelete="RESTRICT"),
        nullable=False,
    )
    previous_artifact_id: Mapped[str | None] = mapped_column(
        ForeignKey("deployment_artifacts.artifact_id", ondelete="SET NULL")
    )
    strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", server_default="pending"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_reason: Mapped[str | None] = mapped_column(Text)


class DeploymentStep(Base):
    """One rollout step (a traffic percentage) and its health outcome."""

    __tablename__ = "deployment_steps"
    __table_args__ = (
        UniqueConstraint(
            "deployment_id", "sequence", name="uq_deployment_step_sequence"
        ),
        CheckConstraint(
            "percentage >= 0 AND percentage <= 100",
            name="ck_deployment_step_percentage",
        ),
        # ``applying`` means the external change was requested but not yet
        # confirmed: the persisted state preserves that uncertainty instead of
        # pretending the step succeeded or failed.
        CheckConstraint(
            "status IN ('applying', 'healthy', 'unhealthy', 'unknown', "
            "'failed', 'restored')",
            name="ck_deployment_step_status",
        ),
    )

    step_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    deployment_id: Mapped[str] = mapped_column(
        ForeignKey("deployments.deployment_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    percentage: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    health_status: Mapped[str] = mapped_column(String(32), nullable=False)
    artifact_id: Mapped[str] = mapped_column(
        ForeignKey("deployment_artifacts.artifact_id", ondelete="RESTRICT"),
        nullable=False,
    )
    detail: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Tenant(Base, TimestampMixin):
    """A customer boundary. Membership, not an event field, decides access."""

    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'suspended', 'archived')",
            name="ck_tenants_status",
        ),
        CheckConstraint("length(slug) >= 2", name="ck_tenants_slug_length"),
    )

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")


class User(Base, TimestampMixin):
    """A human account. External identity lives in ``oidc_identities``."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'suspended', 'disabled')",
            name="ck_users_status",
        ),
    )

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    display_name: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OIDCIdentity(Base, TimestampMixin):
    """One external subject bound to a local user.

    The pair ``(issuer, subject)`` is the identity key. Email is a mutable
    attribute recorded from the provider, never the key and never a login.
    """

    __tablename__ = "oidc_identities"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_oidc_identity_subject"),
    )

    identity_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Membership(Base, TimestampMixin):
    """A user's role inside one tenant. Membership is the only source of roles."""

    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", name="uq_membership_tenant_user"),
        CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'viewer')",
            name="ck_memberships_role",
        ),
        CheckConstraint(
            "status IN ('invited', 'active', 'suspended', 'revoked')",
            name="ck_memberships_status",
        ),
        Index("ix_memberships_tenant_role_status", "tenant_id", "role", "status"),
    )

    membership_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")


class UserSession(Base):
    """A server-side session. Only the token hash is stored."""

    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
        Index("ix_sessions_user_expires", "user_id", "expires_at"),
    )

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    identity_id: Mapped[str | None] = mapped_column(
        ForeignKey("oidc_identities.identity_id", ondelete="SET NULL")
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Invitation(Base, TimestampMixin):
    """A pending membership grant, delivered as an opaque single-use token."""

    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint(
            "role IN ('owner', 'admin', 'editor', 'viewer')",
            name="ck_invitations_role",
        ),
        UniqueConstraint("token_hash", name="uq_invitations_token_hash"),
        Index("ix_invitations_tenant_email", "tenant_id", "email"),
    )

    invitation_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False, index=True
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    invited_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.user_id", ondelete="SET NULL")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.user_id", ondelete="SET NULL")
    )


class OIDCLoginAttempt(Base):
    """Short-lived state, nonce and PKCE verifier for one login redirect."""

    __tablename__ = "oidc_login_attempts"

    attempt_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    nonce: Mapped[str] = mapped_column(String(128), nullable=False)
    code_verifier: Mapped[str] = mapped_column(String(128), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(1024), nullable=False)
    return_path: Mapped[str | None] = mapped_column(String(1024))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SecurityAuditEvent(Base):
    """Append-only security history. The database refuses updates and deletes."""

    __tablename__ = "security_audit_events"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('user', 'system', 'anonymous')",
            name="ck_security_audit_actor_type",
        ),
        CheckConstraint(
            "outcome IN ('success', 'denied', 'failure')",
            name="ck_security_audit_outcome",
        ),
        Index("ix_security_audit_tenant_created", "tenant_id", "created_at"),
        Index("ix_security_audit_action_created", "action", "created_at"),
    )

    audit_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    tenant_id: Mapped[str | None] = mapped_column(
        ForeignKey("tenants.tenant_id", ondelete="SET NULL"), index=True
    )
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(64))
    actor_label: Mapped[str | None] = mapped_column(String(255))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OwnershipAttestation(Base, TimestampMixin):
    """An operator's explicit, auditable statement of who owns a legacy record."""

    __tablename__ = "ownership_attestations"
    __table_args__ = (
        UniqueConstraint("entity_type", "entity_id", name="uq_ownership_attestation_entity"),
    )

    attestation_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id", ondelete="RESTRICT"), nullable=False, index=True
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_by: Mapped[str] = mapped_column(String(255), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    evidence_reference: Mapped[str] = mapped_column(String(1024), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)


__all__ = [
    "Base", "Agent", "AgentVersion", "AgentVersionArtifact", "Run", "Policy", "PolicyVersion", "AgentPolicy",
    "Event", "AgentBehaviorEvent", "ContextEvent", "ContextResource", "ExecutionEvent", "PolicyDecision",
    "Dataset", "DatasetVersion", "EvaluationCase", "EvaluationRun", "EvaluationResult", "EvaluatorManifestRecord",
    "MLModel", "ModelVersion", "PipelineVersion", "PipelineComponent", "Experiment", "TrainingRun",
    "PersistedSignal",
    "PersistedEvidenceRecord", "PersistedRelationship", "RelationshipEvidence",
    "PersistedEvaluationPlan", "PersistedPlanExecution", "PersistedEvidenceBundle",
    "PersistedEvaluationMatrix", "EvaluationComponentState",
    "DeploymentArtifact", "DeploymentEnvironment", "DeploymentAuthorization",
    "Deployment", "DeploymentStep",
    "Analysis", "DifferentialAnalysis", "DriftAnalysis", "RootCauseAnalysis", "Artifact", "Lineage", "OutboxEvent",
    "Tenant", "User", "OIDCIdentity", "Membership", "UserSession", "Invitation",
    "OIDCLoginAttempt", "SecurityAuditEvent", "OwnershipAttestation",
]
