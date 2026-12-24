"""The metric-semantics registry is an enforced dependency, not documentation.

`evaluation/metric_semantics.py` declares, for each metric, the unit, direction,
bounds and comparable field that make its number interpretable. Declaring it is
not enough: if a metric can be *produced* without those declarations, it can be
measured, persisted, satisfy the completion barrier, and then be compared
against a threshold whose meaning nobody ever stated.

These tests hold each boundary that must refuse such a metric:

* **planning** — `validate_plan` rejects a plan whose requirement needs a
  producible metric with no registered semantics;
* **evaluation** — `EvaluationPlanExecutor` refuses to be configured with an
  evaluator for such a metric, before any case is invoked;
* **barrier** — `evaluate_completion_barrier` never credits such a metric, even
  when result rows exist for it;
* **policy** — with value gating enabled, a release-critical metric the registry
  cannot interpret blocks the decision (`metric_semantics_missing`).

Each test removes an entry from the registry with `monkeypatch` to simulate the
drift that would make the check necessary — today the parity test in
`tests/planning/test_metric_alignment.py` and `metrics_without_semantics()`
keep the set empty, which is exactly why the enforcement must be proven by
deliberately breaking the invariant.

The checks deliberately do *not* reject metrics no evaluator produces
(`recall_at_k` and friends): those are `UNMEASURABLE` declarations that the
planner must *flag* (FR-003/SC-002), which is a different problem.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ai_eval_platform.evaluation.errors import EvaluationConfigurationError
from ai_eval_platform.evaluation.metric_semantics import METRIC_SEMANTICS
from ai_eval_platform.evaluation.metrics import missing_semantics
from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.planning.planner import PlanValidationError, validate_plan
from ai_eval_platform.policy.engine import (
    ExecutionStatus,
    MetricMeasurement,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
)
from ai_eval_platform.release.matrix import (
    ComponentEvidence,
    ComponentKind,
    ComponentStatus,
    ExpectedComponent,
    ExpectedEvaluationMatrix,
    evaluate_completion_barrier,
)

from tests.release.conftest import build_plan


# -- the vocabulary itself -------------------------------------------------

def test_producible_metrics_without_semantics_is_empty_today():
    """The invariant the enforcement protects: nothing drifts unnoticed."""
    assert missing_semantics(("groundedness", "latency", "citation")) == ()


def test_a_metric_no_evaluator_produces_is_not_this_check_business():
    """FR-003: an unproducible declaration is *flagged*, not rejected here.

    ``missing_semantics`` only asks about metrics an evaluator can produce; a
    name nothing produces remains expressible so the planner can record it as
    ``UNMEASURABLE`` instead of silently dropping it.
    """
    assert missing_semantics(("recall_at_k",)) == ()


# -- planning --------------------------------------------------------------

def test_a_plan_needs_semantics_for_a_metric_it_can_require(
    monkeypatch,
):
    plan = build_plan()
    validate_plan(plan)  # intact registry: the plan is admissible

    monkeypatch.delitem(METRIC_SEMANTICS, "groundedness")

    with pytest.raises(PlanValidationError) as excinfo:
        validate_plan(plan)

    assert "groundedness" in str(excinfo.value)
    assert "semantics" in str(excinfo.value)


# -- evaluation ------------------------------------------------------------

class _SemanticslessEvaluator:
    metric_name = "frobnication"

    def evaluate(self, target):  # pragma: no cover - never reached
        raise AssertionError("must not be configured")


def test_the_executor_refuses_an_evaluator_the_registry_cannot_describe():
    with pytest.raises(EvaluationConfigurationError) as excinfo:
        EvaluationPlanExecutor(
            invoker=object(),
            evaluators=(_SemanticslessEvaluator(),),
        )

    assert "frobnication" in str(excinfo.value)
    assert "METRIC_SEMANTICS" in str(excinfo.value)


def test_the_executor_still_accepts_the_registered_evaluators():
    executor = EvaluationPlanExecutor(invoker=object())

    assert {"exact_match", "latency", "retrieval"} <= executor.metrics


# -- completion barrier ----------------------------------------------------

def _barrier_fixture(*metric_names: str):
    component = ExpectedComponent(
        component_id="evaluation:v2:ds-1",
        kind=ComponentKind.EVALUATION,
        required_metric_names=tuple(metric_names),
        description="candidate evaluation",
    )
    matrix = ExpectedEvaluationMatrix.create(
        plan_id="plan-1",
        execution_id="exec-1",
        candidate_version_id="v2",
        baseline_version_id="v1",
        policy_version="1.2.0",
        policy_content_hash="hash",
        components=(component,),
        created_at=datetime.now(timezone.utc),
    )
    evidence = {
        component.component_id: ComponentEvidence(
            component_id=component.component_id,
            status=ComponentStatus.SUCCEEDED,
            result_ref="ref",
            metric_names=frozenset(metric_names),
            completed=True,
            run_in_execution=True,
            evidence_hash="h",
            recorded_evidence_hash="h",
        )
    }
    return matrix, evidence


def test_the_barrier_does_not_credit_a_metric_the_registry_cannot_read(
    monkeypatch,
):
    matrix, evidence = _barrier_fixture("groundedness")

    # Rows exist and every other condition holds: with an intact registry this
    # metric is credited.
    assert evaluate_completion_barrier(
        matrix,
        evidence,
        policy_version=matrix.policy_version,
        policy_content_hash=matrix.policy_content_hash,
    ) == ()

    monkeypatch.delitem(METRIC_SEMANTICS, "groundedness")

    unmet = evaluate_completion_barrier(
        matrix,
        evidence,
        policy_version=matrix.policy_version,
        policy_content_hash=matrix.policy_content_hash,
    )

    # The reason identifier stays inside the existing contract
    # (`<component>.unmeasured:<name>`): the rows are there, they just mean
    # nothing, which is what "unmeasured" has always meant here.
    assert "evaluation:v2:ds-1.unmeasured:groundedness" in unmet


# -- policy ----------------------------------------------------------------

def _subject(**overrides) -> PolicySubject:
    payload = dict(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id="v2",
        baseline_version_id=None,
        total_cases=5,
        passed_cases=5,
        failed_cases=0,
        candidate_evidence_count=1,
        baseline_evidence_count=0,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
        metric_measurements=(
            MetricMeasurement(
                metric_name="groundedness",
                measured_rows=2,
                total_rows=2,
                mean_score=0.9,
            ),
        ),
        release_critical_metrics=("groundedness",),
    )
    payload.update(overrides)
    return PolicySubject(**payload)


def test_policy_blocks_a_release_critical_metric_it_cannot_interpret(
    monkeypatch,
):
    rules = PolicyRules(metric_thresholds={"exact_match": 0.7})

    monkeypatch.delitem(METRIC_SEMANTICS, "groundedness")

    evaluation = evaluate_release_policy(_subject(), 1.0, None, rules=rules)

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "metric_semantics_missing"
    assert evaluation.missing_requirements == (
        "metric.semantics:groundedness",
    )
    assert evaluation.metrics["metrics_without_semantics"] == ["groundedness"]


def test_an_intact_registry_leaves_the_threshold_rules_in_charge():
    """Rule 7b is a guard, not a replacement: with coverage it never fires."""
    rules = PolicyRules(
        metric_thresholds={"groundedness": 0.7},
        ungated_metrics=frozenset(),
    )

    evaluation = evaluate_release_policy(_subject(), 1.0, None, rules=rules)

    assert evaluation.outcome.value == "allowed"
    assert evaluation.rule_id == "all_requirements_satisfied"
