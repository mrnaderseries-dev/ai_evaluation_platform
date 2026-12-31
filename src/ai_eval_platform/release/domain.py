from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ai_eval_platform.policy.rule_catalog import LEGACY_DECISION_SEMANTICS_VERSION, PolicyOutcome, PolicyRuleId


class ReleaseEvaluationError(Exception):
    """Base exception for release-evaluation failures."""


class ReleaseExecutionError(ReleaseEvaluationError):
    """Raised when a release plan cannot be executed."""


class LiveLeaseRefusal(ReleaseExecutionError):
    """Raised when a live claim is not held by the caller and is not stolen."""


class JobNotContinued(ReleaseExecutionError):
    """The limits or the repeat rule do not allow another attempt of this job.

    ``ended`` is true when a lost worker was counted and the job was failed by
    this call. Otherwise nothing was changed.
    """

    def __init__(self, message: str, *, code: str, ended: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.ended = ended


class PinnedPolicyError(ReleaseExecutionError):
    """Raised when the ruleset pinned for an execution cannot be verified."""

    def __init__(self, message: str, *, requirement: str) -> None:
        self.requirement = requirement
        super().__init__(message)


class ReleasePersistenceError(ReleaseEvaluationError):
    """Raised when a release stage cannot be persisted."""


class SnapshotValidationError(ReleaseEvaluationError):
    """Raised when an evidence snapshot is invalid or tampered."""


_FROZEN_CONFIG = ConfigDict(frozen=True, extra="forbid")


class EvidenceReference(BaseModel):
    """A stable reference to a piece of persisted evidence."""

    model_config = _FROZEN_CONFIG

    evidence_id: str = Field(min_length=1)
    evidence_type: str = Field(min_length=1)
    artifact_ref: str = Field(min_length=1)
    subject_version_id: str = Field(min_length=1)
    content_hash: str = Field(min_length=1)
    run_id: str = Field(min_length=1)


class _FrozenModel(BaseModel):
    model_config = _FROZEN_CONFIG

class EvidenceSnapshot(_FrozenModel):
    """Immutable snapshot of the evidence references used for one decision."""

    schema_version: str = "1.0"
    plan_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    system_id: str = Field(min_length=1)
    candidate_version_id: str = Field(min_length=1)
    baseline_version_id: str | None = None
    evidence_refs: tuple[EvidenceReference, ...] = ()
    context: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    content_hash: str = Field(min_length=1)

    @classmethod
    def create(
        cls,
        *,
        plan_id: str,
        execution_id: str,
        system_id: str,
        candidate_version_id: str,
        baseline_version_id: str | None,
        evidence_refs: tuple[EvidenceReference, ...],
        context: dict[str, Any],
        created_at: datetime,
    ) -> "EvidenceSnapshot":
        report_data = context.get("validated_evidence_report")
        if isinstance(report_data, dict):
            if report_data.get("evidence_validation_status") != "valid":
                raise ValueError(
                    f"Evidence for execution '{execution_id}' is not usable "
                    f"for a decision: evidence validation status is "
                    f"{report_data.get("evidence_validation_status", "unknown")!r}."
                )
            if report_data.get("completeness_status") != "complete":
                raise ValueError(
                    f"Evidence for execution '{execution_id}' is not usable "
                    f"for a decision: evidence completeness status is "
                    f"{report_data.get("completeness_status", "unknown")!r}."
                )

        content_hash = compute_snapshot_hash(
            evidence_refs=evidence_refs,
            context=context,
        )

        return cls(
            plan_id=plan_id,
            execution_id=execution_id,
            system_id=system_id,
            candidate_version_id=candidate_version_id,
            baseline_version_id=baseline_version_id,
            evidence_refs=evidence_refs,
            context=context,
            created_at=created_at,
            content_hash=content_hash,
        )

    def verify(self) -> None:
        """Re-compute the content hash and raise if it does not match."""
        expected = compute_snapshot_hash(
            evidence_refs=self.evidence_refs,
            context=self.context,
        )
        if self.content_hash != expected:
            raise SnapshotValidationError(
                f"Snapshot '{self.execution_id}' content hash mismatch; "
                f"the bundle may have been altered."
            )

    def evidence_ids_for(self, version_id: str) -> tuple[EvidenceReference, ...]:
        """Return the evidence references for a given subject version."""
        return tuple(
            ref for ref in self.evidence_refs if ref.subject_version_id == version_id
        )

class DecisionRecord(_FrozenModel):
    """The result of a release policy decision."""

    decision_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    evidence_bundle_id: str = Field(min_length=1)
    policy_name: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)
    policy_content_hash: str = Field(min_length=1)
    outcome: PolicyOutcome
    rule_id: PolicyRuleId
    decision_semantics_version: str = LEGACY_DECISION_SEMANTICS_VERSION
    reasons: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    decided_at: datetime


class ReleaseResult(_FrozenModel):
    """The result of running a release evaluation end to end."""

    plan_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    bundle_id: str = Field(min_length=1)
    decision_id: str = Field(min_length=1)
    outcome: PolicyOutcome
    rule_id: PolicyRuleId
    decision_semantics_version: str = LEGACY_DECISION_SEMANTICS_VERSION
    reasons: tuple[str, ...] = ()


class PlanEligibilityResult(_FrozenModel):
    """Whether a plan is eligible for release execution."""

    eligible: bool
    reason: str | None = None


class ReconciledExecution(_FrozenModel):
    """What a reconciliation sweep did with one abandoned execution.

    ``action`` is one of:

    * ``resumed`` — the execution was continued and reached a decision;
    * ``ended`` — its worker was lost and it may not be repeated, so the loss was
      counted and the execution is now ``failed``, with ``reason`` saying why;
    * ``skipped`` — it was left exactly as it was, with ``reason`` saying why
      (a live lease, a missing matrix, a pinned-policy mismatch, a conflicting
      run for the plan, or an error raised while trying).

    A skip never means "fixed": it means the sweep declined to change the
    record, which is the only safe answer when it cannot prove the attempt is
    really over.
    """

    execution_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    action: str = Field(pattern="^(resumed|ended|skipped)$")
    reason: str | None = None
    decision_id: str | None = None
    outcome: str | None = None


class ReconciliationReport(_FrozenModel):
    """The outcome of one sweep over abandoned executions."""

    scanned: int = Field(ge=0)
    results: tuple[ReconciledExecution, ...] = ()

    @property
    def resumed(self) -> tuple[ReconciledExecution, ...]:
        return tuple(item for item in self.results if item.action == "resumed")

    @property
    def skipped(self) -> tuple[ReconciledExecution, ...]:
        return tuple(item for item in self.results if item.action == "skipped")

    @property
    def ended(self) -> tuple[ReconciledExecution, ...]:
        return tuple(item for item in self.results if item.action == "ended")

    @property
    def complete(self) -> bool:
        """True only when nothing was left behind."""
        return not self.skipped and not self.ended


def plan_content_hash(payload: dict[str, Any]) -> str:
    """SHA-256 digest of a serialised plan payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(canonical).hexdigest()


def compute_snapshot_hash(
    *,
    evidence_refs: tuple[EvidenceReference, ...],
    context: dict[str, Any],
) -> str:
    """SHA-256 digest over snapshot evidence refs and context."""
    payload = {
        "evidence_refs": [ref.model_dump(mode="json") for ref in evidence_refs],
        "context": context,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(canonical).hexdigest()


__all__ = [
    "DecisionRecord",
    "EvidenceReference",
    "EvidenceSnapshot",
    "PlanEligibilityResult",
    "JobNotContinued",
    "ReconciledExecution",
    "ReconciliationReport",
    "ReleaseEvaluationError",
    "ReleaseExecutionError",
    "ReleasePersistenceError",
    "ReleaseResult",
    "SnapshotValidationError",
    "compute_snapshot_hash",
    "plan_content_hash",
]
