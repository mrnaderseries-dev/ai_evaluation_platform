from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from ai_eval_platform.policy.engine import (
    ExecutionStatus,
    MetricMeasurement,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
    rules_content_hash,
)
from ai_eval_platform.policy.rule_catalog import (
    PolicyFindingStatus,
    PolicyOutcome,
    PolicyRuleId,
)
from ai_eval_platform.policy.statistical_gate import (
    StatisticalGateEvidence,
    StatisticalGateMetricEvidence,
    StatisticalGateRules,
    parse_statistical_gate,
)

ALPHA = 0.05
CONFIG = PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID
ALL = PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
GATED = ("exact_match",)


def _gate(ungated=frozenset(), gated=GATED):
    return StatisticalGateRules(
        gating_metrics=frozenset(gated),
        margins={name: 0.05 for name in gated},
        alpha=ALPHA,
        statistically_ungated_metrics=frozenset(ungated),
    )


def _rules(ungated=frozenset()):
    return PolicyRules(policy_version="3.0.0-d2-test", statistical_gate=_gate(ungated))


def _measurement(name):
    return MetricMeasurement(metric_name=name, measured_rows=100, total_rows=100, mean_score=0.9, successful_rows=100)


def _evidence():
    return StatisticalGateEvidence(
        method_version="paired-gate/2",
        alpha=ALPHA,
        metrics=(
            StatisticalGateMetricEvidence(
                metric_name="exact_match",
                scale="binary",
                status="NON_INFERIOR",
                margin=0.05,
                n_pairs=100,
                estimate=0.0,
                lower=-0.03,
                upper=0.03,
                baseline_only=0,
                candidate_only=0,
                p_margin_regression_adjusted=0.5,
                p_zero_regression_adjusted=0.5,
                limitations=("independence",),
            ),
        ),
    )


def _subject(release_critical):
    return PolicySubject(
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
        metric_measurements=tuple(_measurement(name) for name in release_critical),
        baseline_metric_measurements=tuple(_measurement(name) for name in release_critical),
        release_critical_metrics=tuple(release_critical),
        statistical_gate=_evidence(),
    )


def _evaluate(release_critical, rules):
    return evaluate_release_policy(_subject(release_critical), 1.0, 1.0, rules=rules)


def _finding(evaluation, rule_id):
    return next(f for f in evaluation.findings if f.rule_id is rule_id)


def test_an_undecided_release_critical_score_metric_blocks():
    evaluation = _evaluate(("exact_match", "retrieval"), _rules())

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is CONFIG
    finding = _finding(evaluation, CONFIG)
    assert finding.status is PolicyFindingStatus.MATCHED
    assert any("'retrieval'" in reason for reason in finding.reasons)
    assert "statistical_gate.metric_decided:retrieval" in finding.missing_requirements
    assert finding.metrics["undecided_release_critical_metrics"] == ["retrieval"]
    assert finding.observed["undecided_release_critical_metric_count"] == 1
    assert finding.expected["undecided_release_critical_metric_count"] == 0


def test_every_undecided_metric_is_named():
    evaluation = _evaluate(("citation", "exact_match", "groundedness", "retrieval"), _rules())

    finding = _finding(evaluation, CONFIG)
    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert finding.metrics["undecided_release_critical_metrics"] == ["citation", "groundedness", "retrieval"]
    assert finding.observed["undecided_release_critical_metric_count"] == 3


def test_a_waived_metric_does_not_block_and_the_waiver_is_recorded():
    evaluation = _evaluate(("exact_match", "retrieval"), _rules(ungated={"retrieval"}))

    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert evaluation.rule_id is ALL
    config = _finding(evaluation, CONFIG)
    assert config.status is PolicyFindingStatus.NOT_MATCHED
    assert config.metrics["statistically_ungated_metrics"] == ["retrieval"]
    assert config.metrics["undecided_release_critical_metrics"] == []
    assert _finding(evaluation, ALL).metrics["statistically_ungated_metrics"] == ["retrieval"]


def test_a_non_score_release_critical_metric_needs_no_decision():
    evaluation = _evaluate(("exact_match", "latency"), _rules())

    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert _finding(evaluation, CONFIG).metrics["undecided_release_critical_metrics"] == []


def test_a_waiver_for_a_metric_the_plan_does_not_declare_is_harmless_and_recorded():
    evaluation = _evaluate(("exact_match",), _rules(ungated={"groundedness"}))

    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert _finding(evaluation, ALL).metrics["statistically_ungated_metrics"] == ["groundedness"]


def test_an_overlap_with_the_gating_metrics_is_rejected():
    with pytest.raises(ValidationError, match="statistically_ungated_metrics.*exact_match"):
        _gate(ungated={"exact_match", "retrieval"})


def test_an_unregistered_metric_cannot_be_waived():
    with pytest.raises(ValidationError, match="no registered semantics"):
        _gate(ungated={"not_a_metric"})


def test_a_non_score_metric_cannot_be_waived():
    with pytest.raises(ValidationError, match="latency.*not a score"):
        _gate(ungated={"latency"})


def test_the_waiver_defaults_to_empty_and_serialises_sorted():
    assert _gate().statistically_ungated_metrics == frozenset()
    assert _gate().model_dump(mode="json")["statistically_ungated_metrics"] == []
    dumped = _gate(ungated={"retrieval", "citation", "groundedness"}).model_dump(mode="json")
    assert dumped["statistically_ungated_metrics"] == ["citation", "groundedness", "retrieval"]


def test_the_waiver_changes_the_policy_content_hash():
    assert rules_content_hash(_rules()) != rules_content_hash(_rules(ungated={"retrieval"}))


def test_the_waiver_can_be_set_through_the_environment_gate():
    raw = json.dumps(
        {
            "gating_metrics": ["exact_match"],
            "margins": {"exact_match": 0.05},
            "alpha": ALPHA,
            "statistically_ungated_metrics": ["retrieval", "citation"],
        }
    )
    assert parse_statistical_gate(raw).statistically_ungated_metrics == frozenset({"citation", "retrieval"})


def test_an_ungated_ruleset_has_no_waiver_field():
    assert "statistical_gate" not in PolicyRules().model_dump(mode="json")
