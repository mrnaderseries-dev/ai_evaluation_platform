"""A production ``PlanExecutor``: invoke the agent, persist, then measure.

Why this exists
---------------
The release path needs a ``PlanExecutor``. ``release/fixture.FixtureAgentExecutor``
scripts an answer per case, which is fine for tests and wrong for production: it
never asks the agent anything, so every evaluation would measure fabricated
output. This module supplies the missing production implementation.

What is real here
-----------------
* the agent is invoked through a ``AgentInvoker`` the deployment supplies (this
  platform is deliberately agent-agnostic: it has no provider SDK and no HTTP
  client, and adding either would invent a contract the repository does not
  have);
* every case becomes a persisted ``Run`` with persisted ``Event`` rows, so the
  evidence trail is the same one ingestion produces: run → events →
  observations/signals → evaluation results;
* the evaluators are the platform's real evaluators, and the metric list comes
  from the plan's own ``required_metrics`` — never from a hard-coded list;
* an evaluation run is marked ``completed`` only if every case was invoked and
  measured. Any invocation failure fails the evaluation run and raises, so the
  release service records the attempt as failed instead of a decision built on
  partial evidence.

What is *not* done here
-----------------------
No retries, no rate limiting and no provider credentials: the invoker owns the
transport. A metric the plan requires but no configured evaluator produces is an
error, not a silent omission — an unmeasured requirement must fail, not pass.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import verify_finalized
from ai_eval_platform.datasets.status import DatasetLifecycleError
from ai_eval_platform.observability.logging import log_event
from ai_eval_platform.observability.tracing import current_trace_headers
from ai_eval_platform.schemas.events.common import (
    PRODUCER_SCHEMA_VERSION,
    EventType,
    EvidenceBasis,
    TimeBasis,
)
from ai_eval_platform.schemas.events.lifecycle_events import ClaimedStopCode, StopReason

from ai_eval_platform.storage.event_identity import EventIdentityConflictError
from ai_eval_platform.storage.event_limits import EventLimitExceededError
from ai_eval_platform.storage.coverage_gaps import (
    STAGE_AGENT_OUTPUT,
    GapKind,
    GapOccurrence,
    raw_sha256,
    record_with_run,
)
from ai_eval_platform.storage.event_order import order_events
from ai_eval_platform.storage.models import (
    EvaluationRun,
    Event,
    Run,
    new_id,
)
from ai_eval_platform.storage.repositories import (
    EntityNotFoundError,
    EvaluationCaseRepository,
    EvaluationRunRepository,
    EventRepository,
    RunRepository,
)

from .agent_failure import DetailCode, choice_problem, refused_answer
from .agent_stop import claimed_stop_code_of
from .domain import EvaluationStatus
from .question_repeats import mark_failed_question
from .refusals import RefusalCode, refused
from .errors import EvaluationConfigurationError, EvaluationExecutionError
from .kept_answers import kept_answers
from .run_attempts import RunAttempts
from .run_inputs import (
    RunInputs,
    run_started_payload,
    storable_input_text,
    without_question,
)
from .run_lifecycle import (
    RUN_STATUS_COMPLETED,
    RUN_STATUS_RUNNING,
    WORKER_PRODUCER,
    EventContractViolation,
    agent_producer,
    envelope,
    fail_open_run,
    final_event_id,
    locked_run,
    next_worker_sequence,
    run_closed_elsewhere,
    started_event_id,
    stop_reason_for,
    store,
    trace_id_from,
    validated_event,
)
from .storable_answer import refuse_unstorable_answer, refuse_unstorable_steps
from .step_events import (
    EVENT_ID_REUSED,
    step_documents,
    time_gaps,
    total_gaps,
)
from .engines.embedding_similarity import EmbeddingSimilarityEngine
from .engines.groundedness_judge import GroundednessJudge
from .engines.openai_compatible import (
    chat_model_from_environment,
    embedder_from_environment,
)
from .engines.protocols import ChatModel, Embedder
from .evaluators.groundedness import GroundednessEvaluator
from .evaluators.semantic_similarity import SemanticSimilarityEvaluator
from .manifest import (
    EVALUATOR_SET_METRICS_KEY,
    EvaluatorManifest,
    evaluator_set,
    evaluator_set_hash,
    manifest_for,
)
from .metric_semantics import semantics_for
from .metrics import RESOLVABLE_METRIC_NAMES
from .evaluator import Evaluator
from .evaluators.answer_text import AnswerTextEvaluator
from .evaluators.citation import CitationEvaluator
from .evaluators.claim_support import ClaimSupportEvaluator
from .evaluators.exact_match import ExactMatchEvaluator
from .evaluators.expected_actions import ExpectedActionsEvaluator
from .evaluators.latency import LatencyEvaluator
from .evaluators.retrieval import RetrievalEvaluator
from .evaluators.tool_usage import ToolUsageEvaluator
from .service import EvaluationService, ensure_manifests
from .write_handling import write_handling_refusal

logger = logging.getLogger(__name__)

UNKNOWN_CLAIMED_STOP_CODE = "UNKNOWN_CLAIMED_STOP_CODE"


@dataclass(frozen=True)
class AgentToolCall:
    """One tool call the agent reported, as the evaluators expect to read it."""

    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    result: Any = None
    latency_ms: int | None = None
    error: str | None = None
    success: bool | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class AgentModelCall:
    model: str
    version: str | None = None
    provider: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: float | None = None


@dataclass(frozen=True)
class AgentAnswer:
    """One agent invocation's output, in the vocabulary the platform records."""

    content: str | None = None
    latency_ms: int | None = None
    model_name: str | None = None
    model_version: str | None = None
    model_provider: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    tool_calls: tuple[AgentToolCall, ...] = ()
    #: Identifiers of the context resources the agent actually used, if any.
    #: Research/retrieval recall works from these.
    context_resources: tuple[str, ...] = ()
    #: The retrieved text for those resources, when the agent (or the code
    #: invoking it) can supply it. Parallel by index to ``context_resources``;
    #: a missing or empty entry means "no text for that resource".
    #:
    #: Groundedness is measured from this, never from the identifiers: a judge
    #: asked whether an answer is supported by ``doc-1`` can only guess. An
    #: agent that reports only ids therefore leaves groundedness unmeasurable,
    #: which blocks the release instead of passing it on a fabricated score.
    context_contents: tuple[str, ...] = ()
    #: Sources the agent cited in its answer. Only the agent knows these; the
    #: platform records them so the ``citation`` metric is measurable instead
    #: of permanently unavailable.
    citations: tuple[str, ...] = ()
    model_calls: tuple[AgentModelCall, ...] = ()
    stop_reason: StopReason | None = None
    claimed_stop_code: Any = None
    events: tuple[Any, ...] | None = None
    reported_lists: frozenset[str] = frozenset()
    http_status: int | None = None


@dataclass(frozen=True)
class AgentRunContext:
    run_id: str
    started_event_id: str
    producer_id: str
    schema_version: str = PRODUCER_SCHEMA_VERSION


class AgentInvoker(Protocol):
    """The deployment-supplied transport to the agent under evaluation.

    ``invoke`` must return the agent's answer for one question, or raise. It is
    the only piece of this module that knows how to reach an agent.

    An invoker whose ``accepts_run_context`` is true also receives
    ``run: AgentRunContext``, so the agent can report its own step events.

    An invoker whose ``accepts_repeat_listener`` is true also receives
    ``repeats: RepeatListener`` and asks it before every repeat. It calls
    ``request_failed`` when a request failed, then ``may_repeat`` directly
    before it sends the repeat. When one of them returns false it sends nothing
    more and raises the failure it already has. An invoker that gets no
    listener does not repeat.
    """

    def invoke(
        self,
        *,
        agent_id: str,
        agent_version_id: str,
        agent_version: str,
        question: str,
    ) -> AgentAnswer: ...


#: Why a registered metric cannot be produced by a *given* deployment.
#: Stated once, here, instead of being rediscovered as an executor exception.
#: Both adapters ship with the platform (see ``engines/openai_compatible``), so
#: the missing piece is configuration, not code: say so.
_ENGINE_REQUIRED_REASONS: Mapping[str, str] = {
    "groundedness": (
        "requires a judge engine: set AI_EVAL_LLM_BASE_URL and "
        "AI_EVAL_JUDGE_MODEL to any OpenAI-compatible /chat/completions "
        "endpoint (local or hosted), or pass a ChatModel to "
        "production_evaluators(). Substituting word overlap would fabricate "
        "the measurement."
    ),
    "claim_support": (
        "requires a judge engine: set AI_EVAL_LLM_BASE_URL and "
        "AI_EVAL_JUDGE_MODEL to any OpenAI-compatible /chat/completions "
        "endpoint (local or hosted), or pass a ChatModel to "
        "production_evaluators(). Claims are never judged without a model."
    ),
    "semantic_similarity": (
        "requires an embedding engine: set AI_EVAL_LLM_BASE_URL and "
        "AI_EVAL_EMBEDDING_MODEL to any OpenAI-compatible /embeddings "
        "endpoint, or pass an Embedder to production_evaluators(). "
        "Substituting a lexical score would fabricate the measurement."
    ),
}


@dataclass(frozen=True)
class MetricCapability:
    """One registered metric, and whether this deployment can produce it.

    ``available`` means an evaluator is *configured* for the metric — not that
    any evaluation has successfully measured it. A configured evaluator can
    still return ``unavailable``/``error`` at runtime, which is why the
    completion barrier checks the persisted status rather than this report.
    """

    metric_name: str
    available: bool
    #: ``None`` only when ``available`` is true.
    reason: str | None = None


@dataclass(frozen=True)
class CapabilityReport:
    """Which metrics this deployment can measure, and why the rest are not."""

    capabilities: tuple[MetricCapability, ...] = ()

    @property
    def available(self) -> frozenset[str]:
        return frozenset(
            item.metric_name for item in self.capabilities if item.available
        )

    @property
    def unavailable(self) -> frozenset[str]:
        return frozenset(
            item.metric_name for item in self.capabilities if not item.available
        )

    @property
    def available_but_unproven(self) -> str:
        """The honest reading of ``available``, for anything that reports it."""
        return (
            "configured, not proven: a metric is only measured when an "
            "evaluation returns a success status for it."
        )

    def missing(self, metrics: Iterable[str]) -> tuple[str, ...]:
        """Declared metrics this deployment cannot produce, sorted."""
        return tuple(sorted(set(metrics) - self.available))

    def explain(self, metric_name: str) -> str | None:
        for item in self.capabilities:
            if item.metric_name == metric_name:
                return item.reason
        return None


def capability_report(
    evaluators: Sequence[Evaluator],
) -> CapabilityReport:
    """Describe the configured evaluators against the registered vocabulary.

    The vocabulary comes from ``RESOLVABLE_METRIC_NAMES`` (derived from the
    evaluator classes), so a metric is never reported available merely because
    someone named it: only a configured evaluator makes it available.
    """
    configured = {evaluator.metric_name for evaluator in evaluators}

    return CapabilityReport(
        capabilities=tuple(
            MetricCapability(
                metric_name=metric_name,
                available=metric_name in configured,
                reason=(
                    None
                    if metric_name in configured
                    else _ENGINE_REQUIRED_REASONS.get(
                        metric_name,
                        "No evaluator for this metric is configured in this "
                        "deployment.",
                    )
                ),
            )
            for metric_name in sorted(RESOLVABLE_METRIC_NAMES)
        )
    )


def default_evaluators() -> tuple[Evaluator, ...]:
    """Every evaluator that needs no external engine or model.

    ``GroundednessEvaluator`` and ``SemanticSimilarityEvaluator`` take an engine
    (an LLM judge / embedding provider), so a deployment that needs those
    metrics must construct them and pass them in. Substituting a dummy here
    would fabricate measurements.
    """
    return (
        ExactMatchEvaluator(),
        LatencyEvaluator(),
        ToolUsageEvaluator(),
        RetrievalEvaluator(),
        CitationEvaluator(),
        ExpectedActionsEvaluator(),
        AnswerTextEvaluator(),
    )


def production_evaluators(
    *,
    chat_model: ChatModel | None = None,
    embedder: Embedder | None = None,
) -> tuple[Evaluator, ...]:
    """Every evaluator this deployment can run, given the engines it has.

    The engine-backed evaluators are added only when their engine is supplied:
    a missing engine must leave the metric *absent* (so the completion barrier
    can refuse it) rather than present and always failing, or present and
    always succeeding. Both alternatives would misreport an unmeasured metric.

    ``chat_model`` is the judge; ``embedder`` is the embedding model. Either may
    be ``None``, which is the default for an unconfigured deployment.
    """
    evaluators: list[Evaluator] = list(default_evaluators())

    if chat_model is not None:
        evaluators.append(GroundednessEvaluator(GroundednessJudge(chat_model)))
        evaluators.append(ClaimSupportEvaluator(chat_model))

    if embedder is not None:
        evaluators.append(
            SemanticSimilarityEvaluator(EmbeddingSimilarityEngine(embedder))
        )

    return tuple(evaluators)


def evaluators_from_environment(
    environ: Mapping[str, str] | None = None,
) -> tuple[Evaluator, ...]:
    """Build evaluators from the deployment's ``AI_EVAL_*`` settings.

    Same contract as :func:`production_evaluators`: an engine that is not
    configured contributes no evaluator, so its metric stays visibly missing.
    Configuration is read here and nowhere else, which keeps the evaluators
    themselves independent of process globals.
    """
    return production_evaluators(
        chat_model=chat_model_from_environment(environ),
        embedder=embedder_from_environment(environ),
    )


def _store_within_limits(session: Any, item: Mapping[str, Any]) -> None:
    try:
        store(session, item, keep_payload=True)
    except EventLimitExceededError as exc:
        error = _refused_agent_steps(
            EventContractViolation(
                str(item.get("event_type")),
                str(exc),
                code=exc.code,
                raw_payload=json.dumps(item, default=str).encode("utf-8"),
            )
        )
        setattr(error, "refused_by_limit", True)
        raise error from None


def _store_reported_step(session: Any, item: Mapping[str, Any]) -> None:
    try:
        _store_within_limits(session, item)
    except EventIdentityConflictError:
        raise _refused_agent_steps(
            EventContractViolation(
                "a reported event",
                "event_id already names another event",
                code=EVENT_ID_REUSED,
                raw_payload=json.dumps(item, default=str).encode("utf-8"),
            )
        ) from None


def _sent_lists(answer: AgentAnswer) -> dict[str, tuple[Any, ...]]:
    lists = {
        "tool_calls": answer.tool_calls,
        "model_calls": answer.model_calls,
        "context_resources": answer.context_resources,
        "citations": answer.citations,
    }
    return {
        name: items
        for name, items in lists.items()
        if items or name in answer.reported_lists
    }


def _refused_agent_steps(violation: EventContractViolation) -> EvaluationExecutionError:
    error = refused_answer(
        f"The agent's reported steps break the event contract: {violation}",
        DetailCode.STEP_REFUSED,
    )
    setattr(
        error,
        "refused_event",
        GapOccurrence(
            kind=GapKind.EVENT_REFUSED,
            code=violation.code,
            stage=STAGE_AGENT_OUTPUT,
            source_key=raw_sha256(violation.raw_payload),
        ),
    )
    return error


class EvaluationPlanExecutor:
    """Invoke the agent for every case, persist it, then run the evaluators."""

    def __init__(
        self,
        *,
        invoker: AgentInvoker,
        evaluators: Sequence[Evaluator] = (),
        system_id: str = "ai-eval-platform",
        evaluator_version: str = "plan-executor-1.1",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._invoker = invoker
        self._evaluators = tuple(evaluators) if evaluators else default_evaluators()
        self._system_id = system_id
        self._evaluator_version = evaluator_version
        self._clock = clock or (lambda: datetime.now(timezone.utc))

        by_metric: dict[str, Evaluator] = {}
        for evaluator in self._evaluators:
            if evaluator.metric_name in by_metric:
                raise EvaluationConfigurationError(
                    f"Multiple evaluators are configured for metric "
                    f"'{evaluator.metric_name}'."
                )
            by_metric[evaluator.metric_name] = evaluator

        # Registry coverage is enforced where evaluators are configured, not
        # only where thresholds are declared: an evaluator whose metric has no
        # declared unit/direction could produce a number that no threshold can
        # honestly gate. Failing here means the misconfiguration surfaces at
        # construction, before any case is invoked.
        # Checked against the registry directly, not against
        # ``RESOLVABLE_METRIC_NAMES``: a *configured* evaluator is by definition
        # able to produce its metric, whatever the built-in vocabulary says.
        undefined = sorted(
            name for name in by_metric if semantics_for(name) is None
        )

        if undefined:
            raise EvaluationConfigurationError(
                "Evaluator(s) configured for metric(s) with no registered "
                "semantics: "
                + ", ".join(undefined)
                + ". Declare them in evaluation.metric_semantics."
                "METRIC_SEMANTICS before configuring an evaluator."
            )

        self._by_metric = by_metric

    @property
    def metrics(self) -> frozenset[str]:
        return frozenset(self._by_metric)

    @property
    def capabilities(self) -> CapabilityReport:
        """What this executor can measure, and why the rest cannot be."""
        return capability_report(self._evaluators)

    @classmethod
    def from_environment(
        cls,
        invoker: "AgentInvoker",
        **kwargs: Any,
    ) -> "EvaluationPlanExecutor":
        """Build an executor whose engines come from ``AI_EVAL_*`` settings.

        This is the production constructor: an unconfigured deployment gets the
        engine-free evaluators and fails closed on a plan that requires
        groundedness, exactly as before; a configured one gets the real judge
        and embedder. ``evaluators`` may still be passed to override either.
        """
        explicit = kwargs.pop("evaluators", None)

        return cls(
            invoker=invoker,
            evaluators=(
                tuple(explicit)
                if explicit is not None
                else evaluators_from_environment()
            ),
            **kwargs,
        )

    # -- PlanExecutor ---------------------------------------------------

    def execute(self, *, plan, execution_id: str, session_factory) -> list[str]:
        return self._run(
            plan=plan,
            execution_id=execution_id,
            session_factory=session_factory,
            reuse_completed=False,
        )

    # -- ResumablePlanExecutor ------------------------------------------

    def resume(
        self,
        *,
        plan,
        execution_id: str,
        session_factory,
        evaluation_run_ids: Sequence[str] = (),
    ) -> list[str]:
        """Keep the evaluation runs that already completed; produce the rest.

        The release service only hands back run ids whose runs are persisted and
        completed, but the check is repeated here per (version, dataset) pair: a
        run is reused only when it is *this* pair's completed run, so a resume
        cannot attach an unrelated run to the plan.

        In a pair that is evaluated again, a case that already has an answer in
        this execution is measured from its stored run and not asked again.
        """
        return self._run(
            plan=plan,
            execution_id=execution_id,
            session_factory=session_factory,
            reuse_completed=True,
            reusable=tuple(str(item) for item in evaluation_run_ids),
        )

    # -- internals ------------------------------------------------------

    def _run(
        self,
        *,
        plan,
        execution_id: str,
        session_factory,
        reuse_completed: bool,
        reusable: tuple[str, ...] = (),
    ) -> list[str]:
        metrics = self._metrics_for(plan)
        dataset_version_ids = sorted(plan.selected_dataset_version_ids)

        if not dataset_version_ids:
            raise refused(
                EvaluationExecutionError(
                    f"Plan '{plan.plan_id}' selected no dataset version; there is "
                    "nothing to evaluate."
                ),
                RefusalCode.NO_DATASET_SELECTED,
            )

        with session_factory() as session:
            unhandled = write_handling_refusal(session, _versions_for(plan))

        if unhandled is not None:
            raise refused(
                EvaluationExecutionError(unhandled),
                RefusalCode.WRITE_HANDLING_MISSING,
            )

        manifests = {
            metric: manifest_for(self._by_metric[metric]) for metric in metrics
        }
        identity = _EvaluatorSetIdentity(
            manifests=manifests,
            composition=evaluator_set(manifests),
        )

        run_ids: list[str] = []

        for version_id in _versions_for(plan):
            for dataset_version_id in dataset_version_ids:
                existing = (
                    self._completed_run(
                        session_factory,
                        agent_version_id=version_id,
                        dataset_version_id=dataset_version_id,
                        reusable=reusable,
                        identity=identity,
                    )
                    if reuse_completed
                    else None
                )

                run_ids.append(
                    existing
                    if existing is not None
                    else self._evaluate_pair(
                        plan=plan,
                        execution_id=execution_id,
                        version_id=version_id,
                        dataset_version_id=dataset_version_id,
                        metrics=metrics,
                        session_factory=session_factory,
                        identity=identity,
                    )
                )

        return run_ids

    def _metrics_for(self, plan) -> tuple[str, ...]:
        """The plan's declared metrics that this executor can actually measure.

        A declared metric with no configured evaluator is refused: planning
        already promises the metric is producible, so the honest response to a
        missing one is an error, not a shorter metric list.
        """
        declared = sorted(
            {
                metric
                for requirement in plan.requirements
                for metric in requirement.required_metrics
            }
        )
        missing = [metric for metric in declared if metric not in self._by_metric]

        if missing:
            capabilities = self.capabilities
            # Say *why* each metric is unavailable, not only that it is: the
            # difference between "an evaluator was forgotten" and "this build
            # has no judge engine" is the difference between a bug and a
            # dependency decision.
            detail = "; ".join(
                f"{metric} — {capabilities.explain(metric)}"
                for metric in missing
            )
            raise refused(
                EvaluationConfigurationError(
                    "Plan "
                    f"'{plan.plan_id}' requires metric(s) this executor cannot "
                    "produce: "
                    + detail
                    + ". Configured metrics: "
                    + ", ".join(sorted(self._by_metric))
                    + "."
                ),
                RefusalCode.METRIC_NOT_AVAILABLE,
            )

        if not declared:
            raise refused(
                EvaluationConfigurationError(
                    f"Plan '{plan.plan_id}' declares no measurable metric; there is "
                    "nothing an evaluator could produce."
                ),
                RefusalCode.NO_MEASURABLE_METRIC,
            )

        return tuple(declared)

    def _evaluate_pair(
        self,
        *,
        plan,
        execution_id: str,
        version_id: str,
        dataset_version_id: str,
        metrics: tuple[str, ...],
        session_factory,
        identity: "_EvaluatorSetIdentity",
    ) -> str:
        service = EvaluationService(
            session_factory=session_factory,
            evaluators=self._evaluators,
            clock=self._clock,
        )

        with session_factory() as session:
            from ai_eval_platform.storage.models import (
                AgentVersion,
                DatasetVersion,
                PersistedPlanExecution,
            )

            execution = session.get(PersistedPlanExecution, execution_id)
            tenant_id = execution.tenant_id if execution is not None else None
            agent_version = session.get(AgentVersion, version_id)
            dataset_version = session.get(DatasetVersion, dataset_version_id)

            for label, row in (
                ("agent version", agent_version),
                ("dataset version", dataset_version),
            ):
                if (
                    tenant_id is not None
                    and row is not None
                    and row.tenant_id not in (None, tenant_id)
                ):
                    raise refused(
                        EvaluationExecutionError(
                            f"The {label} does not belong to the execution's "
                            "tenant; cross-tenant evaluation is refused."
                        ),
                        RefusalCode.TENANT_MISMATCH,
                    )

            try:
                verify_finalized(session, dataset_version_id)
            except (DatasetLifecycleError, EntityNotFoundError) as exc:
                raise refused(
                    EvaluationExecutionError(str(exc)),
                    RefusalCode.DATASET_NOT_FINALIZED,
                ) from exc

            version_label = _version_label(plan, version_id, agent_version)
            inputs = RunInputs.from_rows(agent_version, dataset_version)
            kept = kept_answers(
                session,
                execution_id=execution_id,
                agent_id=plan.agent_id,
                agent_version_id=version_id,
                dataset_version_id=dataset_version_id,
                inputs=inputs,
            )
            ensure_manifests(session, tuple(identity.manifests.values()))
            evaluation_run = EvaluationRunRepository(session).create(
                EvaluationRun(
                    evaluation_run_id=new_id(),
                    dataset_version_id=dataset_version_id,
                    agent_version_id=version_id,
                    status="pending",
                    evaluator_version=self._evaluator_version,
                    evaluator_set_hash=identity.set_hash,
                    total_cases=0,
                    passed_cases=0,
                    failed_cases=0,
                    metrics={
                        EVALUATOR_SET_METRICS_KEY: dict(identity.composition)
                    },
                    tenant_id=tenant_id,
                )
            )
            evaluation_run_id = str(evaluation_run.evaluation_run_id)

            case_repository = EvaluationCaseRepository(session)
            case_specs = [
                (
                    str(case.case_id),
                    str(case.question),
                )
                for case in case_repository.list_for_dataset(dataset_version_id)
            ]
            stored_case_count = case_repository.count_for_dataset(
                dataset_version_id
            )
            declared_case_count = (
                int(dataset_version.case_count or 0)
                if dataset_version is not None
                else 0
            )

        if stored_case_count != len(case_specs):
            service.fail_evaluation_run(evaluation_run_id)
            raise refused(
                EvaluationExecutionError(
                    f"Dataset version '{dataset_version_id}' returned "
                    f"{len(case_specs)} case(s) but stores "
                    f"{stored_case_count}; the case population could not be "
                    "read completely, so the run cannot be treated as complete."
                ),
                RefusalCode.CASE_COUNT_MISMATCH,
            )

        if declared_case_count and declared_case_count != stored_case_count:
            service.fail_evaluation_run(evaluation_run_id)
            raise refused(
                EvaluationExecutionError(
                    f"Dataset version '{dataset_version_id}' declares "
                    f"{declared_case_count} case(s) but stores "
                    f"{stored_case_count}; the declared and stored populations "
                    "disagree, so the run cannot be treated as complete."
                ),
                RefusalCode.CASE_COUNT_MISMATCH,
            )

        if not case_specs:
            service.fail_evaluation_run(evaluation_run_id)
            raise refused(
                EvaluationExecutionError(
                    f"Dataset version '{dataset_version_id}' has no evaluation "
                    "cases; the plan cannot be executed against it."
                ),
                RefusalCode.NO_CASES,
            )

        service.start_evaluation_run(evaluation_run_id)

        try:
            for case_id, question in case_specs:
                run_id = kept.get(case_id) or self._invoke_and_record(
                    plan=plan,
                    execution_id=execution_id,
                    version_id=version_id,
                    version_label=version_label,
                    question=question,
                    session_factory=session_factory,
                    case_id=case_id,
                    inputs=inputs,
                )
                service.evaluate_run(
                    run_id,
                    metrics=metrics,
                    evaluation_run_id=evaluation_run_id,
                    case_id=case_id,
                )
        except Exception:
            # Never leave a partially measured run looking complete.
            service.fail_evaluation_run(evaluation_run_id)
            raise

        service.complete_evaluation_run(evaluation_run_id)

        return evaluation_run_id

    def _invoke_and_record(
        self,
        *,
        plan,
        execution_id: str,
        version_id: str,
        version_label: str,
        question: str,
        session_factory,
        case_id: str,
        inputs: RunInputs | None = None,
    ) -> str:
        trace_id = trace_id_from(current_trace_headers().get("traceparent"))
        run_id, started_at, attempts, tenant_id = self._start_run(
            plan=plan,
            execution_id=execution_id,
            version_id=version_id,
            question=question,
            session_factory=session_factory,
            trace_id=trace_id,
            case_id=case_id,
            inputs=inputs or RunInputs(),
        )
        answered = False

        try:
            context = (
                {
                    "run": AgentRunContext(
                        run_id=run_id,
                        started_event_id=started_event_id(run_id),
                        producer_id=agent_producer(plan.agent_id),
                    )
                }
                if getattr(self._invoker, "accepts_run_context", False) is True
                else {}
            )
            if getattr(self._invoker, "accepts_repeat_listener", False) is True:
                context["repeats"] = attempts
            answer = self._invoker.invoke(
                agent_id=plan.agent_id,
                agent_version_id=version_id,
                agent_version=version_label,
                question=question,
                **context,
            )
            answered_at = self._clock()
            attempts.answered(at=answered_at, http_status=answer.http_status)
            answered = True
            _refuse_claimed_stop(answer, run_id)
            _refuse_unusable_stop_reason(answer)
            refuse_unstorable_answer(answer, tenant_owned=tenant_id is not None)
            self._finish_run(
                plan=plan,
                run_id=run_id,
                version_id=version_id,
                answer=answer,
                started_at=started_at,
                answered_at=answered_at,
                session_factory=session_factory,
                trace_id=trace_id,
                attempts=attempts,
            )
        except BaseException as error:
            reason = stop_reason_for(error)
            shown = _error_without_question(error, question, inputs or RunInputs())
            mark_failed_question(shown, attempts.question)

            if answered and getattr(error, "stop_reason", None) is None and (
                isinstance(error, Exception)
            ):
                reason = StopReason.WORKER_LOST

            if (
                answered
                and (
                    reason is StopReason.STEP_LIMIT
                    or claimed_stop_code_of(error) is not None
                )
                and answer.events is not None
            ):
                self._close_limited_run(
                    plan=plan,
                    run_id=run_id,
                    version_id=version_id,
                    answer=answer,
                    started_at=started_at,
                    answered_at=answered_at,
                    error=error,
                    stop_reason=reason,
                    session_factory=session_factory,
                    trace_id=trace_id,
                    attempts=attempts,
                )
                if shown is not error:
                    raise shown from None
                raise

            self._fail_run(
                run_id=run_id,
                version_id=version_id,
                error=error,
                stop_reason=reason,
                session_factory=session_factory,
                trace_id=trace_id,
                attempts=attempts,
            )
            if shown is not error:
                raise shown from None
            raise

        return run_id

    def _start_run(
        self,
        *,
        plan,
        execution_id: str,
        version_id: str,
        question: str,
        session_factory,
        trace_id: str | None,
        case_id: str,
        inputs: RunInputs | None = None,
    ) -> tuple[str, datetime, RunAttempts, str | None]:
        run_id = new_id()
        started_at = self._clock()
        attempts = RunAttempts(
            session_factory=session_factory,
            clock=self._clock,
            execution_id=execution_id,
            case_id=case_id,
            run_id=run_id,
        )

        with session_factory() as session:
            from ai_eval_platform.storage.models import PersistedPlanExecution

            execution = session.get(PersistedPlanExecution, execution_id)
            tenant_id = execution.tenant_id if execution is not None else None

            RunRepository(session).create(
                Run(
                    run_id=run_id,
                    agent_id=plan.agent_id,
                    agent_version_id=version_id,
                    status=RUN_STATUS_RUNNING,
                    tenant_id=tenant_id,
                    input_text=storable_input_text(
                        (inputs or RunInputs()).data_class, question
                    ),
                    started_at=started_at,
                    metadata_json={
                        "source": "change_trigger_evaluation",
                        "evaluation_execution_id": execution_id,
                        "plan_id": plan.plan_id,
                    },
                )
            )
            store(
                session,
                envelope(
                    event_id=started_event_id(run_id),
                    run_id=run_id,
                    event_type=EventType.RUN_STARTED.value,
                    occurred_at=started_at,
                    payload=run_started_payload(
                        inputs or RunInputs(),
                        agent_id=plan.agent_id,
                        agent_version_id=version_id,
                        case_id=case_id,
                        question=question,
                    ),
                    producer_id=WORKER_PRODUCER,
                    evidence_basis=EvidenceBasis.OBSERVED,
                    system_id=self._system_id,
                    system_version=version_id,
                    sequence_number=next_worker_sequence(session, run_id),
                    trace_id=trace_id,
                ),
                keep_payload=True,
            )
            attempts.open_first(session, started_at=started_at)

        return run_id, started_at, attempts, tenant_id

    def _finish_run(
        self,
        *,
        plan,
        run_id: str,
        version_id: str,
        answer: AgentAnswer,
        started_at: datetime,
        answered_at: datetime,
        session_factory,
        trace_id: str | None,
        attempts: RunAttempts,
    ) -> None:
        producer = agent_producer(plan.agent_id)

        with session_factory() as session:
            run = locked_run(session, run_id)

            if run is None or run.status != RUN_STATUS_RUNNING:
                raise run_closed_elsewhere(run_id)

            repository = EventRepository(session)
            worker_sequence = next_worker_sequence(session, run_id)

            def document(
                event_type: str,
                payload: Mapping[str, Any],
                *,
                event_id: str,
                producer_id: str,
                basis: EvidenceBasis,
                occurred_at: datetime,
                sequence: int,
                parent: str | None,
            ) -> dict[str, Any]:
                return envelope(
                    event_id=event_id,
                    run_id=run_id,
                    event_type=event_type,
                    occurred_at=occurred_at,
                    payload=payload,
                    producer_id=producer_id,
                    evidence_basis=basis,
                    system_id=self._system_id,
                    system_version=version_id,
                    sequence_number=sequence,
                    parent_event_id=parent,
                    trace_id=trace_id,
                )

            if answer.events is not None:
                last_step, last_number = self._store_reported_steps(
                    session,
                    run,
                    answer=answer,
                    base=self._step_base(
                        run_id=run_id,
                        producer=producer,
                        version_id=version_id,
                        started_at=started_at,
                        trace_id=trace_id,
                    ),
                    started_at=started_at,
                    answered_at=answered_at,
                )
                model_known = any(
                    isinstance(item, Mapping)
                    and item.get("event_type") == EventType.MODEL_OUTPUT.value
                    for item in answer.events
                )
            else:
                last_step, last_number = self._store_built_steps(
                    session,
                    _agent_steps(run_id=run_id, answer=answer),
                    document=document,
                    producer=producer,
                    started_at=started_at,
                    first=repository.next_sequence_number(run_id, producer),
                    run_id=run_id,
                )
                model_known = bool(answer.model_calls) or answer.model_name is not None

            answer_id = new_id()
            _store_within_limits(
                session,
                document(
                    EventType.ANSWER_GENERATED.value,
                    {
                        "answer_id": f"{run_id}:answer",
                        "answer_type": "final",
                        "content": answer.content,
                        "latency_ms": answer.latency_ms,
                    },
                    event_id=answer_id,
                    producer_id=WORKER_PRODUCER,
                    basis=EvidenceBasis.OBSERVED,
                    occurred_at=answered_at,
                    sequence=worker_sequence,
                    parent=last_step or started_event_id(run_id),
                ),
            )

            completed_at = self._clock()
            run.final_answer = answer.content
            run.duration_ms = answer.latency_ms
            run.status = RUN_STATUS_COMPLETED
            run.completed_at = completed_at
            session.flush()

            store(
                session,
                document(
                    EventType.RUN_COMPLETED.value,
                    {
                        "stop_reason": (
                            StopReason.AGENT_REFUSED.value
                            if answer.stop_reason == StopReason.AGENT_REFUSED
                            else StopReason.COMPLETED.value
                        ),
                        "last_sequence": {
                            WORKER_PRODUCER: worker_sequence + 1,
                            producer: last_number,
                        },
                        **_answering_model_marker(model_known),
                    },
                    event_id=final_event_id(run_id),
                    producer_id=WORKER_PRODUCER,
                    basis=EvidenceBasis.OBSERVED,
                    occurred_at=completed_at,
                    sequence=worker_sequence + 1,
                    parent=answer_id,
                ),
                keep_payload=True,
            )
            attempts.close_completed(session)
            attempts.report_failure(session, run)

    @staticmethod
    def _store_built_steps(
        session: Any,
        steps: Sequence[tuple[str, dict[str, Any]]],
        *,
        document: Callable[..., dict[str, Any]],
        producer: str,
        started_at: datetime,
        first: int,
        run_id: str,
    ) -> tuple[str | None, int]:
        documents = [
            document(
                event_type,
                payload,
                event_id=new_id(),
                producer_id=producer,
                basis=EvidenceBasis.CLAIMED,
                occurred_at=started_at,
                sequence=first + offset,
                parent=started_event_id(run_id) if offset == 0 else None,
            )
            for offset, (event_type, payload) in enumerate(steps)
        ]

        for item in documents:
            try:
                validated_event(item)
            except EventContractViolation as exc:
                raise _refused_agent_steps(exc) from None

        for item in documents:
            _store_within_limits(session, item)

        return (
            documents[-1]["event_id"] if documents else None,
            first + len(documents) - 1,
        )

    @staticmethod
    def _store_reported_steps(
        session: Any,
        run: Run,
        *,
        answer: AgentAnswer,
        base: Mapping[str, Any],
        started_at: datetime,
        answered_at: datetime,
    ) -> tuple[str | None, int]:
        run_id = str(run.run_id)
        producer = str(base["producer_id"])

        try:
            documents = step_documents(
                answer.events or (),
                base=base,
                started_at=started_at,
                reserved_ids={started_event_id(run_id), final_event_id(run_id)},
                stored_ids=set(
                    session.scalars(select(Event.event_id).where(Event.run_id == run_id))
                ),
            )
        except EventContractViolation as exc:
            raise _refused_agent_steps(exc) from None

        refuse_unstorable_steps(documents, tenant_owned=run.tenant_id is not None)

        for item in documents:
            _store_reported_step(session, item)

        record_with_run(
            session,
            run,
            time_gaps(documents, requested_at=started_at, answered_at=answered_at)
            + total_gaps(documents, _sent_lists(answer), run_id=run_id),
        )
        steps = order_events(
            session.scalars(
                select(Event).where(Event.run_id == run_id, Event.producer_id == producer)
            )
        ).events
        return (
            steps[-1].event_id if steps else None,
            max((step.sequence_number for step in steps), default=0),
        )

    def _step_base(
        self,
        *,
        run_id: str,
        producer: str,
        version_id: str,
        started_at: datetime,
        trace_id: str | None,
    ) -> dict[str, Any]:
        return envelope(
            event_id="",
            run_id=run_id,
            event_type="",
            occurred_at=started_at,
            payload={},
            producer_id=producer,
            evidence_basis=EvidenceBasis.CLAIMED,
            system_id=self._system_id,
            system_version=version_id,
            sequence_number=0,
            trace_id=trace_id,
        )

    def _close_limited_run(
        self,
        *,
        plan,
        run_id: str,
        version_id: str,
        answer: AgentAnswer,
        started_at: datetime,
        answered_at: datetime,
        error: BaseException,
        stop_reason: StopReason,
        session_factory,
        trace_id: str | None,
        attempts: RunAttempts,
    ) -> None:
        """
        Store the reported steps and close the run as failed in one transaction.

        When the steps cannot be stored, that transaction is rolled back and the
        run is closed without them. The stop reason and the claimed code stay
        the same either way.
        """
        producer = agent_producer(plan.agent_id)
        refusal: BaseException | None = None

        try:
            with session_factory() as session:
                run = locked_run(session, run_id)

                if run is None or run.status != RUN_STATUS_RUNNING:
                    return

                _last_step, last_number = self._store_reported_steps(
                    session,
                    run,
                    answer=answer,
                    base=self._step_base(
                        run_id=run_id,
                        producer=producer,
                        version_id=version_id,
                        started_at=started_at,
                        trace_id=trace_id,
                    ),
                    started_at=started_at,
                    answered_at=answered_at,
                )
                ended_at = self._clock()
                fail_open_run(
                    session,
                    run_id,
                    stop_reason=stop_reason,
                    ended_at=ended_at,
                    error=error,
                    system_id=self._system_id,
                    system_version=version_id,
                    trace_id=trace_id,
                    agent_last_sequence={producer: last_number},
                )
                attempts.close_failed(session, error, stop_reason, ended_at=ended_at)
                attempts.report_failure(session, run)
            return
        except Exception as exc:
            if getattr(exc, "refused_event", None) is not None:
                refusal = exc
            else:
                log_event(
                    logger,
                    logging.WARNING,
                    "reported steps could not be kept",
                    run_id=run_id,
                    error_type=type(exc).__name__,
                    component="evaluation",
                )

        self._fail_run(
            run_id=run_id,
            version_id=version_id,
            error=error,
            stop_reason=stop_reason,
            session_factory=session_factory,
            trace_id=trace_id,
            attempts=attempts,
            refusal=refusal,
        )

    def _fail_run(
        self,
        *,
        run_id: str,
        version_id: str,
        error: BaseException,
        stop_reason: StopReason,
        session_factory,
        trace_id: str | None,
        attempts: RunAttempts,
        refusal: BaseException | None = None,
    ) -> None:
        refused_by = error if refusal is None else refusal

        try:
            with session_factory() as session:
                ended_at = self._clock()
                closed = fail_open_run(
                    session,
                    run_id,
                    stop_reason=stop_reason,
                    ended_at=ended_at,
                    error=error,
                    system_id=self._system_id,
                    system_version=version_id,
                    trace_id=trace_id,
                )
                if closed:
                    attempts.close_failed(session, error, stop_reason, ended_at=ended_at)

                refused_event = getattr(refused_by, "refused_event", None)

                if closed and getattr(refused_by, "refused_by_limit", False):
                    EventRepository(session).mark_limit_refusal(run_id)

                if isinstance(refused_event, GapOccurrence):
                    run = session.get(Run, run_id)

                    if run is not None:
                        record_with_run(session, run, [refused_event])

                if closed:
                    attempts.report_failure(session, session.get(Run, run_id))
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "run failure could not be recorded",
                run_id=run_id,
                error_type=type(exc).__name__,
                component="evaluation",
            )

    def _completed_run(
        self,
        session_factory,
        *,
        agent_version_id: str,
        dataset_version_id: str,
        reusable: tuple[str, ...],
        identity: "_EvaluatorSetIdentity",
    ) -> str | None:
        if not reusable or not identity.reusable:
            return None

        with session_factory() as session:
            repository = EvaluationRunRepository(session)

            for run_id in dict.fromkeys(reusable):
                row = repository.get(run_id)

                if (
                    row is None
                    or str(row.agent_version_id) != agent_version_id
                    or str(row.dataset_version_id or "") != dataset_version_id
                    or row.status != "completed"
                    or row.evaluator_set_hash is None
                    or row.evaluator_set_hash != identity.set_hash
                ):
                    continue
                return str(row.evaluation_run_id)

        return None


@dataclass(frozen=True)
class _EvaluatorSetIdentity:
    manifests: Mapping[str, EvaluatorManifest]
    composition: Mapping[str, str]

    @property
    def set_hash(self) -> str:
        return evaluator_set_hash(self.composition)

    @property
    def reusable(self) -> bool:
        return all(manifest.is_declared for manifest in self.manifests.values())


def _agent_steps(
    *, run_id: str, answer: "AgentAnswer"
) -> list[tuple[str, dict[str, Any]]]:
    steps: list[tuple[str, dict[str, Any]]] = []

    for index, call in enumerate(answer.model_calls, start=1):
        steps.append(
            (
                EventType.MODEL_OUTPUT.value,
                {
                    "model_id": call.model,
                    "model_version": call.version,
                    "provider": call.provider,
                    "input_tokens": call.input_tokens,
                    "output_tokens": call.output_tokens,
                    "latency_ms": call.latency_ms,
                    "output_id": f"{run_id}:model_output:{index}",
                    "time_basis": TimeBasis.UNKNOWN.value,
                },
            )
        )

    if not answer.model_calls and answer.model_name is not None:
        steps.append(
            (
                EventType.MODEL_OUTPUT.value,
                {
                    "model_id": answer.model_name,
                    "model_version": answer.model_version,
                    "provider": answer.model_provider,
                    "input_tokens": answer.input_tokens,
                    "output_tokens": answer.output_tokens,
                    "latency_ms": answer.latency_ms,
                    "output_id": f"{run_id}:model_output",
                    "time_basis": TimeBasis.UNKNOWN.value,
                },
            )
        )

    if answer.context_resources:
        resources = _context_resource_payloads(answer)
        steps.append(
            (
                EventType.CONTEXT_ASSEMBLED.value,
                {
                    "context_id": f"context:{run_id}",
                    "resources": [
                        {
                            **resource,
                            "resource_type": None,
                            "unknown_fields": ["resource_type"],
                        }
                        for resource in resources
                    ],
                    "citations": [
                        {"source": source} for source in answer.citations
                    ],
                    "resource_count": len(resources),
                    "token_count": None,
                    "unknown_fields": ["token_count"],
                    "time_basis": TimeBasis.UNKNOWN.value,
                },
            )
        )

    for index, call in enumerate(answer.tool_calls, start=1):
        call_id = f"{run_id}:tool:{index}"
        steps.append(
            (
                EventType.TOOL_CALLED.value,
                {
                    "call_id": call_id,
                    "tool_id": call.name,
                    "tool_name": call.name,
                    "arguments": dict(call.arguments),
                    "time_basis": TimeBasis.UNKNOWN.value,
                },
            )
        )
        steps.append(
            (
                EventType.TOOL_COMPLETED.value,
                _tool_completed_payload(call_id, call),
            )
        )

    return steps


def _error_without_question(
    error: BaseException, question: str, inputs: RunInputs
) -> BaseException:
    if (
        not isinstance(error, Exception)
        or storable_input_text(inputs.data_class, question) is not None
    ):
        return error

    message = str(error)
    cleaned = without_question(message, question)

    if cleaned == message:
        return error

    shown = EvaluationExecutionError(cleaned, stop_reason=stop_reason_for(error))

    for name in (
        "refusal_code",
        "refused_event",
        "refused_by_limit",
        "agent_failure",
        "answer_detail",
        "claimed_stop_code",
    ):
        if hasattr(error, name):
            setattr(shown, name, getattr(error, name))

    return shown


def _unknown_claim_gap(value: Any, run_id: str) -> GapOccurrence:
    def gap(code: str) -> GapOccurrence:
        return GapOccurrence(
            kind=GapKind.EVENT_REFUSED,
            code=code,
            stage=STAGE_AGENT_OUTPUT,
            source_key=raw_sha256(f"{run_id}:claimed_stop_code".encode("utf-8")),
        )

    if isinstance(value, str):
        try:
            return gap(value)
        except ValueError:
            pass

    return gap(UNKNOWN_CLAIMED_STOP_CODE)


def _refuse_claimed_stop(answer: "AgentAnswer", run_id: str) -> None:
    value = answer.claimed_stop_code

    if value is None:
        return

    try:
        code = ClaimedStopCode(value)
    except ValueError:
        error = refused_answer(
            "The agent sent a 'claimed_stop_code' that the contract does not "
            "know.",
            choice_problem(value),
            "claimed_stop_code",
        )
        setattr(error, "refused_event", _unknown_claim_gap(value, run_id))
        raise error from None

    if answer.stop_reason is not None:
        raise refused_answer(
            "The agent sent 'claimed_stop_code' and 'stop_reason' together; "
            "only one of them is accepted.",
            DetailCode.CONFLICTING_FIELDS,
        )

    error = EvaluationExecutionError(
        f"The agent reported that it could not finish ({code.value}); the run "
        "has no usable result.",
        stop_reason=StopReason.AGENT_ERROR,
    )
    setattr(error, "claimed_stop_code", code)
    raise error


def _refuse_unusable_stop_reason(answer: "AgentAnswer") -> None:
    reported = answer.stop_reason

    if reported is None or reported == StopReason.AGENT_REFUSED:
        return

    if reported == StopReason.STEP_LIMIT:
        raise EvaluationExecutionError(
            "The agent reported that it reached its step limit; the run has no "
            "usable result.",
            stop_reason=StopReason.STEP_LIMIT,
        )

    raise refused_answer(
        "The agent reported a stop reason an answer may not carry; only "
        "AGENT_REFUSED and STEP_LIMIT are accepted.",
        choice_problem(reported),
        "stop_reason",
    )


def _answering_model_marker(model_known: bool) -> dict[str, Any]:
    if model_known:
        return {}

    return {"answering_models": None, "unknown_fields": ["answering_models"]}


def _tool_completed_payload(call_id: str, call: "AgentToolCall") -> dict[str, Any]:
    unknown = [
        name
        for name, missing in (
            ("success", call.success is None),
            ("error_code", call.error_code is None and call.success is not True),
            ("latency_ms", call.latency_ms is None),
        )
        if missing
    ]

    return {
        "call_id": call_id,
        "tool_id": call.name,
        "tool_name": call.name,
        "result": call.result,
        "latency_ms": call.latency_ms,
        "error_message": call.error,
        "success": call.success,
        "error_code": call.error_code,
        "unknown_fields": unknown,
        "time_basis": TimeBasis.UNKNOWN.value,
    }


def _resource_payload(resource_id: str, content: str | None) -> dict[str, Any]:
    """One context resource, carrying its text when the agent supplied it."""
    payload: dict[str, Any] = {"resource_id": resource_id}

    if isinstance(content, str) and content.strip():
        payload["content"] = content

    return payload


def _context_resource_payloads(answer: "AgentAnswer") -> list[dict[str, Any]]:
    """Pair each reported resource id with its text, when there is one.

    ``context_contents`` is parallel by index and may be shorter (or absent);
    a resource without text is emitted with its id only, so the evaluator can
    report groundedness as unmeasurable rather than grade the identifier.
    """
    contents = answer.context_contents

    return [
        _resource_payload(
            resource_id,
            contents[index] if index < len(contents) else None,
        )
        for index, resource_id in enumerate(answer.context_resources)
    ]


def _versions_for(plan) -> list[str]:
    """Baseline first, then candidate; deterministic and de-duplicated."""
    ordered = [plan.from_agent_version_id, plan.to_agent_version_id]
    seen: set[str] = set()
    result: list[str] = []

    for version_id in ordered:
        if version_id in seen:
            continue
        seen.add(version_id)
        result.append(version_id)

    return result


def _version_label(plan, agent_version_id: str, stored: Any) -> str:
    key = (
        "from_version"
        if agent_version_id == plan.from_agent_version_id
        else "to_version"
    )
    label = str(plan.metadata.get(key) or agent_version_id)

    if label == agent_version_id and stored is not None:
        return str(stored.version)

    return label


__all__ = [
    "AgentAnswer",
    "AgentInvoker",
    "AgentModelCall",
    "AgentRunContext",
    "AgentToolCall",
    "CapabilityReport",
    "MetricCapability",
    "capability_report",
    "default_evaluators",
    "evaluators_from_environment",
    "EvaluationPlanExecutor",
    "production_evaluators",
]
