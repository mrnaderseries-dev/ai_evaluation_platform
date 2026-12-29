from __future__ import annotations

import json
import random

import pytest

from ai_eval_platform.policy.engine import (
    ExecutionStatus,
    MetricMeasurement,
    PolicyRules,
    PolicySubject,
    decision_semantics_version_for,
    evaluate_release_policy,
)
from ai_eval_platform.policy.rule_catalog import (
    DECISION_SEMANTICS_VERSION,
    DEPLOYABLE_DECISION_SEMANTICS_VERSIONS,
    LEGACY_DECISION_SEMANTICS_VERSION,
    STATISTICAL_DECISION_SEMANTICS_VERSION,
    SUPPORTED_DECISION_SEMANTICS_VERSIONS,
    PolicyFindingStatus,
    PolicyOutcome,
    PolicyRuleCategory,
    PolicyRuleId,
    catalog_for_version,
    category_for,
    outcome_for,
    priority_for,
    serialize_findings,
)
from ai_eval_platform.policy.statistical_gate import (
    StatisticalGateEvidence,
    StatisticalGateMetricEvidence,
    StatisticalGateRules,
)
from ai_eval_platform.statistics.paired_gate import (
    GateMetricInput,
    binary_paired_estimate,
    classify_gate,
)

ALPHA = 0.05
MR = PolicyRuleId.METRIC_MEANINGFUL_REGRESSION
CONFIG = PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID
UNMEASURABLE = PolicyRuleId.METRIC_COMPARISON_UNMEASURABLE
NOT_SHOWN = PolicyRuleId.METRIC_NONINFERIORITY_NOT_SHOWN
ALL = PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
GATED = ("exact_match", "semantic_similarity")


def _rules(metrics=GATED, margin=0.05, **overrides):
    payload = dict(
        policy_version="3.0.0-test",
        statistical_gate=StatisticalGateRules(
            gating_metrics=frozenset(metrics),
            margins={name: margin for name in metrics},
            alpha=ALPHA,
        ),
    )
    payload.update(overrides)
    return PolicyRules(**payload)


def _measurement(name, mean=0.9, rows=100, out_of_range_rows=0):
    return MetricMeasurement(
        metric_name=name,
        measured_rows=rows,
        total_rows=rows,
        mean_score=mean,
        successful_rows=rows - out_of_range_rows,
        out_of_range_rows=out_of_range_rows,
    )


def _metric(name, status, *, margin=0.05, reasons=(), regression_detected=False, scale=None, p_margin=None, p_zero=None):
    resolved_scale = scale or ("binary" if name in {"exact_match", "tool_usage"} else "bounded_continuous")
    measurable = status != "UNMEASURABLE"
    if p_margin is None:
        p_margin = 0.01 if status == "MEANINGFUL_REGRESSION" else 0.5
    if p_zero is None:
        p_zero = 0.01 if regression_detected else 0.5
    return StatisticalGateMetricEvidence(
        metric_name=name,
        scale=resolved_scale,
        status=status,
        reasons=tuple(reasons) or (("noninferiority_not_shown",) if status == "UNDERPOWERED" else ("effective_pairs_below_minimum",) if status == "UNMEASURABLE" else ()),
        margin=margin,
        n_pairs=100 if measurable else 3,
        estimate=-0.01 if measurable else None,
        lower=-0.04 if measurable else None,
        upper=0.02 if measurable else None,
        baseline_only=5 if resolved_scale == "binary" and measurable else None,
        candidate_only=4 if resolved_scale == "binary" and measurable else None,
        p_margin_regression_adjusted=p_margin if measurable else None,
        p_zero_regression_adjusted=p_zero if measurable else None,
        regression_detected=regression_detected,
        limitations=("independence",),
    )


def _evidence(*metrics, **overrides):
    payload = dict(method_version="paired-gate/2", alpha=ALPHA, metrics=tuple(sorted(metrics, key=lambda m: m.metric_name)))
    payload.update(overrides)
    return StatisticalGateEvidence(**payload)


def _subject(evidence=None, **overrides):
    payload = dict(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id="cand-1",
        baseline_version_id="base-1",
        total_cases=100,
        passed_cases=100,
        failed_cases=0,
        candidate_evidence_count=1,
        baseline_evidence_count=1,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
        metric_measurements=tuple(_measurement(name) for name in GATED),
        baseline_metric_measurements=tuple(_measurement(name) for name in GATED),
        release_critical_metrics=GATED,
        statistical_gate=evidence,
    )
    payload.update(overrides)
    return PolicySubject(**payload)


def _all_noninferior():
    return _evidence(_metric("exact_match", "NON_INFERIOR"), _metric("semantic_similarity", "NON_INFERIOR"))


def _evaluate(subject, rules=None, candidate=1.0, baseline=1.0, order=None):
    return evaluate_release_policy(subject, candidate, baseline, rules=rules or _rules(), rule_evaluation_order=order)


def _finding(evaluation, rule_id):
    return next(f for f in evaluation.findings if f.rule_id is rule_id)


def test_version_constants_and_selection():
    assert STATISTICAL_DECISION_SEMANTICS_VERSION == "3.0.0"
    assert DECISION_SEMANTICS_VERSION == "2.0.0"
    assert SUPPORTED_DECISION_SEMANTICS_VERSIONS == frozenset({"1.0.0", "2.0.0", "3.0.0", "4.0.0", "5.0.0"})
    assert DEPLOYABLE_DECISION_SEMANTICS_VERSIONS == frozenset({"2.0.0", "3.0.0", "4.0.0", "5.0.0"})
    assert decision_semantics_version_for(PolicyRules()) == "2.0.0"
    assert decision_semantics_version_for(_rules()) == "3.0.0"


def test_3_0_0_catalog_is_2_0_0_minus_retired_plus_four_rules():
    current = [e.rule_id for e in catalog_for_version("2.0.0")]
    gated = [e.rule_id for e in catalog_for_version("3.0.0")]
    retired = {PolicyRuleId.PASS_RATE_REGRESSION, PolicyRuleId.STATISTICAL_METRIC_REGRESSION}
    added = {MR, CONFIG, UNMEASURABLE, NOT_SHOWN}

    assert set(gated) == (set(current) - retired) | added
    assert not (set(gated) & retired)
    priorities = [e.priority for e in catalog_for_version("3.0.0")]
    assert priorities == sorted(priorities) and len(set(priorities)) == len(priorities)
    for rule_id in set(current) - retired:
        assert outcome_for(rule_id, "3.0.0") is outcome_for(rule_id, "2.0.0")
        assert category_for(rule_id, "3.0.0") is category_for(rule_id, "2.0.0")
        assert priority_for(rule_id, "3.0.0") == priority_for(rule_id, "2.0.0")


def test_new_rules_have_the_planned_outcome_category_and_priority():
    assert (outcome_for(MR, "3.0.0"), category_for(MR, "3.0.0"), priority_for(MR, "3.0.0")) == (PolicyOutcome.BLOCKED, PolicyRuleCategory.REGRESSION_GATE, 60)
    assert (outcome_for(CONFIG, "3.0.0"), category_for(CONFIG, "3.0.0"), priority_for(CONFIG, "3.0.0")) == (PolicyOutcome.BLOCKED, PolicyRuleCategory.POLICY_CONFIGURATION, 85)
    assert (outcome_for(UNMEASURABLE, "3.0.0"), category_for(UNMEASURABLE, "3.0.0"), priority_for(UNMEASURABLE, "3.0.0")) == (PolicyOutcome.INCONCLUSIVE, PolicyRuleCategory.MEASUREMENT_TRUST, 97)
    assert (outcome_for(NOT_SHOWN, "3.0.0"), category_for(NOT_SHOWN, "3.0.0"), priority_for(NOT_SHOWN, "3.0.0")) == (PolicyOutcome.INCONCLUSIVE, PolicyRuleCategory.STATISTICAL_EVIDENCE, 135)


def test_new_rules_are_absent_from_older_catalogs():
    for version in (LEGACY_DECISION_SEMANTICS_VERSION, DECISION_SEMANTICS_VERSION):
        ids = {e.rule_id for e in catalog_for_version(version)}
        assert not ids & {MR, CONFIG, UNMEASURABLE, NOT_SHOWN}


def test_legacy_catalog_is_unchanged():
    legacy = catalog_for_version("1.0.0")
    assert len(legacy) == 20
    assert outcome_for(PolicyRuleId.PASS_RATE_REGRESSION, "1.0.0") is PolicyOutcome.BLOCKED
    assert priority_for(PolicyRuleId.ALL_REQUIREMENTS_SATISFIED, "1.0.0") == 200


def test_ungated_rules_still_use_2_0_0():
    subject = _subject(None, baseline_version_id=None, baseline_evidence_count=0, baseline_metric_measurements=None, release_critical_metrics=())
    evaluation = evaluate_release_policy(subject, 1.0, None, rules=PolicyRules())

    assert evaluation.decision_semantics_version == "2.0.0"
    assert [f.rule_id for f in evaluation.findings] == [e.rule_id for e in catalog_for_version("2.0.0")]


def test_ungated_rules_refuse_gate_evidence():
    with pytest.raises(ValueError, match="statistical_gate"):
        evaluate_release_policy(_subject(_all_noninferior()), 1.0, 1.0, rules=PolicyRules())


def test_all_noninferior_is_allowed_under_3_0_0():
    evaluation = _evaluate(_subject(_all_noninferior()))

    assert evaluation.decision_semantics_version == "3.0.0"
    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert evaluation.rule_id is ALL
    assert [f.rule_id for f in evaluation.findings] == [e.rule_id for e in catalog_for_version("3.0.0")]
    for rule_id in (MR, CONFIG, UNMEASURABLE, NOT_SHOWN):
        assert _finding(evaluation, rule_id).status is PolicyFindingStatus.NOT_MATCHED


def test_meaningful_regression_blocks():
    evidence = _evidence(_metric("exact_match", "MEANINGFUL_REGRESSION", regression_detected=True), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = _evaluate(_subject(evidence))

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is MR
    assert evaluation.category is PolicyRuleCategory.REGRESSION_GATE
    assert evaluation.missing_requirements == ("metric.noninferior:exact_match",)
    finding = _finding(evaluation, MR)
    assert finding.metrics["statistical_gate"]["exact_match"]["status"] == "MEANINGFUL_REGRESSION"
    trace = finding.trace_dict()
    assert trace["observed"]["exact_match.p_margin_adjusted"] == pytest.approx(0.01)
    assert trace["expected"]["exact_match.margin"] == pytest.approx(0.05)
    assert trace["expected"]["exact_match.alpha"] == pytest.approx(ALPHA)


def test_underpowered_is_inconclusive_and_never_allowed():
    evidence = _evidence(_metric("exact_match", "UNDERPOWERED"), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = _evaluate(_subject(evidence))

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is NOT_SHOWN
    assert evaluation.category is PolicyRuleCategory.STATISTICAL_EVIDENCE
    assert evaluation.missing_requirements == ("metric.noninferior:exact_match",)
    assert _finding(evaluation, ALL).status is PolicyFindingStatus.NOT_MATCHED


def test_unmeasurable_is_inconclusive_and_never_allowed():
    evidence = _evidence(_metric("exact_match", "UNMEASURABLE"), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = _evaluate(_subject(evidence))

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is UNMEASURABLE
    assert evaluation.missing_requirements == ("metric.comparable:exact_match",)
    assert _finding(evaluation, UNMEASURABLE).reason_codes == ("effective_pairs_below_minimum",)


def test_unmeasurable_outranks_underpowered():
    evidence = _evidence(_metric("exact_match", "UNMEASURABLE"), _metric("semantic_similarity", "UNDERPOWERED"))
    evaluation = _evaluate(_subject(evidence))

    assert evaluation.rule_id is UNMEASURABLE
    assert _finding(evaluation, NOT_SHOWN).status is PolicyFindingStatus.MATCHED


def test_existing_blocked_rule_outranks_the_gate():
    evidence = _evidence(_metric("exact_match", "UNDERPOWERED"), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = _evaluate(_subject(evidence, execution_status=ExecutionStatus.FAILED))

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is PolicyRuleId.EXECUTION_NOT_COMPLETED


def test_review_outranks_inconclusive_gate_results():
    evidence = _evidence(_metric("exact_match", "UNDERPOWERED"), _metric("semantic_similarity", "UNMEASURABLE"))
    evaluation = _evaluate(_subject(evidence, passed_cases=90, failed_cases=10), candidate=0.9)

    assert evaluation.outcome is PolicyOutcome.REVIEW
    assert evaluation.rule_id is PolicyRuleId.CANDIDATE_CASE_FAILURES
    assert "pass rate did not regress" not in evaluation.reasons[0]


def test_meaningful_regression_outranks_review():
    evidence = _evidence(_metric("exact_match", "MEANINGFUL_REGRESSION", regression_detected=True), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = _evaluate(_subject(evidence, passed_cases=90, failed_cases=10), candidate=0.9)

    assert evaluation.rule_id is MR


def test_out_of_range_is_primary_over_unmeasurable_and_forces_the_metric_unmeasurable():
    evidence = _all_noninferior()
    subject = _subject(evidence, metric_measurements=(_measurement("exact_match", out_of_range_rows=1), _measurement("semantic_similarity")))
    evaluation = _evaluate(subject)

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is PolicyRuleId.MEASUREMENT_OUT_OF_RANGE
    finding = _finding(evaluation, UNMEASURABLE)
    assert finding.status is PolicyFindingStatus.MATCHED
    assert "out_of_range_measurement" in finding.reason_codes
    assert finding.metrics["statistical_gate"]["exact_match"]["status"] == "UNMEASURABLE"


def test_baseline_out_of_range_also_makes_the_metric_unmeasurable():
    subject = _subject(_all_noninferior(), baseline_metric_measurements=(_measurement("exact_match"), _measurement("semantic_similarity", mean=1.5)))
    evaluation = _evaluate(subject)

    assert _finding(evaluation, UNMEASURABLE).metrics["statistical_gate"]["semantic_similarity"]["status"] == "UNMEASURABLE"
    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE


def test_no_baseline_under_a_gated_policy_is_unmeasurable():
    subject = _subject(None, baseline_version_id=None, baseline_evidence_count=0, baseline_metric_measurements=None)
    evaluation = _evaluate(subject, baseline=None)

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is UNMEASURABLE
    finding = _finding(evaluation, UNMEASURABLE)
    assert finding.reason_codes == ("no_baseline",)
    assert finding.missing_requirements == ("metric.comparable:exact_match", "metric.comparable:semantic_similarity")
    assert _finding(evaluation, MR).status is PolicyFindingStatus.NOT_EVALUATED
    assert _finding(evaluation, MR).reason_codes == ("precondition_unmet:no_baseline",)
    assert _finding(evaluation, NOT_SHOWN).status is PolicyFindingStatus.NOT_EVALUATED


def test_missing_gate_evidence_is_unmeasurable_never_allowed():
    evaluation = _evaluate(_subject(None))

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is UNMEASURABLE
    assert _finding(evaluation, UNMEASURABLE).reason_codes == ("no_gate_evidence",)


def test_gating_metric_not_declared_by_the_plan_is_a_configuration_error():
    evidence = _all_noninferior()
    subject = _subject(evidence, release_critical_metrics=("exact_match",), metric_measurements=(_measurement("exact_match"),), baseline_metric_measurements=(_measurement("exact_match"),))
    evaluation = _evaluate(subject)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is CONFIG
    assert evaluation.missing_requirements == ("statistical_gate.metric_declared:semantic_similarity",)


def test_gating_metric_without_an_evaluator_is_a_configuration_error():
    evidence = _evidence(_metric("exact_match", "NON_INFERIOR"), _metric("semantic_similarity", "UNMEASURABLE", reasons=("no_evaluator",)), metrics_without_evaluator=("semantic_similarity",))
    evaluation = _evaluate(_subject(evidence))

    assert evaluation.rule_id is CONFIG
    assert evaluation.missing_requirements == ("statistical_gate.metric_evaluator:semantic_similarity",)


def test_configuration_error_outranks_meaningful_regression_in_priority_order_only_after_it():
    evidence = _evidence(_metric("exact_match", "MEANINGFUL_REGRESSION", regression_detected=True), _metric("semantic_similarity", "NON_INFERIOR"), metrics_without_evaluator=("semantic_similarity",))
    evaluation = _evaluate(_subject(evidence))

    assert evaluation.rule_id is MR
    assert _finding(evaluation, CONFIG).status is PolicyFindingStatus.MATCHED


@pytest.mark.parametrize(
    "evidence",
    [
        lambda: _evidence(_metric("exact_match", "NON_INFERIOR")),
        lambda: _evidence(_metric("exact_match", "NON_INFERIOR"), _metric("semantic_similarity", "NON_INFERIOR"), _metric("retrieval", "NON_INFERIOR")),
        lambda: _evidence(_metric("exact_match", "NON_INFERIOR", margin=0.03), _metric("semantic_similarity", "NON_INFERIOR")),
        lambda: _evidence(_metric("exact_match", "NON_INFERIOR"), _metric("semantic_similarity", "NON_INFERIOR"), alpha=0.025),
        lambda: _evidence(_metric("exact_match", "NON_INFERIOR", scale="bounded_continuous"), _metric("semantic_similarity", "NON_INFERIOR")),
        lambda: _evidence(_metric("exact_match", "MEANINGFUL_REGRESSION", p_margin=0.2), _metric("semantic_similarity", "NON_INFERIOR")),
        lambda: _evidence(_metric("exact_match", "UNDERPOWERED", regression_detected=True, p_zero=0.2), _metric("semantic_similarity", "NON_INFERIOR")),
        lambda: _evidence(_metric("exact_match", "UNDERPOWERED", regression_detected=False, p_zero=0.01), _metric("semantic_similarity", "NON_INFERIOR")),
    ],
    ids=["missing_metric", "extra_metric", "margin", "alpha", "scale", "mr_without_p", "flag_without_p", "p_without_flag"],
)
def test_evidence_inconsistent_with_the_pinned_rules_is_refused(evidence):
    with pytest.raises(ValueError, match="statistical gate evidence"):
        _evaluate(_subject(evidence()))


def test_unmeasurable_evidence_needs_a_reason_and_no_regression_flag():
    with pytest.raises(ValueError):
        StatisticalGateMetricEvidence(metric_name="exact_match", scale="binary", status="UNMEASURABLE", reasons=(), margin=0.05, n_pairs=0)
    with pytest.raises(ValueError):
        StatisticalGateMetricEvidence(metric_name="exact_match", scale="binary", status="UNMEASURABLE", reasons=("no_estimate",), margin=0.05, n_pairs=0, regression_detected=True)


def test_evidence_metrics_must_be_sorted_and_unique():
    with pytest.raises(ValueError):
        StatisticalGateEvidence(method_version="paired-gate/2", alpha=ALPHA, metrics=(_metric("semantic_similarity", "NON_INFERIOR"), _metric("exact_match", "NON_INFERIOR")))
    with pytest.raises(ValueError):
        StatisticalGateEvidence(method_version="paired-gate/2", alpha=ALPHA, metrics=(_metric("exact_match", "NON_INFERIOR"), _metric("exact_match", "NON_INFERIOR")))


def test_regressions_within_margin_and_underpowered_are_recorded():
    evidence = _evidence(_metric("exact_match", "UNDERPOWERED", regression_detected=True), _metric("semantic_similarity", "NON_INFERIOR", regression_detected=True))
    evaluation = _evaluate(_subject(evidence))
    finding = _finding(evaluation, NOT_SHOWN)

    assert finding.metrics["regression_detected_underpowered"] == ["exact_match"]
    assert finding.metrics["regression_within_margin"] == ["semantic_similarity"]


def test_regression_within_margin_is_recorded_on_an_allowed_decision():
    evidence = _evidence(_metric("exact_match", "NON_INFERIOR", regression_detected=True), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = _evaluate(_subject(evidence))

    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert evaluation.metrics["regression_within_margin"] == ["exact_match"]


def test_3_0_0_ignores_pass_rate_regression():
    evaluation = _evaluate(_subject(_all_noninferior()), candidate=0.5, baseline=0.9)

    assert evaluation.rule_id is ALL


def test_thresholds_still_apply_under_3_0_0():
    rules = _rules(metric_thresholds={"exact_match": 0.5, "semantic_similarity": 0.95})
    evaluation = _evaluate(_subject(_all_noninferior()), rules=rules)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is PolicyRuleId.METRIC_BELOW_THRESHOLD


def test_shuffled_order_gives_the_same_3_0_0_bytes():
    evidence = _evidence(_metric("exact_match", "UNDERPOWERED", regression_detected=True), _metric("semantic_similarity", "UNMEASURABLE"))
    subject = _subject(evidence, passed_cases=95, failed_cases=5)
    catalog_ids = [e.rule_id for e in catalog_for_version("3.0.0")]
    shuffled = list(catalog_ids)
    random.Random(7).shuffle(shuffled)
    normal = _evaluate(subject, candidate=0.95)
    for order in (tuple(reversed(catalog_ids)), tuple(shuffled)):
        other = _evaluate(subject, candidate=0.95, order=order)
        assert other.rule_id is normal.rule_id
        assert serialize_findings(other.findings) == serialize_findings(normal.findings)


def test_3_0_0_order_must_cover_the_3_0_0_catalog():
    order = tuple(e.rule_id for e in catalog_for_version("2.0.0"))
    with pytest.raises(ValueError, match="rule_evaluation_order"):
        _evaluate(_subject(_all_noninferior()), order=order)


def test_trace_is_numeric_and_json_serialisable():
    evidence = _evidence(_metric("exact_match", "UNDERPOWERED", regression_detected=True), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = _evaluate(_subject(evidence))
    parsed = json.loads(serialize_findings(evaluation.findings))
    for item in parsed:
        for value in list(item["observed"].values()) + list(item["expected"].values()):
            assert isinstance(value, (int, float))


def _evidence_from_results(results):
    metrics = []
    for result in results:
        estimate = result.estimate
        binary = estimate is not None and estimate.scale == "binary"
        metrics.append(
            StatisticalGateMetricEvidence(
                metric_name=result.metric_name,
                scale=result.scale,
                status=result.status,
                reasons=result.reasons,
                margin=result.margin,
                n_pairs=result.n_pairs,
                estimate=None if estimate is None else estimate.estimate,
                lower=None if estimate is None else estimate.lower,
                upper=None if estimate is None else estimate.upper,
                baseline_only=estimate.baseline_only_pass if binary else None,
                candidate_only=estimate.candidate_only_pass if binary else None,
                p_margin_regression_adjusted=None if result.status == "UNMEASURABLE" else result.p_margin_regression_adjusted,
                p_zero_regression_adjusted=None if result.status == "UNMEASURABLE" else result.p_zero_regression_adjusted,
                regression_detected=result.regression_detected,
                limitations=result.limitations,
            )
        )
    return _evidence(*metrics)


def _worked_example(margin):
    baseline = [1] * 70 + [1] * 10 + [0] * 2 + [0] * 18
    candidate = [1] * 70 + [0] * 10 + [1] * 2 + [0] * 18
    estimate = binary_paired_estimate(baseline, candidate, margin=margin, alpha=ALPHA)
    results = classify_gate(
        [GateMetricInput(metric_name="exact_match", scale="binary", margin=margin, estimate=estimate)],
        alpha=ALPHA,
        min_effective_pairs=15,
        min_pairs_continuous_noninferiority=100,
    )
    rules = _rules(metrics=("exact_match",), margin=margin)
    subject = _subject(
        _evidence_from_results(results),
        passed_cases=72,
        failed_cases=28,
        metric_measurements=(_measurement("exact_match", mean=0.72),),
        baseline_metric_measurements=(_measurement("exact_match", mean=0.8),),
        release_critical_metrics=("exact_match",),
    )
    return evaluate_release_policy(subject, 0.72, 0.8, rules=rules)


def test_worked_example_at_margin_0_03_is_inconclusive_with_the_regression_recorded():
    evaluation = _worked_example(0.03)

    assert evaluation.outcome is PolicyOutcome.REVIEW
    not_shown = _finding(evaluation, NOT_SHOWN)
    assert not_shown.status is PolicyFindingStatus.MATCHED
    assert not_shown.metrics["regression_detected_underpowered"] == ["exact_match"]
    assert _finding(evaluation, MR).status is PolicyFindingStatus.NOT_MATCHED


def test_worked_example_without_case_failures_review_is_inconclusive_at_0_03_and_blocked_at_0_01():
    rules_kwargs = dict(review_on_candidate_case_failure=False)
    for margin, outcome, rule_id in ((0.03, PolicyOutcome.INCONCLUSIVE, NOT_SHOWN), (0.01, PolicyOutcome.BLOCKED, MR)):
        baseline = [1] * 80 + [0] * 20
        candidate = [1] * 70 + [0] * 10 + [1] * 2 + [0] * 18
        estimate = binary_paired_estimate(baseline, candidate, margin=margin, alpha=ALPHA)
        results = classify_gate(
            [GateMetricInput(metric_name="exact_match", scale="binary", margin=margin, estimate=estimate)],
            alpha=ALPHA,
            min_effective_pairs=15,
            min_pairs_continuous_noninferiority=100,
        )
        subject = _subject(
            _evidence_from_results(results),
            passed_cases=72,
            failed_cases=28,
            metric_measurements=(_measurement("exact_match", mean=0.72),),
            baseline_metric_measurements=(_measurement("exact_match", mean=0.8),),
            release_critical_metrics=("exact_match",),
        )
        evaluation = evaluate_release_policy(subject, 0.72, 0.8, rules=_rules(metrics=("exact_match",), margin=margin, **rules_kwargs))
        assert evaluation.outcome is outcome
        assert evaluation.rule_id is rule_id
