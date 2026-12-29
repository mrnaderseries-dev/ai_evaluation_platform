from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.datasets.lifecycle import verify_finalized
from ai_eval_platform.datasets.status import DatasetLifecycleError, is_finalized
from ai_eval_platform.schemas.events.lifecycle_events import input_sha256
from ai_eval_platform.storage.models import (
    DatasetVersion,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    Event,
    Run,
)
from ai_eval_platform.storage.repositories import (
    EvaluationCaseRepository,
    EvaluationResultRepository,
    EvaluationRunRepository,
    EvaluatorManifestRepository,
    EventRepository,
    RunRepository,
)

from .domain import (
    EvaluationCriteria,
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
    measurement_status,
)
from .errors import (
    EvaluationConfigurationError,
    InvalidEvaluationTargetError,
)
from .evaluator import Evaluator
from .manifest import EVALUATOR_SET_METRICS_KEY, EvaluatorManifest, manifest_for
from .refusals import RefusalCode, refused
from .result_mapper import measurement_to_result
from .run_inputs import recorded_input_hashes
from .runner import EvaluationRunner
from .target_builder import EvaluationTargetBuilder


@dataclass(frozen=True)
class _RunSummary:
    total_cases: int
    passed_cases: int
    failed_cases: int
    unmeasured_cases: int
    no_verdict_cases: int
    metrics: dict[str, Any]


class CaseVerdict(Enum):
    PASSED = "passed"
    FAILED = "failed"
    UNMEASURED = "unmeasured"
    NO_VERDICT = "no_verdict"


def case_verdict(results: Sequence[EvaluationResult]) -> CaseVerdict:
    eligible = [
        result
        for result in results
        if measurement_status(result.metrics) is EvaluationStatus.SUCCESS
    ]

    if any(result.passed is False for result in eligible):
        return CaseVerdict.FAILED
    if len(eligible) != len(results):
        return CaseVerdict.UNMEASURED
    if any(result.passed is True for result in eligible):
        return CaseVerdict.PASSED
    return CaseVerdict.NO_VERDICT


def _summarize(
    results: Sequence[EvaluationResult],
) -> _RunSummary:
    entities: dict[tuple[str | None, str], list[EvaluationResult]] = {}

    for result in results:
        entities.setdefault(
            (result.case_id, result.run_id),
            [],
        ).append(result)

    verdicts = Counter(case_verdict(group) for group in entities.values())
    passed_cases = verdicts[CaseVerdict.PASSED]
    failed_cases = verdicts[CaseVerdict.FAILED]
    unmeasured_cases = verdicts[CaseVerdict.UNMEASURED]
    no_verdict_cases = verdicts[CaseVerdict.NO_VERDICT]

    status_counts = {"success": 0, "unavailable": 0, "error": 0}
    metric_summaries: dict[str, dict[str, Any]] = {}

    for result in results:
        # Unreadable evidence is uncounted, not assumed good: a payload with no
        # status, an unknown status, or a shape that is not a mapping simply
        # contributes to no bucket.
        status = measurement_status(result.metrics)

        if status is not None:
            status_counts[status.value] += 1

        metric_summary = metric_summaries.setdefault(
            result.metric_name,
            {
                "count": 0,
                "passed": 0,
                "failed": 0,
                "unmeasured": 0,
                "no_verdict": 0,
                "scores": [],
            },
        )
        metric_summary["count"] += 1

        if status is not EvaluationStatus.SUCCESS:
            metric_summary["unmeasured"] += 1
        elif result.passed is None:
            metric_summary["no_verdict"] += 1
        elif result.passed is True:
            metric_summary["passed"] += 1
        else:
            metric_summary["failed"] += 1

        if (
            status is EvaluationStatus.SUCCESS
            and result.score is not None
        ):
            metric_summary["scores"].append(result.score)

    for metric_summary in metric_summaries.values():
        scores = metric_summary.pop("scores")
        metric_summary["mean_score"] = (
            sum(scores) / len(scores) if scores else None
        )

    return _RunSummary(
        total_cases=len(entities),
        passed_cases=passed_cases,
        failed_cases=failed_cases,
        unmeasured_cases=unmeasured_cases,
        no_verdict_cases=no_verdict_cases,
        metrics={
            "result_count": len(results),
            "status_counts": status_counts,
            "case_counts": {
                "passed": passed_cases,
                "failed": failed_cases,
                "unmeasured": unmeasured_cases,
                "no_verdict": no_verdict_cases,
            },
            "metric_summaries": metric_summaries,
        },
    )


def _question_of_case(
    run: Run, events: Sequence[Event], case: EvaluationCase
) -> str | None:
    recorded = recorded_input_hashes(run, events)

    if not recorded:
        return None

    question = str(case.question)

    if recorded != {input_sha256(question)}:
        raise refused(
            InvalidEvaluationTargetError(
                f"The text of case '{case.case_id}' no longer matches the "
                f"SHA-256 that run '{run.run_id}' stored for its input, so the "
                "evaluators would judge another question than the agent "
                "answered; the evaluation is refused."
            ),
            RefusalCode.CASE_TEXT_CHANGED,
        )

    return question


def ensure_manifests(
    session: Session,
    manifests: Sequence[EvaluatorManifest],
) -> None:
    repository = EvaluatorManifestRepository(session)

    for manifest in manifests:
        repository.ensure(manifest.manifest_hash, manifest.canonical_payload())


class EvaluationService:
    """Coordinates target construction, evaluator execution and result persistence."""

    def __init__(
        self,
        *,
        session_factory: Callable[
            [], AbstractContextManager[Session]
        ],
        evaluators: Sequence[Evaluator] = (),
        runner: EvaluationRunner | None = None,
        target_builder: EvaluationTargetBuilder | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._evaluator_by_metric: dict[str, Evaluator] = {}

        for evaluator in evaluators:
            metric_name = evaluator.metric_name

            if metric_name in self._evaluator_by_metric:
                raise EvaluationConfigurationError(
                    f"Multiple evaluators are configured for metric '{metric_name}'."
                )

            self._evaluator_by_metric[metric_name] = evaluator

        self._runner = runner or EvaluationRunner()
        self._target_builder = target_builder or EvaluationTargetBuilder()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def evaluate_run(
        self,
        run_id: str,
        *,
        metrics: Sequence[str] | None = None,
        evaluation_run_id: str | None = None,
        case_id: str | None = None,
        criteria: EvaluationCriteria | None = None,
    ) -> list[EvaluationMeasurement]:
        evaluators = self._resolve_evaluators(metrics)

        if case_id is not None and evaluation_run_id is None:
            raise InvalidEvaluationTargetError(
                f"Case '{case_id}' cannot be evaluated "
                "outside an evaluation run."
            )

        with self._session_factory() as session:
            target = self._build_target(
                session,
                run_id=run_id,
                evaluation_run_id=evaluation_run_id,
                case_id=case_id,
                criteria=criteria,
            )

        manifests = [manifest_for(evaluator) for evaluator in evaluators]

        measurements = [
            self._runner.run(evaluator, target)
            for evaluator in evaluators
        ]

        results = [
            measurement_to_result(
                measurement,
                target,
                evaluation_run_id=evaluation_run_id,
                case_id=case_id,
                evaluator_manifest_hash=manifest.manifest_hash,
            )
            for measurement, manifest in zip(measurements, manifests)
        ]

        with self._session_factory() as session:
            run = RunRepository(session).get_required(run_id)
            tenant_id = run.tenant_id

            if evaluation_run_id is not None:
                evaluation_run = EvaluationRunRepository(session).get_required(
                    evaluation_run_id
                )

                if evaluation_run.tenant_id != tenant_id:
                    raise InvalidEvaluationTargetError(
                        "The evaluation run and the observed run do not share "
                        "one tenant."
                    )

            for result in results:
                result.tenant_id = tenant_id

            ensure_manifests(session, manifests)
            EvaluationResultRepository(session).upsert_many(results)

        return measurements

    def start_evaluation_run(
        self,
        evaluation_run_id: str,
    ) -> EvaluationRun:
        with self._session_factory() as session:
            run = EvaluationRunRepository(session).get_required(
                evaluation_run_id
            )

            if run.dataset_version_id is not None:
                try:
                    verify_finalized(session, run.dataset_version_id)
                except DatasetLifecycleError as exc:
                    raise InvalidEvaluationTargetError(str(exc)) from exc

            return EvaluationRunRepository(session).start(
                evaluation_run_id,
                status="running",
                started_at=self._clock(),
            )

    def complete_evaluation_run(
        self,
        evaluation_run_id: str,
    ) -> EvaluationRun:
        return self._finalize_evaluation_run(
            evaluation_run_id,
            status="completed",
        )

    def fail_evaluation_run(
        self,
        evaluation_run_id: str,
    ) -> EvaluationRun:
        return self._finalize_evaluation_run(
            evaluation_run_id,
            status="failed",
        )

    def _finalize_evaluation_run(
        self,
        evaluation_run_id: str,
        *,
        status: str,
    ) -> EvaluationRun:
        with self._session_factory() as session:
            existing_run = EvaluationRunRepository(session).get_required(
                evaluation_run_id
            )
            existing_metrics = existing_run.metrics or {}

            results = EvaluationResultRepository(session).list_for_run(
                evaluation_run_id
            )
            summary = _summarize(results)
            metrics = dict(summary.metrics)

            if EVALUATOR_SET_METRICS_KEY in existing_metrics:
                metrics[EVALUATOR_SET_METRICS_KEY] = existing_metrics[
                    EVALUATOR_SET_METRICS_KEY
                ]

            return EvaluationRunRepository(session).finalize(
                evaluation_run_id,
                status=status,
                completed_at=self._clock(),
                total_cases=summary.total_cases,
                passed_cases=summary.passed_cases,
                failed_cases=summary.failed_cases,
                metrics=metrics,
            )

    def _build_target(
        self,
        session: Session,
        *,
        run_id: str,
        evaluation_run_id: str | None,
        case_id: str | None,
        criteria: EvaluationCriteria | None,
    ) -> EvaluationTarget:
        run = RunRepository(session).get_required(run_id)
        events = EventRepository(session).list_all_for_run(
            run_id, registered_only=True
        )

        evaluation_run = None

        if evaluation_run_id is not None:
            evaluation_run = EvaluationRunRepository(session).get_required(
                evaluation_run_id
            )

            if evaluation_run.dataset_version_id is not None:
                dataset_version = session.get(
                    DatasetVersion, evaluation_run.dataset_version_id
                )

                if (
                    dataset_version is None
                    or not is_finalized(dataset_version)
                ):
                    raise InvalidEvaluationTargetError(
                        f"Dataset version "
                        f"'{evaluation_run.dataset_version_id}' is not "
                        "finalized; it cannot be evaluated."
                    )

        resolved_criteria = criteria
        question: str | None = None

        if case_id is not None:
            case = EvaluationCaseRepository(session).get_required(case_id)

            if (
                evaluation_run is not None
                and evaluation_run.dataset_version_id is not None
                and case.dataset_version_id
                != evaluation_run.dataset_version_id
            ):
                raise InvalidEvaluationTargetError(
                    f"Case '{case_id}' does not belong to the dataset "
                    f"version of evaluation run '{evaluation_run_id}'."
                )

            question = _question_of_case(run, events, case)

            if resolved_criteria is None:
                resolved_criteria = self._target_builder.criteria_from_case(
                    case
                )

        if question is None:
            return self._target_builder.build(run, events, resolved_criteria)

        return self._target_builder.build(
            run,
            events,
            resolved_criteria,
            question=question,
        )

    def _resolve_evaluators(
        self,
        metrics: Sequence[str] | None,
    ) -> list[Evaluator]:
        if metrics is None:
            evaluators = list(self._evaluator_by_metric.values())

            if not evaluators:
                raise EvaluationConfigurationError(
                    "No evaluators are configured."
                )

            return evaluators

        resolved: list[Evaluator] = []

        for metric_name in metrics:
            evaluator = self._evaluator_by_metric.get(metric_name)

            if evaluator is None:
                raise EvaluationConfigurationError(
                    f"No evaluator is configured for metric '{metric_name}'."
                )

            resolved.append(evaluator)

        if not resolved:
            raise EvaluationConfigurationError(
                "No evaluation metrics were requested."
            )

        return resolved



