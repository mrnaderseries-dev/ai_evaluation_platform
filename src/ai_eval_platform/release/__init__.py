"""The minimal, reliable release-evaluation vertical slice.

One path, end to end::

    Change  ->  persisted evaluation plan  ->  plan execution
            ->  evidence snapshot          ->  policy decision record

Each stage is durable and inspectable; a later stage refuses to run if an
earlier one did not persist. The stages are separate transactions.
"""

from .domain import (
    DecisionRecord,
    EvidenceReference,
    EvidenceSnapshot,
    LiveLeaseRefusal,
    PinnedPolicyError,
    PlanEligibilityResult,
    ReconciledExecution,
    ReconciliationReport,
    ReleaseEvaluationError,
    ReleaseExecutionError,
    ReleasePersistenceError,
    ReleaseResult,
    SnapshotValidationError,
    compute_snapshot_hash,
    plan_content_hash,
)
from .matrix import (
    ComponentKind,
    ComponentStatus,
    CompletionBarrierError,
    CompletionBarrierReport,
    ExpectedComponent,
    ExpectedEvaluationMatrix,
    MatrixValidationError,
)
from .service import ReleaseEvaluationService

__all__ = [
    "ComponentKind",
    "ComponentStatus",
    "CompletionBarrierError",
    "CompletionBarrierReport",
    "ExpectedComponent",
    "ExpectedEvaluationMatrix",
    "LiveLeaseRefusal",
    "MatrixValidationError",
    "PinnedPolicyError",
    "DecisionRecord",
    "EvidenceReference",
    "EvidenceSnapshot",
    "PlanEligibilityResult",
    "ReconciledExecution",
    "ReconciliationReport",
    "ReleaseEvaluationError",
    "ReleaseEvaluationService",
    "ReleaseExecutionError",
    "ReleasePersistenceError",
    "ReleaseResult",
    "SnapshotValidationError",
    "compute_snapshot_hash",
    "plan_content_hash",
]