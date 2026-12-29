"""Start one evaluation for a registered version, and read its progress.

Why this module exists
----------------------
The HTTP contract answers ``202`` with an execution id *before* the evaluation
runs, while ``ReleaseEvaluationService.execute_plan`` creates the execution row
and runs the executor in the same call. ``release/`` must not be modified, so
this module performs the two preparations that method performs (pin the
ruleset, declare the expected matrix), inserts the execution row, and hands the
id to ``ReleaseEvaluationService.resume_execution`` — the service's existing
continuation path. Continuation reuses the persisted matrix, runs the real
``EvaluationPlanExecutor``, passes the completion barrier and produces the
policy decision, so this path adds no new decision logic.

The execution row is created ``pending`` and the HTTP call returns once it is
committed. Nothing in this module runs the evaluation: an
``EvaluationWorker`` claims the row with a lease and calls ``execute`` (the
same ``resume_execution`` continuation), so a process exit after the 202
cannot lose the job.

Planning
--------
Change analysis, the planner and the strategy registry are the same objects the
polling change trigger uses. A version with an earlier version is compared with
that predecessor; a version that is the only one is compared with an empty
baseline snapshot, so its components are reported as added. A plan that is not
``ready`` is refused with its own reason — never executed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.observability.tracing import current_trace_headers
from ai_eval_platform.planning.change_analysis import (
    AgentVersionSnapshot,
    ChangeAnalyzer,
)
from ai_eval_platform.planning.domain import (
    AgentDescriptor,
    DatasetDescriptor,
    EvaluationPlan,
)
from ai_eval_platform.planning.planner import EvaluationPlanner, PlanRequest
from ai_eval_platform.planning.requested_metrics import agent_settings, stored_metrics
from ai_eval_platform.planning.strategies import (
    AgenticRAGStrategy,
    StrategyRegistry,
    UnsupportedAgentTypeError,
    no_strategy_and_no_profile,
)
from ai_eval_platform.policy.engine import (
    DEFAULT_RULES,
    PolicyRules,
    ensure_policy_version,
    rules_content_hash,
)
from ai_eval_platform.evaluation.refusals import RefusalCode, refused
from ai_eval_platform.evaluation.write_handling import write_handling_refusal
from ai_eval_platform.release.domain import ReleaseResult
from ai_eval_platform.release.matrix import ComponentStatus, build_expected_matrix
from ai_eval_platform.release.plan_admission import case_outcome_metric_refusal
from ai_eval_platform.release.service import (
    DEFAULT_LEASE_TTL,
    ReleaseEvaluationService,
)
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.coverage_gaps import (
    STAGE_TRIGGER,
    record_evaluation_refusal,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedEvaluationMatrix,
    PersistedPlanExecution,
    new_id,
    utc_now,
)
from ai_eval_platform.storage.repositories import (
    AgentRepository,
    AgentVersionArtifactRepository,
    AgentVersionRepository,
    EvaluationComponentStateRepository,
    PersistedEvaluationMatrixRepository,
    PersistedEvaluationPlanRepository,
    PersistedPlanExecutionRepository,
)

EMPTY_BASELINE_PREFIX = "empty-baseline-"
TRACEPARENT_MAX_LENGTH = 64

#: Descriptor fields a dataset version declares in its ``metadata`` JSON. The
#: storage tables have no coverage columns, so this JSON object is the only
#: place a deployment can declare coverage — and coverage is never inferred
#: from a name, an id or the presence of cases.
_DATASET_COVERAGE_KEYS = (
    "capabilities_covered",
    "requirement_types_covered",
    "metrics_covered",
)


class TriggerNotReady(RuntimeError):
    """The version cannot start an evaluation, and the reason is reportable."""

    def __init__(self, message: str, code: RefusalCode) -> None:
        super().__init__(message)
        refused(self, code)


class _UnusedExecutor:
    """Fails loudly if anything tries to *start* an execution from here.

    Only ``persist_plan`` is used; a first-pass ``execute`` through this
    instance would mean the two-phase split was bypassed.
    """

    def execute(self, *, plan, execution_id, session_factory):
        raise RuntimeError(
            "ApiTriggerService never starts an execution through execute(); "
            "it creates the row and continues it with resume_execution()."
        )


@dataclass(frozen=True)
class TriggerStart:
    """The ids the API returns as soon as the execution row exists."""

    execution_id: str
    plan_id: str


def _snapshot(row: AgentVersion, artifacts: Mapping[str, str]) -> AgentVersionSnapshot:
    return AgentVersionSnapshot(
        agent_version_id=str(row.agent_version_id),
        agent_id=str(row.agent_id),
        version=str(row.version),
        code_hash=row.code_hash,
        prompt_version=row.prompt_version,
        model_provider=row.model_provider,
        model_name=row.model_name,
        config=agent_settings(row.config),
        declared_changes={},
        artifact_fingerprints=dict(artifacts),
    )


def _request_traceparent() -> str | None:
    value = current_trace_headers().get("traceparent")

    if not isinstance(value, str) or not value or len(value) > TRACEPARENT_MAX_LENGTH:
        return None

    return value


def _empty_baseline(agent_id: str) -> AgentVersionSnapshot:
    """A predecessor with no content at all, so everything is reported added."""
    return AgentVersionSnapshot(
        agent_version_id=f"{EMPTY_BASELINE_PREFIX}{agent_id}",
        agent_id=agent_id,
        version="0.0.0-empty-baseline",
        code_hash=None,
        prompt_version=None,
        model_provider=None,
        model_name=None,
        config={},
        declared_changes={},
        artifact_fingerprints={},
    )


class ApiTriggerService:
    """Build the plan once, then continue its execution in the background."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        invoker: Any,
        datasets: Sequence[DatasetDescriptor] = (),
        evaluators: Sequence[Any] | None = None,
        rules: PolicyRules = DEFAULT_RULES,
        planner: EvaluationPlanner | None = None,
        analyzer: ChangeAnalyzer | None = None,
        lease_owner: str | None = None,
        lease_ttl: timedelta = DEFAULT_LEASE_TTL,
    ) -> None:
        if lease_ttl <= timedelta(0):
            raise ValueError("lease_ttl must be positive")

        self._session_factory = session_factory
        self._invoker = invoker
        self._rules = rules
        self._lease_owner = lease_owner or f"api-trigger:{uuid4().hex[:12]}"
        self._lease_ttl = lease_ttl
        self._datasets = tuple(datasets)
        self._planner = planner or EvaluationPlanner(
            StrategyRegistry([AgenticRAGStrategy()])
        )
        self._analyzer = analyzer or ChangeAnalyzer()
        self._executor = (
            EvaluationPlanExecutor(invoker=invoker, evaluators=tuple(evaluators))
            if evaluators is not None
            else EvaluationPlanExecutor.from_environment(invoker)
        )
        self._plans = ReleaseEvaluationService(
            session_factory=session_factory,
            executor=_UnusedExecutor(),
            rules=rules,
            lease_owner=self._lease_owner,
            lease_ttl=self._lease_ttl,
        )
        self._release = ReleaseEvaluationService(
            session_factory=session_factory,
            executor=self._executor,
            rules=rules,
            lease_owner=self._lease_owner,
            lease_ttl=self._lease_ttl,
        )
        #: Bound recorded on each execution row; the worker reads it per row so
        #: an operator can lower it for new jobs without changing code.
        self._max_attempts = 3

    @property
    def invoker(self) -> Any:
        """The transport this service invokes; composition reads it for wiring."""
        return self._invoker

    @property
    def lease_owner(self) -> str:
        return self._lease_owner

    def renew_lease(self, execution_id: str) -> datetime:
        return self._release.renew_lease(execution_id)

    # -- planning ------------------------------------------------------

    def plan_for(
        self,
        agent_version_id: str,
        *,
        tenant_id: str | None = None,
        unowned: bool = False,
    ) -> EvaluationPlan:
        """Plan one version against its predecessor, or an empty baseline."""
        try:
            return self._plan_for(
                agent_version_id, tenant_id=tenant_id, unowned=unowned
            )
        except TriggerNotReady as error:
            record_evaluation_refusal(
                self._session_factory,
                error,
                stage=STAGE_TRIGGER,
                tenant_id=tenant_id,
                agent_version_id=agent_version_id,
            )
            raise

    def _plan_for(
        self,
        agent_version_id: str,
        *,
        tenant_id: str | None,
        unowned: bool,
    ) -> EvaluationPlan:
        with self._session_factory() as session:
            target = AgentVersionRepository(session).get(
                agent_version_id, tenant_id=tenant_id, unowned=unowned
            )

            if target is None:
                raise TriggerNotReady(
                    f"Agent version '{agent_version_id}' does not exist.",
                    RefusalCode.AGENT_VERSION_NOT_FOUND,
                )

            agent_id = str(target.agent_id)
            agent = AgentRepository(session).get(
                agent_id, tenant_id=tenant_id, unowned=unowned
            )

            if agent is None or agent.tenant_id != target.tenant_id:
                raise TriggerNotReady(
                    "The agent version and its agent do not share one tenant.",
                    RefusalCode.TENANT_MISMATCH,
                )

            metadata = dict(agent.metadata_json or {})
            raw_type = metadata.get("agent_type")
            declared_capabilities = frozenset(
                str(item)
                for item in (metadata.get("capabilities") or ())
                if isinstance(item, str) and item.strip()
            )
            datasets = self._datasets or self._database_datasets(
                session, tenant_id=tenant_id, unowned=unowned
            )
            artifacts = AgentVersionArtifactRepository(session).fingerprints_for(
                agent_version_id
            )
            target_snapshot = _snapshot(target, artifacts)
            profile = AgentProfileRepository(session).latest(agent_version_id)

            try:
                requested = stored_metrics(target.config)
            except ValueError as error:
                raise TriggerNotReady(
                    f"The stored metric list is not usable: {error}.",
                    RefusalCode.METRIC_NOT_AVAILABLE,
                ) from None

            declared_parent_id = target.parent_version_id
            parent = None
            parent_artifacts: dict[str, str] = {}
            rows = []

            if declared_parent_id is not None:
                parent = session.get(AgentVersion, declared_parent_id)

                if (
                    parent is None
                    or str(parent.agent_id) != agent_id
                    or parent.tenant_id != target.tenant_id
                ):
                    raise TriggerNotReady(
                        "The declared parent version was not found for this "
                        "agent and tenant.",
                        RefusalCode.PARENT_VERSION_NOT_FOUND,
                    )

                parent_artifacts = AgentVersionArtifactRepository(
                    session
                ).fingerprints_for(declared_parent_id)
            else:
                rows = list(
                    session.scalars(
                        select_versions(agent_id),
                    )
                )

        agent_type = (
            str(raw_type).strip().lower() if isinstance(raw_type, str) else ""
        )

        if not agent_type:
            raise TriggerNotReady(
                "Agent metadata does not declare 'agent_type', so no planning "
                "strategy can produce requirements.",
                RefusalCode.AGENT_TYPE_MISSING,
            )

        if declared_parent_id is not None and parent is not None:
            baseline = _snapshot(parent, parent_artifacts)
            from_version_id = declared_parent_id
            to_version_id = agent_version_id
        else:
            ordered = [str(row.agent_version_id) for row in rows]
            position = ordered.index(agent_version_id)
            predecessor_id = (
                ordered[position + 1] if position + 1 < len(ordered) else None
            )

            if predecessor_id is None:
                baseline = _empty_baseline(agent_id)
                from_version_id = agent_version_id
                to_version_id = agent_version_id
            else:
                with self._session_factory() as session:
                    predecessor = session.get(AgentVersion, predecessor_id)
                    predecessor_artifacts = AgentVersionArtifactRepository(
                        session
                    ).fingerprints_for(predecessor_id)

                if predecessor is None:
                    baseline = _empty_baseline(agent_id)
                    from_version_id = agent_version_id
                    to_version_id = agent_version_id
                else:
                    baseline = _snapshot(predecessor, predecessor_artifacts)
                    from_version_id = predecessor_id
                    to_version_id = agent_version_id

        changes = self._analyzer.analyze(baseline, target_snapshot)

        if not changes.changes:
            detail = "; ".join(changes.limitations) or (
                "the analyzer observed no difference from its baseline."
            )
            raise TriggerNotReady(
                f"No change was detected: {detail}",
                RefusalCode.NO_CHANGE_DETECTED,
            )

        try:
            plan = self._planner.plan(
                PlanRequest(
                    agent=AgentDescriptor(
                        agent_id=agent_id,
                        agent_type=agent_type,
                        capabilities=declared_capabilities,
                        requested_metrics=requested,
                    ),
                    changes=changes,
                    datasets=datasets,
                    policy_version=self._rules.policy_version,
                    profile=profile,
                )
            )
        except UnsupportedAgentTypeError:
            raise TriggerNotReady(
                no_strategy_and_no_profile(agent_type, agent_version_id),
                RefusalCode.PROFILE_MISSING,
            ) from None

        plan.metadata.setdefault("from_version", from_version_id)
        plan.metadata.setdefault("to_version", to_version_id)

        if declared_parent_id is None:
            limitation = (
                "The predecessor was inferred by registration time because "
                "parent_version_id was not declared."
            )
            limitations = list(plan.metadata.get("limitations") or ())

            if limitation not in limitations:
                limitations.append(limitation)

            plan.metadata["limitations"] = limitations
            plan.metadata["predecessor_limitation"] = limitation
            plan.metadata["predecessor_selection"] = (
                "inferred_by_registration_time"
            )
        else:
            plan.metadata["predecessor_selection"] = "parent_version_id"

        return plan

    def _database_datasets(
        self,
        session: Any,
        *,
        tenant_id: str | None = None,
        unowned: bool = False,
    ) -> tuple[DatasetDescriptor, ...]:
        """The datasets already registered, as descriptors the planner can read.

        A version is offered only when it has cases to evaluate and is not
        switched off. Coverage comes from the version's ``metadata`` JSON,
        because the storage tables carry no coverage columns; a version that
        declares none is still offered, with empty coverage, so the planner
        reports its own coverage gap instead of this method guessing one.
        """
        statement = (
            select(DatasetVersion, Dataset)
            .join(Dataset, Dataset.dataset_id == DatasetVersion.dataset_id)
            .order_by(DatasetVersion.dataset_version_id)
        )
        statement = (
            statement.where(DatasetVersion.tenant_id.is_(None))
            if unowned
            else statement.where(DatasetVersion.tenant_id == tenant_id)
        )
        rows = session.execute(statement).all()
        descriptors: list[DatasetDescriptor] = []

        for version, dataset in rows:
            declared = {
                **dict(dataset.metadata_json or {}),
                **dict(version.metadata_json or {}),
            }

            if not declared.get("is_active", True):
                continue

            case_count = session.scalar(
                select(func.count())
                .select_from(EvaluationCase)
                .where(
                    EvaluationCase.dataset_version_id
                    == version.dataset_version_id
                )
            )

            if not case_count:
                continue

            descriptors.append(
                DatasetDescriptor(
                    dataset_version_id=str(version.dataset_version_id),
                    dataset_id=str(version.dataset_id),
                    capabilities_covered=_declared_strings(
                        declared, "capabilities_covered"
                    ),
                    requirement_types_covered=_declared_strings(
                        declared, "requirement_types_covered"
                    ),
                    metrics_covered=_declared_strings(
                        declared, "metrics_covered"
                    ),
                    agent_types_supported=_optional_strings(
                        declared, "agent_types_supported"
                    ),
                    quality_status=_declared_quality(declared),
                    validation_evidence_refs=tuple(
                        _declared_strings(
                            declared, "validation_evidence_refs"
                        )
                    ),
                    limitations=tuple(
                        _declared_strings(declared, "limitations")
                    ),
                )
            )

        return tuple(descriptors)

    # -- execution -----------------------------------------------------

    def begin(
        self,
        plan: EvaluationPlan,
        *,
        tenant_id: str | None = None,
        unowned: bool = False,
    ) -> TriggerStart:
        """Persist the plan and its ``pending`` job, then return to the caller.

        The commit in the session block is the acceptance point: once
        ``begin`` returns, the job is durable and discoverable by a worker.
        """
        try:
            return self._begin(plan, tenant_id=tenant_id)
        except TriggerNotReady as error:
            record_evaluation_refusal(
                self._session_factory,
                error,
                stage=STAGE_TRIGGER,
                tenant_id=tenant_id,
                agent_version_id=plan.to_agent_version_id,
            )
            raise

    def _begin(
        self, plan: EvaluationPlan, *, tenant_id: str | None
    ) -> TriggerStart:
        if plan.status != "ready":
            reasons = [gap.reason for gap in plan.coverage_gaps]
            detail = "; ".join(reasons or plan.limitations) or (
                "the planner reported no reason."
            )
            raise TriggerNotReady(
                f"Plan status is '{plan.status}'; only a ready plan can be "
                f"executed: {detail}",
                RefusalCode.PLAN_NOT_READY,
            )

        refusal = case_outcome_metric_refusal(plan, self._rules)
        if refusal is not None:
            raise TriggerNotReady(refusal, RefusalCode.METRIC_NEEDS_CASE_OUTCOMES)

        with self._session_factory() as session:
            unhandled = write_handling_refusal(
                session, (plan.from_agent_version_id, plan.to_agent_version_id)
            )

        if unhandled is not None:
            raise TriggerNotReady(unhandled, RefusalCode.WRITE_HANDLING_MISSING)

        plan_row = self._plans.persist_plan(plan, tenant_id=tenant_id)
        # A second accepted trigger for a plan that is already queued, retrying
        # or running must not enqueue a duplicate evaluation. The partial unique
        # index `uq_plan_executions_active` is the authority; this read is the
        # cheap path, and the IntegrityError path below closes the race.
        existing = self._active_execution(plan.plan_id)

        if existing is not None:
            return TriggerStart(execution_id=existing, plan_id=plan.plan_id)

        self._ensure_baseline_version(plan, tenant_id=tenant_id)
        policy_content_hash = self._pin_policy()
        started_at = utc_now()
        execution_id = new_id()
        matrix = build_expected_matrix(
            plan,
            execution_id=execution_id,
            created_at=started_at,
            policy_content_hash=policy_content_hash,
        )

        try:
            self._create_execution(
                plan_id=plan_row.plan_id,
                matrix=matrix,
                execution_id=execution_id,
                started_at=started_at,
                tenant_id=tenant_id,
            )
        except IntegrityError:
            # Lost the race to another intake. The whole transaction rolled
            # back, so nothing was half-written; reuse the winner.
            winner = self._active_execution(plan.plan_id)

            if winner is None:
                raise

            return TriggerStart(execution_id=winner, plan_id=plan.plan_id)

        return TriggerStart(execution_id=execution_id, plan_id=plan.plan_id)

    def _ensure_baseline_version(
        self, plan: EvaluationPlan, *, tenant_id: str | None = None
    ) -> None:
        """Materialise the synthetic empty baseline so a run can reference it.

        The planner compares a first version against an empty baseline and the
        expected matrix requires an evaluation component for it, so the
        executor inserts an ``evaluation_runs`` row for
        ``from_agent_version_id``. That id is synthetic; without a real
        ``agent_versions`` row the insert violates the foreign key (only
        visible on PostgreSQL, where SQLite's default does not enforce it).

        The row is marked ``internal-baseline``: it is not a registered
        release candidate, carries no artifacts, and exists only as the
        comparison anchor the planner and matrix already name.
        """
        baseline_id = plan.from_agent_version_id

        if not baseline_id.startswith(EMPTY_BASELINE_PREFIX):
            return

        if baseline_id == plan.to_agent_version_id:
            return

        with self._session_factory() as session:
            if session.get(AgentVersion, baseline_id) is not None:
                return

            session.add(
                AgentVersion(
                    agent_version_id=baseline_id,
                    agent_id=plan.agent_id,
                    version="0.0.0-empty-baseline",
                    status="internal-baseline",
                    config={},
                    tenant_id=tenant_id,
                )
            )
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                concurrent = session.get(AgentVersion, baseline_id)
                if (
                    concurrent is None
                    or concurrent.agent_id != plan.agent_id
                    or concurrent.status != "internal-baseline"
                    or concurrent.tenant_id != tenant_id
                ):
                    raise

    def _active_execution(self, plan_id: str) -> str | None:
        """Id of the plan's unfinished execution, if one is queued or running."""
        with self._session_factory() as session:
            return session.scalar(
                select(PersistedPlanExecution.execution_id)
                .where(
                    PersistedPlanExecution.plan_id == plan_id,
                    PersistedPlanExecution.status.in_(
                        ("pending", "retry_pending", "running")
                    ),
                )
                .limit(1)
            )

    def _create_execution(
        self,
        *,
        plan_id: str,
        matrix: Any,
        execution_id: str,
        started_at: Any,
        tenant_id: str | None = None,
    ) -> None:
        with self._session_factory() as session:
            PersistedEvaluationPlanRepository(session).get_required(
                plan_id
            ).status = "executing"
            PersistedPlanExecutionRepository(session).create(
                PersistedPlanExecution(
                    execution_id=execution_id,
                    plan_id=plan_id,
                    # Accepted, durable, not started. The worker claims it.
                    status="pending",
                    idempotency_key=None,
                    started_at=None,
                    evaluation_run_ids=[],
                    attempt_count=0,
                    max_attempts=self._max_attempts,
                    available_at=None,
                    lease_owner=None,
                    lease_expires_at=None,
                    tenant_id=tenant_id,
                    traceparent=_request_traceparent(),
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
            states = EvaluationComponentStateRepository(session)

            for component in matrix.components:
                states.upsert(
                    matrix_id=matrix.matrix_id,
                    component_id=component.component_id,
                    component_kind=component.kind.value,
                    required=component.required,
                    status=ComponentStatus.PENDING.value,
                )

    def execute(self, execution_id: str) -> ReleaseResult:
        """Continue the prepared execution through the existing release path."""
        return self._release.resume_execution(execution_id)

    def _pin_policy(self) -> str:
        expected_hash = rules_content_hash(self._rules)

        with self._session_factory() as session:
            persisted = ensure_policy_version(session, self._rules)

            if persisted.content_hash != expected_hash:
                raise TriggerNotReady(
                    f"Policy version '{self._rules.policy_version}' is persisted "
                    "with a different content hash than the running ruleset; "
                    "execution is refused.",
                    RefusalCode.POLICY_NOT_PINNED,
                )

        return expected_hash


def _declared_strings(declared: Mapping[str, Any], key: str) -> frozenset[str]:
    """Declared coverage values, keeping only non-empty strings."""
    raw = declared.get(key)

    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()

    return frozenset(
        item.strip()
        for item in raw
        if isinstance(item, str) and item.strip()
    )


def _optional_strings(
    declared: Mapping[str, Any], key: str
) -> frozenset[str] | None:
    raw = declared.get(key)

    if raw is None:
        return None

    return _declared_strings(declared, key)


def _declared_quality(declared: Mapping[str, Any]) -> str:
    raw = declared.get("quality_status")
    text = raw.strip().lower() if isinstance(raw, str) else ""
    return text or "unknown"


def select_versions(agent_id: str):
    """Newest-first versions of one agent, with a deterministic tie-break."""
    return (
        select(AgentVersion)
        .where(AgentVersion.agent_id == agent_id)
        .order_by(
            AgentVersion.created_at.desc(),
            AgentVersion.agent_version_id.desc(),
        )
    )


__all__ = [
    "ApiTriggerService",
    "EMPTY_BASELINE_PREFIX",
    "TriggerNotReady",
    "TriggerStart",
]
