"""Read the comparisons persisted for one execution, as evidence.

Both the release policy and the operator-facing API need the same answer to
"what did the statistical layer establish for this execution?", so the answer is
computed once, here. If the API re-implemented this decoding it could show an
operator a regression the policy never acted on — or hide the one that blocked a
release.

Two readers are provided:

* :func:`persisted_comparisons` — every comparison whose two evaluation runs
  belong to the execution, with its recorded significance settings;
* :func:`statistical_regressions` — the ``regressed`` subset the policy gates
  on, each carrying the alpha *that comparison recorded*.

Nothing here chooses an alpha, an effect size or a tolerance. A comparison is
decoded only when its payload agrees with its own ``differential_analyses`` row;
anything weaker contributes nothing, which is not the same as passing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.policy.engine import MetricRegression
from ai_eval_platform.storage.models import EvaluationRun
from ai_eval_platform.storage.repositories import (
    AnalysisRepository,
    DifferentialAnalysisRepository,
    PersistedPlanExecutionRepository,
)

COMPARISON_ANALYSIS_TYPE = "evaluation_run_comparison"


@dataclass(frozen=True)
class PersistedComparison:
    """One persisted baseline-versus-candidate comparison for an execution."""

    differential_analysis_id: str
    analysis_id: str
    baseline_evaluation_run_id: str
    candidate_evaluation_run_id: str
    baseline_agent_version_id: str | None
    candidate_agent_version_id: str | None
    dataset_lineage_status: str
    alpha: float | None
    confidence_level: float | None
    metrics: tuple[dict[str, Any], ...]
    regressed_metrics: tuple[str, ...]
    limitations: tuple[str, ...]
    created_at: datetime | None


def persisted_comparisons(
    session: Session,
    *,
    execution_id: str,
) -> tuple[PersistedComparison, ...]:
    """Comparisons persisted for ``execution_id``, deterministically ordered.

    A comparison belongs to the execution when **both** of its evaluation runs
    do. The payload must also agree with the ``differential_analyses`` row it is
    read through, so a row cannot be pointed at a comparison of other runs.
    """
    execution = PersistedPlanExecutionRepository(session).get_required(execution_id)
    run_ids = {str(item) for item in (execution.evaluation_run_ids or ())}

    if len(run_ids) < 2:
        return ()

    differentials = DifferentialAnalysisRepository(session)
    analyses = AnalysisRepository(session)
    versions = _run_versions(session, run_ids)

    found: dict[str, PersistedComparison] = {}

    for candidate_run_id in sorted(run_ids):
        for differential in differentials.list_for_candidate(candidate_run_id):
            baseline_run_id = differential.baseline_evaluation_run_id
            compared_candidate_run_id = differential.candidate_evaluation_run_id

            if baseline_run_id not in run_ids or compared_candidate_run_id not in run_ids:
                continue

            if differential.differential_analysis_id in found:
                continue

            analysis = analyses.get(differential.analysis_id)

            if analysis is None or analysis.analysis_type != COMPARISON_ANALYSIS_TYPE:
                continue

            payload = (analysis.metrics or {}).get("comparison")

            if not isinstance(payload, dict):
                continue

            # Provenance: the payload must describe the runs this row claims.
            if (
                payload.get("baseline_evaluation_run_id") != baseline_run_id
                or payload.get("candidate_evaluation_run_id")
                != compared_candidate_run_id
            ):
                continue

            config = payload.get("config")
            alpha = _optional_float(config.get("alpha")) if isinstance(config, dict) else None
            confidence_level = (
                _optional_float(config.get("confidence_level"))
                if isinstance(config, dict)
                else None
            )

            if alpha is not None and not 0.0 < alpha < 1.0:
                alpha = None

            if confidence_level is not None and not 0.0 < confidence_level < 1.0:
                confidence_level = None

            metrics = tuple(
                metric
                for metric in (payload.get("metrics") or ())
                if isinstance(metric, dict)
            )

            found[differential.differential_analysis_id] = PersistedComparison(
                differential_analysis_id=differential.differential_analysis_id,
                analysis_id=differential.analysis_id,
                baseline_evaluation_run_id=baseline_run_id,
                candidate_evaluation_run_id=compared_candidate_run_id,
                baseline_agent_version_id=versions.get(baseline_run_id),
                candidate_agent_version_id=versions.get(
                    compared_candidate_run_id
                ),
                dataset_lineage_status=(
                    payload.get("dataset_lineage_status")
                    if isinstance(payload.get("dataset_lineage_status"), str)
                    else "unknown"
                ),
                alpha=alpha,
                confidence_level=confidence_level,
                metrics=metrics,
                regressed_metrics=tuple(
                    sorted(
                        {
                            metric["metric_name"]
                            for metric in metrics
                            if metric.get("status") == "regressed"
                            and isinstance(metric.get("metric_name"), str)
                            and metric["metric_name"].strip()
                        }
                    )
                ),
                limitations=tuple(
                    item
                    for item in (payload.get("limitations") or ())
                    if isinstance(item, str)
                ),
                created_at=analysis.created_at,
            )

    return tuple(found[key] for key in sorted(found))


def statistical_regressions(
    session: Session,
    *,
    execution_id: str,
) -> tuple[MetricRegression, ...]:
    """The significant regressions a release decision may act on.

    Only a ``regressed`` metric the comparison itself reported as significant
    (Holm-adjusted p-value below the alpha the comparison recorded, decision
    p-value equal to the adjusted one) is returned. Where the same metric is
    regressed in more than one comparison, the most significant record wins,
    ties broken by differential id, so the result is reproducible.
    """
    strongest: dict[str, MetricRegression] = {}

    for comparison in persisted_comparisons(session, execution_id=execution_id):
        if comparison.alpha is None:
            continue

        for metric in comparison.metrics:
            record = _regression_from_metric(
                metric,
                alpha=comparison.alpha,
                differential_analysis_id=(
                    comparison.differential_analysis_id
                ),
            )

            if record is None:
                continue

            existing = strongest.get(record.metric_name)

            if existing is None or (
                record.adjusted_p_value,
                record.differential_analysis_id,
            ) < (
                existing.adjusted_p_value,
                existing.differential_analysis_id,
            ):
                strongest[record.metric_name] = record

    return tuple(strongest[name] for name in sorted(strongest))


def _run_versions(session: Session, run_ids: set[str]) -> dict[str, str]:
    versions: dict[str, str] = {}

    for run_id in sorted(run_ids):
        row = session.get(EvaluationRun, run_id)

        if row is not None and isinstance(row.agent_version_id, str):
            versions[run_id] = row.agent_version_id

    return versions


def _optional_float(value: Any) -> float | None:
    """A finite float from a persisted payload, or ``None``.

    ``None`` is the honest answer for a value that is absent, boolean, a string
    or non-finite: a regression record must never be built from a coerced
    number.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    number = float(value)

    if number != number or number in (float("inf"), float("-inf")):
        return None

    return number


def _regression_from_metric(
    metric: Any,
    *,
    alpha: float,
    differential_analysis_id: str,
) -> MetricRegression | None:
    """Decode one persisted ``MetricComparison`` payload, or nothing.

    The alpha compared against is the one the comparison recorded; this function
    never supplies a p-value cutoff of its own.
    """
    if not isinstance(metric, dict):
        return None

    if metric.get("status") != "regressed":
        return None

    if metric.get("statistically_significant") is not True:
        return None

    if metric.get("decision_p_value_source") != "adjusted_p_value":
        return None

    adjusted = metric.get("adjusted_p_value")
    decision = metric.get("decision_p_value")

    if (
        isinstance(adjusted, bool)
        or not isinstance(adjusted, (int, float))
        or isinstance(decision, bool)
        or not isinstance(decision, (int, float))
    ):
        return None

    if not 0.0 <= float(adjusted) <= 1.0 or float(decision) != float(adjusted):
        return None

    if not float(adjusted) < alpha:
        return None

    metric_name = metric.get("metric_name")

    if not isinstance(metric_name, str) or not metric_name.strip():
        return None

    try:
        return MetricRegression(
            metric_name=metric_name.strip(),
            differential_analysis_id=differential_analysis_id,
            adjusted_p_value=float(adjusted),
            alpha=alpha,
            median_difference=_optional_float(metric.get("median_difference")),
            rank_biserial_correlation=_optional_float(
                metric.get("rank_biserial_correlation")
            ),
            baseline_median=_optional_float(metric.get("baseline_median")),
            candidate_median=_optional_float(metric.get("candidate_median")),
        )
    except ValueError:
        return None


__all__ = [
    "COMPARISON_ANALYSIS_TYPE",
    "PersistedComparison",
    "persisted_comparisons",
    "statistical_regressions",
]
