"""Stages that the orchestrator executes against real components.

Every stage here delegates to an existing implementation; none of them
re-implements detector logic, analysis, RCA or gate semantics:

===================  ==================================================
component            delegate
===================  ==================================================
detector:<name>      ``monitoring.orchestration.runner.execute_detector``
analysis:relationship ``analysis.relationship_service``
analysis:statistical ``statistics.evaluation.EvaluationStatisticsService``
memory_gate          ``memory.gate.MemoryGate``
ci                   ``root_cause.evidence.artifact_from_cicd``
rca                  ``root_cause.analyzer.RCAAnalyzer`` + persistence
===================  ==================================================

A stage reports an explicit :class:`ComponentOutcome`. It never reports
``SUCCEEDED`` for work it did not durably produce, and "nothing was found" is
``SUCCEEDED_NO_FINDINGS`` rather than a failure.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from pydantic import BaseModel

from ai_eval_platform.analysis.relationship_service import (
    RelationshipAnalysisService,
)
from ai_eval_platform.evaluation.domain import (
    EvaluationStatus,
    measurement_status,
)
from ai_eval_platform.evaluation.metric_semantics import semantics_for
from ai_eval_platform.memory.gate import MemoryGate
from ai_eval_platform.monitoring.detectors.base import Detector
from ai_eval_platform.monitoring.orchestration.runner import (
    DetectorOutcome,
    execute_detector,
)
from ai_eval_platform.planning.domain import EvaluationPlan
from ai_eval_platform.release.matrix import ComponentKind, ComponentStatus
from ai_eval_platform.root_cause.analyzer import RCAAnalyzer
from ai_eval_platform.root_cause.domain import InvestigationScope
from ai_eval_platform.root_cause.evidence import RCAArtifact, artifact_from_cicd
from ai_eval_platform.root_cause.service import RCAReportService
from ai_eval_platform.routing.models import DatasetSelection
from ai_eval_platform.statistics.comparison import (
    ComparisonConfig,
    EvaluationRunComparisonService,
    MetricRequest,
)
from ai_eval_platform.statistics.evaluation import (
    EvaluationMetricStatistics,
    EvaluationStatisticsService,
)
from ai_eval_platform.storage.models import Analysis, PersistedSignal
from ai_eval_platform.storage.repositories import (
    AnalysisRepository,
    EvaluationResultRepository,
    EvaluationRunRepository,
    PersistedSignalRepository,
    RootCauseAnalysisRepository,
)

from .requirements import (
    CI_COMPONENT_ID,
    MEMORY_GATE_COMPONENT_ID,
    RCA_COMPONENT_ID,
    RELATIONSHIP_COMPONENT_ID,
    STATISTICAL_COMPONENT_ID,
    detector_component_id,
)
from .signals import persist_detector_signals

MAX_EVIDENCE_REFERENCES = 256


@dataclass(frozen=True)
class StageContext:
    """Everything a stage may consume about the run it belongs to."""

    plan: EvaluationPlan
    execution_id: str
    evaluation_run_ids: tuple[str, ...]
    agent_id: str
    change_context: Mapping[str, Any] = field(default_factory=dict)
    detected_at: datetime | None = None


@dataclass(frozen=True)
class ComponentOutcome:
    """What one stage produced, in the matrix's vocabulary."""

    component_id: str
    status: ComponentStatus
    result_ref: str | None = None
    output_signal_ids: tuple[str, ...] = ()
    evidence_references: tuple[str, ...] = ()
    error_category: str | None = None
    summary: str | None = None
    #: In-memory summary for downstream correlation (RCA). Never treated as
    #: persisted evidence; the barrier validates ``result_ref`` and the stored
    #: signal/reference ids instead.
    attributes: dict[str, Any] = field(default_factory=dict)


class Stage(Protocol):
    component_id: str
    kind: ComponentKind

    def run(
        self,
        context: StageContext,
        outcomes: Mapping[str, ComponentOutcome],
    ) -> ComponentOutcome: ...

    #: Optional. A stage whose RCA-correlation attributes cannot be recovered
    #: from persisted state may expose them to a resumed run. Stages without it
    #: are replayed with the identifiers that were persisted.
    # def replay_attributes(self) -> dict[str, Any]: ...


def _digest(payload: Any) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


# ---------------------------------------------------------------------------
# Stage A — detectors
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DetectorBinding:
    """A detector plus the input builder for the run being orchestrated."""

    name: str
    detector: Detector
    input_factory: Callable[[StageContext], BaseModel | None]

    @property
    def component_id(self) -> str:
        return detector_component_id(self.name)


class DetectorStage:
    """Runs one detector, persists its signals, then reports the outcome."""

    kind = ComponentKind.DETECTOR

    def __init__(self, binding: DetectorBinding, session_factory: Any) -> None:
        self._binding = binding
        self._session_factory = session_factory
        self.component_id = binding.component_id

    def run(
        self,
        context: StageContext,
        outcomes: Mapping[str, ComponentOutcome],
    ) -> ComponentOutcome:
        detector = self._binding.detector
        input_data = self._binding.input_factory(context)

        if input_data is None:
            return ComponentOutcome(
                component_id=self.component_id,
                status=ComponentStatus.SKIPPED,
                error_category="NoDetectorInput",
                summary=(
                    f"No input could be constructed for detector "
                    f"'{self._binding.name}' in this run."
                ),
            )

        run = execute_detector(detector, input_data, context.agent_id)

        result_ref = f"detector-run:{self._binding.name}:{context.execution_id}"

        if run.outcome is DetectorOutcome.SIGNALS:
            with self._session_factory() as session:
                signal_ids = persist_detector_signals(
                    session,
                    detector_name=self._binding.name,
                    agent_id=context.agent_id,
                    signals=run.signals,
                )
            return ComponentOutcome(
                component_id=self.component_id,
                status=ComponentStatus.SUCCEEDED,
                result_ref=result_ref,
                output_signal_ids=signal_ids[:MAX_EVIDENCE_REFERENCES],
                summary=(
                    f"Detector '{self._binding.name}' produced "
                    f"{len(signal_ids)} signal(s)."
                ),
                attributes={"signal_count": len(signal_ids)},
            )

        if run.outcome in {
            DetectorOutcome.NO_FINDING,
            DetectorOutcome.NO_DATA,
            DetectorOutcome.INSUFFICIENT_SAMPLES,
        }:
            # A detector that ran and found nothing is a completed detection,
            # not a failure. The reason is preserved so "no data" stays
            # distinguishable from "no finding".
            return ComponentOutcome(
                component_id=self.component_id,
                status=ComponentStatus.SUCCEEDED_NO_FINDINGS,
                result_ref=result_ref,
                summary=(
                    f"Detector '{self._binding.name}' completed with outcome "
                    f"'{run.outcome.value}'."
                    + (f" Reason: {run.reason}" if run.reason else "")
                ),
                attributes={"detector_outcome": run.outcome.value},
            )

        if run.outcome is DetectorOutcome.DISABLED:
            return ComponentOutcome(
                component_id=self.component_id,
                status=ComponentStatus.SKIPPED,
                error_category="DetectorDisabled",
                summary=(
                    f"Detector '{self._binding.name}' is disabled by its policy."
                ),
            )

        category = (
            "DetectorInputError"
            if run.outcome
            in {DetectorOutcome.INVALID_INPUT, DetectorOutcome.CONFIGURATION_ERROR}
            else "DetectorFailure"
        )

        return ComponentOutcome(
            component_id=self.component_id,
            status=ComponentStatus.FAILED,
            error_category=category,
            summary=(
                f"Detector '{self._binding.name}' failed with outcome "
                f"'{run.outcome.value}'."
                + (f" Reason: {run.reason}" if run.reason else "")
            ),
        )


# ---------------------------------------------------------------------------
# Stage B — analysis
# ---------------------------------------------------------------------------


class RelationshipStage:
    """Relationship analysis over this agent's persisted evidence."""

    kind = ComponentKind.RELATIONSHIP_ANALYSIS
    component_id = RELATIONSHIP_COMPONENT_ID

    def __init__(self, session_factory: Any) -> None:
        self._session_factory = session_factory

    def run(
        self,
        context: StageContext,
        outcomes: Mapping[str, ComponentOutcome],
    ) -> ComponentOutcome:
        try:
            with self._session_factory() as session:
                result = RelationshipAnalysisService(session).analyze_subject(
                    domain="evaluation",
                    subject_type="agent_version",
                    subject_id=context.plan.to_agent_version_id,
                )
        except Exception as exc:  # noqa: BLE001 - reported, not swallowed
            return ComponentOutcome(
                component_id=self.component_id,
                status=ComponentStatus.FAILED,
                error_category="RelationshipAnalysisError",
                summary=f"Relationship analysis failed: {type(exc).__name__}.",
            )

        references = tuple(
            f"relationship:{relationship.relationship_id}"
            for relationship in result.relationships
        )[:MAX_EVIDENCE_REFERENCES]

        return ComponentOutcome(
            component_id=self.component_id,
            status=(
                ComponentStatus.SUCCEEDED
                if references
                else ComponentStatus.SUCCEEDED_NO_FINDINGS
            ),
            result_ref=result.analysis_id,
            evidence_references=references,
            summary=(
                f"Relationship analysis persisted '{result.analysis_id}' with "
                f"{len(result.relationships)} relationship(s) over "
                f"{result.evidence_count} evidence record(s)."
            ),
            attributes={
                "relationship_count": len(result.relationships),
                "evidence_count": result.evidence_count,
            },
        )


@dataclass(frozen=True)
class _RunComparisonOutcome:
    """What the baseline-versus-candidate comparison contributed, if anything."""

    attempted: bool
    analysis_id: str | None = None
    differential_analysis_id: str | None = None
    statuses: dict[str, str] = field(default_factory=dict)
    limitations: tuple[str, ...] = ()

    def attributes(self) -> dict[str, Any]:
        return {
            "comparison_attempted": self.attempted,
            "comparison_analysis_id": self.analysis_id,
            "comparison_differential_analysis_id": self.differential_analysis_id,
            "comparison_statuses": dict(self.statuses),
            "comparison_limitations": list(self.limitations),
        }


class StatisticalStage:
    """Per-run metric summaries plus the baseline-versus-candidate comparison.

    Descriptive summaries alone establish no comparison: they say what one run
    looked like. The comparative half of the statistics package
    (:class:`EvaluationRunComparisonService` — Mann-Whitney U, a bootstrap
    confidence interval for the median difference, the rank-biserial effect
    size and the Holm multiple-testing correction) had no production caller, so
    a regression it can compute could never be persisted, correlated by RCA, or
    seen by an operator.

    A comparison is attempted only when comparability can actually be
    established: two distinct *completed* evaluation runs that resolve to the
    plan's baseline and candidate versions and share one dataset version. When
    that does not hold, the stage records the reason it did not compare — an
    incomparable pair is not evidence of "no difference" — and still reports
    the descriptive summaries it did produce.
    """

    kind = ComponentKind.STATISTICAL_ANALYSIS
    component_id = STATISTICAL_COMPONENT_ID

    def __init__(
        self,
        session_factory: Any,
        *,
        comparison_config: ComparisonConfig | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._comparison_config = comparison_config or ComparisonConfig()

    def run(
        self,
        context: StageContext,
        outcomes: Mapping[str, ComponentOutcome],
    ) -> ComponentOutcome:
        summaries: list[EvaluationMetricStatistics] = []
        comparison = _RunComparisonOutcome(False)

        try:
            with self._session_factory() as session:
                service = EvaluationStatisticsService(session)
                for evaluation_run_id in context.evaluation_run_ids:
                    summaries.extend(
                        service.summarize_evaluation_run(evaluation_run_id)
                    )
                comparison = self._compare(session, context)
        except Exception as exc:  # noqa: BLE001
            return ComponentOutcome(
                component_id=self.component_id,
                status=ComponentStatus.FAILED,
                error_category="StatisticalAnalysisError",
                summary=f"Statistical analysis failed: {type(exc).__name__}.",
            )

        references = tuple(
            f"statistics:{item.evaluation_run_id}:{item.metric_name}"
            for item in summaries
        )
        if comparison.differential_analysis_id:
            references = references + (
                f"differential:{comparison.differential_analysis_id}",
            )
        references = references[:MAX_EVIDENCE_REFERENCES]

        digest_payload: dict[str, Any] = {
            "summaries": [
                {
                    "run": item.evaluation_run_id,
                    "metric": item.metric_name,
                    "count": item.score_observation_count,
                    "pass_rate": item.pass_rate,
                }
                for item in summaries
            ]
        }
        if comparison.attempted:
            digest_payload["comparison"] = dict(comparison.statuses)
        digest = _digest(digest_payload)

        comparison_note = ""
        if comparison.attempted:
            comparison_note = (
                f" Compared the baseline and candidate runs across "
                f"{len(comparison.statuses)} metric(s) "
                f"({', '.join(f'{name}={status}' for name, status in sorted(comparison.statuses.items()))})."
            )
        elif comparison.limitations:
            comparison_note = f" {comparison.limitations[0]}"

        return ComponentOutcome(
            component_id=self.component_id,
            status=(
                ComponentStatus.SUCCEEDED
                if summaries
                else ComponentStatus.SUCCEEDED_NO_FINDINGS
            ),
            result_ref=f"statistics:{digest[:32]}",
            evidence_references=references,
            summary=(
                f"Computed {len(summaries)} metric summar"
                f"{'y' if len(summaries) == 1 else 'ies'} across "
                f"{len(context.evaluation_run_ids)} evaluation run(s)."
                + comparison_note
            ),
            attributes={
                "metric_count": len(summaries),
                "pass_rates": {
                    f"{item.evaluation_run_id}:{item.metric_name}": item.pass_rate
                    for item in summaries
                },
                **comparison.attributes(),
            },
        )

    def _compare(self, session: Any, context: StageContext) -> _RunComparisonOutcome:
        """Persist the comparison when the two runs are actually comparable.

        Raises only when a comparison whose preconditions *do* hold fails; a
        pair that cannot be compared returns the reason instead, so the
        component neither invents a comparison nor fails for lacking one.
        """
        plan = context.plan
        run_ids = tuple(dict.fromkeys(context.evaluation_run_ids))
        if len(run_ids) < 2:
            return _RunComparisonOutcome(
                False,
                limitations=(
                    "No cross-run comparison was attempted: fewer than two "
                    "evaluation runs are attached to this execution.",
                ),
            )

        runs = EvaluationRunRepository(session)
        baseline = candidate = None
        for run_id in run_ids:
            row = runs.get(run_id)
            if row is None:
                continue
            if row.agent_version_id == plan.from_agent_version_id:
                baseline = row
            elif row.agent_version_id == plan.to_agent_version_id:
                candidate = row

        if (
            baseline is None
            or candidate is None
            or baseline.evaluation_run_id == candidate.evaluation_run_id
        ):
            return _RunComparisonOutcome(
                False,
                limitations=(
                    "No cross-run comparison was attempted: the execution's "
                    "evaluation runs do not resolve to a distinct baseline "
                    "and candidate version of this plan.",
                ),
            )

        for label, run in (("baseline", baseline), ("candidate", candidate)):
            if run.status != "completed":
                return _RunComparisonOutcome(
                    False,
                    limitations=(
                        "No cross-run comparison was attempted: the "
                        f"{label} evaluation run "
                        f"'{run.evaluation_run_id}' has status '{run.status}', "
                        "and only completed runs are comparable.",
                    ),
                )

        if (
            not baseline.dataset_version_id
            or baseline.dataset_version_id != candidate.dataset_version_id
        ):
            detail = (
                "is missing on at least one run"
                if not baseline.dataset_version_id
                or not candidate.dataset_version_id
                else "differs between the runs"
            )
            return _RunComparisonOutcome(
                False,
                limitations=(
                    "No cross-run comparison was attempted: dataset version "
                    f"lineage {detail}, so comparability was not established.",
                ),
            )

        requests, skipped = self._metric_requests(session, plan, baseline, candidate)
        limitations = tuple(skipped)
        if not requests:
            return _RunComparisonOutcome(
                False,
                limitations=limitations
                + (
                    "No cross-run comparison was attempted: no metric "
                    "declared by the plan has bounded case-level scores in "
                    "both evaluation runs.",
                ),
            )

        service = EvaluationRunComparisonService(session)
        comparison = service.compare_runs(
            baseline.evaluation_run_id,
            candidate.evaluation_run_id,
            requests,
            config=self._comparison_config,
        )
        analysis, differential = service.save(comparison)

        return _RunComparisonOutcome(
            True,
            analysis_id=analysis.analysis_id,
            differential_analysis_id=differential.differential_analysis_id,
            statuses={
                metric.metric_name: metric.status for metric in comparison.metrics
            },
            limitations=limitations + comparison.limitations,
        )

    @staticmethod
    def _metric_requests(
        session: Any,
        plan: EvaluationPlan,
        baseline: Any,
        candidate: Any,
    ) -> tuple[tuple[MetricRequest, ...], tuple[str, ...]]:
        """One request per declared metric that is a score in both runs.

        The direction comes from the metric-semantics registry, never from a
        hard-coded list: a metric whose number is not a bounded score (latency)
        cannot participate in a score comparison, and a metric with no scored
        observations on one side would make the comparison refuse the pair.
        """
        results = EvaluationResultRepository(session)
        baseline_rows = results.list_for_run(baseline.evaluation_run_id)
        candidate_rows = results.list_for_run(candidate.evaluation_run_id)

        def scored_count(rows: Sequence[Any], metric_name: str) -> int:
            return sum(
                1
                for row in rows
                if row.metric_name == metric_name
                and row.case_id is not None
                and row.score is not None
                and measurement_status(row.metrics) is EvaluationStatus.SUCCESS
            )

        declared = sorted(
            {
                metric_name
                for requirement in plan.requirements
                for metric_name in requirement.required_metrics
            }
        )

        requests: list[MetricRequest] = []
        skipped: list[str] = []
        for metric_name in declared:
            semantics = semantics_for(metric_name)
            if semantics is None or not semantics.is_score:
                skipped.append(
                    f"Metric '{metric_name}' has no bounded score semantics and "
                    "was excluded from the cross-run comparison."
                )
                continue
            if not scored_count(baseline_rows, metric_name) or not scored_count(
                candidate_rows, metric_name
            ):
                skipped.append(
                    f"Metric '{metric_name}' has no eligible successful "
                    "case-level scores in both evaluation runs and was "
                    "excluded from the cross-run comparison."
                )
                continue
            requests.append(
                MetricRequest(
                    metric_name=metric_name,
                    observation_unit="case",
                    metric_direction=semantics.direction,
                )
            )

        return tuple(requests), tuple(skipped)


class MemoryGateStage:
    """Memory Gate evaluated against this agent's own history."""

    kind = ComponentKind.MEMORY_GATE
    component_id = MEMORY_GATE_COMPONENT_ID

    def __init__(self, session_factory: Any) -> None:
        self._session_factory = session_factory

    def run(
        self,
        context: StageContext,
        outcomes: Mapping[str, ComponentOutcome],
    ) -> ComponentOutcome:
        selection = _dataset_selection(context.plan)

        try:
            with self._session_factory() as session:
                decision = MemoryGate(session=session).evaluate(
                    agent_id=context.plan.agent_id,
                    agent_type=context.plan.agent_type,
                    change_context=dict(context.change_context),
                    routing_selection=selection,
                )
        except Exception as exc:  # noqa: BLE001
            return ComponentOutcome(
                component_id=self.component_id,
                status=ComponentStatus.FAILED,
                error_category="MemoryGateError",
                summary=f"Memory Gate failed: {type(exc).__name__}.",
            )

        digest = _digest(
            {
                "rationale": decision.rationale,
                "evidence_ids": list(decision.evidence_ids),
                "candidates": [item.test_name for item in decision.candidates],
            }
        )

        return ComponentOutcome(
            component_id=self.component_id,
            status=(
                ComponentStatus.SUCCEEDED
                if decision.candidates
                else ComponentStatus.SUCCEEDED_NO_FINDINGS
            ),
            result_ref=f"memory-gate:{digest[:32]}",
            evidence_references=tuple(decision.evidence_ids)[
                :MAX_EVIDENCE_REFERENCES
            ],
            summary=decision.rationale,
            attributes={
                "candidate_count": len(decision.candidates),
                "history_evidence_count": len(decision.evidence_ids),
                "rationale": decision.rationale,
            },
        )


class CiStage:
    """Collects an externally produced CI result as evidence.

    No CI producer exists in this repository, so this stage reports what it was
    given. With no result configured it is ``SKIPPED`` (and therefore blocks
    only if the matrix marks CI required) rather than inventing a pass.
    """

    kind = ComponentKind.CI_CD
    component_id = CI_COMPONENT_ID

    def __init__(self, *, ci_result: Mapping[str, Any] | None, required: bool) -> None:
        self._ci_result = dict(ci_result) if ci_result is not None else None
        self._required = required

    def replay_attributes(self) -> dict[str, Any]:
        """The CI result is caller-supplied and persisted nowhere.

        A resumed run still holds it, so the RCA correlation attributes survive
        the interruption; without one there is nothing to report.
        """
        if self._ci_result is None:
            return {}
        return {"ci_result": dict(self._ci_result)}

    def run(
        self,
        context: StageContext,
        outcomes: Mapping[str, ComponentOutcome],
    ) -> ComponentOutcome:
        if self._ci_result is None:
            return ComponentOutcome(
                component_id=self.component_id,
                status=(
                    ComponentStatus.FAILED
                    if self._required
                    else ComponentStatus.SKIPPED
                ),
                error_category="MissingCiResult",
                summary=(
                    "No CI result was supplied for this run; CI cannot be "
                    "treated as passed."
                ),
            )

        artifact = artifact_from_cicd(self._ci_result)

        return ComponentOutcome(
            component_id=self.component_id,
            status=ComponentStatus.SUCCEEDED,
            result_ref=str(artifact.source_ref),
            evidence_references=(artifact.artifact_id,),
            summary=(
                f"Collected CI result '{artifact.source_ref}' with decision "
                f"{artifact.attributes.get('decision')!r}."
            ),
            attributes={"ci_result": dict(self._ci_result)},
        )


# ---------------------------------------------------------------------------
# RCA — consumes the upstream outcomes
# ---------------------------------------------------------------------------


class RcaStage:
    """Correlates upstream evidence into one persisted RCA report."""

    kind = ComponentKind.RCA
    component_id = RCA_COMPONENT_ID

    def __init__(
        self,
        session_factory: Any,
        *,
        trigger_type: str = "manual",
        analyzer: RCAAnalyzer | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._trigger_type = trigger_type
        self._analyzer = analyzer or RCAAnalyzer()

    def run(
        self,
        context: StageContext,
        outcomes: Mapping[str, ComponentOutcome],
    ) -> ComponentOutcome:
        investigation_id = f"rca:{context.execution_id}"

        try:
            with self._session_factory() as session:
                existing = RootCauseAnalysisRepository(
                    session
                ).get_by_investigation(investigation_id)

                if existing is not None:
                    # A resumed run reuses its own investigation instead of
                    # minting a second report for the same evidence.
                    return ComponentOutcome(
                        component_id=self.component_id,
                        status=ComponentStatus.SUCCEEDED,
                        result_ref=investigation_id,
                        summary=(
                            f"RCA investigation '{investigation_id}' already "
                            "exists for this execution; reused."
                        ),
                    )

                artifacts, limitations = self._artifacts(session, outcomes, context)

                report = self._analyzer.analyze(
                    investigation_id=investigation_id,
                    trigger_type=self._trigger_type,
                    scope=InvestigationScope(
                        domain="evaluation",
                        subject_type="agent_version",
                        subject_id=context.plan.to_agent_version_id,
                        agent_id=context.plan.agent_id,
                    ),
                    artifacts=artifacts,
                    limitations=limitations,
                )
                RCAReportService(session).persist_report(report)
        except Exception as exc:  # noqa: BLE001
            return ComponentOutcome(
                component_id=self.component_id,
                status=ComponentStatus.FAILED,
                error_category="RCAError",
                summary=f"RCA failed: {type(exc).__name__}.",
            )

        references = tuple(
            artifact_id
            for artifact_id in (
                reference.evidence_id
                for hypothesis in report.hypotheses
                for reference in hypothesis.evidence
            )
        )

        return ComponentOutcome(
            component_id=self.component_id,
            status=(
                ComponentStatus.SUCCEEDED
                if report.hypotheses
                else ComponentStatus.SUCCEEDED_NO_FINDINGS
            ),
            result_ref=investigation_id,
            evidence_references=references[:MAX_EVIDENCE_REFERENCES],
            summary=(
                f"RCA conclusion '{report.conclusion_type}' at "
                f"'{report.conclusion_level}' with "
                f"{len(report.hypotheses)} hypothesis(es)."
            ),
            attributes={
                "conclusion_type": report.conclusion_type,
                "conclusion_level": report.conclusion_level,
                "evidence_fingerprint": report.evidence_fingerprint,
                "hypothesis_count": len(report.hypotheses),
            },
        )

    def _artifacts(
        self,
        session: Any,
        outcomes: Mapping[str, ComponentOutcome],
        context: StageContext,
    ) -> tuple[tuple[RCAArtifact, ...], tuple[str, ...]]:
        """Build the correlation input from what upstream stages produced."""
        artifacts: list[RCAArtifact] = []
        limitations: list[str] = []

        signals = PersistedSignalRepository(session)
        analysis_repository = AnalysisRepository(session)

        for outcome in outcomes.values():
            if outcome.status not in {
                ComponentStatus.SUCCEEDED,
                ComponentStatus.SUCCEEDED_NO_FINDINGS,
            }:
                continue

            for signal_id in outcome.output_signal_ids:
                row = signals.get(signal_id)
                if row is None:
                    limitations.append(
                        f"Signal '{signal_id}' was declared but could not be "
                        "read for correlation."
                    )
                    continue
                artifacts.append(_signal_artifact(row))

            if outcome.component_id == RELATIONSHIP_COMPONENT_ID and outcome.result_ref:
                analysis_row = analysis_repository.get(outcome.result_ref)
                if analysis_row is None:
                    limitations.append(
                        "The relationship analysis row could not be read for "
                        "correlation."
                    )
                else:
                    artifacts.append(_analysis_artifact(analysis_row))

            if (
                outcome.component_id == STATISTICAL_COMPONENT_ID
                and outcome.result_ref
            ):
                artifacts.append(
                    RCAArtifact(
                        artifact_id=f"statistical_analysis:{outcome.result_ref}",
                        source_type="statistical_analysis",
                        source_ref=outcome.result_ref,
                        agent_id=context.plan.agent_id,
                        evaluation_run_id=(
                            context.evaluation_run_ids[0]
                            if context.evaluation_run_ids
                            else None
                        ),
                        attributes=dict(outcome.attributes),
                        limitations=(
                            "A statistical summary describes measured data; it "
                            "does not establish a cause.",
                        ),
                    )
                )

            if (
                outcome.component_id == MEMORY_GATE_COMPONENT_ID
                and outcome.result_ref
            ):
                artifacts.append(
                    RCAArtifact(
                        artifact_id=f"analysis_result:{outcome.result_ref}",
                        source_type="analysis_result",
                        source_ref=outcome.result_ref,
                        agent_id=context.plan.agent_id,
                        attributes=dict(outcome.attributes),
                        limitations=(
                            "The Memory Gate decision is advisory and is not a "
                            "release policy verdict.",
                        ),
                    )
                )

            if outcome.component_id == CI_COMPONENT_ID and outcome.evidence_references:
                ci_result = outcome.attributes.get("ci_result")
                if isinstance(ci_result, Mapping):
                    artifacts.append(artifact_from_cicd(dict(ci_result)))

        if not artifacts:
            limitations.append(
                "No upstream artifact was available for correlation; the "
                "report therefore contains no supported cause."
            )

        return tuple(artifacts), tuple(limitations)


def _signal_artifact(row: PersistedSignal) -> RCAArtifact:
    # SQLite drops tzinfo on read; the stored value is UTC by construction.
    observed_at = row.detected_at
    if observed_at is not None and observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=timezone.utc)

    return RCAArtifact(
        artifact_id=f"signal:{row.signal_id}",
        source_type="signal",
        source_ref=row.signal_id,
        observed_at=observed_at,
        agent_id=row.agent_id,
        run_id=row.run_id,
        evaluation_run_id=row.evaluation_run_id,
        attributes={
            "origin": row.origin,
            "signal_type": row.signal_type,
            "scope": row.scope,
            "payload": dict(row.payload or {}),
            "source_event_id": row.source_event_id,
            "source_observation_id": row.source_observation_id,
            "projection_version": row.projection_version,
            "detector_name": row.detector_name,
        },
        limitations=(
            "A signal indicates an observed condition; it does not by itself "
            "establish a cause.",
        ),
    )


def _analysis_artifact(row: Analysis) -> RCAArtifact:
    return RCAArtifact(
        artifact_id=f"analysis:{row.analysis_id}",
        source_type="analysis_result",
        source_ref=row.analysis_id,
        evaluation_run_id=row.source_evaluation_run_id,
        attributes={
            "analysis_type": row.analysis_type,
            "metrics": dict(row.metrics or {}),
            "summary": row.summary,
        },
        limitations=(
            "A discovered relationship is exploratory and is not proof of "
            "causation.",
        ),
    )


def _dataset_selection(plan: EvaluationPlan) -> DatasetSelection:
    dataset_ids = plan.metadata.get("dataset_ids")
    if not isinstance(dataset_ids, (list, tuple)) or not all(
        isinstance(item, str) and item.strip() for item in dataset_ids
    ):
        dataset_ids = tuple(sorted(plan.selected_dataset_version_ids))

    version_ids = sorted(plan.selected_dataset_version_ids)

    return DatasetSelection(
        dataset_ids=tuple(sorted({str(item) for item in dataset_ids})),
        strategy_name="orchestration",
        dataset_version_id=version_ids[0] if len(version_ids) == 1 else None,
        rationale=(
            "Dataset selection inherited from the persisted evaluation plan.",
        ),
    )


def stages_for(
    *,
    session_factory: Any,
    detectors: Sequence[DetectorBinding] = (),
    ci_result: Mapping[str, Any] | None = None,
    ci_required: bool = False,
    include_relationship: bool = True,
    include_statistical: bool = True,
    include_memory_gate: bool = True,
    include_rca: bool = False,
    trigger_type: str = "manual",
) -> tuple[Stage, ...]:
    """Assemble the stages declared by :class:`OrchestrationRequirements`."""
    stages: list[Stage] = [
        DetectorStage(binding, session_factory) for binding in detectors
    ]

    if include_relationship:
        stages.append(RelationshipStage(session_factory))
    if include_statistical:
        stages.append(StatisticalStage(session_factory))
    if include_memory_gate:
        stages.append(MemoryGateStage(session_factory))
    if ci_result is not None or ci_required:
        stages.append(CiStage(ci_result=ci_result, required=ci_required))
    if include_rca:
        stages.append(RcaStage(session_factory, trigger_type=trigger_type))

    return tuple(stages)


__all__ = [
    "CiStage",
    "ComponentOutcome",
    "DetectorBinding",
    "DetectorStage",
    "MemoryGateStage",
    "RcaStage",
    "RelationshipStage",
    "Stage",
    "StageContext",
    "StatisticalStage",
    "stages_for",
]
