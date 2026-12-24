"""Deterministic reliability evidence for one release execution.

This annex answers a different question from the release policy: *what did each
reliability layer establish, and what did it not establish?* It is assembled
from persisted state, stored inside the evidence snapshot, and exposed read-only.
It is deliberately not a policy verdict.

The annex preserves distinctions that are easy to erase:

* a dataset quality ``FAIL`` is a finding, not a release outcome;
* no persisted comparison means the statistical layer did not establish
  comparability, not that no regression exists;
* no detector signal means no signal was emitted, not that no anomaly or drift
  exists;
* an evaluation baseline and a monitoring baseline are different evidence
  objects, and the latter has no implemented persistent store.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ai_eval_platform.datasets.lifecycle import compute_content_hash, verify_finalized
from ai_eval_platform.datasets.quality import (
    DatasetQualityReport,
    evaluate_dataset_quality,
    resolve_profile,
)
from ai_eval_platform.datasets.status import lifecycle_status
from ai_eval_platform.storage.models import EvaluationRun
from ai_eval_platform.storage.repositories import (
    DatasetVersionRepository,
    EvaluationCaseRepository,
    EvaluationRunRepository,
    PersistedPlanExecutionRepository,
    PersistedSignalRepository,
)

from .comparison_evidence import persisted_comparisons
from .evidence_validation import ValidatedEvidenceReport
from .matrix import (
    SUCCESS_STATUSES,
    ComponentKind,
    ComponentStatus,
    ExpectedEvaluationMatrix,
)

RELIABILITY_EVIDENCE_SCHEMA_VERSION = "1.0"
DEFAULT_QUALITY_PROFILE = "general"


class ReliabilityEvidenceError(ValueError):
    """Reliability evidence is missing, malformed, or no longer reproduces."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "reliability.evidence",
    ) -> None:
        self.code = code
        super().__init__(message)


class EvidenceAvailability(StrEnum):
    """Whether an evidence source was available for this execution."""

    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    INCOMPLETE = "incomplete"
    NOT_APPLICABLE = "not_applicable"


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DatasetQualityEvidence(_FrozenModel):
    """Quality evidence for one selected dataset version.

    ``content_hash`` is the hash recomputed while assembling the annex. The
    stored hash is recorded separately so a reader can see that the evidence
    was checked against the dataset lifecycle rather than merely copied from a
    column.
    """

    dataset_version_id: str = Field(min_length=1)
    dataset_id: str = Field(min_length=1)
    lifecycle_state: str = Field(min_length=1)
    content_hash: str = Field(min_length=1)
    stored_content_hash: str | None = None
    content_hash_matches: bool
    quality: DatasetQualityReport
    evidence_hash: str = Field(min_length=1)


class ComparisonEvidence(_FrozenModel):
    """One persisted statistical comparison relevant to the execution."""

    differential_analysis_id: str = Field(min_length=1)
    analysis_id: str = Field(min_length=1)
    baseline_evaluation_run_id: str = Field(min_length=1)
    candidate_evaluation_run_id: str = Field(min_length=1)
    dataset_lineage_status: str = Field(min_length=1)
    alpha: float | None = None
    metric_statuses: dict[str, str] = Field(default_factory=dict)
    regressed_metrics: tuple[str, ...] = ()


class StatisticalEvidence(_FrozenModel):
    """What the persisted statistical layer established, or did not."""

    status: EvidenceAvailability
    comparison_count: int = Field(ge=0)
    comparisons: tuple[ComparisonEvidence, ...] = ()
    regressed_metrics: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()


class MonitoringComponentEvidence(_FrozenModel):
    """One detector component and the signal output it declared."""

    component_id: str = Field(min_length=1)
    required: bool
    status: str = Field(min_length=1)
    result_ref: str | None = None
    signal_ids: tuple[str, ...] = ()
    signal_types: tuple[str, ...] = ()
    missing_signal_ids: tuple[str, ...] = ()


class MonitoringEvidence(_FrozenModel):
    """Detector evidence without turning silence into a negative finding."""

    status: EvidenceAvailability
    component_count: int = Field(ge=0)
    succeeded_component_count: int = Field(ge=0)
    signal_count: int = Field(ge=0)
    signal_counts: dict[str, int] = Field(default_factory=dict)
    components: tuple[MonitoringComponentEvidence, ...] = ()
    limitations: tuple[str, ...] = ()


class EvaluationEvidenceSummary(_FrozenModel):
    """Evaluation evidence counts and validation outcome for the execution."""

    candidate_run_count: int = Field(ge=0)
    baseline_run_count: int = Field(ge=0)
    candidate_case_count: int = Field(ge=0)
    baseline_case_count: int = Field(ge=0)
    candidate_pass_rate: float | None = None
    baseline_pass_rate: float | None = None
    evidence_validation_status: str = Field(min_length=1)
    evidence_completeness_status: str = Field(min_length=1)


class ReliabilityEvidenceReport(_FrozenModel):
    """The persisted reliability annex for one release execution.

    The annex has no ``overall_status`` or score. Those would invite callers to
    treat concatenated evidence as a release permission. The release decision
    remains the policy engine's output.
    """

    schema_version: str = RELIABILITY_EVIDENCE_SCHEMA_VERSION
    execution_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    candidate_version_id: str = Field(min_length=1)
    baseline_version_id: str | None = None
    quality_profile: str = Field(min_length=1)
    dataset_quality: tuple[DatasetQualityEvidence, ...] = ()
    statistical: StatisticalEvidence
    monitoring: MonitoringEvidence
    evaluation: EvaluationEvidenceSummary
    baseline_management_status: str = Field(min_length=1)
    limitations: tuple[str, ...] = ()
    content_hash: str = Field(min_length=1)

    def verify(self) -> None:
        """Recompute the annex digest and refuse a changed report."""
        expected = _content_hash(
            self.model_dump(mode="json", exclude={"content_hash"})
        )

        if self.content_hash != expected:
            raise ReliabilityEvidenceError(
                f"Reliability evidence for execution '{self.execution_id}' "
                "does not match its recorded content hash.",
                code="reliability.content_hash",
            )


def assemble_reliability_evidence(
    session: Session,
    *,
    execution_id: str,
    plan: Any,
    matrix: ExpectedEvaluationMatrix | None,
    component_states: Mapping[str, Any],
    validation_report: ValidatedEvidenceReport,
    quality_profile: str = DEFAULT_QUALITY_PROFILE,
) -> ReliabilityEvidenceReport:
    """Build the annex from persisted state and current dataset content."""
    execution = PersistedPlanExecutionRepository(session).get_required(execution_id)

    if str(execution.plan_id) != str(plan.plan_id):
        raise ReliabilityEvidenceError(
            f"Execution '{execution_id}' belongs to plan '{execution.plan_id}', "
            f"not '{plan.plan_id}'.",
            code="reliability.plan",
        )

    dataset_quality = _dataset_quality_evidence(
        session,
        plan=plan,
        quality_profile=quality_profile,
    )
    statistical = _statistical_evidence(
        session,
        execution_id=execution_id,
        baseline_version_id=plan.from_agent_version_id,
    )
    monitoring = _monitoring_evidence(
        session,
        matrix=matrix,
        component_states=component_states,
    )
    evaluation = _evaluation_evidence(
        session,
        execution_id=execution_id,
        candidate_version_id=plan.to_agent_version_id,
        baseline_version_id=plan.from_agent_version_id,
        validation_report=validation_report,
    )

    limitations = [
        "This annex is evidence, not a release verdict; the release policy "
        "remains the sole authorization output.",
        "Dataset quality is advisory and is not consumed by a release rule.",
        "A missing statistical comparison means comparability was not "
        "established; it does not mean there is no regression.",
        "No detector signal is not equivalent to a calibrated no-anomaly or "
        "no-drift finding.",
        "Monitoring baseline lifecycle and versioning are not implemented; "
        "the evaluation baseline is a different evidence object.",
    ]
    if not dataset_quality:
        limitations.append(
            "The plan selected no dataset version, so dataset quality evidence "
            "is not available."
        )
    if statistical.status is EvidenceAvailability.UNAVAILABLE:
        limitations.append(
            "A baseline was declared, but no persisted comparison exists for "
            "this execution."
        )
    if monitoring.status is EvidenceAvailability.NOT_APPLICABLE:
        limitations.append(
            "No detector component was declared for this execution."
        )

    payload = {
        "schema_version": RELIABILITY_EVIDENCE_SCHEMA_VERSION,
        "execution_id": str(execution_id),
        "plan_id": str(plan.plan_id),
        "candidate_version_id": str(plan.to_agent_version_id),
        "baseline_version_id": (
            str(plan.from_agent_version_id)
            if plan.from_agent_version_id is not None
            else None
        ),
        "quality_profile": resolve_profile(quality_profile).name
        + "@"
        + resolve_profile(quality_profile).version,
        "dataset_quality": [
            item.model_dump(mode="json") for item in dataset_quality
        ],
        "statistical": statistical.model_dump(mode="json"),
        "monitoring": monitoring.model_dump(mode="json"),
        "evaluation": evaluation.model_dump(mode="json"),
        "baseline_management_status": "not_implemented",
        "limitations": limitations,
    }
    payload["content_hash"] = _content_hash(payload)

    return ReliabilityEvidenceReport.model_validate(payload)


def reliability_evidence_from_snapshot(snapshot: Any) -> ReliabilityEvidenceReport:
    """Read and verify the annex carried by an evidence snapshot."""
    context = snapshot.context or {}
    raw = context.get("reliability_evidence")

    if not isinstance(raw, dict):
        raise ReliabilityEvidenceError(
            f"Evidence snapshot '{snapshot.execution_id}' has no reliability "
            "evidence annex.",
            code="reliability.missing",
        )

    report = ReliabilityEvidenceReport.model_validate(raw)
    report.verify()

    recorded_hash = context.get("reliability_evidence_hash")

    if recorded_hash != report.content_hash:
        raise ReliabilityEvidenceError(
            f"Evidence snapshot '{snapshot.execution_id}' carries a reliability "
            "annex hash that does not match its context.",
            code="reliability.context_hash",
        )

    if report.execution_id != snapshot.execution_id:
        raise ReliabilityEvidenceError(
            f"Reliability evidence belongs to execution '{report.execution_id}', "
            f"not '{snapshot.execution_id}'.",
            code="reliability.execution",
        )

    if report.plan_id != snapshot.plan_id:
        raise ReliabilityEvidenceError(
            f"Reliability evidence belongs to plan '{report.plan_id}', not "
            f"'{snapshot.plan_id}'.",
            code="reliability.plan",
        )

    return report


def verify_reliability_evidence(
    session: Session,
    report: ReliabilityEvidenceReport,
) -> None:
    """Re-derive dataset quality and hash evidence before a decision.

    The snapshot hash proves the annex was not edited. This second check proves
    the dataset content described by the annex is still the content persisted
    now. Both are required: a self-consistent report can still be stale.
    """
    report.verify()

    for item in report.dataset_quality:
        try:
            version = verify_finalized(session, item.dataset_version_id)
        except Exception as exc:
            raise ReliabilityEvidenceError(
                f"Dataset version '{item.dataset_version_id}' can no longer "
                f"support its quality evidence: {exc}",
                code=f"reliability.dataset:{item.dataset_version_id}",
            ) from exc

        cases = EvaluationCaseRepository(session).list_for_dataset(
            item.dataset_version_id
        )
        current_hash = compute_content_hash(cases)

        if current_hash != item.content_hash:
            raise ReliabilityEvidenceError(
                f"Dataset version '{item.dataset_version_id}' content changed "
                "after the reliability annex was recorded.",
                code=f"reliability.dataset:{item.dataset_version_id}",
            )

        if version.content_hash != current_hash:
            raise ReliabilityEvidenceError(
                f"Dataset version '{item.dataset_version_id}' stored hash does "
                "not match its current content.",
                code=f"reliability.dataset:{item.dataset_version_id}",
            )

        profile = (
            f"{item.quality.profile_name}@{item.quality.profile_version}"
        )
        current_quality = evaluate_dataset_quality(
            cases,
            dataset_version_id=item.dataset_version_id,
            dataset_id=item.dataset_id,
            lifecycle_state=lifecycle_status(version),
            profile=profile,
        )
        current_quality_hash = _content_hash(
            current_quality.model_dump(mode="json")
        )

        if current_quality_hash != item.evidence_hash:
            raise ReliabilityEvidenceError(
                f"Dataset quality evidence for '{item.dataset_version_id}' no "
                "longer reproduces from current content.",
                code=f"reliability.quality:{item.dataset_version_id}",
            )


def _dataset_quality_evidence(
    session: Session,
    *,
    plan: Any,
    quality_profile: str,
) -> tuple[DatasetQualityEvidence, ...]:
    selected = sorted(plan.selected_dataset_version_ids)
    if not selected:
        return ()

    cases_repository = EvaluationCaseRepository(session)
    evidence: list[DatasetQualityEvidence] = []

    for dataset_version_id in selected:
        version = verify_finalized(session, dataset_version_id)
        cases = cases_repository.list_for_dataset(dataset_version_id)
        content_hash = compute_content_hash(cases)
        quality = evaluate_dataset_quality(
            cases,
            dataset_version_id=dataset_version_id,
            dataset_id=str(version.dataset_id),
            lifecycle_state=lifecycle_status(version),
            profile=quality_profile,
        )
        evidence.append(
            DatasetQualityEvidence(
                dataset_version_id=dataset_version_id,
                dataset_id=str(version.dataset_id),
                lifecycle_state=lifecycle_status(version),
                content_hash=content_hash,
                stored_content_hash=version.content_hash,
                content_hash_matches=version.content_hash == content_hash,
                quality=quality,
                evidence_hash=_content_hash(quality.model_dump(mode="json")),
            )
        )

    return tuple(evidence)


def _statistical_evidence(
    session: Session,
    *,
    execution_id: str,
    baseline_version_id: str | None,
) -> StatisticalEvidence:
    if baseline_version_id is None:
        return StatisticalEvidence(
            status=EvidenceAvailability.NOT_APPLICABLE,
            comparison_count=0,
            limitations=(
                "The plan declares no baseline version, so no baseline-versus-"
                "candidate comparison is applicable.",
            ),
        )

    comparisons = persisted_comparisons(session, execution_id=execution_id)

    if not comparisons:
        return StatisticalEvidence(
            status=EvidenceAvailability.UNAVAILABLE,
            comparison_count=0,
            limitations=(
                "No comparison was persisted for both evaluation runs of this "
                "execution; absence of a regression label is not evidence of no "
                "regression.",
            ),
        )

    records: list[ComparisonEvidence] = []
    regressions: set[str] = set()

    for comparison in comparisons:
        statuses = {
            metric["metric_name"]: str(metric.get("status"))
            for metric in comparison.metrics
            if isinstance(metric, dict)
            and isinstance(metric.get("metric_name"), str)
            and metric["metric_name"].strip()
        }
        regressions.update(comparison.regressed_metrics)
        records.append(
            ComparisonEvidence(
                differential_analysis_id=comparison.differential_analysis_id,
                analysis_id=comparison.analysis_id,
                baseline_evaluation_run_id=(
                    comparison.baseline_evaluation_run_id
                ),
                candidate_evaluation_run_id=(
                    comparison.candidate_evaluation_run_id
                ),
                dataset_lineage_status=comparison.dataset_lineage_status,
                alpha=comparison.alpha,
                metric_statuses=statuses,
                regressed_metrics=comparison.regressed_metrics,
            )
        )

    return StatisticalEvidence(
        status=EvidenceAvailability.AVAILABLE,
        comparison_count=len(records),
        comparisons=tuple(records),
        regressed_metrics=tuple(sorted(regressions)),
        limitations=tuple(
            limitation
            for comparison in comparisons
            for limitation in comparison.limitations
        ),
    )


def _monitoring_evidence(
    session: Session,
    *,
    matrix: ExpectedEvaluationMatrix | None,
    component_states: Mapping[str, Any],
) -> MonitoringEvidence:
    if matrix is None:
        return MonitoringEvidence(
            status=EvidenceAvailability.NOT_APPLICABLE,
            component_count=0,
            succeeded_component_count=0,
            signal_count=0,
            limitations=(
                "No expected-evaluation matrix was available, so detector "
                "components cannot be enumerated.",
            ),
        )

    detector_components = [
        component
        for component in matrix.components
        if component.kind is ComponentKind.DETECTOR
    ]

    if not detector_components:
        return MonitoringEvidence(
            status=EvidenceAvailability.NOT_APPLICABLE,
            component_count=0,
            succeeded_component_count=0,
            signal_count=0,
            limitations=(
                "No detector component was declared for this execution.",
            ),
        )

    signals = PersistedSignalRepository(session)
    entries: list[MonitoringComponentEvidence] = []
    signal_counts: dict[str, int] = {}
    all_signal_ids: set[str] = set()
    succeeded = 0

    for component in detector_components:
        state = component_states.get(component.component_id)
        status = _status_value(
            _read(state, "status", ComponentStatus.MISSING.value)
        )
        signal_ids = tuple(
            sorted(str(item) for item in (_read(state, "output_signal_ids", ()) or ()))
        )
        signal_types: list[str] = []
        missing: list[str] = []

        for signal_id in signal_ids:
            all_signal_ids.add(signal_id)
            row = signals.get(signal_id)

            if row is None:
                missing.append(signal_id)
                continue

            signal_type = str(row.signal_type)
            signal_types.append(signal_type)
            signal_counts[signal_type] = signal_counts.get(signal_type, 0) + 1

        if status in {item.value for item in SUCCESS_STATUSES}:
            succeeded += 1

        entries.append(
            MonitoringComponentEvidence(
                component_id=component.component_id,
                required=component.required,
                status=status,
                result_ref=_read(state, "result_ref"),
                signal_ids=signal_ids,
                signal_types=tuple(sorted(signal_types)),
                missing_signal_ids=tuple(sorted(missing)),
            )
        )

    required = [entry for entry in entries if entry.required]
    required_failed = any(
        entry.status not in {item.value for item in SUCCESS_STATUSES}
        for entry in required
    )
    missing_signals = any(entry.missing_signal_ids for entry in entries)
    optional_incomplete = any(
        entry.status not in {item.value for item in SUCCESS_STATUSES}
        for entry in entries
        if not entry.required
    )

    if required_failed:
        availability = EvidenceAvailability.UNAVAILABLE
    elif missing_signals or optional_incomplete:
        availability = EvidenceAvailability.INCOMPLETE
    else:
        availability = EvidenceAvailability.AVAILABLE

    return MonitoringEvidence(
        status=availability,
        component_count=len(entries),
        succeeded_component_count=succeeded,
        signal_count=len(all_signal_ids),
        signal_counts=signal_counts,
        components=tuple(entries),
        limitations=(
            "Monitoring evidence records components and emitted signals, not "
            "every detector assessment outcome.",
            "No emitted signal does not prove that no anomaly or drift exists.",
            "A detector signal is an observation, not an incident conclusion.",
        ),
    )


def _evaluation_evidence(
    session: Session,
    *,
    execution_id: str,
    candidate_version_id: str,
    baseline_version_id: str | None,
    validation_report: ValidatedEvidenceReport,
) -> EvaluationEvidenceSummary:
    execution = PersistedPlanExecutionRepository(session).get_required(execution_id)
    runs = EvaluationRunRepository(session)

    candidate_runs: list[EvaluationRun] = []
    baseline_runs: list[EvaluationRun] = []

    for run_id in execution.evaluation_run_ids or ():
        run = runs.get(str(run_id))

        if run is None:
            continue
        if run.agent_version_id == candidate_version_id:
            candidate_runs.append(run)
        elif baseline_version_id is not None and run.agent_version_id == baseline_version_id:
            baseline_runs.append(run)

    def _counts(rows: list[EvaluationRun]) -> tuple[int, int, float | None]:
        total = sum(int(row.total_cases or 0) for row in rows)
        passed = sum(int(row.passed_cases or 0) for row in rows)
        return total, passed, (passed / total if total else None)

    candidate_total, _candidate_passed, candidate_rate = _counts(candidate_runs)
    baseline_total, _baseline_passed, baseline_rate = _counts(baseline_runs)

    return EvaluationEvidenceSummary(
        candidate_run_count=len(candidate_runs),
        baseline_run_count=len(baseline_runs),
        candidate_case_count=candidate_total,
        baseline_case_count=baseline_total,
        candidate_pass_rate=candidate_rate,
        baseline_pass_rate=baseline_rate,
        evidence_validation_status=validation_report.evidence_validation_status,
        evidence_completeness_status=validation_report.completeness_status,
    )


def _read(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _status_value(value: Any) -> str:
    if isinstance(value, ComponentStatus):
        return value.value
    return str(value)


def _content_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


__all__ = [
    "DEFAULT_QUALITY_PROFILE",
    "RELIABILITY_EVIDENCE_SCHEMA_VERSION",
    "ComparisonEvidence",
    "DatasetQualityEvidence",
    "EvaluationEvidenceSummary",
    "EvidenceAvailability",
    "MonitoringComponentEvidence",
    "MonitoringEvidence",
    "ReliabilityEvidenceError",
    "ReliabilityEvidenceReport",
    "StatisticalEvidence",
    "assemble_reliability_evidence",
    "reliability_evidence_from_snapshot",
    "verify_reliability_evidence",
]
