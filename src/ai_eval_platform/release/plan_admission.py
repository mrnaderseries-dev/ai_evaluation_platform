"""Plan admission rules checked before any execution row is written or any agent is called."""

from __future__ import annotations

from ai_eval_platform.evaluation.metric_semantics import CASE_OUTCOME_EVIDENCE_METRICS
from ai_eval_platform.planning.domain import EvaluationPlan
from ai_eval_platform.policy.engine import PolicyRules, decision_semantics_version_for
from ai_eval_platform.policy.rule_catalog import CASE_OUTCOME_DECISION_SEMANTICS_VERSION


def case_outcome_metric_refusal(plan: EvaluationPlan, rules: PolicyRules) -> str | None:
    semantics_version = decision_semantics_version_for(rules)
    if semantics_version == CASE_OUTCOME_DECISION_SEMANTICS_VERSION:
        return None
    declared = sorted(
        {metric for requirement in plan.requirements for metric in requirement.required_metrics}
        & CASE_OUTCOME_EVIDENCE_METRICS
    )
    if not declared:
        return None
    return (
        f"Plan '{plan.plan_id}' declares {', '.join(declared)}, case-outcome evidence with no score and no "
        f"pass verdict; decision semantics {semantics_version} cannot use it, so the plan is refused before "
        "any agent call."
    )


__all__ = ["case_outcome_metric_refusal"]
