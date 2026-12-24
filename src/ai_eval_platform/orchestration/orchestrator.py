"""Signal-driven orchestration over the existing release-evaluation path.

The orchestrator does not replace ``ReleaseEvaluationService``; it supplies that
service's ``PlanExecutor`` so the stages run *inside* one declared execution:

1. the service pins the policy version and persists the Expected Evaluation
   Matrix (evaluation components **plus** the detector/analysis/RCA components
   derived from the plan);
2. the inner executor runs the evaluation itself;
3. Stage A runs every configured detector and persists its signals durably;
4. Stage B runs the analysis/gate/RCA components in the matrix's declared
   dependency order, each one reading upstream evidence **from the database**;
5. every stage records its own component state, so the Completion Barrier can
   decide from persisted facts;
6. only then can ``snapshot_evidence`` and ``decide`` be reached.

An interrupted execution can be continued with ``resume``: the persisted
matrix is reused, components that already reached an accepted terminal success
are replayed from their persisted state, and only unfinished or failed work is
attempted again. Evaluation runs recorded before the interruption are reused,
so resuming never evaluates the same plan twice by accident.

Ordering is taken from the matrix, not from the order stages were registered,
so a matrix that declared RCA before the detectors would not execute that way.
Execution is deliberately sequential: the dependency graph already allows
independent components to run concurrently, but this repository has no
scheduler (no worker pool, no distributed lock), so inventing one here would
claim a guarantee that is not tested. Sequential order is deterministic and is
asserted by the ordering tests.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.planning.domain import EvaluationPlan
from ai_eval_platform.policy.engine import DEFAULT_RULES, PolicyRules
from ai_eval_platform.release.domain import (
    ReconciliationReport,
    ReleaseExecutionError,
    ReleaseResult,
)
from ai_eval_platform.release.matrix import (
    SUCCESS_STATUSES,
    ComponentKind,
    ComponentStatus,
    ExpectedComponent,
    ExpectedEvaluationMatrix,
)
from ai_eval_platform.release.service import (
    DEFAULT_LEASE_TTL,
    PlanExecutor,
    ReleaseEvaluationService,
)
from ai_eval_platform.storage.models import utc_now
from ai_eval_platform.storage.repositories import (
    EvaluationComponentStateRepository,
    PersistedEvaluationMatrixRepository,
)

from .requirements import OrchestrationRequirements
from .stages import (
    ComponentOutcome,
    DetectorBinding,
    Stage,
    StageContext,
    stages_for,
)


class OrchestrationError(ReleaseExecutionError):
    """The orchestration wiring cannot satisfy the declared matrix."""


def _matrix_for(session: Session, execution_id: str) -> ExpectedEvaluationMatrix:
    from ai_eval_platform.release.service import _matrix_from_row

    row = PersistedEvaluationMatrixRepository(session).get_for_execution(
        execution_id
    )
    if row is None:
        raise OrchestrationError(
            f"No expected-evaluation matrix exists for execution "
            f"'{execution_id}'; orchestration cannot begin."
        )
    return _matrix_from_row(row)


def _execution_order(
    components: Sequence[ExpectedComponent],
) -> tuple[str, ...]:
    """Topological order over ``dependency_keys``.

    The matrix already rejected cycles at construction; this is the scheduling
    order it implies. Ties are broken by component id so the order is stable
    across runs.
    """
    by_id = {component.component_id: component for component in components}
    ordered: list[str] = []
    ready = sorted(
        component_id
        for component_id, component in by_id.items()
        if not component.dependency_keys
    )

    remaining = {
        component_id: set(component.dependency_keys)
        for component_id, component in by_id.items()
    }

    while ready:
        current = ready.pop(0)
        ordered.append(current)
        remaining.pop(current, None)

        for component_id in sorted(remaining):
            dependencies = remaining[component_id]
            dependencies.discard(current)
            if not dependencies and component_id not in ordered:
                if component_id not in ready:
                    ready.append(component_id)
        ready.sort()

    if len(ordered) != len(by_id):
        unresolved = sorted(set(by_id) - set(ordered))
        raise OrchestrationError(
            "The expected matrix contains unresolvable dependencies: "
            + ", ".join(unresolved)
        )

    return tuple(ordered)


def _satisfied_evaluation_components(
    session: Session,
    *,
    matrix: ExpectedEvaluationMatrix,
    run_ids: Sequence[str],
) -> frozenset[str]:
    """Which evaluation components are backed by a completed persisted run."""
    from ai_eval_platform.storage.repositories import EvaluationRunRepository

    runs = EvaluationRunRepository(session)
    completed: set[tuple[str, str]] = set()

    for run_id in run_ids:
        run = runs.get(str(run_id))
        if run is not None and run.status == "completed":
            completed.add((run.agent_version_id, run.dataset_version_id))

    return frozenset(
        component.component_id
        for component in matrix.components
        if component.kind is ComponentKind.EVALUATION
        and (component.agent_version_id, component.dataset_version_id)
        in completed
    )


def _change_context(plan: EvaluationPlan) -> dict[str, Any]:
    """The plan's change facts, passed to the Memory Gate unchanged."""
    context: dict[str, Any] = {
        "change_id": plan.metadata.get("change_id", plan.plan_id),
        "agent_id": plan.agent_id,
        "from_agent_version_id": plan.from_agent_version_id,
        "to_agent_version_id": plan.to_agent_version_id,
    }

    for key in (
        "change_kind",
        "kind",
        "description",
        "capability",
        "capabilities",
        "registered_capabilities",
        "affected_components",
        "changes",
    ):
        if key in plan.metadata:
            context[key] = plan.metadata[key]

    return context


class _OrchestrationExecutor:
    """A ``PlanExecutor`` that runs the orchestration stages after evaluation."""

    def __init__(self, inner: PlanExecutor, stages: Sequence[Stage]) -> None:
        self._inner = inner
        self._stages: dict[str, Stage] = {}
        self._recorder: Callable[..., None] | None = None
        self._run_recorder: Callable[..., None] | None = None
        self._lease_renewer: Callable[..., None] | None = None

        for stage in stages:
            if stage.component_id in self._stages:
                raise OrchestrationError(
                    f"Two stages claim component '{stage.component_id}'."
                )
            self._stages[stage.component_id] = stage

    def bind_recorder(self, recorder: Callable[..., None]) -> None:
        self._recorder = recorder

    def bind_run_recorder(self, recorder: Callable[..., None]) -> None:
        self._run_recorder = recorder

    def bind_lease_renewer(self, renewer: Callable[..., None]) -> None:
        self._lease_renewer = renewer

    # -- PlanExecutor ---------------------------------------------------

    def execute(
        self,
        *,
        plan: EvaluationPlan,
        execution_id: str,
        session_factory: Callable[[], Any],
    ) -> list[str]:
        run_ids = list(
            self._inner.execute(
                plan=plan,
                execution_id=execution_id,
                session_factory=session_factory,
            )
        )

        # Persist the evaluation prefix immediately: a crash during Stage B
        # then leaves finished evaluation work a resume can reuse instead of
        # evaluating the same plan a second time.
        self._record_run_ids(execution_id, run_ids)
        self._run_stages(
            plan=plan,
            execution_id=execution_id,
            run_ids=run_ids,
            session_factory=session_factory,
        )

        return run_ids

    def resume(
        self,
        *,
        plan: EvaluationPlan,
        execution_id: str,
        session_factory: Callable[[], Any],
        evaluation_run_ids: Sequence[str] = (),
    ) -> list[str]:
        """Continue an execution without redoing work that already succeeded.

        Called by ``ReleaseEvaluationService.resume_execution``; the matrix is
        read from the database, so a resumed run executes exactly the work the
        first attempt declared.
        """
        run_ids = [str(item) for item in evaluation_run_ids]

        if not run_ids:
            run_ids = list(
                self._inner.execute(
                    plan=plan,
                    execution_id=execution_id,
                    session_factory=session_factory,
                )
            )
            self._record_run_ids(execution_id, run_ids)

        self._run_stages(
            plan=plan,
            execution_id=execution_id,
            run_ids=run_ids,
            session_factory=session_factory,
            resume=True,
        )

        return run_ids

    # -- stage execution -------------------------------------------------

    def _run_stages(
        self,
        *,
        plan: EvaluationPlan,
        execution_id: str,
        run_ids: Sequence[str],
        session_factory: Callable[[], Any],
        resume: bool = False,
    ) -> None:
        with session_factory() as session:
            matrix = _matrix_for(session, execution_id)
            # Evaluation components are recorded by the release service *after*
            # the executor returns, so their dependency status is derived from
            # the runs the inner executor just persisted.
            satisfied_evaluation = _satisfied_evaluation_components(
                session, matrix=matrix, run_ids=run_ids
            )
            persisted_states = (
                {
                    row.component_id: row
                    for row in EvaluationComponentStateRepository(
                        session
                    ).get_for_matrix(matrix.matrix_id)
                }
                if resume
                else {}
            )

        self._require_stage_coverage(matrix)

        context = StageContext(
            plan=plan,
            execution_id=execution_id,
            evaluation_run_ids=tuple(str(item) for item in run_ids),
            agent_id=plan.agent_id,
            change_context=_change_context(plan),
        )

        by_id = {
            component.component_id: component for component in matrix.components
        }
        outcomes: dict[str, ComponentOutcome] = {}

        for component_id in _execution_order(matrix.components):
            component = by_id[component_id]

            if component.kind is ComponentKind.EVALUATION:
                # Evaluation state is derived by the release service from the
                # persisted runs; it is never asserted by a stage.
                continue

            # Renew before each stage: a stage boundary is the only place this
            # process can prove it is still alive without inventing a
            # background heartbeat thread, and a lapsed lease would let a
            # reconciler treat work that is still in progress as abandoned.
            self._renew_lease(execution_id)

            already_succeeded = persisted_states.get(component_id)

            if (
                resume
                and already_succeeded is not None
                and already_succeeded.status
                in {item.value for item in SUCCESS_STATUSES}
            ):
                # Durable work is reused, not redone: re-running it would
                # duplicate evidence and could disagree with what the barrier
                # already verified. Its persisted output stays available to
                # dependents.
                outcomes[component_id] = self._replay(
                    component_id, already_succeeded
                )
                continue

            stage = self._stages.get(component_id)

            if stage is None:
                if component.required:
                    raise OrchestrationError(
                        f"Component '{component_id}' is required by the matrix "
                        "but no stage implements it."
                    )
                outcome = ComponentOutcome(
                    component_id=component_id,
                    status=ComponentStatus.SKIPPED,
                    error_category="NoOrchestrationStage",
                    summary=(
                        f"Optional component '{component_id}' was declared but "
                        "no stage is wired for it."
                    ),
                )
            else:
                blocked_by = self._blocked_dependency(
                    component,
                    by_id,
                    outcomes,
                    satisfied=satisfied_evaluation,
                )
                if blocked_by is not None:
                    outcome = ComponentOutcome(
                        component_id=component_id,
                        status=ComponentStatus.BLOCKED,
                        error_category="DependencyNotSatisfied",
                        summary=(
                            f"Component '{component_id}' could not run because "
                            f"required dependency '{blocked_by}' did not "
                            "succeed."
                        ),
                    )
                else:
                    outcome = stage.run(context, outcomes)

            outcomes[component_id] = outcome
            self._record(execution_id, component, outcome, retry=resume)

    def _renew_lease(self, execution_id: str) -> None:
        if self._lease_renewer is None:
            return

        self._lease_renewer(execution_id=execution_id)

    def _record_run_ids(
        self, execution_id: str, run_ids: Sequence[str]
    ) -> None:
        if not run_ids or self._run_recorder is None:
            return

        self._run_recorder(
            execution_id=execution_id,
            run_ids=tuple(str(item) for item in run_ids),
        )

    def _replay(self, component_id: str, row: Any) -> ComponentOutcome:
        """Rebuild a stage outcome from its persisted component state."""
        attributes: dict[str, Any] = {}
        stage = self._stages.get(component_id)
        describe = getattr(stage, "replay_attributes", None)

        if callable(describe):
            # A stage may contribute facts it still holds in memory (the CI
            # result is supplied by the caller, not persisted anywhere); it
            # cannot invent attributes it no longer has.
            attributes = dict(describe())

        return ComponentOutcome(
            component_id=component_id,
            status=ComponentStatus(row.status),
            result_ref=row.result_ref,
            output_signal_ids=tuple(
                str(item) for item in (row.output_signal_ids or ())
            ),
            evidence_references=tuple(
                str(item) for item in (row.evidence_references or ())
            ),
            error_category=row.error_category,
            summary=row.error_message,
            attributes=attributes,
        )


    # -- internals ------------------------------------------------------

    def _require_stage_coverage(
        self, matrix: ExpectedEvaluationMatrix
    ) -> None:
        missing = sorted(
            component.component_id
            for component in matrix.components
            if component.required
            and component.kind is not ComponentKind.EVALUATION
            and component.component_id not in self._stages
        )

        if missing:
            raise OrchestrationError(
                "The matrix requires components that no stage implements: "
                + ", ".join(missing)
            )

    @staticmethod
    def _blocked_dependency(
        component: ExpectedComponent,
        by_id: Mapping[str, ExpectedComponent],
        outcomes: Mapping[str, ComponentOutcome],
        *,
        satisfied: frozenset[str] = frozenset(),
    ) -> str | None:
        for dependency in component.dependency_keys:
            declared = by_id.get(dependency)

            # Only a *required* dependency can block: a failed optional
            # component is recorded but must not stop the run.
            if declared is None or not declared.required:
                continue

            if dependency in satisfied:
                continue

            observed = outcomes.get(dependency)

            if observed is None or observed.status not in {
                ComponentStatus.SUCCEEDED,
                ComponentStatus.SUCCEEDED_NO_FINDINGS,
            }:
                return dependency

        return None

    def _record(
        self,
        execution_id: str,
        component: ExpectedComponent,
        outcome: ComponentOutcome,
        *,
        retry: bool = False,
    ) -> None:
        if self._recorder is None:
            raise OrchestrationError(
                "No component recorder is bound; orchestration cannot persist "
                "component outcomes."
            )

        self._recorder(
            execution_id=execution_id,
            component_id=component.component_id,
            status=outcome.status.value,
            result_ref=outcome.result_ref,
            error_message=outcome.summary,
            error_category=outcome.error_category,
            output_signal_ids=outcome.output_signal_ids,
            evidence_references=outcome.evidence_references,
            input_fingerprint=component.input_fingerprint,
            retry=retry,
        )


@dataclasses.dataclass(frozen=True)
class OrchestrationResult:
    """The release result plus what each component reported."""

    release: ReleaseResult
    execution_id: str
    components: tuple[tuple[str, str], ...]


class SignalDrivenOrchestrator:
    """Wires detectors and downstream stages into one release execution."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        executor: PlanExecutor,
        requirements: OrchestrationRequirements,
        detectors: Sequence[DetectorBinding] = (),
        stages: Sequence[Stage] | None = None,
        ci_result: Mapping[str, Any] | None = None,
        trigger_type: str = "manual",
        rules: PolicyRules = DEFAULT_RULES,
        system_id: str = "ai-eval-platform",
        clock: Callable[[], datetime] | None = None,
        lease_owner: str | None = None,
        lease_ttl: timedelta = DEFAULT_LEASE_TTL,
    ) -> None:
        # Requirements and wiring must agree before anything runs: a detector
        # that is expected but not wired would otherwise only fail at the
        # barrier, after the evaluation had already been spent.
        declared = {binding.component_id for binding in detectors}
        expected = {
            f"detector:{name}" for name in requirements.detector_names
        }

        if declared != expected:
            raise OrchestrationError(
                "Detector wiring does not match the declared requirements; "
                f"expected {sorted(expected)}, wired {sorted(declared)}."
            )

        if requirements.require_ci and ci_result is None:
            raise OrchestrationError(
                "CI is required by the requirements but no CI result was "
                "supplied; refusing to orchestrate a run that cannot satisfy "
                "its own matrix."
            )

        self.requirements = requirements
        self._session_factory = session_factory

        self._stages = (
            tuple(stages)
            if stages is not None
            else stages_for(
                session_factory=session_factory,
                detectors=detectors,
                ci_result=ci_result,
                ci_required=requirements.require_ci,
                include_relationship=requirements.require_relationship_analysis,
                include_statistical=requirements.require_statistical_analysis,
                include_memory_gate=requirements.require_memory_gate,
                include_rca=requirements.require_rca,
                trigger_type=trigger_type,
            )
        )

        self._executor = _OrchestrationExecutor(executor, self._stages)

        self._service = ReleaseEvaluationService(
            session_factory=session_factory,
            executor=self._executor,
            rules=rules,
            system_id=system_id,
            clock=clock or utc_now,
            extra_required_components=requirements.as_callable(),
            lease_owner=lease_owner,
            lease_ttl=lease_ttl,
        )

        self._executor.bind_recorder(self._service.record_component_result)
        self._executor.bind_run_recorder(
            self._service.record_evaluation_run_ids
        )
        self._executor.bind_lease_renewer(self._service.renew_lease)

    @property
    def service(self) -> ReleaseEvaluationService:
        return self._service

    @property
    def stages(self) -> tuple[Stage, ...]:
        return self._stages

    def run(
        self,
        plan: EvaluationPlan,
        *,
        idempotency_key: str | None = None,
    ) -> OrchestrationResult:
        release = self._service.run(plan, idempotency_key=idempotency_key)
        return self._result_for(release)

    def resume(self, execution_id: str) -> OrchestrationResult:
        """Continue an interrupted execution through the same barrier and policy.

        Delegates to ``ReleaseEvaluationService.resume_execution``: the reused
        matrix, the reused component outcomes and the reused evaluation runs
        are all decided by persisted facts, not by this wrapper.
        """
        release = self._service.resume_execution(execution_id)
        return self._result_for(release)

    def reconcile(self, *, limit: int = 25) -> ReconciliationReport:
        """Continue every abandoned execution, reporting what was left behind.

        Delegates to ``ReleaseEvaluationService.reconcile``: each candidate is
        resumed through the same executor, barrier and policy as a first run, so
        a sweep cannot produce a decision a normal run would refuse. Nothing is
        scheduled here — this repository has no scheduler, so the caller owns
        the cadence.
        """
        return self._service.reconcile(limit=limit)

    def _result_for(self, release: ReleaseResult) -> OrchestrationResult:
        with self._session_factory() as session:
            matrix = _matrix_for(session, release.execution_id)

        return OrchestrationResult(
            release=release,
            execution_id=release.execution_id,
            components=tuple(
                (component.component_id, component.kind.value)
                for component in matrix.components
            ),
        )

    def component_states(self, execution_id: str) -> dict[str, str]:
        """Observed status per component, read from persisted state."""
        from ai_eval_platform.storage.repositories import (
            EvaluationComponentStateRepository,
        )

        with self._session_factory() as session:
            matrix = _matrix_for(session, execution_id)
            rows = EvaluationComponentStateRepository(session).get_for_matrix(
                matrix.matrix_id
            )
            return {row.component_id: row.status for row in rows}


__all__ = [
    "OrchestrationError",
    "OrchestrationResult",
    "SignalDrivenOrchestrator",
]
