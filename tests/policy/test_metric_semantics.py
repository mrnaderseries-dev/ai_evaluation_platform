"""The metric vocabulary: what a number means, and which gates are real.

Two defects motivated this module and these tests:

* ``PolicyRules.metric_thresholds`` accepted any metric name in ``[0, 1]`` and
  compared it against ``metrics["value"]``. ``latency`` records *milliseconds*
  there, so a ``latency=0.5`` threshold could never fire — a gate that existed
  only on paper. The registry refuses such a threshold at configuration time and
  names the unit in the error.
* Enabling value gating said nothing about the metrics it did *not* cover. A
  release-critical score metric could be left ungated because nobody decided.
  Now, once any threshold exists, every release-critical score metric must be
  either thresholded or explicitly waived, and silence blocks.

Nothing here chooses a threshold value: the registry supplies structure, the
operator supplies numbers, and a waiver is a recorded decision rather than a
default.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.metrics import (
    RESOLVABLE_METRIC_NAMES,
    metrics_without_semantics,
    semantics_without_evaluator,
)
from ai_eval_platform.evaluation.metric_semantics import (
    METRIC_SEMANTICS,
    is_score_metric,
    registered_metric_names,
    score_metric_names,
    semantics_for,
    threshold_rejection_reason,
)
from ai_eval_platform.policy.engine import (
    ENV_METRIC_THRESHOLDS,
    ExecutionStatus,
    MetricMeasurement,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
    parse_metric_thresholds,
    rules_from_environment,
)

# -- the registry itself ---------------------------------------------------

def test_every_evaluator_has_declared_semantics():
    assert metrics_without_semantics() == ()


def test_no_declared_semantics_without_an_evaluator():
    assert semantics_without_evaluator() == ()


def test_the_vocabularies_are_the_same_set():
    assert registered_metric_names() == RESOLVABLE_METRIC_NAMES


def test_scores_are_bounded_and_direction_is_declared():
    for name in score_metric_names():
        semantics = METRIC_SEMANTICS[name]

        assert semantics.is_score is True
        assert semantics.lower_bound is not None
        assert semantics.upper_bound is not None
        assert semantics.comparable_field == "score"
        assert semantics.direction in ("higher_is_better", "lower_is_better")


def test_latency_is_not_a_score_and_is_lower_is_better():
    semantics = semantics_for("latency")

    assert semantics is not None
    assert semantics.is_score is False
    assert semantics.direction == "lower_is_better"
    assert semantics.unit == "milliseconds"
    assert semantics.comparable_field == "value"
    assert is_score_metric("latency") is False


def test_an_unknown_metric_has_no_semantics():
    assert semantics_for("recall_at_k") is None
    assert threshold_rejection_reason("recall_at_k") is not None


# -- thresholds must be enforceable ----------------------------------------

def test_a_millisecond_threshold_is_refused_with_its_unit():
    with pytest.raises(ValueError) as excinfo:
        PolicyRules(metric_thresholds={"latency": 0.5})

    message = str(excinfo.value)
    assert "milliseconds" in message
    assert "lower_is_better" in message


def test_a_threshold_for_an_unregistered_metric_is_refused():
    with pytest.raises(ValueError) as excinfo:
        PolicyRules(metric_thresholds={"recall_at_k": 0.8})

    assert "recall_at_k" in str(excinfo.value)


def test_the_environment_path_refuses_a_non_score_metric():
    with pytest.raises(ValueError) as excinfo:
        parse_metric_thresholds("latency=0.5")

    assert "milliseconds" in str(excinfo.value)

    with pytest.raises(ValueError):
        rules_from_environment({ENV_METRIC_THRESHOLDS: "latency=0.5"})


# -- waivers are explicit, validated and disjoint --------------------------

def test_a_waiver_of_a_non_score_metric_is_refused():
    with pytest.raises(ValueError):
        PolicyRules(ungated_metrics=frozenset({"latency"}))


def test_a_waiver_of_an_unregistered_metric_is_refused():
    with pytest.raises(ValueError):
        PolicyRules(ungated_metrics=frozenset({"recall_at_k"}))


def test_a_metric_cannot_be_both_gated_and_waived():
    with pytest.raises(ValueError):
        PolicyRules(
            metric_thresholds={"groundedness": 0.7},
            ungated_metrics=frozenset({"groundedness"}),
        )


def test_an_unknown_unit_never_appears_in_the_observed_thresholds():
    rules = PolicyRules(
        metric_thresholds={"groundedness": 0.7},
        ungated_metrics=frozenset({"exact_match"}),
    )
    evaluation = evaluate_release_policy(_subject(), 1.0, None, rules=rules)

    observed = evaluation.metrics["metric_thresholds"]["groundedness"]

    assert observed["unit"] == "ratio"
    assert observed["direction"] == "higher_is_better"


# -- fail closed: nobody decided is not a pass -----------------------------

def _measurement(metric_name="groundedness", mean_score=0.9) -> MetricMeasurement:
    return MetricMeasurement(
        metric_name=metric_name,
        measured_rows=2,
        total_rows=2,
        mean_score=mean_score,
    )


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
            _measurement(),
            _measurement("exact_match", 0.9),
            _measurement("latency", 120.0),
        ),
        release_critical_metrics=("groundedness", "exact_match", "latency"),
    )
    payload.update(overrides)
    return PolicySubject(**payload)


def test_a_release_critical_score_metric_with_no_threshold_blocks():
    """``exact_match`` is required and a score, but nobody gated it."""

    rules = PolicyRules(
        metric_thresholds={"groundedness": 0.7},
        ungated_metrics=frozenset(),
    )

    evaluation = evaluate_release_policy(_subject(), 1.0, None, rules=rules)

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "metric_threshold_missing"
    assert evaluation.missing_requirements == (
        "metric.threshold_missing:exact_match",
    )
    # A non-score metric is not a missing gate: a [0, 1] threshold could never
    # gate latency, so demanding one would be dishonest.
    assert "latency" not in " ".join(evaluation.reasons)
    assert evaluation.metrics["ungated_metrics"] == []


def test_an_explicit_waiver_is_what_makes_the_same_subject_allowed():
    rules = PolicyRules(
        metric_thresholds={"groundedness": 0.7},
        ungated_metrics=frozenset({"exact_match"}),
    )

    evaluation = evaluate_release_policy(_subject(), 1.0, None, rules=rules)

    assert evaluation.outcome.value == "allowed"
    assert evaluation.rule_id == "all_requirements_satisfied"


def test_the_missing_threshold_rule_is_off_until_value_gating_is_enabled():
    """The default ruleset keeps its previous behaviour exactly.

    Declaring no thresholds at all is not the same as enabling gates and leaving
    some undone: the first is an unconfigured deployment, the second is a
    configuration gap that now blocks.
    """

    assert PolicyRules().metric_thresholds == {}
    assert PolicyRules().ungated_metrics == frozenset()

    evaluation = evaluate_release_policy(_subject(), 1.0, None)

    assert evaluation.outcome.value == "allowed"
    assert evaluation.rule_id == "all_requirements_satisfied"


def test_the_missing_threshold_rule_cannot_mask_an_evidence_rule():
    rules = PolicyRules(
        metric_thresholds={"groundedness": 0.7},
        ungated_metrics=frozenset(),
    )
    subject = _subject(evidence_validation_status="unknown", evidence_completeness_status="unknown")

    evaluation = evaluate_release_policy(subject, 1.0, None, rules=rules)

    assert evaluation.rule_id == "evidence_not_validated"


def test_missing_thresholds_are_reported_in_a_stable_order():
    rules = PolicyRules(
        metric_thresholds={"groundedness": 0.7},
        ungated_metrics=frozenset(),
    )
    subject = _subject(
        release_critical_metrics=("retrieval", "exact_match", "citation"),
        metric_measurements=(
            _measurement(),
            _measurement("retrieval", 0.8),
            _measurement("exact_match", 0.9),
            _measurement("citation", 0.9),
        ),
    )

    evaluation = evaluate_release_policy(subject, 1.0, None, rules=rules)

    assert evaluation.missing_requirements == (
        "metric.threshold_missing:citation",
        "metric.threshold_missing:exact_match",
        "metric.threshold_missing:retrieval",
    )
