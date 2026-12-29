"""Read-only operator view of comparisons, regressions and release decisions.

"The release was blocked" is not a usable answer on its own. These endpoints
answer *why*, from persisted state only:

* ``GET /evaluations/{execution_id}/comparisons`` — the baseline-versus-
  candidate comparisons recorded for this execution, with every metric's
  status, p-values, medians and effect size;
* ``GET /evaluations/{execution_id}/regressions`` — the significant regressions
  the policy gate acts on, decoded by the *same* reader the policy uses
  (``release.comparison_evidence``), so the API cannot show a different story
  from the one that decided;
* ``GET /evaluations/{execution_id}/decisions`` — every release decision for the
  execution, with the rule that fired, its reasons, the machine-readable missing
  requirements and the metrics/regressions it was made from;
* ``GET /decisions/{decision_id}`` — one decision, for linking from a ticket.

Nothing here mutates state, recomputes statistics or re-runs the policy. An
unknown execution or decision is a 404; an execution that produced no
comparison returns an empty list rather than a fabricated one.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.api.models import (
    ComparisonResponse,
    DecisionResponse,
    RegressionResponse,
)
from ai_eval_platform.api.tenant_access import TenantPrincipal, tenant_principal
from ai_eval_platform.release.comparison_evidence import (
    PersistedComparison,
    persisted_comparisons,
    statistical_regressions,
)
from ai_eval_platform.policy.rule_catalog import PolicyRuleId, category_for
from ai_eval_platform.storage.models import PolicyDecision, PolicyVersion
from ai_eval_platform.storage.postgres import get_session
from ai_eval_platform.storage.repositories import (
    PersistedEvidenceBundleRepository,
    PersistedPlanExecutionRepository,
    PolicyDecisionRepository,
)

router = APIRouter(prefix="/evaluations", tags=["evaluations"])
decisions_router = APIRouter(prefix="/decisions", tags=["decisions"])

STATISTICAL_REGRESSION_RULE = "statistical_metric_regression"


def _session() -> Generator[Session, None, None]:
    session = get_session()
    try:
        yield session
    finally:
        session.close()


def _require_execution(
    session: Session,
    execution_id: str,
    principal: TenantPrincipal,
) -> None:
    execution = PersistedPlanExecutionRepository(session).get(
        execution_id,
        tenant_id=principal.tenant_id,
        unowned=principal.unowned,
    )

    if execution is None:
        raise HTTPException(
            status_code=404, detail="Evaluation execution not found"
        )


def _comparison_response(comparison: PersistedComparison) -> ComparisonResponse:
    return ComparisonResponse(
        differential_analysis_id=comparison.differential_analysis_id,
        analysis_id=comparison.analysis_id,
        baseline_evaluation_run_id=comparison.baseline_evaluation_run_id,
        candidate_evaluation_run_id=comparison.candidate_evaluation_run_id,
        baseline_agent_version_id=comparison.baseline_agent_version_id,
        candidate_agent_version_id=comparison.candidate_agent_version_id,
        dataset_lineage_status=comparison.dataset_lineage_status,
        alpha=comparison.alpha,
        confidence_level=comparison.confidence_level,
        metrics=[
            {
                "metric_name": metric.get("metric_name"),
                "observation_unit": metric.get("observation_unit"),
                "design": metric.get("design"),
                "method": metric.get("method"),
                "metric_direction": metric.get("metric_direction"),
                "direction": metric.get("direction"),
                "status": metric.get("status"),
                "baseline_sample_size": metric.get("baseline_sample_size"),
                "candidate_sample_size": metric.get("candidate_sample_size"),
                "compared_pair_count": metric.get("compared_pair_count"),
                "baseline_median": metric.get("baseline_median"),
                "candidate_median": metric.get("candidate_median"),
                "median_difference": metric.get("median_difference"),
                "rank_biserial_correlation": metric.get(
                    "rank_biserial_correlation"
                ),
                "raw_p_value": metric.get("raw_p_value"),
                "adjusted_p_value": metric.get("adjusted_p_value"),
                "decision_p_value": metric.get("decision_p_value"),
                "statistically_significant": bool(
                    metric.get("statistically_significant")
                ),
                "insufficient_evidence_reasons": list(
                    metric.get("insufficient_evidence_reasons") or ()
                ),
                "limitations": list(metric.get("limitations") or ()),
            }
            for metric in comparison.metrics
        ],
        regressed_metrics=list(comparison.regressed_metrics),
        limitations=list(comparison.limitations),
        created_at=comparison.created_at,
    )


@router.get(
    "/{execution_id}/comparisons",
    response_model=list[ComparisonResponse],
)
def list_execution_comparisons(
    request: Request,
    execution_id: str = Path(min_length=1, max_length=64),
    session: Session = Depends(_session),
) -> list[ComparisonResponse]:
    principal = tenant_principal(request, session)
    _require_execution(session, execution_id, principal)

    return [
        _comparison_response(comparison)
        for comparison in persisted_comparisons(
            session, execution_id=execution_id
        )
    ]


@router.get(
    "/{execution_id}/regressions",
    response_model=list[RegressionResponse],
)
def list_execution_regressions(
    request: Request,
    execution_id: str = Path(min_length=1, max_length=64),
    session: Session = Depends(_session),
) -> list[RegressionResponse]:
    principal = tenant_principal(request, session)
    _require_execution(session, execution_id, principal)

    runs_by_differential = {
        comparison.differential_analysis_id: (
            comparison.baseline_evaluation_run_id,
            comparison.candidate_evaluation_run_id,
        )
        for comparison in persisted_comparisons(
            session, execution_id=execution_id
        )
    }

    responses: list[RegressionResponse] = []

    for regression in statistical_regressions(session, execution_id=execution_id):
        baseline_run_id, candidate_run_id = runs_by_differential.get(
            regression.differential_analysis_id, (None, None)
        )

        responses.append(
            RegressionResponse(
                metric_name=regression.metric_name,
                differential_analysis_id=regression.differential_analysis_id,
                rule_id=STATISTICAL_REGRESSION_RULE,
                adjusted_p_value=regression.adjusted_p_value,
                alpha=regression.alpha,
                median_difference=regression.median_difference,
                rank_biserial_correlation=(
                    regression.rank_biserial_correlation
                ),
                baseline_median=regression.baseline_median,
                candidate_median=regression.candidate_median,
                baseline_evaluation_run_id=baseline_run_id,
                candidate_evaluation_run_id=candidate_run_id,
            )
        )

    return responses


@router.get(
    "/{execution_id}/decisions",
    response_model=list[DecisionResponse],
)
def list_execution_decisions(
    request: Request,
    execution_id: str = Path(min_length=1, max_length=64),
    limit: int = Query(default=50, ge=1, le=500),
    session: Session = Depends(_session),
) -> list[DecisionResponse]:
    principal = tenant_principal(request, session)
    _require_execution(session, execution_id, principal)

    bundles = PersistedEvidenceBundleRepository(session).list_for_execution(
        execution_id
    )
    bundle_ids = [bundle.bundle_id for bundle in bundles]

    if not bundle_ids:
        return []

    statement = (
        select(PolicyDecision)
        .where(PolicyDecision.evidence_bundle_id.in_(bundle_ids))
        .order_by(PolicyDecision.decided_at, PolicyDecision.policy_decision_id)
        .limit(limit)
    )

    return [
        _decision_response(session, row)
        for row in session.scalars(statement)
    ]


@decisions_router.get("/{decision_id}", response_model=DecisionResponse)
def get_decision(
    request: Request,
    decision_id: str = Path(min_length=1, max_length=64),
    session: Session = Depends(_session),
) -> DecisionResponse:
    principal = tenant_principal(request, session)
    row = PolicyDecisionRepository(session).get(
        decision_id,
        tenant_id=principal.tenant_id,
        unowned=principal.unowned,
    )

    if row is None:
        raise HTTPException(status_code=404, detail="Decision not found")

    return _decision_response(session, row)


def _decision_response(
    session: Session,
    row: PolicyDecision,
) -> DecisionResponse:
    details: dict[str, Any] = dict(row.details or {})
    policy_version = session.get(PolicyVersion, row.policy_version_id)

    reasons = [
        reason for reason in (details.get("reasons") or ()) if isinstance(reason, str)
    ]

    if not reasons and row.reason:
        # Older rows stored one joined string; keep them readable rather than
        # reporting a decision with no stated reason.
        reasons = [row.reason]

    semantics_version = getattr(row, "decision_semantics_version", None) or details.get("decision_semantics_version")
    rule_category = details.get("rule_category")
    if rule_category is None and row.rule_id and semantics_version:
        try:
            rule_category = category_for(PolicyRuleId(row.rule_id), str(semantics_version)).value
        except Exception:
            rule_category = None

    return DecisionResponse(
        decision_id=row.policy_decision_id,
        outcome=row.outcome,
        decision_semantics_version=semantics_version,
        rule_category=rule_category,
        rule_id=row.rule_id or details.get("rule_id"),
        reasons=reasons,
        missing_requirements=[
            item
            for item in (details.get("missing_requirements") or ())
            if isinstance(item, str)
        ],
        execution_id=details.get("execution_id"),
        plan_id=row.plan_id or details.get("plan_id"),
        evidence_bundle_id=row.evidence_bundle_id,
        candidate_version_id=details.get("candidate_version_id"),
        baseline_version_id=details.get("baseline_version_id"),
        policy_version=policy_version.version if policy_version else None,
        policy_content_hash=(
            details.get("policy_content_hash")
            or (policy_version.content_hash if policy_version else None)
        ),
        evidence_bundle_content_hash=details.get(
            "evidence_bundle_content_hash"
        ),
        human_review_required=bool(row.human_review_required),
        decided_at=row.decided_at,
        metric_thresholds={
            str(name): float(value)
            for name, value in (details.get("metric_thresholds") or {}).items()
        },
        metric_measurements=[
            item
            for item in (details.get("metric_measurements") or ())
            if isinstance(item, dict)
        ],
        comparison_regressions=[
            item
            for item in (details.get("comparison_regressions") or ())
            if isinstance(item, dict)
        ],
        block_on_statistical_regression=details.get(
            "block_on_statistical_regression"
        ),
        unvalidated_judge_metrics=_unvalidated_judge_metrics(details),
        limitations=details.get("limitations"),
        run_evidence=details.get("run_evidence"),
    )


def _unvalidated_judge_metrics(details: dict[str, Any]) -> list[dict[str, Any]] | None:
    if "unvalidated_judge_metrics" not in details:
        return None
    labels = details["unvalidated_judge_metrics"]
    if not isinstance(labels, list) or not all(isinstance(item, dict) for item in labels):
        return None
    return [dict(item) for item in labels]


__all__ = ["decisions_router", "router"]
