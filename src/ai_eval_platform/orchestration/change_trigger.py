"""Polling change trigger: a registered agent version starts an evaluation.

Why polling
-----------
This repository has no scheduler and no event bus for *version registration*
(Task 1.1). Registration is a row in ``agent_versions``; polling observes that
persisted state and triggers processing. A row insertion is not an event, and
this module does not pretend otherwise.

Idempotency is structural, not a cursor
---------------------------------------
There is no "last seen" marker and no schema change. Each candidate version is
evaluated under a deterministic idempotency key
(``change-trigger:<agent_version_id>``), so:

* a repeated poll finds the existing execution and does nothing;
* a restart re-scans and finds the same execution (completed work is skipped,
  failed work is resumed through the release service's own resume path);
* two workers polling concurrently race on the same key, and the release
  service's unique idempotency key / ``uq_plan_executions_running`` constraint
  lets exactly one of them execute.

The cost of this design is that every poll re-reads every version pair. Change
analysis is pure computation over a handful of fields, so that is cheap; the
alternative (a persisted cursor) would need a schema change that Task 1.1 does
not justify.

What a version pair can prove
-----------------------------
Change analysis here compares the four semantic version fields (``code_hash``,
``prompt_version``, ``model_provider``, ``model_name``), the recorded artifact
fingerprints (``system_prompt``, ``tool_schemas``, ``chunk_manifest.json``,
``uv.lock``, model weights, ...) and the documented configuration paths of
:class:`ChangeAnalyzer`.

Fingerprints come from ``agent_version_artifacts``, written by the producer
through :func:`planning.artifact_registry.record_version_artifacts`. A version
with no fingerprints recorded is **not** treated as unchanged: the analyzer
reports artifacts as unobservable, and a pair that produced no detected change
while it could not observe the artifacts is reported as ``not_observable``
rather than silently skipped.

Planning input
--------------
``agent_versions`` carries no agent type, capabilities or dataset descriptors,
so the trigger reads the documented ``agents.metadata`` keys ``agent_type`` and
``capabilities``, and takes dataset descriptors from its caller. A plan that is
not ``ready`` (coverage gaps, or a partial/unknown change) is persisted as
evidence but not executed: the release service refuses such plans, and this
module does not work around that decision.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from ai_eval_platform.planning.change_analysis import (
    AgentVersionSnapshot,
    ChangeAnalyzer,
)
from ai_eval_platform.planning.domain import AgentDescriptor, EvaluationPlan
from ai_eval_platform.planning.planner import EvaluationPlanner, PlanRequest
from ai_eval_platform.planning.requested_metrics import agent_settings, stored_metrics
from ai_eval_platform.planning.strategies import (
    AgenticRAGStrategy,
    StrategyRegistry,
    UnsupportedAgentTypeError,
    no_strategy_and_no_profile,
)
from ai_eval_platform.policy.engine import DEFAULT_RULES, PolicyRules
from ai_eval_platform.release.domain import JobNotContinued, plan_content_hash
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import Agent, AgentVersion
from ai_eval_platform.storage.repositories import (
    AgentVersionArtifactRepository,
    PersistedEvaluationPlanRepository,
    PersistedPlanExecutionRepository,
)

from .orchestrator import SignalDrivenOrchestrator
from .requirements import OrchestrationRequirements

logger = logging.getLogger(__name__)

#: Recorded on the matrix so a change-triggered run is distinguishable from a
#: manually started one.
TRIGGER_TYPE = "change_trigger"

IDEMPOTENCY_KEY_PREFIX = "change-trigger:"

#: Outcome actions reported by :class:`ChangeTrigger`.
ACTION_EVALUATED = "evaluated"
ACTION_RESUMED = "resumed"
ACTION_ALREADY_EVALUATED = "already_evaluated"
ACTION_ALREADY_RUNNING = "already_running"
ACTION_NO_CHANGE = "no_change"
ACTION_NOT_OBSERVABLE = "not_observable"
ACTION_PLAN_NOT_READY = "plan_not_ready"
ACTION_REFUSED = "refused"
ACTION_FAILED = "failed"

_ENV_ENABLED = "AI_EVAL_CHANGE_TRIGGER"
_ENV_INTERVAL = "AI_EVAL_CHANGE_TRIGGER_INTERVAL_SECONDS"
_DEFAULT_INTERVAL_SECONDS = 10.0


def idempotency_key(agent_version_id: str) -> str:
    """The deterministic key one candidate version is evaluated under."""
    return f"{IDEMPOTENCY_KEY_PREFIX}{agent_version_id}"


def build_change_trigger(
    session_factory: Callable[[], Any],
    invoker: Any,
    *,
    datasets: Sequence[Any] | Callable[[], Sequence[Any]],
    evaluators: Sequence[Any] = (),
    detectors: Sequence[Any] = (),
    stages: Sequence[Any] | None = None,
    require_rca: bool | None = None,
    rules: PolicyRules = DEFAULT_RULES,
    policy_version: str | None = None,
) -> "ChangeTrigger":
    """Production wiring: the real executor plus the polling trigger.

    The deployment supplies the agent transport (``invoker``) and the dataset
    descriptors. ``evaluators`` defaults to whatever this deployment's
    ``AI_EVAL_*`` settings allow: the engine-free evaluators always, plus the
    judge-backed and embedder-backed ones when an endpoint is configured.
    Without this wiring the trigger can only run a scripted executor, which
    would measure fabricated answers.

    ``rules`` is the release gate this deployment runs. It is passed through to
    the orchestrator so a thresholded ruleset — for example
    ``PolicyRules(policy_version="2.0.0", metric_thresholds={"groundedness":
    0.7})`` — actually decides the runs this trigger starts. ``policy_version``
    defaults to the ruleset's own version, because a plan pinned to a different
    version is refused before execution.

    A plan that needs a metric this deployment cannot produce still fails
    closed — the executor refuses before invoking the agent, rather than
    recording an unmeasured metric as if it had passed.
    """
    from ai_eval_platform.evaluation.plan_executor import (
        EvaluationPlanExecutor,
        evaluators_from_environment,
    )

    configured = tuple(evaluators) if evaluators else evaluators_from_environment()

    executor = EvaluationPlanExecutor(
        invoker=invoker,
        evaluators=configured,
    )

    return ChangeTrigger(
        session_factory,
        executor,
        datasets=datasets,
        detectors=detectors,
        stages=stages,
        require_rca=require_rca,
        rules=rules,
        policy_version=policy_version,
    )


@dataclass(frozen=True)
class TriggerOutcome:
    """What the trigger decided for one version pair, and why."""

    agent_id: str
    from_agent_version_id: str | None
    to_agent_version_id: str
    action: str
    plan_id: str | None = None
    execution_id: str | None = None
    decision_outcome: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class TriggerReport:
    """One poll: how many pairs were examined and what happened to each."""

    scanned: int
    outcomes: tuple[TriggerOutcome, ...]

    def actions(self) -> tuple[str, ...]:
        return tuple(outcome.action for outcome in self.outcomes)


@dataclass(frozen=True)
class _VersionRef:
    """A version's comparable fields, copied out of the session."""

    agent_version_id: str
    agent_id: str
    version: str
    code_hash: str | None
    prompt_version: str | None
    model_provider: str | None
    model_name: str | None
    config: dict[str, Any]
    artifacts: Mapping[str, str]


@dataclass(frozen=True)
class _AgentIdentity:
    agent_type: str
    capabilities: tuple[str, ...]


class ChangeTrigger:
    """Detect version changes from persisted state and start an evaluation.

    ``executor`` is the existing ``PlanExecutor`` contract; the orchestrator,
    the release service, the completion barrier and the policy engine are all
    reused unchanged. This class only decides *that* a pair changed, and owns
    the trigger cadence.
    """

    def __init__(
        self,
        session_factory: Callable[[], Any],
        executor: Any,
        *,
        planner: EvaluationPlanner | None = None,
        analyzer: ChangeAnalyzer | None = None,
        datasets: Sequence[Any] | Callable[[], Sequence[Any]] = (),
        detectors: Sequence[Any] = (),
        stages: Sequence[Any] | None = None,
        require_rca: bool | None = None,
        rules: PolicyRules = DEFAULT_RULES,
        policy_version: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._executor = executor
        self._planner = planner or EvaluationPlanner(
            StrategyRegistry([AgenticRAGStrategy()])
        )
        self._analyzer = analyzer or ChangeAnalyzer()
        self._datasets = datasets
        self._detectors = tuple(detectors)
        self._stages = tuple(stages) if stages is not None else None
        self._require_rca = require_rca
        self._rules = rules
        # A plan pinned to a version the release gate does not run is refused
        # before execution, so the ruleset is the default source of truth and an
        # explicit ``policy_version`` has to agree with it.
        self._policy_version = policy_version or rules.policy_version

        if self._policy_version != rules.policy_version:
            raise ValueError(
                f"Plan policy version '{self._policy_version}' does not match "
                f"the release ruleset version '{rules.policy_version}'; every "
                "plan this trigger starts would be refused."
            )

    # -- polling --------------------------------------------------------

    def poll_once(self) -> TriggerReport:
        """Examine every consecutive version pair once and report each outcome.

        One broken pair cannot abort the sweep: its failure is recorded as an
        outcome, exactly like ``ReleaseEvaluationService.reconcile`` records a
        refusal instead of stopping at the first un-resumable execution.
        """
        versions_by_agent, identities = self._load_state()
        outcomes: list[TriggerOutcome] = []

        for agent_id in sorted(versions_by_agent):
            versions = versions_by_agent[agent_id]
            identity = identities.get(agent_id)

            for before, after in zip(versions, versions[1:]):
                try:
                    outcomes.append(
                        self._process_pair(agent_id, identity, before, after)
                    )
                except Exception as exc:  # one pair must not stop the sweep
                    logger.exception(
                        "Change trigger failed for %s -> %s",
                        before.agent_version_id,
                        after.agent_version_id,
                    )
                    outcomes.append(
                        TriggerOutcome(
                            agent_id=agent_id,
                            from_agent_version_id=before.agent_version_id,
                            to_agent_version_id=after.agent_version_id,
                            action=ACTION_FAILED,
                            reason=f"{type(exc).__name__}: {exc}",
                        )
                    )

        return TriggerReport(scanned=len(outcomes), outcomes=tuple(outcomes))

    # -- one pair -------------------------------------------------------

    def _process_pair(
        self,
        agent_id: str,
        identity: _AgentIdentity | None,
        before: _VersionRef,
        after: _VersionRef,
    ) -> TriggerOutcome:
        key = idempotency_key(after.agent_version_id)
        existing = self._find_execution(key)

        if existing is not None:
            return self._handle_existing(agent_id, before, after, existing)

        changes = self._analyzer.analyze(
            self._snapshot(before), self._snapshot(after)
        )

        if not changes.changes:
            if changes.completeness == "complete":
                return self._outcome(
                    before,
                    after,
                    ACTION_NO_CHANGE,
                    reason=(
                        "No change detected between version "
                        f"'{before.version}' and '{after.version}'."
                    ),
                )
            return self._outcome(
                before,
                after,
                ACTION_NOT_OBSERVABLE,
                reason=(
                    "; ".join(changes.limitations)
                    or "Change analysis could not observe enough of either "
                    "version to rule a change out."
                ),
            )

        if identity is None or not identity.agent_type:
            return self._outcome(
                before,
                after,
                ACTION_REFUSED,
                reason=(
                    "Agent metadata does not declare 'agent_type', so no "
                    "planning strategy can produce requirements."
                ),
            )

        try:
            requested = stored_metrics(after.config)
        except ValueError as error:
            return self._outcome(
                before,
                after,
                ACTION_REFUSED,
                reason=f"The stored metric list is not usable: {error}.",
            )

        with self._session_factory() as session:
            profile = AgentProfileRepository(session).latest(after.agent_version_id)

        try:
            plan = self._planner.plan(
                PlanRequest(
                    agent=AgentDescriptor(
                        agent_id=agent_id,
                        agent_type=identity.agent_type,
                        capabilities=frozenset(identity.capabilities),
                        requested_metrics=requested,
                    ),
                    changes=changes,
                    datasets=self._resolve_datasets(),
                    policy_version=self._policy_version,
                    profile=profile,
                )
            )
        except UnsupportedAgentTypeError:
            return self._outcome(
                before,
                after,
                ACTION_REFUSED,
                reason=no_strategy_and_no_profile(
                    identity.agent_type, after.agent_version_id
                ),
            )

        if plan.status != "ready":
            # Persisted as evidence of the refusal, never executed: a blocked
            # or draft plan cannot support a release decision.
            persisted_plan_id = self._persist_plan(plan)
            return self._outcome(
                before,
                after,
                ACTION_PLAN_NOT_READY,
                plan_id=persisted_plan_id,
                reason=self._not_ready_reason(plan),
            )

        orchestrator = self._orchestrator_for(plan)
        result = orchestrator.run(plan, idempotency_key=key)

        return self._outcome(
            before,
            after,
            ACTION_EVALUATED,
            plan_id=result.release.plan_id,
            execution_id=result.execution_id,
            decision_outcome=result.release.outcome,
        )

    def _handle_existing(
        self,
        agent_id: str,
        before: _VersionRef,
        after: _VersionRef,
        existing: tuple[str, str, str],
    ) -> TriggerOutcome:
        execution_id, plan_id, status = existing

        if status == "completed":
            return self._outcome(
                before,
                after,
                ACTION_ALREADY_EVALUATED,
                plan_id=plan_id,
                execution_id=execution_id,
                reason=(
                    "This agent version was already evaluated under idempotency "
                    f"key '{idempotency_key(after.agent_version_id)}'."
                ),
            )

        if status == "running":
            return self._outcome(
                before,
                after,
                ACTION_ALREADY_RUNNING,
                plan_id=plan_id,
                execution_id=execution_id,
                reason=(
                    "An execution for this agent version is already running; a "
                    "second attempt is refused rather than duplicated."
                ),
            )

        # A failed attempt is retried through the release service's resume
        # path, which reuses the persisted matrix and the persisted plan.
        plan = self._load_persisted_plan(plan_id)
        orchestrator = self._orchestrator_for(plan)

        try:
            result = orchestrator.resume(execution_id)
        except JobNotContinued as refusal:
            return self._outcome(
                before,
                after,
                ACTION_REFUSED,
                plan_id=plan_id,
                execution_id=execution_id,
                reason=str(refusal),
            )

        return self._outcome(
            before,
            after,
            ACTION_RESUMED,
            plan_id=plan_id,
            execution_id=execution_id,
            decision_outcome=result.release.outcome,
            reason="The previous attempt failed; it was resumed and completed.",
        )

    # -- state ----------------------------------------------------------

    def _load_state(
        self,
    ) -> tuple[dict[str, tuple[_VersionRef, ...]], dict[str, _AgentIdentity]]:
        """Read every agent and version, ordered by registration.

        ``created_at`` is the registration time; ``agent_version_id`` is the
        deterministic tie-break for rows written inside the same second.
        """
        versions: dict[str, list[_VersionRef]] = {}
        identities: dict[str, _AgentIdentity] = {}

        with self._session_factory() as session:
            artifact_index = AgentVersionArtifactRepository(
                session
            ).all_fingerprints()
            version_rows = session.scalars(
                select(AgentVersion).order_by(
                    AgentVersion.agent_id,
                    AgentVersion.created_at,
                    AgentVersion.agent_version_id,
                )
            )

            for row in version_rows:
                versions.setdefault(str(row.agent_id), []).append(
                    _VersionRef(
                        agent_version_id=str(row.agent_version_id),
                        agent_id=str(row.agent_id),
                        version=str(row.version),
                        code_hash=row.code_hash,
                        prompt_version=row.prompt_version,
                        model_provider=row.model_provider,
                        model_name=row.model_name,
                        config=dict(row.config or {}),
                        artifacts=artifact_index.get(
                            str(row.agent_version_id), {}
                        ),
                    )
                )

            for agent in session.scalars(select(Agent)):
                metadata = dict(agent.metadata_json or {})
                raw_type = metadata.get("agent_type")
                raw_capabilities = metadata.get("capabilities") or ()
                identities[str(agent.agent_id)] = _AgentIdentity(
                    agent_type=(
                        str(raw_type).strip().lower()
                        if isinstance(raw_type, str)
                        else ""
                    ),
                    capabilities=tuple(
                        str(item)
                        for item in raw_capabilities
                        if isinstance(item, str) and item.strip()
                    ),
                )

        return (
            {agent_id: tuple(items) for agent_id, items in versions.items()},
            identities,
        )

    def _find_execution(self, key: str) -> tuple[str, str, str] | None:
        with self._session_factory() as session:
            row = PersistedPlanExecutionRepository(
                session
            ).find_by_idempotency_key(key)

            if row is None:
                return None

            return (str(row.execution_id), str(row.plan_id), str(row.status))

    def _load_persisted_plan(self, plan_id: str) -> EvaluationPlan:
        with self._session_factory() as session:
            row = PersistedEvaluationPlanRepository(session).get_required(plan_id)
            payload = dict(row.plan_payload)
            stored_hash = row.content_hash

        if plan_content_hash(payload) != stored_hash:
            raise ValueError(
                f"Persisted plan '{plan_id}' does not match its recorded "
                "content hash; a resume would use different requirements."
            )

        return EvaluationPlan.model_validate(payload)

    def _persist_plan(self, plan: EvaluationPlan) -> str:
        with self._session_factory() as session:
            repository = PersistedEvaluationPlanRepository(session)
            existing = repository.get(plan.plan_id)

            if existing is not None:
                return str(existing.plan_id)

            from ai_eval_platform.storage.models import PersistedEvaluationPlan

            repository.create(
                PersistedEvaluationPlan(
                    plan_id=plan.plan_id,
                    agent_id=plan.agent_id,
                    agent_type=plan.agent_type,
                    from_agent_version_id=plan.from_agent_version_id,
                    to_agent_version_id=plan.to_agent_version_id,
                    change_id=str(plan.metadata.get("change_id") or plan.plan_id),
                    strategy_name=plan.strategy_name,
                    strategy_version=plan.strategy_version,
                    policy_version=plan.policy_version,
                    status="planned",
                    content_hash=plan_content_hash(plan.model_dump(mode="json")),
                    plan_payload=plan.model_dump(mode="json"),
                )
            )

        return plan.plan_id

    # -- wiring ---------------------------------------------------------

    def _orchestrator_for(self, plan: EvaluationPlan) -> SignalDrivenOrchestrator:
        requirements = OrchestrationRequirements.for_plan(
            plan,
            detector_names=tuple(
                str(getattr(binding, "name")) for binding in self._detectors
            ),
            require_rca=self._require_rca,
        )

        return SignalDrivenOrchestrator(
            session_factory=self._session_factory,
            executor=self._executor,
            requirements=requirements,
            detectors=self._detectors,
            stages=self._stages,
            trigger_type=TRIGGER_TYPE,
            rules=self._rules,
        )

    def _resolve_datasets(self) -> tuple[Any, ...]:
        datasets = self._datasets
        return tuple(datasets() if callable(datasets) else datasets)

    @staticmethod
    def _snapshot(reference: _VersionRef) -> AgentVersionSnapshot:
        return AgentVersionSnapshot(
            agent_version_id=reference.agent_version_id,
            agent_id=reference.agent_id,
            version=reference.version,
            code_hash=reference.code_hash,
            prompt_version=reference.prompt_version,
            model_provider=reference.model_provider,
            model_name=reference.model_name,
            config=agent_settings(reference.config),
            declared_changes={},
            artifact_fingerprints=reference.artifacts,
        )

    @staticmethod
    def _not_ready_reason(plan: EvaluationPlan) -> str:
        if plan.coverage_gaps:
            gaps = sorted({gap.requirement_id for gap in plan.coverage_gaps})
            return (
                f"Plan status is '{plan.status}': uncovered requirements "
                + ", ".join(gaps)
                + " have no eligible dataset version; execution is refused."
            )

        return (
            f"Plan status is '{plan.status}': change completeness is "
            f"'{plan.change_completeness}', so the plan is not release-eligible."
        )

    @staticmethod
    def _outcome(
        before: _VersionRef,
        after: _VersionRef,
        action: str,
        *,
        plan_id: str | None = None,
        execution_id: str | None = None,
        decision_outcome: str | None = None,
        reason: str | None = None,
    ) -> TriggerOutcome:
        return TriggerOutcome(
            agent_id=after.agent_id,
            from_agent_version_id=before.agent_version_id,
            to_agent_version_id=after.agent_version_id,
            action=action,
            plan_id=plan_id,
            execution_id=execution_id,
            decision_outcome=decision_outcome,
            reason=reason,
        )


class ChangeTriggerScheduler:
    """Runs :class:`ChangeTrigger` on a fixed interval in a daemon thread.

    The loop owns only its cadence. Every decision about *whether* and *how*
    often work is duplicated is made by the trigger and the release service, so
    stopping and starting this thread cannot change an evaluation outcome.
    """

    def __init__(
        self,
        trigger: ChangeTrigger,
        *,
        interval_seconds: float = _DEFAULT_INTERVAL_SECONDS,
        on_report: Callable[[TriggerReport], None] | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")

        self._trigger = trigger
        self._interval = float(interval_seconds)
        self._on_report = on_report
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def interval_seconds(self) -> float:
        return self._interval

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return

        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="change-trigger",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()

        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def tick(self) -> TriggerReport:
        """One poll, with failures logged rather than raised into the loop."""
        report = self._trigger.poll_once()

        if self._on_report is not None:
            self._on_report(report)

        return report

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # a failed poll must not kill the scheduler
                logger.exception("Change trigger poll failed")

            self._stop.wait(self._interval)


#: A process registers how to build a trigger; the application lifecycle starts
#: it. This keeps the executor (and therefore any provider credentials) out of
#: the API module.
TriggerFactory = Callable[[], ChangeTrigger]

_factory_lock = threading.Lock()
_factory: TriggerFactory | None = None


def register_change_trigger_factory(factory: TriggerFactory | None) -> None:
    """Register (or clear, with ``None``) the trigger the lifecycle builds."""
    global _factory

    with _factory_lock:
        _factory = factory


def start_change_trigger_from_environment() -> ChangeTriggerScheduler | None:
    """Start the polling loop when the environment explicitly asks for it.

    Disabled by default: importing the API must not open a database
    connection, spawn threads or start evaluating agents. Enabled only when
    ``AI_EVAL_CHANGE_TRIGGER`` is truthy *and* a factory has been registered;
    an enabled-but-unwired trigger is logged and not started, so a
    misconfiguration cannot look like a working scheduler.
    """
    if os.getenv(_ENV_ENABLED, "").strip().lower() not in {"1", "true", "yes", "on"}:
        return None

    with _factory_lock:
        factory = _factory

    if factory is None:
        logger.warning(
            "%s is enabled but no change-trigger factory is registered; the "
            "scheduler was not started.",
            _ENV_ENABLED,
        )
        return None

    raw_interval = os.getenv(_ENV_INTERVAL, "").strip()

    try:
        interval = float(raw_interval) if raw_interval else _DEFAULT_INTERVAL_SECONDS
    except ValueError:
        logger.warning(
            "%s=%r is not a number; using %s seconds.",
            _ENV_INTERVAL,
            raw_interval,
            _DEFAULT_INTERVAL_SECONDS,
        )
        interval = _DEFAULT_INTERVAL_SECONDS

    if interval <= 0:
        logger.warning(
            "%s=%r must be positive; using %s seconds.",
            _ENV_INTERVAL,
            raw_interval,
            _DEFAULT_INTERVAL_SECONDS,
        )
        interval = _DEFAULT_INTERVAL_SECONDS

    scheduler = ChangeTriggerScheduler(factory(), interval_seconds=interval)
    scheduler.start()
    logger.info(
        "Change trigger started with a %.3f second interval.", interval
    )

    return scheduler


__all__ = [
    "ACTION_ALREADY_EVALUATED",
    "ACTION_ALREADY_RUNNING",
    "ACTION_EVALUATED",
    "ACTION_FAILED",
    "ACTION_NO_CHANGE",
    "ACTION_NOT_OBSERVABLE",
    "ACTION_PLAN_NOT_READY",
    "ACTION_REFUSED",
    "ACTION_RESUMED",
    "ChangeTrigger",
    "ChangeTriggerScheduler",
    "IDEMPOTENCY_KEY_PREFIX",
    "TRIGGER_TYPE",
    "TriggerOutcome",
    "TriggerReport",
    "build_change_trigger",
    "idempotency_key",
    "register_change_trigger_factory",
    "start_change_trigger_from_environment",
]
