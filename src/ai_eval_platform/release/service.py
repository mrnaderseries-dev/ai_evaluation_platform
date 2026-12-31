
"""Orchestration for the release-evaluation vertical slice.

Stage ownership
---------------
ReleaseEvaluationService is the only component that decides when a stage
runs. Each stage opens one session from the injected session_factory and
commits on exit; repositories only flush. Therefore:

* a plan, an execution, a bundle and a decision are each written atomically
  within their own stage;
* there is no atomicity across stages, and this class does not pretend
  otherwise — a crash between stages leaves an inspectable, resumable prefix;
* a stage never consumes a predecessor it cannot read back from the database.
  snapshot_evidence re-reads the execution and requires completed;
  decide re-reads the bundle and re-verifies its content hash.

The class never sends, deploys or mutates anything outside the database.
Recording an allowed decision is not a deployment.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any, Protocol
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.datasets.lifecycle import verify_finalized
from ai_eval_platform.evaluation.domain import (
    EvaluationStatus,
    measurement_status,
)
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.metric_semantics import (
    semantics_for,
    value_outside_declared_bounds,
)
from ai_eval_platform.evaluation.refusals import RefusalCode, refusal_code_of, refused
from ai_eval_platform.evaluation.held_lease import holding_lease
from ai_eval_platform.evaluation.repeat_cause import repeating_because
from ai_eval_platform.evaluation.run_lifecycle import close_lost_runs
from ai_eval_platform.ingestion.outbox import (
    decision_event_topic,
    release_decision_event,
)
from ai_eval_platform.observability.logging import log_event
from ai_eval_platform.observability.metrics import record_policy_decision
from ai_eval_platform.planning.domain import EvaluationPlan
from ai_eval_platform.policy.engine import (
    CaseMeasurementCoverage,
    DatasetCaseCoverage,
    DEFAULT_RULES,
    ExecutionStatus,
    MetricMeasurement,
    MetricRegression,
    PolicyRules,
    PolicySubject,
    ensure_policy_version,
    evaluate_release_policy,
    rules_content_hash,
    serialize_findings,
)
from ai_eval_platform.storage.agent_call_attempts import AttemptCause
from ai_eval_platform.storage.coverage_gaps import (
    STAGE_EXECUTION,
    record_capability_gaps,
    record_evaluation_refusal,
)
from ai_eval_platform.storage.models import (
    DatasetVersion,
    EvaluationResult,
    PersistedEvaluationMatrix,
    PersistedEvaluationPlan,
    PersistedEvidenceBundle,
    PersistedPlanExecution,
    PolicyDecision,
    new_id,
    utc_now,
)
from ai_eval_platform.storage.repositories import (
    EvaluationCaseRepository,
    EvaluationComponentStateRepository,
    EvaluationResultRepository,
    EvaluationRunRepository,
    EntityNotFoundError,
    OutboxEventRepository,
    PersistedEvaluationMatrixRepository,
    PersistedEvaluationPlanRepository,
    PersistedEvidenceBundleRepository,
    PersistedPlanExecutionRepository,
    PersistedSignalRepository,
    PolicyDecisionRepository,
    PolicyVersionRepository,
)

from .comparison_evidence import statistical_regressions
from .case_outcome_evidence import (
    CONTEXT_HASH_KEY as CASE_OUTCOME_CONTEXT_HASH_KEY,
    CONTEXT_KEY as CASE_OUTCOME_CONTEXT_KEY,
    DETAILS_KEY as CASE_OUTCOME_DETAILS_KEY,
    CaseOutcomeEvidenceError,
    assemble_case_outcomes,
    persist_case_outcomes,
    verify_case_outcome_evidence,
)
from .judge_labels import UNVALIDATED_JUDGE_DETAILS_KEY, unvalidated_judge_metrics
from .plan_admission import case_outcome_metric_refusal
from .failed_attempt import FailedAttempt, NotRepeated, failed_attempt_of
from .job_recovery import lease_is_lapsed, try_to_recover_lost_job, why_not_continued
from .run_evidence import (
    CONTEXT_KEY as RUN_EVIDENCE_CONTEXT_KEY,
    assemble_run_evidence,
    policy_run_evidence,
    run_evidence_details,
)
from .evidence_manifest import (
    build_component_evidence_manifest,
    validate_manifest,
)
from .evidence_validation import (
    EvidenceFinding,
    ValidatedEvidenceReport,
    validate_evidence_scope,
)
from .evidence_validator import evaluation_result_digest
from .statistical_gate import (
    CONTEXT_HASH_KEY as STATISTICAL_GATE_CONTEXT_HASH_KEY,
    CONTEXT_KEY as STATISTICAL_GATE_CONTEXT_KEY,
    StatisticalGateEvidenceError,
    assemble_statistical_gate_report,
    persist_statistical_gate_report,
    statistical_gate_decision_details,
    verify_statistical_gate_evidence,
)
from .reliability_evidence import (
    DEFAULT_QUALITY_PROFILE,
    ReliabilityEvidenceError,
    assemble_reliability_evidence,
    reliability_evidence_from_snapshot,
    verify_reliability_evidence,
)
from .matrix import (
    SUCCESS_STATUSES,
    TERMINAL_STATUSES,
    ComponentEvidence,
    ComponentKind,
    ComponentStatus,
    CompletionBarrierError,
    CompletionBarrierReport,
    ExpectedComponent,
    ExpectedEvaluationMatrix,
    build_expected_matrix,
    evaluate_completion_barrier,
)
from .domain import (
    DecisionRecord,
    EvidenceReference,
    EvidenceSnapshot,
    JobNotContinued,
    LiveLeaseRefusal,
    PinnedPolicyError,
    ReconciledExecution,
    ReconciliationReport,
    ReleaseExecutionError,
    ReleasePersistenceError,
    ReleaseResult,
    SnapshotValidationError,
    plan_content_hash,
)

PLAN_STATUS_PLANNED = "planned"
PLAN_STATUS_EXECUTING = "executing"
PLAN_STATUS_EXECUTED = "executed"
PLAN_STATUS_FAILED = "failed"

EVALUATION_RESULT_EVIDENCE_TYPE = "evaluation_result"

#: How long a worker's claim on a running execution stays valid without being
#: renewed. Long enough that a healthy slow stage is not mistaken for a dead
#: worker, short enough that a crashed attempt becomes recoverable promptly.
DEFAULT_LEASE_TTL = timedelta(minutes=5)

JOB_CHANGED = "JOB_CHANGED"
RECOVERY_FAILED = "RECOVERY_FAILED"


class PlanExecutor(Protocol):
    """Executes a plan and returns the ids of the evaluation runs it persisted."""

    def execute(
        self,
        *,
        plan: EvaluationPlan,
        execution_id: str,
        session_factory: Callable[[], Any],
    ) -> list[str]: ...


class ResumablePlanExecutor(Protocol):
    """A ``PlanExecutor`` that can continue an execution it already started.

    ``resume`` must be safe on an execution whose stages only partially ran:
    work that already reached an accepted terminal success is reused, and only
    unfinished or failed work is attempted again. It returns the evaluation run
    ids the execution is based on, exactly like ``execute``.
    """

    def resume(
        self,
        *,
        plan: EvaluationPlan,
        execution_id: str,
        session_factory: Callable[[], Any],
        evaluation_run_ids: Sequence[str] = (),
    ) -> list[str]: ...


@dataclasses.dataclass(frozen=True)
class _VersionEvidence:
    version_id: str
    evaluation_run_ids: tuple[str, ...]
    references: tuple[EvidenceReference, ...]
    total_cases: int
    passed_cases: int
    failed_cases: int

    @property
    def pass_rate(self) -> float | None:
        if self.total_cases <= 0:
            return None
        return self.passed_cases / self.total_cases


def _not_continued(
    execution_id: str, refusal: NotRepeated, *, ended: bool = False
) -> JobNotContinued:
    return JobNotContinued(
        f"Execution '{execution_id}' is not continued.{refusal.shown()}",
        code=refusal.code,
        ended=ended,
    )


def _refuse_a_failed_job(
    session: Session, row: Any, observed_token: int | None
) -> None:
    """Raise when a failed job may not be continued. Nothing is changed."""
    if observed_token is not None and int(row.lease_token or 0) != observed_token:
        raise _changed_meanwhile(row.execution_id)
    if row.status != "failed":
        return

    refusal = why_not_continued(session, row)

    if refusal is not None:
        raise _not_continued(row.execution_id, refusal)


def _recovery_failed(execution_id: str, error_type: str) -> JobNotContinued:
    return JobNotContinued(
        f"Execution '{execution_id}' could not be recovered and was not changed: "
        f"{RECOVERY_FAILED}, {error_type}.",
        code=RECOVERY_FAILED,
    )


def _changed_meanwhile(execution_id: str) -> JobNotContinued:
    return JobNotContinued(
        f"Execution '{execution_id}' was changed by another worker or sweep "
        "meanwhile; nothing was done.",
        code=JOB_CHANGED,
    )


def _reusable_plan(existing, plan_id: str, digest: str, tenant_id: str | None):
    if existing.content_hash != digest:
        raise ReleasePersistenceError(
            f"Plan '{plan_id}' already exists with different "
            "content; a changed plan must have a new plan_id."
        )

    if existing.tenant_id != tenant_id:
        raise ReleasePersistenceError(
            f"Plan '{plan_id}' belongs to a different tenant "
            "scope; it was not re-owned by this request."
        )

    return existing


class ReleaseEvaluationService:
    """One deterministic path: plan -> execute -> snapshot -> decide."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        executor: PlanExecutor,
        rules: PolicyRules = DEFAULT_RULES,
        system_id: str = "ai-eval-platform",
        clock: Callable[[], datetime] | None = None,
        extra_required_components: (
            tuple[ExpectedComponent, ...]
            | Callable[[EvaluationPlan], Iterable[ExpectedComponent]]
        ) = (),
        lease_owner: str | None = None,
        lease_ttl: timedelta = DEFAULT_LEASE_TTL,
        dataset_quality_profile: str = DEFAULT_QUALITY_PROFILE,
    ) -> None:
        if lease_ttl <= timedelta(0):
            raise ValueError("lease_ttl must be positive")

        self._session_factory = session_factory
        self._executor = executor
        self._rules = rules
        self._system_id = system_id
        self._clock = clock or utc_now
        self._extra_required_components = extra_required_components
        # One service instance is one worker. The default identity is unique per
        # instance so two processes never share a claim by accident; a caller
        # that restarts the same worker can supply a stable id.
        self._lease_owner = lease_owner or f"release-service:{uuid4().hex[:12]}"
        self._lease_ttl = lease_ttl
        self._dataset_quality_profile = dataset_quality_profile
        self._lease_tokens: dict[str, int] = {}
        self._lease_tokens_lock = threading.RLock()

    @property
    def rules(self) -> PolicyRules:
        return self._rules

    @property
    def lease_owner(self) -> str:
        return self._lease_owner

    def _held_lease_token(self, execution_id: str) -> int | None:
        with self._lease_tokens_lock:
            return self._lease_tokens.get(execution_id)

    def _remember_lease_token(self, execution_id: str, token: int) -> None:
        with self._lease_tokens_lock:
            self._lease_tokens[execution_id] = int(token)

    def _forget_lease_token(self, execution_id: str) -> None:
        with self._lease_tokens_lock:
            self._lease_tokens.pop(execution_id, None)

    def _lease_fence_refusal(
        self,
        execution_id: str,
        execution: Any,
        *,
        action: str,
    ) -> str | None:
        held = self._held_lease_token(execution_id)
        owner = execution.lease_owner
        token = int(execution.lease_token or 0)

        if owner is None and held is None:
            return None

        if owner is not None and owner != self._lease_owner:
            return (
                f"Execution '{execution_id}' is leased to '{owner}'; "
                f"'{self._lease_owner}' cannot {action} for it."
            )

        if held is None:
            return (
                f"Execution '{execution_id}' is leased to '{owner or self._lease_owner}' "
                f"without a held fencing token; '{self._lease_owner}' cannot "
                f"{action} for it."
            )

        if token != held:
            return (
                f"Execution '{execution_id}' has lease token {token}; "
                f"'{self._lease_owner}' holds fencing token {held} and cannot "
                f"{action} for it."
            )

        return None

    # -- Stage 1: persist the plan --------------------------------------

    def persist_plan(
        self,
        plan: EvaluationPlan,
        *,
        tenant_id: str | None = None,
    ) -> PersistedEvaluationPlan:
        row = self._persist_plan(plan, tenant_id=tenant_id)
        record_capability_gaps(self._session_factory, plan, tenant_id=tenant_id)
        return row

    def _persist_plan(
        self,
        plan: EvaluationPlan,
        *,
        tenant_id: str | None,
    ) -> PersistedEvaluationPlan:
        payload = plan.model_dump(mode="json")
        digest = plan_content_hash(payload)

        with self._session_factory() as session:
            repository = PersistedEvaluationPlanRepository(session)
            existing = repository.get(plan.plan_id)

            if existing is not None:
                return _reusable_plan(existing, plan.plan_id, digest, tenant_id)

            try:
                return repository.create(
                    PersistedEvaluationPlan(
                        plan_id=plan.plan_id,
                        agent_id=plan.agent_id,
                        agent_type=plan.agent_type,
                        from_agent_version_id=plan.from_agent_version_id,
                        to_agent_version_id=plan.to_agent_version_id,
                        change_id=str(
                            plan.metadata.get("change_id") or plan.plan_id
                        ),
                        strategy_name=plan.strategy_name,
                        strategy_version=plan.strategy_version,
                        policy_version=plan.policy_version,
                        status=PLAN_STATUS_PLANNED,
                        content_hash=digest,
                        plan_payload=payload,
                        tenant_id=tenant_id,
                    )
                )
            except IntegrityError as exc:
                session.rollback()
                concurrent = repository.get(plan.plan_id)
                if concurrent is None:
                    raise ReleasePersistenceError(
                        f"Could not persist plan '{plan.plan_id}': {exc}"
                    ) from exc
                return _reusable_plan(concurrent, plan.plan_id, digest, tenant_id)
            except Exception as exc:
                raise ReleasePersistenceError(
                    f"Could not persist plan '{plan.plan_id}': {exc}"
                ) from exc

    def get_plan(self, plan_id: str) -> EvaluationPlan:
        """Rebuild the plan from storage, verifying it was not altered."""
        with self._session_factory() as session:
            row = PersistedEvaluationPlanRepository(session).get_required(plan_id)
            payload = dict(row.plan_payload)
            stored_hash = row.content_hash

        if plan_content_hash(payload) != stored_hash:
            raise ReleasePersistenceError(
                f"Persisted plan '{plan_id}' does not match its recorded content hash."
            )

        return EvaluationPlan.model_validate(payload)


    def execute_plan(
        self,
        plan_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> PersistedPlanExecution:
        try:
            return self._execute_plan(plan_id, idempotency_key=idempotency_key)
        except Exception as error:
            record_evaluation_refusal(
                self._session_factory, error, stage=STAGE_EXECUTION, plan_id=plan_id
            )
            raise

    def _execute_plan(
        self, plan_id: str, *, idempotency_key: str | None
    ) -> PersistedPlanExecution:
        if idempotency_key is not None:
            with self._session_factory() as session:
                existing = PersistedPlanExecutionRepository(
                    session
                ).find_by_idempotency_key(idempotency_key)

                if existing is not None:
                    # A retried request must not create a second execution.
                    return existing

        plan = self.get_plan(plan_id)
        self._require_release_eligible_plan(plan)
        # Bind the execution to one pinned, persisted ruleset *before* any
        # evaluation work starts.
        policy_content_hash = self._pin_policy_version(plan)
        execution_id = new_id()
        started_at = self._clock()

        # Declare what "complete" means *before* anything runs. The matrix is
        # persisted with the execution row, so an executor cannot widen or
        # narrow the expectation set after the fact.
        matrix = build_expected_matrix(
            plan,
            execution_id=execution_id,
            created_at=started_at,
            extra_components=self._resolved_extra_components(plan),
            policy_content_hash=policy_content_hash,
        )

        with self._session_factory() as session:
            plan_row = PersistedEvaluationPlanRepository(session).get_required(plan_id)
            plan_row.status = PLAN_STATUS_EXECUTING

            try:
                PersistedPlanExecutionRepository(session).create(
                    PersistedPlanExecution(
                        execution_id=execution_id,
                        plan_id=plan_id,
                        status="running",
                        idempotency_key=idempotency_key,
                        started_at=started_at,
                        evaluation_run_ids=[],
                        lease_owner=self._lease_owner,
                        lease_expires_at=started_at + self._lease_ttl,
                        lease_token=1,
                    )
                )
                PersistedEvaluationMatrixRepository(session).create(
                    PersistedEvaluationMatrix(
                        matrix_id=matrix.matrix_id,
                        plan_id=matrix.plan_id,
                        execution_id=matrix.execution_id,
                        candidate_version_id=matrix.candidate_version_id,
                        baseline_version_id=matrix.baseline_version_id,
                        policy_version=matrix.policy_version,
                        policy_content_hash=matrix.policy_content_hash,
                        components=[
                            component.model_dump(mode="json")
                            for component in matrix.components
                        ],
                        content_hash=matrix.content_hash,
                        created_at=matrix.created_at,
                    )
                )
                state_rows = EvaluationComponentStateRepository(session)
                for component in matrix.components:
                    state_rows.upsert(
                        matrix_id=matrix.matrix_id,
                        component_id=component.component_id,
                        component_kind=component.kind.value,
                        required=component.required,
                        status=ComponentStatus.PENDING.value,
                    )
            except IntegrityError as exc:
                # uq_plan_executions_running: another request already started
                # this plan. The whole transaction rolls back, so no plan-status
                # change or matrix row survives.
                raise ReleaseExecutionError(
                    f"Plan '{plan_id}' already has a running execution; a "
                    "second concurrent execution is refused."
                ) from exc
            except Exception as exc:
                raise ReleasePersistenceError(
                    f"Could not record the start of execution '{execution_id}': {exc}"
                ) from exc

        self._remember_lease_token(execution_id, 1)

        try:
            with holding_lease(execution_id, self._lease_owner, 1):
                evaluation_run_ids = list(
                    self._executor.execute(
                        plan=plan,
                        execution_id=execution_id,
                        session_factory=self._session_factory,
                    )
                )
        except Exception as exc:
            self._mark_execution_failed(execution_id, plan_id, exc)
            raise ReleaseExecutionError(
                f"Plan '{plan_id}' execution '{execution_id}' failed: {exc}"
            ) from exc

        return self._complete_execution(
            execution_id=execution_id,
            plan_id=plan_id,
            matrix=matrix,
            evaluation_run_ids=evaluation_run_ids,
        )

    def _complete_execution(
        self,
        *,
        execution_id: str,
        plan_id: str,
        matrix: ExpectedEvaluationMatrix,
        evaluation_run_ids: Sequence[str],
    ) -> PersistedPlanExecution:
        """Finalise an execution whose executor returned its evaluation runs.

        Shared by the first pass and by :meth:`resume_execution`, so a resumed
        execution is completed by exactly the same rule: evaluation component
        state is *derived* from persisted runs, never asserted by a stage.
        """
        if not evaluation_run_ids:
            error = ReleaseExecutionError(
                "executor returned no evaluation runs; nothing was evaluated"
            )
            self._mark_execution_failed(execution_id, plan_id, error)
            raise error

        with self._session_factory() as session:
            execution = PersistedPlanExecutionRepository(
                session
            ).get_for_update(execution_id)

            if execution is None:
                raise EntityNotFoundError(
                    f"Plan execution '{execution_id}' does not exist."
                )

            refusal = self._lease_fence_refusal(
                execution_id, execution, action="complete the execution"
            )
            if refusal is not None:
                raise ReleaseExecutionError(refusal)

            execution.status = "completed"
            execution.completed_at = self._clock()
            execution.evaluation_run_ids = [
                str(item) for item in evaluation_run_ids
            ]
            execution.error_type = None
            execution.error_message = None
            execution.lease_owner = None
            execution.lease_expires_at = None

            plan_row = PersistedEvaluationPlanRepository(session).get_required(plan_id)
            plan_row.status = PLAN_STATUS_EXECUTED

            self._record_evaluation_components(
                session,
                matrix=matrix,
                run_ids=tuple(str(item) for item in evaluation_run_ids),
                clock=self._clock,
            )

            session.flush()
            completed = execution

        self._forget_lease_token(execution_id)
        return completed

    def record_evaluation_run_ids(
        self,
        *,
        execution_id: str,
        run_ids: Sequence[str],
    ) -> None:
        """Persist the evaluation prefix as soon as the executor produced it.

        Run ids are otherwise written only when the execution completes, i.e.
        after every downstream stage. Writing them here closes the window in
        which a crash during later stages would leave finished evaluation work
        that no resume can find, forcing a second evaluation that orphans the
        first.

        Idempotent: replaying the same ids is a no-op. A *different* set is
        refused, because replacing the run ids would silently detach the
        evaluation components the persisted matrix already describes.
        """
        ordered = tuple(str(item) for item in run_ids)

        if not ordered:
            raise ReleaseExecutionError(
                "An execution cannot record an empty evaluation run set."
            )

        with self._session_factory() as session:
            execution = PersistedPlanExecutionRepository(
                session
            ).get_for_update(execution_id)

            if execution is None:
                raise EntityNotFoundError(
                    f"Plan execution '{execution_id}' does not exist."
                )

            if execution.status != "running":
                raise ReleaseExecutionError(
                    f"Execution '{execution_id}' has status "
                    f"'{execution.status}'; evaluation run ids may only be "
                    "recorded while it is still running."
                )

            refusal = self._lease_fence_refusal(
                execution_id, execution, action="record evaluation runs"
            )
            if refusal is not None:
                raise ReleaseExecutionError(refusal)

            recorded = tuple(
                str(item) for item in (execution.evaluation_run_ids or ())
            )

            if recorded == ordered:
                return

            if recorded:
                raise ReleaseExecutionError(
                    f"Execution '{execution_id}' already recorded evaluation "
                    f"runs {list(recorded)}; refusing to replace them with "
                    f"{list(ordered)}."
                )

            execution.evaluation_run_ids = list(ordered)

    def renew_lease(self, execution_id: str) -> datetime:
        """Extend this worker's claim on a running execution.

        The lease is the only durable statement that someone is still working,
        so a long run has to renew it before it lapses — otherwise a reconciler
        is entitled to treat the attempt as abandoned.

        Renewal is owner-scoped: a worker cannot extend a claim it does not
        hold, so a worker that has been superseded cannot talk its way back
        into the attempt. A pre-lease row (``lease_owner`` NULL) may be adopted
        by the worker running it, since no other owner exists to contradict it.
        """
        now = self._clock()
        expires_at = now + self._lease_ttl

        adopted_token: int | None = None

        with self._session_factory() as session:
            execution = PersistedPlanExecutionRepository(
                session
            ).get_for_update(execution_id)

            if execution is None:
                raise EntityNotFoundError(
                    f"Plan execution '{execution_id}' does not exist."
                )

            if execution.status != "running":
                raise ReleaseExecutionError(
                    f"Execution '{execution_id}' has status "
                    f"'{execution.status}'; a lease can only be renewed while "
                    "an execution is running."
                )

            refusal = self._lease_fence_refusal(
                execution_id,
                execution,
                action="renew a claim it does not hold",
            )
            if refusal is not None:
                raise ReleaseExecutionError(refusal)

            if (
                execution.lease_owner is None
                and self._held_lease_token(execution_id) is None
            ):
                adopted_token = int(execution.lease_token or 0) + 1
                execution.lease_token = adopted_token

            execution.lease_owner = self._lease_owner
            execution.lease_expires_at = expires_at

        if adopted_token is not None:
            self._remember_lease_token(execution_id, adopted_token)

        return expires_at

    def resume_execution(self, execution_id: str) -> ReleaseResult:
        """Continue an interrupted execution, then decide from its evidence.

        Resume is an explicit *reconciliation* transition, not a replay of the
        original request:

        * the persisted matrix is reused, never rebuilt, so the expectation set
          declared before the first attempt still defines what complete means;
        * components that already reached an accepted terminal success are
          reused rather than produced twice;
        * failed, blocked, skipped and never-started work is attempted again
          through the executor's ``resume`` hook;
        * evaluation work is reused when its runs are persisted and completed,
          and evaluated again otherwise.

        Refused once the execution produced an evidence bundle: that bundle is
        the immutable basis of a decision, so changing the evidence behind it
        would silently rewrite the decision. Such a run needs a new execution.

        A job whose worker was lost is recovered first, and a failed job is
        continued only when the job limit and the repeat rule allow it.
        """
        return self._continue_execution(execution_id)

    def _continue_execution(
        self, execution_id: str, *, observed_token: int | None = None
    ) -> ReleaseResult:
        try:
            if self._recover_if_lost(execution_id, observed_token):
                return self._resume_recovered(execution_id)
            return self._resume_execution(execution_id, observed_token)
        except Exception as error:
            record_evaluation_refusal(
                self._session_factory,
                error,
                stage=STAGE_EXECUTION,
                source_key=execution_id,
                plan_id=self._plan_id_of(execution_id, error),
            )
            raise

    def _recover_if_lost(
        self, execution_id: str, observed_token: int | None
    ) -> bool:
        """Take over the job of a lost worker. True when it was handed over.

        The claim of this very worker is no loss, unless a sweep observed it.
        """
        now = self._clock()

        with self._session_factory() as session:
            row = PersistedPlanExecutionRepository(session).get(execution_id)

            if (
                row is None
                or row.status != "running"
                or not lease_is_lapsed(row.lease_expires_at, now)
                or (observed_token is None and row.lease_owner == self._lease_owner)
            ):
                return False

            found = try_to_recover_lost_job(
                session,
                execution_id=execution_id,
                observed_token=(
                    int(row.lease_token or 0)
                    if observed_token is None
                    else observed_token
                ),
                owner=self._lease_owner,
                now=now,
                lease_expires_at=now + self._lease_ttl,
            )

        if found.error_type is not None:
            raise _recovery_failed(execution_id, found.error_type)
        if found.not_repeated is not None:
            raise _not_continued(execution_id, found.not_repeated, ended=True)
        if found.lease_token is None:
            raise _changed_meanwhile(execution_id)

        self._remember_lease_token(execution_id, found.lease_token)
        return True

    def _resume_recovered(self, execution_id: str) -> ReleaseResult:
        """Resume a recovered job; a refusal before it starts ends its attempt."""
        try:
            return self._resume_execution(execution_id)
        except Exception as error:
            if self._held_lease_token(execution_id) is not None:
                self._mark_execution_failed(
                    execution_id, self._stored_plan_id(execution_id) or "", error
                )
            raise

    def _stored_plan_id(self, execution_id: str) -> str | None:
        with self._session_factory() as session:
            row = PersistedPlanExecutionRepository(session).get(execution_id)
            return None if row is None else str(row.plan_id)

    def _plan_id_of(self, execution_id: str, error: BaseException) -> str | None:
        if refusal_code_of(error) is None:
            return None

        try:
            return self._stored_plan_id(execution_id)
        except Exception:
            return None

    def _resume_execution(
        self, execution_id: str, observed_token: int | None = None
    ) -> ReleaseResult:
        with self._session_factory() as session:
            execution = PersistedPlanExecutionRepository(session).get_required(
                execution_id
            )
            plan_id = execution.plan_id
            matrix_row = PersistedEvaluationMatrixRepository(
                session
            ).get_for_execution(execution_id)
            bundles = PersistedEvidenceBundleRepository(
                session
            ).list_for_execution(execution_id)
            # A prefix whose runs did not all complete cannot support the
            # evaluation components, so it is discarded rather than
            # half-trusted; the executor evaluates again.
            resumable_run_ids = self._resumable_run_ids(
                session, execution.evaluation_run_ids or ()
            )

        if matrix_row is None:
            raise ReleaseExecutionError(
                f"No expected-evaluation matrix exists for execution "
                f"'{execution_id}'; it cannot be resumed."
            )

        if bundles:
            raise ReleaseExecutionError(
                f"Execution '{execution_id}' already produced evidence bundle "
                f"'{bundles[0].bundle_id}'; that bundle is the immutable basis "
                "of a decision. Run a new execution instead of resuming."
            )

        resume = getattr(self._executor, "resume", None)
        if resume is None:
            raise ReleaseExecutionError(
                "The configured plan executor cannot resume an execution; a "
                "partially executed run must be completed by its executor's "
                "own recovery path."
            )

        matrix = _matrix_from_row(matrix_row)
        plan = self.get_plan(plan_id)

        if matrix.plan_id != plan.plan_id:
            raise ReleaseExecutionError(
                f"Matrix '{matrix.matrix_id}' belongs to plan "
                f"'{matrix.plan_id}', not '{plan.plan_id}'; the execution "
                "cannot be resumed."
            )

        with self._session_factory() as session:
            try:
                pinned_rules = self._load_pinned_rules(
                    session,
                    policy_version=matrix.policy_version,
                    policy_content_hash=matrix.policy_content_hash,
                )
            except PinnedPolicyError as exc:
                refused(exc, RefusalCode.POLICY_NOT_PINNED)
                raise

        if plan.policy_version != pinned_rules.policy_version:
            raise refused(
                PinnedPolicyError(
                    f"Plan '{plan.plan_id}' was produced under policy version "
                    f"'{plan.policy_version}' but execution '{execution_id}' is "
                    f"pinned to persisted policy version "
                    f"'{pinned_rules.policy_version}'; it cannot be resumed.",
                    requirement="matrix.policy_version",
                ),
                RefusalCode.POLICY_NOT_PINNED,
            )

        attempt_token: int

        try:
            with self._session_factory() as session:
                plan_row = PersistedEvaluationPlanRepository(
                    session
                ).get_required(plan_id)
                plan_row.status = PLAN_STATUS_EXECUTING

                execution = PersistedPlanExecutionRepository(session).get_for_update(
                    execution_id
                )

                if execution is None:
                    raise EntityNotFoundError(
                        f"Plan execution '{execution_id}' does not exist."
                    )

                now = self._clock()
                lease_live = not lease_is_lapsed(
                    execution.lease_expires_at, now
                )
                current_token = int(execution.lease_token or 0)
                reuse_claim = (
                    lease_live
                    and execution.lease_owner == self._lease_owner
                    and current_token > 0
                    and execution.status
                    in ("running", "pending", "retry_pending")
                )

                if lease_live and execution.lease_owner != self._lease_owner:
                    raise LiveLeaseRefusal(
                        f"Execution '{execution_id}' is running under a live "
                        f"lease held by '{execution.lease_owner}' until "
                        f"{_as_utc(execution.lease_expires_at).isoformat()}; a "
                        "live attempt is not taken over. Retry once the lease "
                        "lapses, or let the owning worker finish it."
                    )

                if (
                    execution.status == "running"
                    and execution.lease_owner != self._lease_owner
                ):
                    raise _changed_meanwhile(execution_id)

                _refuse_a_failed_job(session, execution, observed_token)

                if execution.status == "failed":
                    close_lost_runs(session, [execution_id], now=now)

                attempt_token = current_token if reuse_claim else current_token + 1

                execution.status = "running"
                execution.completed_at = None
                execution.started_at = execution.started_at or now
                execution.error_type = None
                execution.error_message = None
                execution.evaluation_run_ids = list(resumable_run_ids)
                execution.lease_owner = self._lease_owner
                execution.lease_expires_at = now + self._lease_ttl
                execution.lease_token = attempt_token
                session.flush()
        except IntegrityError as exc:
            raise ReleaseExecutionError(
                f"Execution '{execution_id}' could not be reopened: another "
                f"execution for plan '{plan_id}' is already running."
            ) from exc
        except ReleaseExecutionError:
            raise
        except Exception as exc:
            raise ReleasePersistenceError(
                f"Could not reopen execution '{execution_id}': {exc}"
            ) from exc

        self._remember_lease_token(execution_id, attempt_token)

        try:
            with holding_lease(execution_id, self._lease_owner, attempt_token):
                evaluation_run_ids = list(
                    resume(
                        plan=plan,
                        execution_id=execution_id,
                        session_factory=self._session_factory,
                        evaluation_run_ids=resumable_run_ids,
                    )
                )
        except Exception as exc:
            failure = ReleaseExecutionError(
                f"Resumed execution '{execution_id}' failed again: {exc}"
            )
            failure.__cause__ = exc
            self._mark_execution_failed(
                execution_id, plan_id, exc, job_error=failure
            )
            raise failure

        self._complete_execution(
            execution_id=execution_id,
            plan_id=plan_id,
            matrix=matrix,
            evaluation_run_ids=evaluation_run_ids,
        )

        return self._release_result_for(execution_id)

    def reconcile(self, *, limit: int = 25) -> ReconciliationReport:
        """Resume every abandoned execution, one at a time, without aborting.

        ``resume_execution`` reconciles one execution and raises when it cannot;
        this is the operational sweep around it. It walks the abandoned set and
        *records* each refusal instead of stopping at it, so one un-resumable
        execution cannot starve the rest of the backlog.

        Candidates are exactly the attempts that are over but unfinished: a
        ``failed`` execution, or a ``running`` one whose lease has lapsed. A
        live lease is never a candidate — that worker may still be writing.

        Nothing here decides *when* to run: this repository has no scheduler, so
        a sweep is invoked by whoever owns retries (a cron job, an operator, a
        test). A sweep obeys the limits of the worker: the attempt of a lost
        worker is counted, its open runs are closed, and a job is continued only
        when it has attempts left and the repeat rule allows its last failed
        question. Otherwise it is skipped, unchanged, with its reason. A failed
        job at its attempt limit is not read any more. A user who wants more
        starts a new job.

        A job whose recovery fails is skipped, unchanged, and does not count
        towards ``limit``: the next job takes its place.
        """
        if limit <= 0:
            raise ValueError("limit must be positive")

        results: list[ReconciledExecution] = []
        room = limit

        while room > 0:
            observed = self._abandoned(
                room, [item.execution_id for item in results]
            )
            room = self._reconcile_each(observed, results)

        return ReconciliationReport(scanned=len(results), results=tuple(results))

    def _abandoned(
        self, limit: int, excluding: Sequence[str]
    ) -> list[tuple[str, str, int]]:
        with self._session_factory() as session:
            candidates = PersistedPlanExecutionRepository(
                session
            ).list_reconcilable(
                now=self._clock(), limit=limit, excluding=excluding
            )
            # Copy the identity out of the session: resuming opens its own
            # transactions, and a detached row is not something to rely on.
            return [
                (str(row.execution_id), str(row.plan_id), int(row.lease_token or 0))
                for row in candidates
            ]

    def _reconcile_each(
        self,
        observed: Sequence[tuple[str, str, int]],
        results: list[ReconciledExecution],
    ) -> int:
        """Add one result for each job. Returns how many recoveries failed."""
        unrecovered = 0

        for execution_id, plan_id, token in observed:
            try:
                with repeating_because(execution_id, AttemptCause.PERSON):
                    release = self._continue_execution(
                        execution_id, observed_token=token
                    )
            except ReleaseExecutionError as exc:
                unrecovered += getattr(exc, "code", None) == RECOVERY_FAILED
                results.append(
                    ReconciledExecution(
                        execution_id=execution_id,
                        plan_id=plan_id,
                        action=(
                            "ended" if getattr(exc, "ended", False) else "skipped"
                        ),
                        reason=str(exc),
                    )
                )
            except Exception as exc:  # one broken row must not abort the sweep
                results.append(
                    ReconciledExecution(
                        execution_id=execution_id,
                        plan_id=plan_id,
                        action="skipped",
                        reason=f"{type(exc).__name__}: {exc}",
                    )
                )
            else:
                results.append(
                    ReconciledExecution(
                        execution_id=execution_id,
                        plan_id=plan_id,
                        action="resumed",
                        decision_id=release.decision_id,
                        outcome=release.outcome,
                    )
                )

        return unrecovered

    @staticmethod
    def _resumable_run_ids(
        session: Session, run_ids: Sequence[str]
    ) -> tuple[str, ...]:
        """The recorded run ids whose runs are persisted and completed.

        All-or-nothing: a partial prefix means some evaluation work did not
        finish, so none of it is treated as reusable.
        """
        if not run_ids:
            return ()

        runs = EvaluationRunRepository(session)

        for run_id in run_ids:
            run = runs.get(str(run_id))
            if run is None or run.status != "completed":
                return ()

        return tuple(str(item) for item in run_ids)

    def _release_result_for(self, execution_id: str) -> ReleaseResult:
        """The shared tail: barrier, snapshot, decision — in that order."""
        try:
            self.assert_completion_barrier(execution_id)
            bundle = self.snapshot_evidence(execution_id)
            decision = self.decide(bundle.bundle_id)
        except Exception as error:
            # The executor has already marked the execution completed. A
            # refusal here must not leave that row looking clean.
            self._record_post_execution_failure(execution_id, error)
            raise

        with self._session_factory() as session:
            plan_id = PersistedPlanExecutionRepository(session).get_required(
                execution_id
            ).plan_id

        return ReleaseResult(
            plan_id=plan_id,
            execution_id=execution_id,
            bundle_id=bundle.bundle_id,
            decision_id=decision.decision_id,
            outcome=decision.outcome,
            rule_id=decision.rule_id,
            decision_semantics_version=decision.decision_semantics_version,
            reasons=decision.reasons,
        )

    def _resolved_extra_components(
        self, plan: EvaluationPlan
    ) -> tuple[ExpectedComponent, ...]:
        """Additional expected work, optionally derived per plan.

        The orchestration layer derives detector/analysis/RCA requirements from
        the plan, which is only available here; accepting a callable keeps that
        derivation out of the release service while still declaring the matrix
        *before* the executor runs.
        """
        declared = self._extra_required_components
        if callable(declared):
            return tuple(declared(plan))
        return tuple(declared)

    @staticmethod
    def _require_release_eligible_plan(plan: EvaluationPlan) -> None:
       
        if plan.status != "ready":
            raise refused(
                ReleaseExecutionError(
                    f"Plan '{plan.plan_id}' is not eligible for release execution: "
                    f"status is '{plan.status}', expected 'ready'."
                ),
                RefusalCode.PLAN_NOT_READY,
            )

        if plan.coverage_gaps:
            gap_ids = sorted({gap.requirement_id for gap in plan.coverage_gaps})
            raise refused(
                ReleaseExecutionError(
                    f"Plan '{plan.plan_id}' has uncovered requirements and cannot be "
                    "used for a release decision: " + ", ".join(gap_ids)
                ),
                RefusalCode.PLAN_HAS_COVERAGE_GAPS,
            )

    def _pin_policy_version(self, plan: EvaluationPlan) -> str:
        """Resolve and persist the ruleset this execution is bound to.

        Called *before* the executor runs. Fails closed when the plan was
        produced under a different policy version, when the persisted ruleset
        no longer matches the running code, or when the persisted version
        carries no content hash to pin against.
        """
        expected_hash = rules_content_hash(self._rules)

        if plan.policy_version != self._rules.policy_version:
            raise refused(
                ReleaseExecutionError(
                    f"Plan '{plan.plan_id}' was produced under policy version "
                    f"'{plan.policy_version}' but this release service runs "
                    f"'{self._rules.policy_version}'; execution is refused before "
                    "any evaluation work starts."
                ),
                RefusalCode.POLICY_NOT_PINNED,
            )

        refusal = case_outcome_metric_refusal(plan, self._rules)
        if refusal is not None:
            raise refused(
                ReleaseExecutionError(refusal), RefusalCode.METRIC_NEEDS_CASE_OUTCOMES
            )

        with self._session_factory() as session:
            try:
                persisted = ensure_policy_version(session, self._rules)
            except ValueError as exc:
                raise refused(
                    ReleaseExecutionError(
                        f"Policy version '{self._rules.policy_version}' could not "
                        f"be pinned before execution: {exc}"
                    ),
                    RefusalCode.POLICY_NOT_PINNED,
                ) from exc

            if persisted.content_hash != expected_hash:
                raise refused(
                    ReleaseExecutionError(
                        f"Policy version '{self._rules.policy_version}' is "
                        f"persisted with content hash {persisted.content_hash!r} "
                        f"but the running rules hash to {expected_hash!r}; "
                        "execution is refused."
                    ),
                    RefusalCode.POLICY_NOT_PINNED,
                )

        return expected_hash

    def _load_pinned_rules(
        self,
        session: Session,
        *,
        policy_version: str,
        policy_content_hash: str | None,
    ) -> PolicyRules:
        if not policy_content_hash:
            raise PinnedPolicyError(
                "The expected-evaluation matrix carries no policy content "
                "hash; the ruleset it was pinned to cannot be loaded.",
                requirement="matrix.policy_content_hash",
            )

        versions = PolicyVersionRepository(session)
        row = versions.get_by_content_hash(policy_content_hash)
        if row is not None:
            if row.version != policy_version:
                raise PinnedPolicyError(
                    f"Persisted policy version '{row.version}' matches content "
                    f"hash {policy_content_hash!r} but the matrix pinned "
                    f"version '{policy_version}'; the ruleset cannot be loaded.",
                    requirement="matrix.policy_version",
                )
            return self._verify_pinned_row(
                row,
                policy_version=policy_version,
                expected_hash=policy_content_hash,
            )

        candidates = versions.list_by_version(policy_version)
        if not candidates:
            raise PinnedPolicyError(
                f"No persisted policy version '{policy_version}' matches "
                f"policy content hash {policy_content_hash!r}; the ruleset "
                "cannot be loaded.",
                requirement="matrix.persisted_policy_version",
            )

        row = candidates[0]
        stored_hash = row.content_hash
        try:
            rules = PolicyRules.model_validate(dict(row.rules or {}))
        except (TypeError, ValueError) as exc:
            raise PinnedPolicyError(
                f"Persisted policy version '{policy_version}' carries invalid "
                f"rules that cannot be loaded: {exc}",
                requirement="matrix.persisted_policy_version",
            ) from exc

        computed = rules_content_hash(rules)
        if policy_content_hash != stored_hash:
            if stored_hash == computed:
                requirement = "matrix.policy_content_hash"
            else:
                requirement = "matrix.persisted_policy_version"
            raise PinnedPolicyError(
                f"Persisted policy version '{policy_version}' content hash "
                f"{stored_hash!r} does not match the execution pin "
                f"{policy_content_hash!r} or its canonical rules hash "
                f"{computed!r}.",
                requirement=requirement,
            )
        return self._verify_pinned_row(
            row,
            policy_version=policy_version,
            expected_hash=policy_content_hash,
        )

    @staticmethod
    def _verify_pinned_row(
        row: Any,
        *,
        policy_version: str,
        expected_hash: str,
    ) -> PolicyRules:
        if row.version != policy_version:
            raise PinnedPolicyError(
                f"Persisted policy version '{row.version}' does not match the "
                f"pinned version '{policy_version}'.",
                requirement="matrix.policy_version",
            )
        try:
            rules = PolicyRules.model_validate(dict(row.rules or {}))
        except (TypeError, ValueError) as exc:
            raise PinnedPolicyError(
                f"Persisted policy version '{policy_version}' carries invalid "
                f"rules that cannot be loaded: {exc}",
                requirement="matrix.persisted_policy_version",
            ) from exc

        computed = rules_content_hash(rules)
        if row.content_hash != expected_hash or computed != expected_hash:
            raise PinnedPolicyError(
                f"Persisted policy version '{policy_version}' content hash "
                f"{row.content_hash!r} and canonical rules hash {computed!r} "
                f"do not verify against pinned content hash {expected_hash!r}.",
                requirement="matrix.persisted_policy_version",
            )
        if rules.policy_version != policy_version:
            raise PinnedPolicyError(
                f"Persisted policy version '{policy_version}' carries rules "
                f"for version '{rules.policy_version}'; the content hash "
                "cannot verify the pinned version.",
                requirement="matrix.persisted_policy_version",
            )
        return rules

    def _snapshot_pinned_rules(
        self, session: Session, matrix_row: Any
    ) -> PolicyRules | None:
        if matrix_row is None:
            return None
        try:
            return self._load_pinned_rules(
                session,
                policy_version=matrix_row.policy_version,
                policy_content_hash=matrix_row.policy_content_hash,
            )
        except PinnedPolicyError:
            return None

    @staticmethod
    def _case_outcome_rules_for_snapshot(rules: PolicyRules | None):
        return None if rules is None else rules.case_outcomes

    def _statistical_gate_report(
        self,
        session: Session,
        *,
        execution_id: str,
        plan: EvaluationPlan,
        matrix_row: Any,
        evaluation_run_ids: tuple[str, ...],
    ):
        if matrix_row is None:
            return None
        try:
            rules = self._load_pinned_rules(
                session,
                policy_version=matrix_row.policy_version,
                policy_content_hash=matrix_row.policy_content_hash,
            )
        except PinnedPolicyError:
            return None
        if rules.statistical_gate is None:
            return None
        release_critical_metrics = tuple(
            sorted(
                {
                    name
                    for component in _matrix_from_row(matrix_row).components
                    for name in component.required_metric_names
                }
            )
        )
        try:
            return assemble_statistical_gate_report(
                session,
                execution_id=execution_id,
                plan=plan,
                rules=rules,
                policy_content_hash=matrix_row.policy_content_hash,
                evaluation_run_ids=evaluation_run_ids,
                release_critical_metrics=release_critical_metrics,
            )
        except Exception as exc:
            raise SnapshotValidationError(
                f"Statistical gate evidence for execution '{execution_id}' "
                f"could not be computed: {exc}"
            ) from exc

    def _mark_execution_failed(
        self,
        execution_id: str,
        plan_id: str,
        error: BaseException,
        *,
        job_error: BaseException | None = None,
    ) -> None:
        """Best-effort failure record. Never masks the original error."""
        attempt = failed_attempt_of(execution_id)
        shown = job_error or error

        if attempt is None:
            shown = error
            attempt = FailedAttempt(
                execution_id, clock=self._clock, retry_delay=None
            )
        counted = False

        try:
            recorded = False

            with self._session_factory() as session:
                execution = PersistedPlanExecutionRepository(
                    session
                ).get_for_update(execution_id)

                if execution is None:
                    plan_row = PersistedEvaluationPlanRepository(session).get(plan_id)
                    if plan_row is not None:
                        plan_row.status = PLAN_STATUS_FAILED
                    recorded = True
                else:
                    refusal = self._lease_fence_refusal(
                        execution_id,
                        execution,
                        action="record the execution failure",
                    )

                    if refusal is None:
                        execution.status = "failed"
                        execution.completed_at = self._clock()
                        execution.error_type = type(error).__name__
                        execution.error_message = str(error)[:2000]
                        execution.lease_owner = None
                        execution.lease_expires_at = None

                        attempt.count(session, execution, shown)
                        counted = True

                        plan_row = PersistedEvaluationPlanRepository(session).get(
                            plan_id
                        )
                        if plan_row is not None:
                            plan_row.status = PLAN_STATUS_FAILED
                        recorded = True
                    else:
                        log_event(
                            logging.getLogger(__name__),
                            logging.WARNING,
                            "refused stale execution failure record",
                            execution_id=execution_id,
                            owner=execution.lease_owner,
                            component="release",
                        )

            if counted:
                attempt.committed = True

            if recorded:
                self._forget_lease_token(execution_id)
        except Exception as exc:
            log_event(
                logging.getLogger(__name__),
                logging.WARNING,
                "failed to record execution failure",
                execution_id=execution_id,
                error_type=type(exc).__name__,
                component="release",
            )

    def _record_post_execution_failure(
        self,
        execution_id: str,
        error: BaseException,
    ) -> None:
        """Record why a completed execution produced no decision.

        The execution status is deliberately left ``completed``: the completion
        barrier is derived from that status, so rewriting it here would rewrite
        the very report an operator is about to read. Leaving the row with no
        error at all is what must not happen — a completed execution without a
        decision is a failed release path, and the worker reports it as complete
        only because the executor did finish. Persisting the reason makes that
        failure visible to the read API and to the next operator.
        """
        try:
            with self._session_factory() as session:
                execution = PersistedPlanExecutionRepository(session).get(
                    execution_id
                )

                if execution is None:
                    return

                execution.error_type = type(error).__name__
                execution.error_message = str(error)[:2000]
        except Exception as exc:
            log_event(
                logging.getLogger(__name__),
                logging.WARNING,
                "failed to record post-execution failure",
                execution_id=execution_id,
                error_type=type(exc).__name__,
                component="release",
            )

    # -- Completion barrier ---------------------------------------------

    @staticmethod
    def _record_evaluation_components(
        session: Session,
        *,
        matrix: ExpectedEvaluationMatrix,
        run_ids: tuple[str, ...],
        clock: Callable[[], datetime],
    ) -> None:
        """Derive every evaluation component's state from persisted results."""
        runs = EvaluationRunRepository(session)
        results = EvaluationResultRepository(session)
        states = EvaluationComponentStateRepository(session)

        for component in matrix.components:
            if component.kind is not ComponentKind.EVALUATION:
                # External components are recorded by their own stage.
                continue

            matched = None
            for run_id in run_ids:
                run = runs.get(run_id)
                if run is None:
                    continue
                if run.agent_version_id != component.agent_version_id:
                    continue
                if (
                    component.dataset_version_id is not None
                    and run.dataset_version_id
                    != component.dataset_version_id
                ):
                    continue
                matched = run
                if run.status == "completed":
                    break

            common = {
                "matrix_id": matrix.matrix_id,
                "component_id": component.component_id,
                "component_kind": component.kind.value,
                "required": component.required,
            }

            if matched is None:
                states.upsert(
                    **common,
                    status=ComponentStatus.MISSING.value,
                    error_type="MissingComponentResult",
                    error_message=(
                        "No evaluation run was recorded for this component's "
                        "version and dataset in the execution."
                    ),
                )
                continue

            result_rows = results.list_for_run(matched.evaluation_run_id)
            metric_names = sorted(
                {
                    row.metric_name
                    for row in result_rows
                    if row.metric_name
                }
            )
            usable = (
                matched.status == "completed"
                and int(matched.total_cases or 0) > 0
                and bool(result_rows)
            )

            states.upsert(
                **common,
                status=(
                    ComponentStatus.SUCCEEDED.value
                    if usable
                    else ComponentStatus.FAILED.value
                ),
                result_ref=matched.evaluation_run_id,
                metric_names=metric_names,
                evidence_hash=_run_evidence_hash(result_rows),
                started_at=matched.started_at,
                completed_at=matched.completed_at or clock(),
                error_type=None if usable else "UnusableEvaluationResult",
                error_message=None
                if usable
                else (
                    "The evaluation run for this component did not complete "
                    "with usable results."
                ),
            )

    def record_component_result(
        self,
        *,
        execution_id: str,
        component_id: str,
        status: str,
        result_ref: str | None = None,
        error_message: str | None = None,
        output_signal_ids: Sequence[str] = (),
        evidence_references: Sequence[str] = (),
        error_category: str | None = None,
        input_fingerprint: str | None = None,
        started_at: datetime | None = None,
        retry: bool = False,
    ) -> None:
        """Record the outcome of a non-evaluation component (CI/CD, RCA, ...).

        Evaluation components cannot be recorded here: their state is derived
        from persisted evaluation runs so an assertion cannot replace a result.

        ``output_signal_ids``/``evidence_references`` are what this component
        produced. They are stored per component, so recording a later component
        never overwrites an earlier component's evidence. ``attempt_count`` is
        incremented here, never supplied by the caller: only the transaction
        that actually writes can know how many attempts reached this row.

        ``retry`` is the explicit reconciliation transition used when resuming.
        It may replace a *non-success* terminal state (``failed``, ``blocked``,
        ``skipped``, ``missing``) of an execution that has not completed. A
        recorded success is final, and a completed execution's outcomes belong
        to a finished evidence set; both are refused even with ``retry``.
        """
        try:
            parsed = ComponentStatus(status)
        except ValueError as exc:
            raise ReleaseExecutionError(
                f"Unknown component status '{status}'."
            ) from exc

        if parsed not in TERMINAL_STATUSES:
            raise ReleaseExecutionError(
                f"Component status '{parsed.value}' is not terminal; only "
                "terminal outcomes can satisfy the barrier."
            )

        succeeded = parsed in {
            ComponentStatus.SUCCEEDED,
            ComponentStatus.SUCCEEDED_NO_FINDINGS,
        }

        if succeeded and not result_ref:
            raise ReleaseExecutionError(
                "A succeeded component must reference the result it produced."
            )

        ordered_signals = tuple(sorted({str(item) for item in output_signal_ids}))
        ordered_references = tuple(
            sorted({str(item) for item in evidence_references})
        )
        evidence_hash = _component_evidence_digest(
            result_ref=result_ref,
            output_signal_ids=ordered_signals,
            evidence_references=ordered_references,
        )

        last_conflict: IntegrityError | None = None

        # Bounded retry: the unique (matrix_id, component_id) constraint decides
        # which of two concurrent submissions wins; a replay of the same payload
        # is a no-op, a *different* payload is a conflict and is refused.
        for _attempt in range(3):
            try:
                with self._session_factory() as session:
                    matrix_row = PersistedEvaluationMatrixRepository(
                        session
                    ).get_for_execution(execution_id)

                    if matrix_row is None:
                        raise CompletionBarrierError(
                            ("matrix.present",), execution_id=execution_id
                        )

                    matrix = _matrix_from_row(matrix_row)
                    component = next(
                        (
                            item
                            for item in matrix.components
                            if item.component_id == component_id
                        ),
                        None,
                    )

                    if component is None:
                        raise ReleaseExecutionError(
                            f"Component '{component_id}' is not part of the "
                            f"expected matrix for execution '{execution_id}'."
                        )

                    if component.kind is ComponentKind.EVALUATION:
                        raise ReleaseExecutionError(
                            "Evaluation component outcomes are derived from "
                            "persisted evaluation runs and cannot be recorded "
                            "externally."
                        )

                    owning_execution = PersistedPlanExecutionRepository(
                        session
                    ).get_for_update(execution_id)

                    if owning_execution is None:
                        raise EntityNotFoundError(
                            f"Plan execution '{execution_id}' does not exist."
                        )

                    refusal = self._lease_fence_refusal(
                        execution_id,
                        owning_execution,
                        action="record component outcomes",
                    )
                    if refusal is not None:
                        raise ReleaseExecutionError(refusal)

                    states = EvaluationComponentStateRepository(session)
                    # Lock the row for the rest of this transaction: the
                    # "already terminal?" check and the write it guards must be
                    # one atomic decision, otherwise two concurrent writers can
                    # both pass the check and the second silently overwrites
                    # the first (verified on PostgreSQL in
                    # tests/integration/test_postgres_concurrency_phase6.py).
                    existing = states.find(
                        matrix.matrix_id,
                        component.component_id,
                        for_update=True,
                    )

                    if existing is not None:
                        same_payload = (
                            existing.status == parsed.value
                            and (existing.result_ref or None)
                            == (result_ref or None)
                            and tuple(sorted(existing.output_signal_ids or ()))
                            == ordered_signals
                            and tuple(
                                sorted(existing.evidence_references or ())
                            )
                            == ordered_references
                        )

                        if same_payload:
                            # Idempotent replay of an already-recorded result.
                            return

                        terminal = {
                            status.value for status in TERMINAL_STATUSES
                        }
                        if existing.status in terminal:
                            if retry and existing.status in {
                                item.value for item in SUCCESS_STATUSES
                            }:
                                raise ReleaseExecutionError(
                                    "Component '"
                                    f"{component.component_id}' already "
                                    f"succeeded ({existing.status}) for "
                                    f"execution '{execution_id}'; a recorded "
                                    "success is final and is not overwritten "
                                    "by a retry."
                                )

                            if not retry:
                                raise ReleaseExecutionError(
                                    "Component '"
                                    f"{component.component_id}' already has a "
                                    f"terminal result ({existing.status}) for "
                                    "execution "
                                    f"'{execution_id}'; a conflicting duplicate "
                                    "is refused."
                                )

                            self._require_retryable_execution(session, execution_id)

                    states.upsert(
                        matrix_id=matrix.matrix_id,
                        component_id=component.component_id,
                        component_kind=component.kind.value,
                        required=component.required,
                        status=parsed.value,
                        result_ref=result_ref,
                        evidence_hash=evidence_hash,
                        output_signal_ids=ordered_signals,
                        evidence_references=ordered_references,
                        attempt_count=(
                            int(existing.attempt_count or 0) + 1
                            if existing is not None
                            else 1
                        ),
                        input_fingerprint=input_fingerprint,
                        started_at=(
                            existing.started_at
                            if existing is not None
                            and existing.started_at is not None
                            else started_at
                        ),
                        completed_at=self._clock(),
                        error_category=error_category,
                        error_type=error_category,
                        error_message=error_message,
                    )
                return
            except IntegrityError as exc:
                last_conflict = exc
                continue

        raise ReleaseExecutionError(
            f"Could not record component '{component_id}' after "
            f"{3} attempts: {last_conflict}"
        ) from last_conflict

    @staticmethod
    def _require_retryable_execution(session: Session, execution_id: str) -> None:
        """A retry may only replace a non-success of an in-flight execution."""
        execution = PersistedPlanExecutionRepository(session).get_required(
            execution_id
        )

        if execution.status == "completed":
            raise ReleaseExecutionError(
                f"Execution '{execution_id}' is already completed; its "
                "component outcomes are part of a finished evidence set and "
                "cannot be retried. Resume the execution to reopen it."
            )

    def assert_completion_barrier(self, execution_id: str) -> None:
        """Refuse until every required component produced verified evidence."""
        self.completion_barrier_report(execution_id).raise_if_unmet()

    def completion_barrier_report(
        self, execution_id: str
    ) -> CompletionBarrierReport:
        """Why this execution can or cannot support a decision, as data.

        The barrier is a deterministic function of persisted state, so its
        verdict does not have to be captured from the text of an exception: it
        can be asked for again at any time — after a restart, from another
        process, or long after the run that hit it. That is deliberately *not*
        a stored field: a stored copy could disagree with the state it was
        derived from, while a re-derivation always describes what is persisted
        now. Nothing here creates, mutates or acknowledges anything.
        """
        return self._completion_barrier_report(execution_id)

    def _completion_barrier_report(
        self, execution_id: str
    ) -> CompletionBarrierReport:
        with self._session_factory() as session:
            execution = PersistedPlanExecutionRepository(session).get_required(
                execution_id
            )
            matrix_row = PersistedEvaluationMatrixRepository(
                session
            ).get_for_execution(execution_id)

            if matrix_row is None:
                # Nothing downstream can be judged without the declaration of
                # what was expected, so this is the whole report.
                return CompletionBarrierReport(
                    execution_id=execution_id,
                    unmet_requirements=("matrix.present",),
                )

            matrix = _matrix_from_row(matrix_row)
            plan_row = PersistedEvaluationPlanRepository(session).get_required(
                execution.plan_id
            )
            plan = EvaluationPlan.model_validate(dict(plan_row.plan_payload))
            pinned_rules: PolicyRules | None = None
            pinned_failure: str | None = None
            try:
                pinned_rules = self._load_pinned_rules(
                    session,
                    policy_version=matrix.policy_version,
                    policy_content_hash=matrix.policy_content_hash,
                )
            except PinnedPolicyError as exc:
                pinned_failure = exc.requirement

            # Every reason is collected rather than raised on first sight: an
            # operator fixing one problem should not have to re-run to discover
            # the next, and the barrier is only ever decided from these facts.
            unmet: list[str] = []

            if execution.status != "completed":
                unmet.append("execution.completed")
            if matrix.plan_id != execution.plan_id:
                unmet.append("matrix.plan")
            if matrix.candidate_version_id != plan.to_agent_version_id:
                unmet.append("matrix.candidate")
            if matrix.baseline_version_id != plan.from_agent_version_id:
                unmet.append("matrix.baseline")

            run_ids = tuple(
                str(item) for item in (execution.evaluation_run_ids or ())
            )
            state_rows = {
                row.component_id: row
                for row in EvaluationComponentStateRepository(
                    session
                ).get_for_matrix(matrix.matrix_id)
            }

            evidence: dict[str, ComponentEvidence] = {}

            for component in matrix.components:
                state = state_rows.get(component.component_id)

                if component.kind is ComponentKind.EVALUATION:
                    evidence[component.component_id] = (
                        self._evaluation_component_evidence(
                            session,
                            component=component,
                            state=state,
                            run_ids=run_ids,
                        )
                    )
                    continue

                if state is None:
                    continue

                evidence[component.component_id] = ComponentEvidence(
                    component_id=component.component_id,
                    status=ComponentStatus(state.status),
                    result_ref=state.result_ref,
                    completed=state.completed_at is not None,
                    metric_names=frozenset(state.metric_names or ()),
                    recorded_evidence_hash=state.evidence_hash,
                    signal_ids=frozenset(state.output_signal_ids or ()),
                    evidence_references=tuple(
                        state.evidence_references or ()
                    ),
                )

            barrier_policy_version = (
                pinned_rules.policy_version
                if pinned_rules is not None
                else matrix.policy_version
            )
            barrier_policy_hash = (
                rules_content_hash(pinned_rules)
                if pinned_rules is not None
                else matrix.policy_content_hash
            )
            unmet.extend(
                evaluate_completion_barrier(
                    matrix,
                    evidence,
                    policy_version=barrier_policy_version,
                    policy_content_hash=barrier_policy_hash,
                )
            )
            if pinned_failure is not None and pinned_failure not in unmet:
                unmet.append(pinned_failure)

            # A stage may claim signal output only if those signals really are
            # persisted, belong to this agent, and are scoped to this run.
            signals = PersistedSignalRepository(session)
            for component in matrix.components:
                state = state_rows.get(component.component_id)
                if state is None or component.kind is ComponentKind.EVALUATION:
                    continue
                for signal_id in state.output_signal_ids or ():
                    stored = signals.get(str(signal_id))
                    if stored is None:
                        unmet.append(
                            f"{component.component_id}.signal:{signal_id}"
                        )
                        continue
                    if stored.agent_id != plan.agent_id:
                        unmet.append(
                            f"{component.component_id}.signal_agent:{signal_id}"
                        )
                    elif (
                        stored.evaluation_run_id is not None
                        and stored.evaluation_run_id not in run_ids
                    ):
                        unmet.append(
                            f"{component.component_id}.signal_scope:{signal_id}"
                        )

            # The manifest the decision will consume is validated here, from
            # the same rows, so "complete" cannot mean two different things.
            manifest = build_component_evidence_manifest(
                matrix=matrix, observations=state_rows
            )
            unmet.extend(validate_manifest(manifest, matrix))

        return CompletionBarrierReport(
            execution_id=execution_id,
            unmet_requirements=tuple(unmet),
        )

    @staticmethod
    def _evaluation_component_evidence(
        session: Session,
        *,
        component: ExpectedComponent,
        state: Any,
        run_ids: tuple[str, ...],
    ) -> ComponentEvidence:
        if state is None or not state.result_ref:
            return ComponentEvidence(
                component_id=component.component_id,
                status=ComponentStatus.MISSING,
            )

        run = EvaluationRunRepository(session).get(state.result_ref)

        if run is None:
            return ComponentEvidence(
                component_id=component.component_id,
                status=ComponentStatus.MISSING,
                result_ref=state.result_ref,
            )

        result_rows = EvaluationResultRepository(session).list_for_run(
            run.evaluation_run_id
        )
        metric_names = sorted(
            {row.metric_name for row in result_rows if row.metric_name}
        )
        # A result row records the measurement's status alongside the metric
        # name, so "a row exists" and "the metric was measured" are two
        # different facts. ``unavailable`` / ``error`` rows are evidence that
        # the evaluator did not establish anything for that metric.
        #
        # ``measurement_status`` returns ``None`` for evidence it cannot read
        # (no status, an unknown status, a payload that is not a mapping), and
        # ``None`` is not success: a malformed row can only ever *remove* a
        # metric from the measured set, never add one.
        measured = {
            row.metric_name
            for row in result_rows
            if row.metric_name
            and measurement_status(row.metrics) is EvaluationStatus.SUCCESS
        }
        usable = (
            run.status == "completed"
            and int(run.total_cases or 0) > 0
            and bool(result_rows)
        )

        return ComponentEvidence(
            component_id=component.component_id,
            status=(
                ComponentStatus.SUCCEEDED
                if usable
                else ComponentStatus.FAILED
            ),
            result_ref=run.evaluation_run_id,
            agent_version_id=run.agent_version_id,
            dataset_version_id=run.dataset_version_id,
            metric_names=frozenset(metric_names),
            unmeasured_metric_names=frozenset(metric_names) - measured,
            completed=run.status == "completed",
            run_in_execution=run.evaluation_run_id in run_ids,
            evidence_hash=_run_evidence_hash(result_rows),
            recorded_evidence_hash=state.evidence_hash,
        )

    # -- Stage 3: build the evidence snapshot ---------------------------

    def snapshot_evidence(self, execution_id: str) -> PersistedEvidenceBundle:
        with self._session_factory() as session:
            existing_bundles = PersistedEvidenceBundleRepository(
                session
            ).list_for_execution(execution_id)

            if existing_bundles:
                # One execution has exactly one snapshot. A retried request
                # reuses it, so later evaluation results cannot quietly change
                # the basis of a decision that was already recorded.
                return existing_bundles[0]

            execution = PersistedPlanExecutionRepository(session).get_required(
                execution_id
            )

            if execution.status != "completed":
                raise ReleaseExecutionError(
                    f"Execution '{execution_id}' has status '{execution.status}'; "
                    "evidence may only be derived from a completed execution."
                )

            plan_row = PersistedEvaluationPlanRepository(session).get_required(
                execution.plan_id
            )
            evaluation_run_ids = tuple(execution.evaluation_run_ids or ())
            plan_id = execution.plan_id

            if not evaluation_run_ids:
                raise ReleaseExecutionError(
                    f"Execution '{execution_id}' recorded no evaluation runs."
                )

            plan = EvaluationPlan.model_validate(dict(plan_row.plan_payload))

            matrix_row = PersistedEvaluationMatrixRepository(
                session
            ).get_for_execution(execution_id)

            # Recorded, not enforced, here: the manifest documents what every
            # expected component did (including failures and empty outputs).
            # The Completion Barrier is what refuses an incomplete set, and it
            # runs before a bundle may support a decision.
            component_manifest: dict[str, Any] | None = None
            matrix_for_reliability: ExpectedEvaluationMatrix | None = None
            states_for_reliability: dict[str, Any] = {}
            if matrix_row is not None:
                matrix = _matrix_from_row(matrix_row)
                matrix_for_reliability = matrix
                states_for_reliability = {
                    row.component_id: row
                    for row in EvaluationComponentStateRepository(
                        session
                    ).get_for_matrix(matrix.matrix_id)
                }
                component_manifest = build_component_evidence_manifest(
                    matrix=matrix,
                    observations=states_for_reliability,
                )

            by_version = self._collect_evidence(
                session,
                evaluation_run_ids=evaluation_run_ids,
                plan=plan,
            )
            validation_inputs = self._validation_inputs(
                session,
                evaluation_run_ids=evaluation_run_ids,
            )
            validation_report = validate_evidence_scope(
                plan=plan,
                execution_id=execution_id,
                runs=validation_inputs,
            )

            try:
                reliability_report = assemble_reliability_evidence(
                    session,
                    execution_id=execution_id,
                    plan=plan,
                    matrix=matrix_for_reliability,
                    component_states=states_for_reliability,
                    validation_report=validation_report,
                    quality_profile=self._dataset_quality_profile,
                )
            except Exception as exc:
                raise SnapshotValidationError(
                    f"Reliability evidence for execution '{execution_id}' could "
                    f"not be assembled: {exc}"
                ) from exc

            statistical_gate_report = self._statistical_gate_report(
                session,
                execution_id=execution_id,
                plan=plan,
                matrix_row=matrix_row,
                evaluation_run_ids=evaluation_run_ids,
            )

            case_outcome_assembly = None
            snapshot_rules = self._snapshot_pinned_rules(session, matrix_row)
            run_evidence = (
                assemble_run_evidence(
                    session, plan=plan, evaluation_run_ids=evaluation_run_ids
                )
                if snapshot_rules is not None
                and snapshot_rules.run_evidence is not None
                else None
            )
            case_outcome_rules = self._case_outcome_rules_for_snapshot(
                snapshot_rules
            )
            if case_outcome_rules is not None:
                try:
                    case_outcome_assembly = assemble_case_outcomes(
                        session,
                        selected_dataset_version_ids=plan.selected_dataset_version_ids,
                        evaluation_run_ids=evaluation_run_ids,
                        candidate_version_id=plan.to_agent_version_id,
                        tenant_id=execution.tenant_id,
                        now=self._clock(),
                    )
                except CaseOutcomeEvidenceError as exc:
                    raise SnapshotValidationError(
                        f"Case outcome evidence for execution '{execution_id}' "
                        f"could not be derived: {exc}"
                    ) from exc

        candidate_version_id = plan.to_agent_version_id
        baseline_version_id = plan.from_agent_version_id

        references: list[EvidenceReference] = []
        for version_id in sorted(by_version):
            references.extend(by_version[version_id].references)

        context = {
            "plan_id": plan_id,
            "execution_id": execution_id,
            "change_id": plan.metadata.get("change_id"),
            "agent_id": plan.agent_id,
            "agent_type": plan.agent_type,
            "from_agent_version_id": plan.from_agent_version_id,
            "to_agent_version_id": plan.to_agent_version_id,
            "selected_dataset_version_ids": list(
                plan.selected_dataset_version_ids
            ),
            "evaluation_run_ids": list(evaluation_run_ids),
            "policy_version": plan.policy_version,
            "validated_evidence_report": validation_report.model_dump(mode="json"),
            "reliability_evidence": reliability_report.model_dump(mode="json"),
            "reliability_evidence_hash": reliability_report.content_hash,
        }

        if statistical_gate_report is not None:
            context[STATISTICAL_GATE_CONTEXT_KEY] = (
                statistical_gate_report.canonical_payload()
            )
            context[STATISTICAL_GATE_CONTEXT_HASH_KEY] = (
                statistical_gate_report.content_hash
            )

        if case_outcome_assembly is not None:
            context[CASE_OUTCOME_CONTEXT_KEY] = (
                case_outcome_assembly.context_payload()
            )
            context[CASE_OUTCOME_CONTEXT_HASH_KEY] = case_outcome_assembly.digest

        if run_evidence is not None:
            context[RUN_EVIDENCE_CONTEXT_KEY] = run_evidence

        if component_manifest is not None:
            # Cumulative, per-component evidence: every expected component's
            # own output, preserved side by side rather than replaced by the
            # last writer. Covered by the snapshot content hash.
            context["matrix_content_hash"] = component_manifest[
                "matrix_content_hash"
            ]
            context["component_evidence_manifest"] = component_manifest

        try:
            snapshot = EvidenceSnapshot.create(
                plan_id=plan_id,
                execution_id=execution_id,
                system_id=self._system_id,
                candidate_version_id=candidate_version_id,
                baseline_version_id=baseline_version_id,
                evidence_refs=tuple(references),
                context=context,
                created_at=self._clock(),
            )
        except Exception as exc:
            raise SnapshotValidationError(
                f"Evidence for execution '{execution_id}' is not usable for a "
                f"decision: {exc}"
            ) from exc

        with self._session_factory() as session:
            execution_row = PersistedPlanExecutionRepository(session).get(
                execution_id
            )
            bundle_tenant_id = (
                execution_row.tenant_id if execution_row is not None else None
            )

            if statistical_gate_report is not None:
                try:
                    persist_statistical_gate_report(
                        session,
                        statistical_gate_report,
                        created_at=self._clock(),
                    )
                except StatisticalGateEvidenceError as exc:
                    raise SnapshotValidationError(
                        f"Statistical gate evidence for execution "
                        f"'{execution_id}' could not be recorded: {exc}"
                    ) from exc

            try:
                bundle_row = PersistedEvidenceBundleRepository(session).create(
                    PersistedEvidenceBundle(
                        bundle_id=new_id(),
                        schema_version=snapshot.schema_version,
                        plan_id=plan_id,
                        execution_id=execution_id,
                        tenant_id=bundle_tenant_id,
                        system_id=snapshot.system_id,
                        candidate_version_id=snapshot.candidate_version_id,
                        baseline_version_id=snapshot.baseline_version_id,
                        evidence_refs=[
                            ref.model_dump(mode="json")
                            for ref in snapshot.evidence_refs
                        ],
                        context=snapshot.context,
                        content_hash=snapshot.content_hash,
                    )
                )
            except Exception as exc:
                raise ReleasePersistenceError(
                    f"Could not persist the evidence bundle for '{execution_id}': {exc}"
                ) from exc

            if case_outcome_assembly is not None:
                try:
                    persist_case_outcomes(
                        session,
                        case_outcome_assembly,
                        evidence_bundle_id=bundle_row.bundle_id,
                    )
                except ValueError as exc:
                    raise SnapshotValidationError(
                        f"Case outcomes for execution '{execution_id}' could "
                        f"not be recorded: {exc}"
                    ) from exc

            return bundle_row

    @staticmethod
    def _validation_inputs(
        session: Session,
        *,
        evaluation_run_ids: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        """Read persisted run/result facts used by the evidence validator."""
        runs = EvaluationRunRepository(session)
        results = EvaluationResultRepository(session)
        payload: list[dict[str, Any]] = []

        for run_id in evaluation_run_ids:
            run = runs.get(run_id)
            if run is None:
                # _collect_evidence raises the authoritative missing-run error.
                continue

            result_rows = results.list_for_run(run_id)
            payload.append(
                {
                    "evaluation_run_id": run.evaluation_run_id,
                    "agent_version_id": run.agent_version_id,
                    "dataset_version_id": run.dataset_version_id,
                    "status": run.status,
                    "metric_names": [row.metric_name for row in result_rows],
                }
            )

        return payload

    @staticmethod
    def _collect_evidence(
        session: Session,
        *,
        evaluation_run_ids: tuple[str, ...],
        plan: EvaluationPlan,
    ) -> dict[str, _VersionEvidence]:
        runs = EvaluationRunRepository(session)
        results = EvaluationResultRepository(session)
        collected: dict[str, _VersionEvidence] = {}

        for evaluation_run_id in evaluation_run_ids:
            run = runs.get(evaluation_run_id)

            if run is None:
                raise ReleaseExecutionError(
                    f"Evaluation run '{evaluation_run_id}' was recorded but is not "
                    "persisted; evidence cannot be derived from it."
                )

            version_id = run.agent_version_id
            result_rows = results.list_for_run(evaluation_run_id)

            references = [
                EvidenceReference(
                    evidence_id=f"eval-result:{row.evaluation_result_id}",
                    evidence_type=EVALUATION_RESULT_EVIDENCE_TYPE,
                    artifact_ref=row.evaluation_result_id,
                    subject_version_id=version_id,
                    content_hash=evaluation_result_digest(row),
                    run_id=row.run_id,
                )
                for row in result_rows
            ]

            previous = collected.get(version_id)

            collected[version_id] = _VersionEvidence(
                version_id=version_id,
                evaluation_run_ids=(
                    (previous.evaluation_run_ids if previous else ())
                    + (evaluation_run_id,)
                ),
                references=(previous.references if previous else ())
                + tuple(references),
                total_cases=(previous.total_cases if previous else 0)
                + int(run.total_cases or 0),
                passed_cases=(previous.passed_cases if previous else 0)
                + int(run.passed_cases or 0),
                failed_cases=(previous.failed_cases if previous else 0)
                + int(run.failed_cases or 0),
            )

        return collected

    
    def snapshot_from_bundle(self, bundle_id: str) -> EvidenceSnapshot:
        """Rehydrate and verify a persisted snapshot. Raises if it was altered."""
        with self._session_factory() as session:
            row = PersistedEvidenceBundleRepository(session).get_required(bundle_id)
            payload = {
                "schema_version": row.schema_version,
                "plan_id": row.plan_id,
                "execution_id": row.execution_id,
                "system_id": row.system_id,
                "candidate_version_id": row.candidate_version_id,
                "baseline_version_id": row.baseline_version_id,
                "evidence_refs": tuple(
                    EvidenceReference.model_validate(item)
                    for item in (row.evidence_refs or ())
                ),
                "context": dict(row.context or {}),
                "created_at": _as_utc(row.created_at),
                "content_hash": row.content_hash,
            }

        snapshot = EvidenceSnapshot(**payload)
        snapshot.verify()
        return snapshot

    def decide(self, bundle_id: str) -> DecisionRecord:
        snapshot = self.snapshot_from_bundle(bundle_id)

        # The policy engine is unreachable until every required component has
        # produced verified evidence for this exact execution.
        self.assert_completion_barrier(snapshot.execution_id)

        # ...and it must consume the *same* evidence set that was verified. If
        # a component reported again after the bundle was created, the policy
        # would be deciding on evidence it never validated.
        manifest_hash = self._require_manifest_unchanged(snapshot)

        with self._session_factory() as session:
            execution = PersistedPlanExecutionRepository(session).get_required(
                snapshot.execution_id
            )
            matrix_row = PersistedEvaluationMatrixRepository(
                session
            ).get_for_execution(snapshot.execution_id)

            if matrix_row is None:
                raise CompletionBarrierError(
                    ("matrix.present",), execution_id=snapshot.execution_id
                )

            pinned_rules = self._load_pinned_rules(
                session,
                policy_version=matrix_row.policy_version,
                policy_content_hash=matrix_row.policy_content_hash,
            )

            try:
                reliability_report = reliability_evidence_from_snapshot(snapshot)
                verify_reliability_evidence(session, reliability_report)
            except ReliabilityEvidenceError as exc:
                raise CompletionBarrierError(
                    (exc.code,), execution_id=snapshot.execution_id
                ) from exc

            statistical_gate_report = None
            if pinned_rules.statistical_gate is not None:
                try:
                    statistical_gate_report = verify_statistical_gate_evidence(
                        session,
                        snapshot=snapshot,
                        rules=pinned_rules,
                        policy_content_hash=matrix_row.policy_content_hash,
                    )
                except StatisticalGateEvidenceError as exc:
                    raise CompletionBarrierError(
                        (exc.code,), execution_id=snapshot.execution_id
                    ) from exc
            elif STATISTICAL_GATE_CONTEXT_KEY in dict(snapshot.context or {}):
                raise CompletionBarrierError(
                    ("statistical_gate.unexpected_evidence",),
                    execution_id=snapshot.execution_id,
                )

            verified_case_outcomes = None
            if self._case_outcome_rules_for_snapshot(pinned_rules) is not None:
                bundle_for_cases = PersistedEvidenceBundleRepository(
                    session
                ).get(bundle_id)
                try:
                    verified_case_outcomes = verify_case_outcome_evidence(
                        session,
                        snapshot=snapshot,
                        evidence_bundle_id=bundle_id,
                        bundle_tenant_id=(
                            bundle_for_cases.tenant_id
                            if bundle_for_cases is not None
                            else None
                        ),
                    )
                except CaseOutcomeEvidenceError as exc:
                    raise CompletionBarrierError(
                        (exc.code,), execution_id=snapshot.execution_id
                    ) from exc
            elif {
                CASE_OUTCOME_CONTEXT_KEY,
                CASE_OUTCOME_CONTEXT_HASH_KEY,
            } & set(dict(snapshot.context or {})):
                raise CompletionBarrierError(
                    ("case_outcomes.unexpected_evidence",),
                    execution_id=snapshot.execution_id,
                )

            run_evidence = None
            stored_run_evidence = dict(snapshot.context or {}).get(
                RUN_EVIDENCE_CONTEXT_KEY
            )
            if pinned_rules.run_evidence is not None:
                plan_row = PersistedEvaluationPlanRepository(session).get_required(
                    snapshot.plan_id
                )
                run_evidence = assemble_run_evidence(
                    session,
                    plan=EvaluationPlan.model_validate(dict(plan_row.plan_payload)),
                    evaluation_run_ids=tuple(execution.evaluation_run_ids or ()),
                )
                if run_evidence != stored_run_evidence:
                    raise CompletionBarrierError(
                        ("run_evidence.unchanged",),
                        execution_id=snapshot.execution_id,
                    )
            elif stored_run_evidence is not None:
                raise CompletionBarrierError(
                    ("run_evidence.unexpected_evidence",),
                    execution_id=snapshot.execution_id,
                )

            candidate_version_id = snapshot.candidate_version_id
            baseline_version_id = snapshot.baseline_version_id

            candidate_refs = snapshot.evidence_ids_for(candidate_version_id)
            baseline_refs = (
                snapshot.evidence_ids_for(baseline_version_id)
                if baseline_version_id is not None
                else ()
            )

            mismatches = tuple(
                sorted(
                    {
                        ref.subject_version_id
                        for ref in snapshot.evidence_refs
                        if ref.subject_version_id
                        not in {candidate_version_id, baseline_version_id}
                    }
                )
            )

            evidence_ids = tuple(
                sorted(ref.evidence_id for ref in snapshot.evidence_refs)
            )

            candidate_metrics = self._metrics_for_version(
                session,
                execution_id=snapshot.execution_id,
                version_id=candidate_version_id,
            )
            baseline_metrics = (
                self._metrics_for_version(
                    session,
                    execution_id=snapshot.execution_id,
                    version_id=baseline_version_id,
                )
                if baseline_version_id is not None
                else (0, 0, 0)
            )

            # Per-metric aggregates make a threshold enforceable. Only the
            # candidate is measured here: a baseline number would be a
            # comparison, which is what ``regression_tolerance`` already does
            # over pass rates.
            metric_measurements = self._metric_measurements_for_version(
                session,
                execution_id=snapshot.execution_id,
                version_id=candidate_version_id,
            )
            case_measurement_coverage = self._case_measurement_coverage(
                session,
                execution_id=snapshot.execution_id,
                version_id=candidate_version_id,
            )
            baseline_metric_measurements = (
                self._metric_measurements_for_version(
                    session,
                    execution_id=snapshot.execution_id,
                    version_id=baseline_version_id,
                )
                if baseline_version_id is not None
                else None
            )
            baseline_case_measurement_coverage = (
                self._case_measurement_coverage(
                    session,
                    execution_id=snapshot.execution_id,
                    version_id=baseline_version_id,
                )
                if baseline_version_id is not None
                else None
            )
            dataset_case_coverage = self._dataset_case_coverage(
                session,
                execution_id=snapshot.execution_id,
                version_id=candidate_version_id,
            )

            raw_validation_report = (snapshot.context or {}).get(
                "validated_evidence_report"
            )
            if isinstance(raw_validation_report, dict):
                try:
                    validation_report = ValidatedEvidenceReport.model_validate(
                        raw_validation_report
                    )
                except Exception:
                    validation_report = None
            else:
                validation_report = None

           
            source_findings: list[dict[str, Any]] = []
            allowed_run_ids = set(execution.evaluation_run_ids or ())
            selected_dataset_ids = set(
                (snapshot.context or {}).get("selected_dataset_version_ids") or ()
            )

            for ref in snapshot.evidence_refs:
                if ref.evidence_type != EVALUATION_RESULT_EVIDENCE_TYPE:
                    continue

                result_row = session.get(EvaluationResult, ref.artifact_ref)
                if result_row is None:
                    source_findings.append(
                        {
                            "code": "evidence_source_missing",
                            "evidence_id": ref.evidence_id,
                            "message": (
                                f"Evidence source '{ref.artifact_ref}' no longer exists."
                            ),
                        }
                    )
                    continue

                if evaluation_result_digest(result_row) != ref.content_hash:
                    source_findings.append(
                        {
                            "code": "evidence_source_hash_mismatch",
                            "evidence_id": ref.evidence_id,
                            "message": (
                                f"Evidence source '{ref.artifact_ref}' changed "
                                "after the bundle was created."
                            ),
                        }
                    )

                source_run = (
                    EvaluationRunRepository(session).get(
                        result_row.evaluation_run_id
                    )
                    if result_row.evaluation_run_id
                    else None
                )

                if (
                    result_row.evaluation_run_id not in allowed_run_ids
                    or source_run is None
                    or source_run.agent_version_id != ref.subject_version_id
                    or source_run.dataset_version_id not in selected_dataset_ids
                ):
                    source_findings.append(
                        {
                            "code": "evidence_source_provenance_mismatch",
                            "evidence_id": ref.evidence_id,
                            "message": (
                                f"Evidence source '{ref.artifact_ref}' no longer "
                                "matches this execution's run/version/dataset scope."
                            ),
                        }
                    )

            if validation_report is not None and source_findings:
                source_report_findings = tuple(
                    validation_report.findings
                    + tuple(
                        EvidenceFinding(
                            code=item["code"],
                            severity="error",
                            message=item["message"],
                        )
                        for item in source_findings
                    )
                )
                validation_report = validation_report.model_copy(
                    update={
                        "evidence_validation_status": "invalid",
                        "findings": source_report_findings,
                    }
                )

            # The matrix is the execution's declaration of what it owed: every
            # release-required metric name the plan put on a component. The
            # policy engine needs it to tell "gated" apart from "nobody looked"
            # when value gating is enabled. It is guaranteed present here — the
            # completion barrier ran first and refuses an execution without it.
            matrix_row = PersistedEvaluationMatrixRepository(
                session
            ).get_for_execution(snapshot.execution_id)
            release_critical_metrics = (
                tuple(
                    sorted(
                        {
                            name
                            for component in _matrix_from_row(
                                matrix_row
                            ).components
                            for name in component.required_metric_names
                        }
                    )
                )
                if matrix_row is not None
                else ()
            )

            # Regressions come from comparisons persisted for *this* execution.
            # Reading them here (rather than trusting a caller) is what makes the
            # block below evidence-backed instead of asserted.
            comparison_regressions = self._statistical_regressions(
                session, execution_id=snapshot.execution_id
            )

            subject = PolicySubject(
                execution_status=ExecutionStatus(execution.status),
                candidate_version_id=candidate_version_id,
                baseline_version_id=baseline_version_id,
                total_cases=candidate_metrics[0],
                passed_cases=candidate_metrics[1],
                failed_cases=candidate_metrics[2],
                candidate_evidence_count=len(candidate_refs),
                baseline_evidence_count=len(baseline_refs),
                evidence_version_mismatches=mismatches,
                evidence_validation_status=(
                    validation_report.evidence_validation_status
                    if validation_report is not None
                    else "unknown"
                ),
                evidence_completeness_status=(
                    validation_report.completeness_status
                    if validation_report is not None
                    else "unknown"
                ),
                metric_measurements=metric_measurements,
                case_measurement_coverage=case_measurement_coverage,
                baseline_metric_measurements=baseline_metric_measurements,
                baseline_case_measurement_coverage=(
                    baseline_case_measurement_coverage
                ),
                dataset_case_coverage=dataset_case_coverage,
                release_critical_metrics=release_critical_metrics,
                comparison_regressions=comparison_regressions,
                statistical_gate=(
                    statistical_gate_report.evidence
                    if statistical_gate_report is not None
                    else None
                ),
                **(
                    {
                        "case_outcomes": verified_case_outcomes.records,
                        "dataset_classification": (
                            verified_case_outcomes.dataset_classification
                        ),
                    }
                    if verified_case_outcomes is not None
                    else {}
                ),
                run_evidence=(
                    policy_run_evidence(run_evidence)
                    if run_evidence is not None
                    else None
                ),
            )

            evaluation = evaluate_release_policy(
                subject,
                _pass_rate(candidate_metrics),
                _pass_rate(baseline_metrics) if baseline_version_id else None,
                rules=pinned_rules,
            )

            try:
                policy_version = ensure_policy_version(session, pinned_rules)
            except ValueError as exc:
                raise PinnedPolicyError(
                    f"Persisted policy version "
                    f"'{pinned_rules.policy_version}' could not be verified for "
                    f"the decision: {exc}",
                    requirement="matrix.persisted_policy_version",
                ) from exc
            policy_hash = rules_content_hash(pinned_rules)

            decisions = PolicyDecisionRepository(session)
            existing = decisions.find_for_bundle(
                bundle_id, policy_version.policy_version_id
            )

            if existing is not None:
                # Identical evidence under an identical policy version is the
                # same decision; do not mint a second record. If the evidence
                # has changed since that decision was recorded, the old outcome
                # must not be returned as if it still described the evidence.
                if (
                    existing.outcome != evaluation.outcome.value
                    or (existing.rule_id or None) != evaluation.rule_id.value
                    or getattr(existing, "decision_semantics_version", None) != evaluation.decision_semantics_version
                ):
                    raise ReleasePersistenceError(
                        f"Evidence for bundle '{bundle_id}' no longer supports "
                        f"the recorded decision '{existing.outcome}'; refusing "
                        "to reuse a stale decision. Run a new execution."
                    )

                return DecisionRecord(
                    decision_id=existing.policy_decision_id,
                    plan_id=snapshot.plan_id,
                    evidence_bundle_id=bundle_id,
                    policy_name=pinned_rules.policy_name,
                    policy_version=pinned_rules.policy_version,
                    policy_content_hash=policy_hash,
                    outcome=existing.outcome,
                    rule_id=existing.rule_id or evaluation.rule_id.value,
                    decision_semantics_version=getattr(existing, "decision_semantics_version", None) or "1.0.0",
                    reasons=evaluation.reasons,
                    evidence_ids=evidence_ids,
                    decided_at=_as_utc(existing.decided_at),
                )

            bundle_row = PersistedEvidenceBundleRepository(session).get(bundle_id)
            decision_id = new_id()
            row = PolicyDecision(
                policy_decision_id=decision_id,
                run_id=None,
                plan_id=snapshot.plan_id,
                evidence_bundle_id=bundle_id,
                tenant_id=(
                    bundle_row.tenant_id if bundle_row is not None else None
                ),
                policy_version_id=policy_version.policy_version_id,
                outcome=evaluation.outcome.value,
                decision_semantics_version=evaluation.decision_semantics_version,
                rule_id=evaluation.rule_id.value,
                reason=" ".join(evaluation.reasons),
                action=None,
                decided_at=self._clock(),
                human_review_required=evaluation.outcome.value == "review",
                details={
                    "reasons": list(evaluation.reasons),
                    "missing_requirements": list(evaluation.missing_requirements),
                    "metrics": evaluation.metrics,
                    "evidence_ids": list(evidence_ids),
                    "evidence_bundle_content_hash": snapshot.content_hash,
                    "policy_content_hash": policy_hash,
                    "plan_id": snapshot.plan_id,
                    "execution_id": snapshot.execution_id,
                    "candidate_version_id": candidate_version_id,
                    "baseline_version_id": baseline_version_id,
                    "release_critical_metrics": list(release_critical_metrics),
                    "ungated_metrics": sorted(pinned_rules.ungated_metrics),
                    "evidence_validation_status": (
                        validation_report.evidence_validation_status
                        if validation_report
                        else "unknown"
                    ),
                    "evidence_completeness_status": (
                        validation_report.completeness_status
                        if validation_report
                        else "unknown"
                    ),
                    "validated_evidence_report": (
                        validation_report.model_dump(mode="json")
                        if validation_report
                        else None
                    ),
                    "evidence_source_validation_findings": source_findings,
                    "component_evidence_manifest_hash": manifest_hash,
                    "metric_thresholds": dict(pinned_rules.metric_thresholds),
                    "metric_measurements": [
                        measurement.model_dump(mode="json")
                        for measurement in metric_measurements
                    ],
                    "comparison_regressions": [
                        regression.model_dump(mode="json")
                        for regression in comparison_regressions
                    ],
                    "block_on_statistical_regression": (
                        pinned_rules.block_on_statistical_regression
                    ),
                    "reliability_evidence_hash": reliability_report.content_hash,
                    "reliability_evidence": reliability_report.model_dump(
                        mode="json"
                    ),
                    **(
                        statistical_gate_decision_details(statistical_gate_report)
                        if statistical_gate_report is not None
                        else {}
                    ),
                    UNVALIDATED_JUDGE_DETAILS_KEY: unvalidated_judge_metrics(
                        session, execution.evaluation_run_ids or ()
                    ),
                    **(
                        {
                            CASE_OUTCOME_DETAILS_KEY: (
                                verified_case_outcomes.decision_details()
                            )
                        }
                        if verified_case_outcomes is not None
                        else {}
                    ),
                    **(
                        run_evidence_details(run_evidence)
                        if run_evidence is not None
                        else {}
                    ),
                    "decision_semantics_version": evaluation.decision_semantics_version,
                    "rule_category": evaluation.category.value,
                    "findings": [finding.trace_dict() for finding in evaluation.findings],
                    "findings_serialized": serialize_findings(evaluation.findings),
                },
            )

            try:
                decisions.create(row)
            except IntegrityError:
                # The unique decision identity decides the race, not the
                # preceding find. A concurrent request may have inserted the
                # same decision; return that row rather than minting a second.
                session.rollback()
                concurrent = decisions.find_for_bundle(
                    bundle_id, policy_version.policy_version_id
                )

                if concurrent is None:
                    raise ReleasePersistenceError(
                        f"Could not persist the decision for bundle "
                        f"'{bundle_id}': a concurrent decision conflicted and "
                        "could not be read back."
                    )

                if (
                    concurrent.outcome != evaluation.outcome.value
                    or (concurrent.rule_id or None) != evaluation.rule_id.value
                    or getattr(concurrent, "decision_semantics_version", None) != evaluation.decision_semantics_version
                ):
                    raise ReleasePersistenceError(
                        f"Evidence for bundle '{bundle_id}' no longer supports "
                        f"the recorded decision '{concurrent.outcome}'; refusing "
                        "to reuse a stale decision. Run a new execution."
                    )

                return DecisionRecord(
                    decision_id=concurrent.policy_decision_id,
                    plan_id=snapshot.plan_id,
                    evidence_bundle_id=bundle_id,
                    policy_name=pinned_rules.policy_name,
                    policy_version=pinned_rules.policy_version,
                    policy_content_hash=policy_hash,
                    outcome=concurrent.outcome,
                    rule_id=concurrent.rule_id or evaluation.rule_id.value,
                    decision_semantics_version=getattr(concurrent, "decision_semantics_version", None) or "1.0.0",
                    reasons=evaluation.reasons,
                    evidence_ids=evidence_ids,
                    decided_at=_as_utc(concurrent.decided_at),
                )
            except Exception as exc:
                raise ReleasePersistenceError(
                    f"Could not persist the decision for bundle '{bundle_id}': {exc}"
                ) from exc

            record_policy_decision(evaluation.outcome.value)
            log_event(
                logging.getLogger(__name__),
                logging.INFO,
                "policy decision recorded",
                decision=evaluation.outcome.value,
                execution_id=snapshot.execution_id,
                component="release",
            )

            # Queued in the same transaction as the decision: either the
            # decision is stored *and* its publication is queued, or neither is.
            # The event id is derived from the decision id, so re-recording the
            # same decision cannot queue a second publication.
            event_id, payload = release_decision_event(
                decision_id=decision_id,
                execution_id=snapshot.execution_id,
                plan_id=snapshot.plan_id,
                evidence_bundle_id=bundle_id,
                outcome=evaluation.outcome.value,
                rule_id=evaluation.rule_id,
                reasons=tuple(evaluation.reasons),
                missing_requirements=tuple(evaluation.missing_requirements),
                policy_name=pinned_rules.policy_name,
                policy_version=pinned_rules.policy_version,
                policy_content_hash=policy_hash,
                candidate_version_id=candidate_version_id,
                baseline_version_id=baseline_version_id,
                evidence_ids=tuple(evidence_ids),
                decided_at=_as_utc(row.decided_at),
                decision_semantics_version=evaluation.decision_semantics_version,
                rule_category=evaluation.category.value,
            )

            try:
                OutboxEventRepository(session).enqueue(
                    event_id=event_id,
                    aggregate_type="policy_decision",
                    aggregate_id=decision_id,
                    topic=decision_event_topic(),
                    message_key=snapshot.execution_id,
                    payload=payload,
                )
            except Exception as exc:
                raise ReleasePersistenceError(
                    "Could not queue the decision event for bundle "
                    f"'{bundle_id}': {exc}"
                ) from exc

            return DecisionRecord(
                decision_id=decision_id,
                plan_id=snapshot.plan_id,
                evidence_bundle_id=bundle_id,
                policy_name=pinned_rules.policy_name,
                policy_version=pinned_rules.policy_version,
                policy_content_hash=policy_hash,
                outcome=evaluation.outcome.value,
                rule_id=evaluation.rule_id,
                decision_semantics_version=evaluation.decision_semantics_version,
                reasons=evaluation.reasons,
                evidence_ids=evidence_ids,
                decided_at=row.decided_at,
            )

    def _manifest_for_execution(self, execution_id: str) -> dict[str, Any] | None:
        """Re-derive the component evidence manifest from persisted state."""
        with self._session_factory() as session:
            matrix_row = PersistedEvaluationMatrixRepository(
                session
            ).get_for_execution(execution_id)

            if matrix_row is None:
                return None

            matrix = _matrix_from_row(matrix_row)
            observations = {
                row.component_id: row
                for row in EvaluationComponentStateRepository(
                    session
                ).get_for_matrix(matrix.matrix_id)
            }

        return build_component_evidence_manifest(
            matrix=matrix, observations=observations
        )

    def _require_manifest_unchanged(self, snapshot: EvidenceSnapshot) -> str:
        """Refuse when the completed evidence set changed after the bundle."""
        recorded = (snapshot.context or {}).get("component_evidence_manifest")

        if not isinstance(recorded, dict):
            raise CompletionBarrierError(
                ("manifest.present",), execution_id=snapshot.execution_id
            )

        current = self._manifest_for_execution(snapshot.execution_id)

        if current is None:
            raise CompletionBarrierError(
                ("matrix.present",), execution_id=snapshot.execution_id
            )

        if current.get("content_hash") != recorded.get("content_hash"):
            raise CompletionBarrierError(
                ("manifest.content",), execution_id=snapshot.execution_id
            )

        return str(current["content_hash"])

    @staticmethod
    def _metrics_for_version(
        session: Session,
        *,
        execution_id: str,
        version_id: str,
    ) -> tuple[int, int, int]:
        execution = PersistedPlanExecutionRepository(session).get_required(
            execution_id
        )
        runs = EvaluationRunRepository(session)

        total = passed = failed = 0

        for evaluation_run_id in execution.evaluation_run_ids or ():
            run = runs.get(evaluation_run_id)

            if run is None or run.agent_version_id != version_id:
                continue

            total += int(run.total_cases or 0)
            passed += int(run.passed_cases or 0)
            failed += int(run.failed_cases or 0)

        return total, passed, failed
 

    @staticmethod
    def _statistical_regressions(
        session: Session,
        *,
        execution_id: str,
    ) -> tuple[MetricRegression, ...]:
        """Regressions recorded by comparisons persisted for this execution.

        Delegates to :mod:`ai_eval_platform.release.comparison_evidence` so the
        API and the policy read the same evidence through the same decoder: an
        operator cannot be shown a regression the gate ignored, or vice versa.
        """
        return statistical_regressions(session, execution_id=execution_id)

    @staticmethod
    def _metric_measurements_for_version(
        session: Session,
        *,
        execution_id: str,
        version_id: str,
    ) -> tuple[MetricMeasurement, ...]:
        """Per-metric mean over the candidate's *successful* measurements only.

        A metric's rows and its measurements are counted separately because they
        are different facts: ``unavailable`` and ``error`` rows are evidence
        that nothing was established, and a malformed payload is read as
        "not measured" by ``measurement_status`` rather than being trusted. A
        mean is therefore taken over successes alone, and a metric with no
        successes is reported with ``mean_score=None`` — which the policy engine
        treats as an unenforceable threshold, never as a pass.
        """
        execution = PersistedPlanExecutionRepository(session).get_required(
            execution_id
        )
        runs = EvaluationRunRepository(session)
        results = EvaluationResultRepository(session)

        total_rows: dict[str, int] = {}
        successful_rows: dict[str, int] = {}
        out_of_range_rows: dict[str, int] = {}
        failure_kinds: dict[str, dict[str, int]] = {}
        scores: dict[str, list[float]] = {}

        for evaluation_run_id in execution.evaluation_run_ids or ():
            run = runs.get(evaluation_run_id)

            if run is None or run.agent_version_id != version_id:
                continue

            for row in results.list_for_run(run.evaluation_run_id):
                metric_name = row.metric_name

                if not metric_name:
                    continue

                total_rows[metric_name] = total_rows.get(metric_name, 0) + 1

                if measurement_status(row.metrics) is not EvaluationStatus.SUCCESS:
                    kinds = failure_kinds.setdefault(metric_name, {})
                    kind = _failure_kind_key(row.metrics)
                    kinds[kind] = kinds.get(kind, 0) + 1
                    continue

                if _measurement_is_out_of_range(row, metric_name):
                    out_of_range_rows[metric_name] = (
                        out_of_range_rows.get(metric_name, 0) + 1
                    )
                    continue

                if not _measurement_is_usable(row, metric_name):
                    continue

                successful_rows[metric_name] = (
                    successful_rows.get(metric_name, 0) + 1
                )

                value = _metric_value(row, metric_name)

                if value is None:
                    continue

                scores.setdefault(metric_name, []).append(value)

        measurements: list[MetricMeasurement] = []

        for metric_name in sorted(total_rows):
            observed = scores.get(metric_name, [])

            measurements.append(
                MetricMeasurement(
                    metric_name=metric_name,
                    measured_rows=len(observed),
                    total_rows=total_rows[metric_name],
                    successful_rows=successful_rows.get(metric_name, 0),
                    mean_score=(sum(observed) / len(observed)) if observed else None,
                    out_of_range_rows=out_of_range_rows.get(metric_name, 0),
                    failure_kind_counts=failure_kinds.get(metric_name, {}),
                )
            )

        return tuple(measurements)

    def _dataset_case_coverage(
        self,
        session: Session,
        *,
        execution_id: str,
        version_id: str,
    ) -> tuple[DatasetCaseCoverage, ...]:
        """Compare each dataset version's declared population with the run.

        ``DatasetVersion.case_count`` is the declaration; the actual case rows
        are the selected population. A version that declares ten cases but has
        one row is not fully covered, and a missing/zero declaration is
        reported as unknown rather than assumed complete.
        """
        execution = PersistedPlanExecutionRepository(session).get_required(
            execution_id
        )
        runs = EvaluationRunRepository(session)
        results = EvaluationResultRepository(session)
        cases = EvaluationCaseRepository(session)

        selected: dict[str, set[str]] = {}
        executed: dict[str, set[str]] = {}
        attempted: dict[str, dict[str, set[str]]] = {}
        measured: dict[str, dict[str, set[str]]] = {}
        declared: dict[str, int | None] = {}
        duplicate_ids: dict[str, set[str]] = {}
        row_counts: dict[tuple[str, str, str], int] = {}

        for evaluation_run_id in execution.evaluation_run_ids or ():
            run = runs.get(evaluation_run_id)

            if run is None or run.agent_version_id != version_id:
                continue

            dataset_version_id = run.dataset_version_id or "<unknown>"
            selected.setdefault(dataset_version_id, set())
            executed.setdefault(dataset_version_id, set())
            attempted.setdefault(dataset_version_id, {})
            measured.setdefault(dataset_version_id, {})
            duplicate_ids.setdefault(dataset_version_id, set())

            if run.dataset_version_id is None:
                declared.setdefault(dataset_version_id, None)
            else:
                dataset_version = session.get(
                    DatasetVersion, run.dataset_version_id
                )
                verify_finalized(session, run.dataset_version_id)
                declared.setdefault(
                    dataset_version_id,
                    (
                        int(dataset_version.case_count)
                        if dataset_version is not None
                        and int(dataset_version.case_count or 0) > 0
                        else None
                    ),
                )
                for case in cases.list_for_dataset(run.dataset_version_id):
                    selected[dataset_version_id].add(str(case.case_id))

            for row in results.list_for_run(run.evaluation_run_id):
                if row.case_id is None or not row.metric_name:
                    continue

                case_id = str(row.case_id)
                executed[dataset_version_id].add(case_id)
                attempted[dataset_version_id].setdefault(case_id, set()).add(
                    row.metric_name
                )

                key = (dataset_version_id, case_id, row.metric_name)
                row_counts[key] = row_counts.get(key, 0) + 1
                if row_counts[key] > 1:
                    duplicate_ids[dataset_version_id].add(case_id)

                if _measurement_is_usable(row, row.metric_name):
                    measured[dataset_version_id].setdefault(case_id, set()).add(
                        row.metric_name
                    )

        entries: list[DatasetCaseCoverage] = []

        for dataset_version_id in sorted(selected):
            expected_metrics = attempted[dataset_version_id]
            measured_case_ids = {
                case_id
                for case_id, metrics in expected_metrics.items()
                if metrics
                and metrics.issubset(
                    measured[dataset_version_id].get(case_id, set())
                )
            }
            selected_case_ids = selected[dataset_version_id]

            entries.append(
                DatasetCaseCoverage(
                    dataset_version_id=dataset_version_id,
                    declared_cases=declared.get(dataset_version_id),
                    selected_cases=len(selected_case_ids),
                    executed_cases=len(executed[dataset_version_id]),
                    measured_cases=len(measured_case_ids),
                    missing_case_ids=tuple(
                        sorted(selected_case_ids - measured_case_ids)
                    ),
                    duplicate_case_ids=tuple(
                        sorted(duplicate_ids[dataset_version_id])
                    ),
                )
            )

        return tuple(entries)

    def _case_measurement_coverage(
        self,
        session: Session,
        *,
        execution_id: str,
        version_id: str,
    ) -> CaseMeasurementCoverage | None:
        """Per-case evidence coverage from persisted result rows.

        The expected cases come from the dataset version each evaluation run
        belongs to, so a case with no result rows at all is visible instead of
        being omitted from a count derived from the rows themselves. A case
        counts as measured only when every metric that run attempted has a
        ``success`` result row for that case; a successful row that resolves to
        a count rather than a score is still a measurement.

        Returns ``None`` when no run has a dataset-backed case, because the
        expected denominator is then genuinely unknown.
        """
        execution = PersistedPlanExecutionRepository(session).get_required(
            execution_id
        )
        runs = EvaluationRunRepository(session)
        results = EvaluationResultRepository(session)
        cases = EvaluationCaseRepository(session)

        expected_metrics: dict[str, set[str]] = {}
        measured_metrics: dict[str, set[str]] = {}
        saw_dataset = False

        for evaluation_run_id in execution.evaluation_run_ids or ():
            run = runs.get(evaluation_run_id)

            if run is None or run.agent_version_id != version_id:
                continue

            result_rows = results.list_for_run(run.evaluation_run_id)
            attempted = {
                row.metric_name for row in result_rows if row.metric_name
            }

            if run.dataset_version_id is not None:
                verify_finalized(session, run.dataset_version_id)

            dataset_cases = (
                cases.list_for_dataset(run.dataset_version_id)
                if run.dataset_version_id is not None
                else ()
            )

            if dataset_cases:
                saw_dataset = True
                for case in dataset_cases:
                    expected_metrics.setdefault(case.case_id, set()).update(
                        attempted
                    )

            for row in result_rows:
                if row.case_id is None or not row.metric_name:
                    continue
                if not _measurement_is_usable(row, row.metric_name):
                    continue
                measured_metrics.setdefault(row.case_id, set()).add(
                    row.metric_name
                )

        if not saw_dataset or not expected_metrics:
            return None

        measured_cases = {
            case_id
            for case_id, required in expected_metrics.items()
            if required
            and required.issubset(measured_metrics.get(case_id, set()))
        }

        return CaseMeasurementCoverage(
            expected_cases=len(expected_metrics),
            measured_cases=len(measured_cases),
            missing_case_ids=tuple(
                sorted(set(expected_metrics) - measured_cases)
            ),
        )

    def run(
        self,
        plan: EvaluationPlan,
        *,
        idempotency_key: str | None = None,
    ) -> ReleaseResult:
        plan_row = self.persist_plan(plan)
        execution = self.execute_plan(
            plan_row.plan_id,
            idempotency_key=idempotency_key,
        )
        # Fails before creating a bundle that could never support a decision.
        return self._release_result_for(execution.execution_id)

    # -- Read helpers (used by tests and future read endpoints) ---------

    def get_decision(self, decision_id: str) -> PolicyDecision:
        with self._session_factory() as session:
            row = PolicyDecisionRepository(session).get(decision_id)

            if row is None:
                raise EntityNotFoundError(
                    f"Policy decision '{decision_id}' does not exist."
                )

            return row


def _matrix_from_row(row: Any) -> ExpectedEvaluationMatrix:
    """Rehydrate and verify a persisted expectation set."""
    matrix = ExpectedEvaluationMatrix(
        matrix_id=row.matrix_id,
        plan_id=row.plan_id,
        execution_id=row.execution_id,
        candidate_version_id=row.candidate_version_id,
        baseline_version_id=row.baseline_version_id,
        policy_version=row.policy_version,
        policy_content_hash=row.policy_content_hash,
        components=tuple(
            ExpectedComponent.model_validate(item)
            for item in (row.components or ())
        ),
        created_at=_as_utc(row.created_at),
        content_hash=row.content_hash,
    )
    matrix.verify()
    return matrix


def _component_evidence_digest(
    *,
    result_ref: str | None,
    output_signal_ids: Sequence[str],
    evidence_references: Sequence[str],
) -> str:
    """Digest of what one non-evaluation component reported producing.

    Deterministic and independent of timestamps, so a retry that produced the
    same output hashes identically while a different output is distinguishable.
    """
    payload = {
        "result_ref": result_ref,
        "output_signal_ids": list(output_signal_ids),
        "evidence_references": list(evidence_references),
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _run_evidence_hash(result_rows: Any) -> str:
    """Digest over the canonical digests of one run's persisted results."""
    digests = sorted(evaluation_result_digest(row) for row in result_rows)
    canonical = json.dumps(digests, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _as_utc(value: datetime) -> datetime:
   
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _pass_rate(metrics: tuple[int, int, int]) -> float | None:
    total, passed, _failed = metrics
    if total <= 0:
        return None
    return passed / total


def _measurement_is_usable(row: Any, metric_name: str) -> bool:
    """Whether a success row actually establishes something for its metric.

    A score metric needs a finite comparable score. ``status == success`` with
    ``score = NaN`` is not a measurement; counting it would let an invalid row
    satisfy the declared-metric and coverage rules while contributing nothing
    to any mean. A count in ``value`` is not a substitute for the ratio.
    Non-score metrics (latency, tool usage) establish a count or duration and
    are accepted on their success status.
    """
    if measurement_status(row.metrics) is not EvaluationStatus.SUCCESS:
        return False

    if _measurement_is_out_of_range(row, metric_name):
        return False

    semantics = semantics_for(metric_name)

    if semantics is not None and semantics.is_score:
        score = getattr(row, "score", None)

        return (
            isinstance(score, (int, float))
            and not isinstance(score, bool)
            and isfinite(float(score))
        )

    if semantics is None:
        return _metric_value(row, metric_name) is not None

    return True


def _measurement_is_out_of_range(row: Any, metric_name: str) -> bool:
    if measurement_status(row.metrics) is not EvaluationStatus.SUCCESS:
        return False

    return value_outside_declared_bounds(metric_name, _metric_value(row, metric_name))


_FAILURE_KIND_VALUES = frozenset(kind.value for kind in MeasurementFailureKind)


def _failure_kind_key(metrics: Any) -> str:
    kind = metrics.get("failure_kind") if isinstance(metrics, dict) else None

    if kind is None:
        return "missing"

    if isinstance(kind, str) and kind in _FAILURE_KIND_VALUES:
        return kind

    return "unknown"


def _metric_value(row: Any, metric_name: str | None = None) -> float | None:
    """The number a threshold should compare, or ``None`` if the row has none.

    Which persisted field is comparable is declared per metric by
    ``evaluation.metric_semantics``, not guessed here:

    * a **score** metric reads the ``score`` column only. Falling back to
      ``metrics["value"]`` would silently average a *count* — ``citation``
      stores its citation count there, ``tool_usage`` its distinct-tool count —
      into a ratio and make the gate meaningless;
    * ``latency`` reads ``metrics["value"]`` (milliseconds);
    * an unregistered metric keeps the historical value-then-score order, so a
      hand-written row is still readable rather than silently dropped.

    ``metrics`` is the JSON column written by ``result_mapper._metrics_payload``.
    Booleans are rejected explicitly: ``isinstance(True, int)`` is true in
    Python, and counting a flag as a 1.0 score would inflate a mean.
    """
    payload = row.metrics
    name = metric_name or getattr(row, "metric_name", None) or ""
    semantics = semantics_for(name)

    if semantics is not None and semantics.is_score:
        candidates: tuple[Any, ...] = (getattr(row, "score", None),)
    else:
        candidates = (
            payload.get("value") if isinstance(payload, dict) else None,
            getattr(row, "score", None),
        )

    for candidate in candidates:
        if isinstance(candidate, bool) or not isinstance(candidate, (int, float)):
            continue

        value = float(candidate)

        if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
            continue

        return value

    return None



__all__ = [
    "PersistedEvaluationPlan",
    "PersistedEvidenceBundle",
    "PersistedPlanExecution",
    "PlanExecutor",
    "ReleaseEvaluationService",
    "ResumablePlanExecutor",
]
