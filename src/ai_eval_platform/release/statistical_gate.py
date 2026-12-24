from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import canonical_json, content_hash
from ai_eval_platform.evaluation.metric_semantics import semantics_for
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.policy.statistical_gate import (
    StatisticalGateEvidence,
    StatisticalGateMetricEvidence,
)
from ai_eval_platform.statistics.paired_gate import (
    GateMetricInput,
    GateMetricResult,
    binary_paired_estimate,
    classify_gate,
    continuous_paired_estimate,
)
from ai_eval_platform.storage.models import EvaluatorManifestRecord
from ai_eval_platform.storage.repositories import (
    EvaluationCaseRepository,
    EvaluationResultRepository,
    EvaluationRunRepository,
    StatisticalGateEvidenceIntegrityError,
    StatisticalGateEvidenceRepository,
)

REPORT_SCHEMA_VERSION = "statistical-gate-report/1"
CONTEXT_KEY = "statistical_gate_evidence"
CONTEXT_HASH_KEY = "statistical_gate_evidence_hash"


class StatisticalGateEvidenceError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


class GateMetricReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_name: str
    scale: Literal["binary", "bounded_continuous"]
    margin: float
    candidate_cases: int = Field(ge=0)
    paired_cases: int = Field(ge=0)
    unpaired_by_reason: dict[str, int]
    unpaired_fraction: float = Field(ge=0.0, le=1.0)
    candidate_evaluator_manifest_hashes: tuple[str, ...]
    baseline_evaluator_manifest_hashes: tuple[str, ...]
    engine_kinds: tuple[str, ...]
    result: dict[str, Any]


class StatisticalGateReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_schema_version: Literal["statistical-gate-report/1"] = REPORT_SCHEMA_VERSION
    execution_id: str
    policy_version: str
    policy_content_hash: str
    candidate_version_id: str
    baseline_version_id: str | None
    evaluation_run_ids: tuple[str, ...]
    configuration: dict[str, Any]
    holm_family: tuple[str, ...]
    metrics: tuple[GateMetricReport, ...]
    evidence: StatisticalGateEvidence
    descriptive: dict[str, Any]

    def canonical_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @property
    def content_hash(self) -> str:
        return content_hash(self.canonical_payload())


def _side_values(session, run_ids, metric_name, case_keys):
    from ai_eval_platform.evaluation.domain import EvaluationStatus, measurement_status
    from ai_eval_platform.release.service import (
        _measurement_is_out_of_range,
        _measurement_is_usable,
        _metric_value,
    )

    results = EvaluationResultRepository(session)
    values: dict[tuple[str, str], float] = {}
    problems: dict[tuple[str, str], str] = {}
    manifests: set[str | None] = set()
    for run_id, dataset_version_id in run_ids:
        for row in results.list_for_run(run_id):
            if row.metric_name != metric_name or row.case_id is None:
                continue
            key = (str(dataset_version_id), str(row.case_id))
            if key in values or key in problems:
                problems[key] = "duplicate_result"
                values.pop(key, None)
                continue
            manifests.add(row.evaluator_manifest_hash)
            if measurement_status(row.metrics) is not EvaluationStatus.SUCCESS:
                problems[key] = "not_success"
                continue
            if _measurement_is_out_of_range(row, metric_name):
                problems[key] = "out_of_range"
                continue
            value = _metric_value(row, metric_name) if _measurement_is_usable(row, metric_name) else None
            if value is None:
                problems[key] = "unusable"
                continue
            values[key] = float(value)
    for key in case_keys:
        if key not in values and key not in problems:
            problems[key] = "missing"
    return values, problems, manifests


def _runs_by_version(session, evaluation_run_ids):
    runs = EvaluationRunRepository(session)
    by_version: dict[str, list[tuple[str, str]]] = {}
    for evaluation_run_id in evaluation_run_ids:
        run = runs.get(evaluation_run_id)
        if run is None:
            raise StatisticalGateEvidenceError(
                f"Evaluation run '{evaluation_run_id}' is missing.", code="statistical_gate.runs"
            )
        by_version.setdefault(str(run.agent_version_id), []).append(
            (str(run.evaluation_run_id), str(run.dataset_version_id))
        )
    return by_version


def _pass_rates(session, by_version, version_id):
    runs = EvaluationRunRepository(session)
    total = passed = 0
    for run_id, _dataset in by_version.get(version_id, ()):
        run = runs.get(run_id)
        total += int(run.total_cases or 0)
        passed += int(run.passed_cases or 0)
    return {"total_cases": total, "passed_cases": passed, "pass_rate": (passed / total) if total else None}


def _engine_kinds(session, hashes):
    kinds = set()
    for manifest_hash in hashes:
        if manifest_hash is None:
            kinds.add("unknown")
            continue
        record = session.get(EvaluatorManifestRecord, manifest_hash)
        kinds.add(str(dict(record.payload or {}).get("engine_kind", "unknown")) if record is not None else "unknown")
    return tuple(sorted(kinds))


def _evidence_metric(result: GateMetricResult) -> StatisticalGateMetricEvidence:
    estimate = result.estimate
    measured = result.status != "UNMEASURABLE"
    binary = estimate is not None and estimate.scale == "binary"
    return StatisticalGateMetricEvidence(
        metric_name=result.metric_name,
        scale=result.scale,
        status=result.status,
        reasons=tuple(result.reasons),
        margin=result.margin,
        n_pairs=result.n_pairs,
        estimate=None if estimate is None else estimate.estimate,
        lower=None if estimate is None else estimate.lower,
        upper=None if estimate is None else estimate.upper,
        baseline_only=estimate.baseline_only_pass if binary else None,
        candidate_only=estimate.candidate_only_pass if binary else None,
        p_margin_regression_adjusted=result.p_margin_regression_adjusted if measured else None,
        p_zero_regression_adjusted=result.p_zero_regression_adjusted if measured else None,
        regression_detected=result.regression_detected,
        limitations=tuple(result.limitations),
    )


def assemble_statistical_gate_report(
    session: Session,
    *,
    execution_id: str,
    plan: Any,
    rules: PolicyRules,
    policy_content_hash: str,
    evaluation_run_ids: tuple[str, ...],
    release_critical_metrics: tuple[str, ...],
) -> StatisticalGateReport:
    gate = rules.statistical_gate
    if gate is None:
        raise StatisticalGateEvidenceError("The pinned rules configure no statistical gate.", code="statistical_gate.not_configured")
    candidate_version_id = str(plan.to_agent_version_id)
    baseline_version_id = plan.from_agent_version_id
    baseline_declared = baseline_version_id is not None and str(baseline_version_id) != candidate_version_id
    by_version = _runs_by_version(session, evaluation_run_ids)
    candidate_runs = tuple(by_version.get(candidate_version_id, ()))
    baseline_runs = tuple(by_version.get(str(baseline_version_id), ())) if baseline_declared else ()
    for runs in (candidate_runs, baseline_runs):
        datasets = [dataset for _run, dataset in runs]
        if len(set(datasets)) != len(datasets):
            raise StatisticalGateEvidenceError(
                "More than one evaluation run per version and dataset; the design is not pairable.",
                code="statistical_gate.design",
            )
    cases = EvaluationCaseRepository(session)
    case_keys = sorted(
        (str(dataset_version_id), str(case.case_id))
        for dataset_version_id in sorted(set(plan.selected_dataset_version_ids))
        for case in cases.list_for_dataset(dataset_version_id)
    )
    inputs: list[GateMetricInput] = []
    accounting: dict[str, dict[str, Any]] = {}
    without_evaluator: list[str] = []
    declared = set(release_critical_metrics)
    for name in sorted(gate.gating_metrics):
        semantics = semantics_for(name)
        margin = gate.margins[name]
        reasons: list[str] = []
        candidate_values, candidate_problems, candidate_manifests = _side_values(session, candidate_runs, name, case_keys)
        baseline_values, baseline_problems, baseline_manifests = _side_values(session, baseline_runs, name, case_keys) if baseline_declared else ({}, {}, set())
        unpaired: dict[str, int] = {}
        paired_keys: list[tuple[str, str]] = []
        for key in case_keys:
            if key in candidate_values and key in baseline_values:
                paired_keys.append(key)
                continue
            if key in candidate_problems:
                reason = f"candidate_{candidate_problems[key]}"
            elif key in baseline_problems:
                reason = f"baseline_{baseline_problems[key]}"
            else:
                reason = "unpaired"
            unpaired[reason] = unpaired.get(reason, 0) + 1
        total = len(paired_keys) + sum(unpaired.values())
        unpaired_fraction = (sum(unpaired.values()) / total) if total else 1.0
        observed_manifests = candidate_manifests | baseline_manifests
        engine_kinds = _engine_kinds(session, observed_manifests)
        if not baseline_declared:
            reasons.append("no_baseline")
        if name not in declared:
            reasons.append("metric_not_declared")
        if not candidate_manifests and not baseline_manifests:
            reasons.append("no_evaluator")
            if name in declared:
                without_evaluator.append(name)
        if any(value.endswith("out_of_range") for value in unpaired):
            reasons.append("out_of_range_measurement")
        if any(value.endswith("duplicate_result") for value in unpaired):
            reasons.append("design_unpairable")
        if baseline_declared and candidate_manifests and baseline_manifests:
            if None in observed_manifests:
                reasons.append("evaluator_identity_unknown")
            elif len(candidate_manifests) != 1 or candidate_manifests != baseline_manifests:
                reasons.append("evaluator_identity_mismatch")
        if "llm_judge" in engine_kinds:
            reasons.append("judge_not_validated")
        if "undeclared" in engine_kinds or "unknown" in engine_kinds:
            reasons.append("evaluator_undeclared")
        if unpaired_fraction > gate.max_unpaired_fraction:
            reasons.append("unpaired_fraction_above_maximum")
        estimate = None
        if paired_keys:
            baseline_series = [baseline_values[key] for key in paired_keys]
            candidate_series = [candidate_values[key] for key in paired_keys]
            try:
                if semantics.scale == "binary":
                    estimate = binary_paired_estimate(baseline_series, candidate_series, margin=margin, alpha=gate.alpha)
                else:
                    estimate = continuous_paired_estimate(
                        [c - b for c, b in zip(candidate_series, baseline_series)],
                        margin=margin,
                        alpha=gate.alpha,
                        difference_range=semantics.upper_bound - semantics.lower_bound,
                        resamples=gate.permutation_resamples,
                        seed=gate.seed,
                        exact_max_pairs=gate.exact_enumeration_max_pairs,
                    )
            except ValueError as exc:
                if "scale_violation" not in str(exc):
                    raise
                reasons.append("scale_violation")
        inputs.append(
            GateMetricInput(
                metric_name=name,
                scale=semantics.scale,
                margin=margin,
                unmeasurable_reasons=tuple(dict.fromkeys(reasons)),
                estimate=estimate,
            )
        )
        accounting[name] = {
            "candidate_cases": len(candidate_values) + len(candidate_problems),
            "paired_cases": len(paired_keys),
            "unpaired_by_reason": dict(sorted(unpaired.items())),
            "unpaired_fraction": unpaired_fraction,
            "candidate_evaluator_manifest_hashes": tuple(sorted(h for h in candidate_manifests if h is not None)),
            "baseline_evaluator_manifest_hashes": tuple(sorted(h for h in baseline_manifests if h is not None)),
            "engine_kinds": engine_kinds,
        }
    results = classify_gate(
        inputs,
        alpha=gate.alpha,
        min_effective_pairs=gate.min_effective_pairs,
        min_pairs_continuous_noninferiority=gate.min_pairs_continuous_noninferiority,
    )
    metric_reports = tuple(
        GateMetricReport(
            metric_name=result.metric_name,
            scale=result.scale,
            margin=result.margin,
            result=result.model_dump(mode="json"),
            **accounting[result.metric_name],
        )
        for result in results
    )
    evidence = StatisticalGateEvidence(
        method_version=gate.method_version,
        alpha=gate.alpha,
        metrics=tuple(_evidence_metric(result) for result in results),
        metrics_without_evaluator=tuple(sorted(without_evaluator)),
    )
    return StatisticalGateReport(
        execution_id=execution_id,
        policy_version=rules.policy_version,
        policy_content_hash=policy_content_hash,
        candidate_version_id=candidate_version_id,
        baseline_version_id=str(baseline_version_id) if baseline_declared else None,
        evaluation_run_ids=tuple(evaluation_run_ids),
        configuration=gate.model_dump(mode="json"),
        holm_family=tuple(sorted(gate.gating_metrics)),
        metrics=metric_reports,
        evidence=evidence,
        descriptive={
            "pass_rate_role": "descriptive",
            "candidate": _pass_rates(session, by_version, candidate_version_id),
            "baseline": _pass_rates(session, by_version, str(baseline_version_id)) if baseline_declared else None,
        },
    )


def persist_statistical_gate_report(session: Session, report: StatisticalGateReport, *, created_at: datetime):
    try:
        return StatisticalGateEvidenceRepository(session).create(
            execution_id=report.execution_id,
            policy_version=report.policy_version,
            policy_content_hash=report.policy_content_hash,
            method_version=report.evidence.method_version,
            candidate_version_id=report.candidate_version_id,
            baseline_version_id=report.baseline_version_id,
            evaluation_run_ids=report.evaluation_run_ids,
            report=report.canonical_payload(),
            content_hash=report.content_hash,
            created_at=created_at,
        )
    except StatisticalGateEvidenceIntegrityError as exc:
        raise StatisticalGateEvidenceError(str(exc), code="statistical_gate.persisted") from exc


def verify_statistical_gate_evidence(
    session: Session,
    *,
    snapshot: Any,
    rules: PolicyRules,
    policy_content_hash: str,
) -> StatisticalGateReport:
    context = dict(snapshot.context or {})
    if CONTEXT_KEY not in context or CONTEXT_HASH_KEY not in context:
        raise StatisticalGateEvidenceError(
            "The evidence bundle carries no statistical gate evidence.", code="statistical_gate.evidence_present"
        )
    try:
        report = StatisticalGateReport.model_validate(context[CONTEXT_KEY])
    except ValueError as exc:
        raise StatisticalGateEvidenceError(
            f"The bundle's statistical gate evidence is not valid: {exc}", code="statistical_gate.evidence_valid"
        ) from exc
    if report.content_hash != context[CONTEXT_HASH_KEY]:
        raise StatisticalGateEvidenceError(
            "The bundle's statistical gate evidence does not match its recorded hash.", code="statistical_gate.evidence_verified"
        )
    if (
        report.execution_id != snapshot.execution_id
        or report.policy_version != rules.policy_version
        or report.policy_content_hash != policy_content_hash
        or report.configuration != rules.statistical_gate.model_dump(mode="json")
        or report.candidate_version_id != snapshot.candidate_version_id
        or report.baseline_version_id != snapshot.baseline_version_id
    ):
        raise StatisticalGateEvidenceError(
            "The bundle's statistical gate evidence was not computed for this execution and pinned policy.",
            code="statistical_gate.evidence_verified",
        )
    repository = StatisticalGateEvidenceRepository(session)
    record = repository.get_for_execution(snapshot.execution_id)
    if record is None:
        raise StatisticalGateEvidenceError(
            "No persisted statistical gate evidence exists for the execution.", code="statistical_gate.persisted"
        )
    try:
        repository.verified(record)
    except StatisticalGateEvidenceIntegrityError as exc:
        raise StatisticalGateEvidenceError(str(exc), code="statistical_gate.persisted") from exc
    if record.content_hash != report.content_hash or canonical_json(record.report) != canonical_json(report.canonical_payload()):
        raise StatisticalGateEvidenceError(
            "The persisted statistical gate evidence differs from the bundle's.", code="statistical_gate.persisted"
        )
    return report


def statistical_gate_decision_details(report: StatisticalGateReport) -> dict[str, Any]:
    return {
        "statistical_gate": {
            "evidence_hash": report.content_hash,
            "method_version": report.evidence.method_version,
            "alpha": report.evidence.alpha,
            "holm_family": list(report.holm_family),
            "statistically_ungated_metrics": list(report.configuration.get("statistically_ungated_metrics", [])),
            "metrics": [metric.model_dump(mode="json") for metric in report.evidence.metrics],
            "descriptive": report.descriptive,
        }
    }


__all__ = [
    "CONTEXT_HASH_KEY",
    "CONTEXT_KEY",
    "GateMetricReport",
    "REPORT_SCHEMA_VERSION",
    "StatisticalGateEvidenceError",
    "StatisticalGateReport",
    "assemble_statistical_gate_report",
    "persist_statistical_gate_report",
    "statistical_gate_decision_details",
    "verify_statistical_gate_evidence",
]
