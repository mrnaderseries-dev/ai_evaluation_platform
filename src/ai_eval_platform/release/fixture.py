
from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.lifecycle_events import input_sha256

from ai_eval_platform.datasets.lifecycle import verify_finalized
from ai_eval_platform.evaluation.domain import EvaluationCriteria
from ai_eval_platform.evaluation.evaluators.groundedness import (
    GroundednessEvaluator,
)
from ai_eval_platform.evaluation.plan_executor import default_evaluators
from ai_eval_platform.evaluation.run_inputs import (
    INPUT_SHA256_METADATA_KEY,
    RunInputs,
    storable_input_text,
)
from ai_eval_platform.evaluation.service import EvaluationService
from ai_eval_platform.planning.domain import EvaluationPlan
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    DatasetVersion,
    EvaluationRun,
    Event,
    Run,
    new_id,
    utc_now,
)
from ai_eval_platform.storage.repositories import (
    AgentRepository,
    AgentVersionRepository,
    EvaluationCaseRepository,
    EvaluationRunRepository,
    RunRepository,
)

DEFAULT_METRICS: tuple[str, ...] = ("exact_match",)

#: Fixed telemetry every scripted run carries, so the metrics a plan declares
#: are really measurable: latency needs a duration, ``retrieval`` and
#: ``groundedness`` need retrieved context, ``citation`` needs citations.
#: Without it a fixture run cannot measure what it declares and the completion
#: barrier would (correctly) refuse its evidence.
FIXTURE_LATENCY_MS = 120
FIXTURE_CONTEXT_ITEMS: tuple[str, ...] = ("doc-1", "doc-2")

#: The retrieved text those resources stand for. A groundedness judge needs the
#: text, not the id, so the fixture must emit it — otherwise the fixture's own
#: groundedness metric would be unmeasurable (and the barrier would say so).
FIXTURE_CONTEXT_TEXT: tuple[str, ...] = (
    "The capital of France is Paris.",
    "Paris is the largest city in France.",
)


class _DeterministicJudge:
    """A deterministic stand-in for an LLM judge: answer/context word overlap.

    A fixture, never a substitute for a real judge in production. Its only job
    is to make ``groundedness`` measurable from the fixture's own data, so the
    barrier is exercised against a real measurement. It implements the same
    ``evaluate(answer, context)`` contract ``GroundednessJudge`` does.
    """

    def evaluate(self, answer: str, context: tuple) -> float:
        words = {word.strip(".,!?;:").lower() for word in answer.split()}
        context_words = {
            word.strip(".,!?;:").lower()
            for item in context
            for word in str(item).split()
        }

        if not words:
            return 0.0

        return len(words & context_words) / len(words)


def fixture_evaluators() -> tuple[Any, ...]:
    """Engine-free evaluators plus a deterministic groundedness judge."""
    return (*default_evaluators(), GroundednessEvaluator(_DeterministicJudge()))


class FixtureAgentExecutor:
    """Executes a plan by scripting one answer per case, per agent version.

    Parameters
    ----------
    answers:
        ``{agent_version_id: {case_key: answer}}``. A case key is matched first
        against ``EvaluationCase.external_case_id`` and then ``case_id``. Any
        case without a scripted answer falls back to the case's own expected
        answer, which makes the default behaviour "the agent got it right" —
        useful for the happy path, and overridable to force failures.
    metrics:
        Metrics handed to ``EvaluationService``; must be configured evaluators.
        Defaults to the plan's own declared metrics this executor can measure,
        so the fixture evaluates what the plan actually promised.
    evaluators:
        Evaluator set; defaults to :func:`fixture_evaluators`.
    expected_context_sources:
        Ground truth for retrieval recall. Defaults to the fixture's own
        retrieved resources; pass an empty tuple to model a case that declares
        no expected sources.
    """

    def __init__(
        self,
        *,
        answers: Mapping[str, Mapping[str, str]] | None = None,
        metrics: tuple[str, ...] | None = None,
        clock: Callable[[], Any] | None = None,
        evaluators: tuple[Any, ...] | None = None,
        expected_context_sources: tuple[str, ...] = FIXTURE_CONTEXT_ITEMS,
    ) -> None:
        self._answers = {k: dict(v) for k, v in (answers or {}).items()}
        self._metrics = metrics
        self._clock = clock or utc_now
        self._expected_context_sources = tuple(expected_context_sources)
        self._evaluators = tuple(
            evaluators if evaluators is not None else fixture_evaluators()
        )
        self._by_metric = {
            evaluator.metric_name: evaluator for evaluator in self._evaluators
        }

    # -- protocol -------------------------------------------------------

    def execute(
        self,
        *,
        plan: EvaluationPlan,
        execution_id: str,
        session_factory: Callable[[], Any],
    ) -> list[str]:
        """Run every (version, dataset version) pair and return evaluation run ids."""
        versions = self._versions_for(plan)
        dataset_version_ids = sorted(plan.selected_dataset_version_ids)

        evaluation_run_ids: list[str] = []

        for version_id in versions:
            self._ensure_agent_version(plan, version_id, session_factory)

            for dataset_version_id in dataset_version_ids:
                evaluation_run_ids.extend(
                    self._execute_one(
                        plan=plan,
                        version_id=version_id,
                        dataset_version_id=dataset_version_id,
                        session_factory=session_factory,
                    )
                )

        return evaluation_run_ids

    # -- internals ------------------------------------------------------

    @staticmethod
    def _versions_for(plan: EvaluationPlan) -> list[str]:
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

    @staticmethod
    def _ensure_agent_version(
        plan: EvaluationPlan,
        version_id: str,
        session_factory: Callable[[], Any],
    ) -> None:
        """Create the Agent/AgentVersion rows a fixture needs, if absent.

        Real deployments register agents and versions before evaluation; the
        fixture creates them so the slice is runnable from a plan alone.
        """
        with session_factory() as session:
            agents = AgentRepository(session)
            versions = AgentVersionRepository(session)

            agent = agents.get(plan.agent_id)
            if agent is None:
                agent = agents.create(
                    Agent(
                        agent_id=plan.agent_id,
                        name=plan.agent_id,
                        description="Registered by the fixture executor.",
                    )
                )

            if versions.get_by_version(agent.agent_id, version_id) is None:
                versions.create(
                    AgentVersion(
                        agent_version_id=version_id,
                        agent_id=agent.agent_id,
                        version=version_id,
                    )
                )

    def _execute_one(
        self,
        *,
        plan: EvaluationPlan,
        version_id: str,
        dataset_version_id: str,
        session_factory: Callable[[], Any],
    ) -> list[str]:
        metrics = self._metrics or self._declared_metrics_for(plan)
        service = EvaluationService(
            session_factory=session_factory,
            evaluators=[self._by_metric[name] for name in metrics],
            clock=self._clock,
        )

        with session_factory() as session:
            dataset_version = verify_finalized(session, dataset_version_id)
            data_class = RunInputs.from_rows(None, dataset_version).data_class

            evaluation_run = EvaluationRunRepository(session).create(
                EvaluationRun(
                    evaluation_run_id=new_id(),
                    dataset_version_id=dataset_version_id,
                    agent_version_id=version_id,
                    status="pending",
                    evaluator_version="fixture-1.1",
                    total_cases=0,
                    passed_cases=0,
                    failed_cases=0,
                    metrics={},
                )
            )
            evaluation_run_id = evaluation_run.evaluation_run_id

            cases = EvaluationCaseRepository(session).list_for_dataset(
                dataset_version_id
            )
            case_specs = [
                (
                    case.case_id,
                    case.external_case_id,
                    case.question,
                    case.expected_answer,
                )
                for case in cases
            ]

        if not case_specs:
            # No cases means nothing was evaluated. Fail loudly rather than
            # finalising an empty run that a decision could misread as a pass.
            service.fail_evaluation_run(evaluation_run_id)
            raise ValueError(
                f"Dataset version '{dataset_version_id}' has no evaluation cases; "
                "the plan cannot be executed against it."
            )

        service.start_evaluation_run(evaluation_run_id)

        scripted = self._answers.get(version_id, {})

        for case_id, external_case_id, question, expected_answer in case_specs:
            answer = self._answer_for(
                scripted,
                external_case_id=external_case_id,
                case_id=case_id,
                expected_answer=expected_answer,
            )

            run_id = self._create_run(
                plan=plan,
                version_id=version_id,
                question=question,
                data_class=data_class,
                answer=answer,
                session_factory=session_factory,
            )

            service.evaluate_run(
                run_id,
                metrics=metrics,
                evaluation_run_id=evaluation_run_id,
                case_id=case_id,
                criteria=EvaluationCriteria(
                    expected_output=expected_answer,
                    expected_context_sources=self._expected_context_sources,
                ),
            )

        service.complete_evaluation_run(evaluation_run_id)

        return [evaluation_run_id]

    def _declared_metrics_for(self, plan: EvaluationPlan) -> tuple[str, ...]:
        """The plan's declared metrics this executor can actually measure."""
        declared = sorted(
            {
                metric
                for requirement in plan.requirements
                for metric in requirement.required_metrics
            }
        )
        usable = tuple(
            metric for metric in declared if metric in self._by_metric
        )

        return usable or DEFAULT_METRICS

    @staticmethod
    def _answer_for(
        scripted: Mapping[str, str],
        *,
        external_case_id: str | None,
        case_id: str,
        expected_answer: str | None,
    ) -> str | None:
        for key in (external_case_id, case_id):
            if key is not None and key in scripted:
                return scripted[key]
        return expected_answer

    def _create_run(
        self,
        *,
        plan: EvaluationPlan,
        version_id: str,
        question: str,
        data_class: str | None,
        answer: str | None,
        session_factory: Callable[[], Any],
    ) -> str:
        stored_text = storable_input_text(data_class, question)

        with session_factory() as session:
            run = RunRepository(session).create(
                Run(
                    run_id=str(uuid.uuid4()),
                    agent_id=plan.agent_id,
                    agent_version_id=version_id,
                    status="completed",
                    input_text=stored_text,
                    final_answer=answer,
                    duration_ms=FIXTURE_LATENCY_MS,
                    started_at=self._clock(),
                    completed_at=self._clock(),
                    metadata_json={
                        "fixture": True,
                        "plan_id": plan.plan_id,
                        **(
                            {INPUT_SHA256_METADATA_KEY: input_sha256(question)}
                            if stored_text is None
                            else {}
                        ),
                    },
                )
            )
            run_id = run.run_id

            # The telemetry the evaluators read: retrieved context (retrieval,
            # groundedness) and the citations the answer carries (citation).
            session.add(
                Event(
                    run_id=run_id,
                    sequence_number=1,
                    event_type=EventType.CONTEXT_ASSEMBLED.value,
                    occurred_at=self._clock(),
                    payload={
                        "context_id": f"ctx-{run_id}",
                        "resources": [
                            {"resource_id": item, "content": text}
                            for item, text in zip(
                                FIXTURE_CONTEXT_ITEMS, FIXTURE_CONTEXT_TEXT
                            )
                        ],
                        "citations": [
                            {"source": item}
                            for item in FIXTURE_CONTEXT_ITEMS
                        ],
                    },
                )
            )

            return run_id


__all__ = [
    "DEFAULT_METRICS",
    "FixtureAgentExecutor",
    "fixture_evaluators",
]
