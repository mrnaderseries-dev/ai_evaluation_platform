from __future__ import annotations

import json
import math

import pytest

from ai_eval_platform.evaluation.metric_semantics import (
    METRIC_SEMANTICS,
    semantics_for,
    value_outside_declared_bounds,
)
from ai_eval_platform.policy.engine import (
    ExecutionStatus,
    MetricMeasurement,
    MetricRegression,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
    parse_metric_thresholds,
)
from ai_eval_platform.policy.rule_catalog import (
    DECISION_SEMANTICS_VERSION,
    LEGACY_DECISION_SEMANTICS_VERSION,
    PolicyFindingStatus,
    PolicyOutcome,
    PolicyRuleCategory,
    PolicyRuleId,
    catalog_entry,
    catalog_for_version,
)

OUT_OF_RANGE = PolicyRuleId.MEASUREMENT_OUT_OF_RANGE
OOR_REASON = "precondition_unmet:out_of_range_measurement"
SCORE_METRICS = frozenset(
    {
        "answer_text", "citation", "exact_match", "expected_actions", "groundedness", "retrieval",
        "semantic_similarity", "tool_usage",
    }
)


def _rules(**thresholds: float) -> PolicyRules:
    return PolicyRules(
        policy_version="2.0.0",
        metric_thresholds=dict(thresholds),
        ungated_metrics=SCORE_METRICS - set(thresholds),
    )


def _m(name="groundedness", *, mean=0.8, measured=2, total=2, successful=None, oor=0, kinds=None):
    payload = dict(metric_name=name, measured_rows=measured, total_rows=total, mean_score=mean)
    if successful is not None:
        payload["successful_rows"] = successful
    if oor:
        payload["out_of_range_rows"] = oor
    if kinds is not None:
        payload["failure_kind_counts"] = kinds
    return MetricMeasurement(**payload)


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
        metric_measurements=(_m(),),
    )
    payload.update(overrides)
    return PolicySubject(**payload)


def _regression(name, *, baseline_median=0.8, candidate_median=0.5):
    return MetricRegression(
        metric_name=name,
        differential_analysis_id=f"da-{name}",
        adjusted_p_value=0.001,
        alpha=0.05,
        median_difference=candidate_median - baseline_median,
        baseline_median=baseline_median,
        candidate_median=candidate_median,
    )


def _finding(evaluation, rule_id):
    (finding,) = [f for f in evaluation.findings if f.rule_id is rule_id]
    return finding


def _evaluate(subject, rules=None, baseline_pass_rate=None):
    kwargs = {} if rules is None else {"rules": rules}
    return evaluate_release_policy(subject, subject.candidate_pass_rate, baseline_pass_rate, **kwargs)


def test_semantic_similarity_declares_raw_cosine_bounds():
    semantics = semantics_for("semantic_similarity")

    assert (semantics.lower_bound, semantics.upper_bound) == (-1.0, 1.0)
    assert semantics.has_declared_bounds
    assert semantics.bounds_text == "[-1, 1]"
    assert semantics_for("groundedness").bounds_text == "[0, 1]"


def test_only_score_metrics_with_both_bounds_are_bounded():
    bounded = {name for name, s in METRIC_SEMANTICS.items() if s.has_declared_bounds}

    assert bounded == SCORE_METRICS
    assert not semantics_for("latency").has_declared_bounds


@pytest.mark.parametrize(
    ("metric", "value", "expected"),
    [
        ("groundedness", 1.5, True),
        ("groundedness", -0.1, True),
        ("groundedness", 0.0, False),
        ("groundedness", 1.0, False),
        ("semantic_similarity", -0.5, False),
        ("semantic_similarity", -1.0, False),
        ("semantic_similarity", -1.2, True),
        ("semantic_similarity", 1.01, True),
        ("latency", 1e9, False),
        ("unknown_metric", 99.0, False),
        ("groundedness", math.nan, False),
        ("groundedness", math.inf, False),
        ("groundedness", -math.inf, False),
    ],
)
def test_value_outside_declared_bounds(metric, value, expected):
    assert value_outside_declared_bounds(metric, value) is expected


def test_contains_requires_a_finite_value_within_both_bounds():
    semantics = semantics_for("semantic_similarity")

    assert semantics.contains(-0.5)
    assert semantics.contains(1.0)
    assert not semantics.contains(math.nan)
    assert not semantics.contains(1.5)
    assert not semantics_for("latency").contains(10.0)


def test_signed_thresholds_follow_declared_bounds():
    assert PolicyRules(metric_thresholds={"semantic_similarity": -0.5}).metric_thresholds == {
        "semantic_similarity": -0.5
    }
    assert parse_metric_thresholds("semantic_similarity=-0.5") == {"semantic_similarity": -0.5}

    for spec in ("groundedness=-0.1", "groundedness=1.5", "semantic_similarity=-1.5", "semantic_similarity=1.5"):
        with pytest.raises(ValueError, match="declared bounds"):
            parse_metric_thresholds(spec)

    for thresholds in ({"groundedness": -0.1}, {"groundedness": 1.5}, {"semantic_similarity": -1.5}):
        with pytest.raises(ValueError, match="declared bounds"):
            PolicyRules(metric_thresholds=thresholds)


def test_metric_measurement_keeps_existing_constructors_and_defaults():
    measurement = MetricMeasurement(metric_name="groundedness", measured_rows=1, total_rows=2, mean_score=0.5)

    assert measurement.out_of_range_rows == 0
    assert measurement.failure_kind_counts == {}


def test_metric_measurement_out_of_range_rows_must_fit_the_total():
    _m(measured=1, total=2, successful=1, oor=1)

    with pytest.raises(ValueError):
        _m(measured=2, total=2, successful=2, oor=1)

    with pytest.raises(ValueError):
        _m(measured=2, total=2, oor=1)

    with pytest.raises(ValueError):
        MetricMeasurement(metric_name="groundedness", total_rows=2, out_of_range_rows=-1)


@pytest.mark.parametrize(
    "kinds",
    [{"bogus": 1}, {"timeout": 0}, {"timeout": -2}, {"": 1}],
)
def test_failure_kind_counts_reject_unknown_keys_and_non_positive_counts(kinds):
    with pytest.raises(ValueError):
        _m(measured=0, total=3, mean=None, kinds=kinds)


def test_failure_kind_counts_serialize_sorted_and_accept_missing_and_unknown():
    measurement = _m(
        measured=0,
        total=4,
        mean=None,
        kinds={"unknown": 1, "timeout": 1, "missing": 1, "provider_error": 1},
    )
    dumped = measurement.model_dump(mode="json")

    assert list(dumped["failure_kind_counts"]) == ["missing", "provider_error", "timeout", "unknown"]
    assert json.dumps(dumped, sort_keys=False).index('"missing"') < json.dumps(dumped).index('"unknown"')


def test_the_rule_is_new_in_2_0_0_with_priority_95():
    entry = catalog_entry(OUT_OF_RANGE, DECISION_SEMANTICS_VERSION)

    assert entry.outcome is PolicyOutcome.INCONCLUSIVE
    assert entry.category is PolicyRuleCategory.MEASUREMENT_TRUST
    assert entry.priority == 95
    assert OUT_OF_RANGE not in {e.rule_id for e in catalog_for_version(LEGACY_DECISION_SEMANTICS_VERSION)}


def test_out_of_range_rows_make_a_direct_caller_inconclusive_without_a_threshold():
    evaluation = _evaluate(_subject(metric_measurements=(_m(measured=1, total=2, successful=1, oor=1),)))

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is OUT_OF_RANGE
    assert evaluation.category is PolicyRuleCategory.MEASUREMENT_TRUST
    assert evaluation.missing_requirements == ("measurement.in_range:groundedness",)


def test_a_mean_outside_bounds_fires_even_without_row_counts():
    evaluation = _evaluate(_subject(metric_measurements=(_m(mean=1.4),)))

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is OUT_OF_RANGE


def test_baseline_out_of_range_also_fires():
    subject = _subject(
        baseline_version_id="v1",
        baseline_evidence_count=1,
        baseline_metric_measurements=(_m(measured=1, total=2, successful=1, oor=1),),
    )

    evaluation = _evaluate(subject, baseline_pass_rate=1.0)

    assert evaluation.rule_id is OUT_OF_RANGE
    assert evaluation.missing_requirements == ("measurement.in_range:groundedness",)


def test_unbounded_and_in_range_measurements_do_not_fire():
    subject = _subject(
        metric_measurements=(
            _m("latency", mean=50000.0),
            _m("semantic_similarity", mean=-0.4),
        )
    )

    evaluation = _evaluate(subject)
    finding = _finding(evaluation, OUT_OF_RANGE)

    assert finding.status is PolicyFindingStatus.NOT_MATCHED
    assert evaluation.outcome is PolicyOutcome.ALLOWED


def test_the_finding_trace_is_numeric_only():
    evaluation = _evaluate(_subject(metric_measurements=(_m(measured=1, total=2, successful=1, oor=1, mean=0.5),)))
    trace = _finding(evaluation, OUT_OF_RANGE).trace_dict()

    assert trace["status"] == "matched"
    assert trace["observed"]
    assert all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in trace["observed"].values())
    assert all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in trace["expected"].values())
    assert trace["observed"]["groundedness.candidate.out_of_range_rows"] == 1
    assert trace["expected"]["groundedness.lower_bound"] == 0.0
    assert trace["expected"]["groundedness.upper_bound"] == 1.0


def test_below_threshold_is_not_evaluated_for_an_out_of_range_metric():
    subject = _subject(metric_measurements=(_m(mean=0.4, measured=1, total=2, successful=1, oor=1),))

    evaluation = _evaluate(subject, _rules(groundedness=0.7))
    below = _finding(evaluation, PolicyRuleId.METRIC_BELOW_THRESHOLD)

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is OUT_OF_RANGE
    assert below.status is PolicyFindingStatus.NOT_EVALUATED
    assert below.reason_codes == (OOR_REASON,)


def test_a_trusted_below_threshold_metric_still_blocks_alongside_an_untrusted_one():
    subject = _subject(
        metric_measurements=(
            _m("groundedness", mean=0.4, measured=1, total=2, successful=1, oor=1),
            _m("retrieval", mean=0.2),
        )
    )

    evaluation = _evaluate(subject, _rules(groundedness=0.7, retrieval=0.7))

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is PolicyRuleId.METRIC_BELOW_THRESHOLD
    assert evaluation.missing_requirements == ("metric.threshold:retrieval",)
    assert _finding(evaluation, OUT_OF_RANGE).status is PolicyFindingStatus.MATCHED


def test_threshold_not_measured_stays_matched_beside_out_of_range():
    subject = _subject(metric_measurements=(_m(mean=None, measured=0, total=2, successful=0, oor=2),))

    evaluation = _evaluate(subject, _rules(groundedness=0.7))

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is OUT_OF_RANGE
    assert _finding(evaluation, PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED).status is PolicyFindingStatus.MATCHED
    assert _finding(evaluation, OUT_OF_RANGE).status is PolicyFindingStatus.MATCHED


def test_the_threshold_observation_keys_are_unchanged():
    subject = _subject(metric_measurements=(_m(mean=0.4, measured=1, total=2, successful=1, oor=1),))

    evaluation = _evaluate(subject, _rules(groundedness=0.7))
    observation = _finding(evaluation, PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED).metrics["metric_thresholds"]

    assert set(observation["groundedness"]) == {
        "threshold",
        "mean_score",
        "measured_rows",
        "total_rows",
        "direction",
        "unit",
    }


def test_blocked_outranks_out_of_range():
    subject = _subject(
        execution_status=ExecutionStatus.FAILED,
        metric_measurements=(_m(mean=1.4),),
    )

    evaluation = _evaluate(subject)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is PolicyRuleId.EXECUTION_NOT_COMPLETED
    assert _finding(evaluation, OUT_OF_RANGE).status is PolicyFindingStatus.MATCHED


def test_review_outranks_out_of_range():
    subject = _subject(passed_cases=4, failed_cases=1, metric_measurements=(_m(mean=1.4),))

    evaluation = _evaluate(subject)

    assert evaluation.outcome is PolicyOutcome.REVIEW
    assert evaluation.rule_id is PolicyRuleId.CANDIDATE_CASE_FAILURES
    assert _finding(evaluation, OUT_OF_RANGE).status is PolicyFindingStatus.MATCHED


def test_a_trusted_regression_still_blocks():
    subject = _subject(comparison_regressions=(_regression("groundedness"),))

    evaluation = _evaluate(subject)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is PolicyRuleId.STATISTICAL_METRIC_REGRESSION
    assert evaluation.missing_requirements == ("metric.regression:groundedness",)
    assert _finding(evaluation, OUT_OF_RANGE).status is PolicyFindingStatus.NOT_MATCHED


def test_a_regression_on_out_of_range_evidence_is_not_trusted():
    subject = _subject(
        metric_measurements=(_m(measured=1, total=2, successful=1, oor=1),),
        comparison_regressions=(_regression("groundedness"),),
    )

    evaluation = _evaluate(subject)
    regression = _finding(evaluation, PolicyRuleId.STATISTICAL_METRIC_REGRESSION)
    trust = _finding(evaluation, OUT_OF_RANGE)

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is OUT_OF_RANGE
    assert regression.status is PolicyFindingStatus.NOT_EVALUATED
    assert regression.reason_codes == (OOR_REASON,)
    assert trust.metrics["untrusted_regressions"] == ["groundedness"]


def test_a_regression_with_a_median_outside_bounds_is_not_trusted():
    subject = _subject(comparison_regressions=(_regression("groundedness", baseline_median=1.3, candidate_median=0.5),))

    evaluation = _evaluate(subject)

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is OUT_OF_RANGE
    assert evaluation.missing_requirements == ("measurement.in_range:groundedness",)
    assert _finding(evaluation, PolicyRuleId.STATISTICAL_METRIC_REGRESSION).status is PolicyFindingStatus.NOT_EVALUATED


def test_mixed_regressions_block_on_the_trusted_metric_only():
    subject = _subject(
        metric_measurements=(_m("groundedness", measured=1, total=2, successful=1, oor=1), _m("retrieval")),
        comparison_regressions=(_regression("groundedness"), _regression("retrieval")),
    )

    evaluation = _evaluate(subject)
    trust = _finding(evaluation, OUT_OF_RANGE)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is PolicyRuleId.STATISTICAL_METRIC_REGRESSION
    assert evaluation.missing_requirements == ("metric.regression:retrieval",)
    assert "groundedness" not in " ".join(evaluation.reasons)
    assert trust.status is PolicyFindingStatus.MATCHED
    assert trust.metrics["untrusted_regressions"] == ["groundedness"]


def test_a_negative_in_range_semantic_similarity_is_gated_normally():
    subject = _subject(metric_measurements=(_m("semantic_similarity", mean=-0.4),))

    allowed = _evaluate(subject, _rules(semantic_similarity=-0.6))
    blocked = _evaluate(subject, _rules(semantic_similarity=0.0))

    assert allowed.outcome is PolicyOutcome.ALLOWED
    assert blocked.outcome is PolicyOutcome.BLOCKED
    assert blocked.rule_id is PolicyRuleId.METRIC_BELOW_THRESHOLD
    assert _finding(blocked, OUT_OF_RANGE).status is PolicyFindingStatus.NOT_MATCHED
