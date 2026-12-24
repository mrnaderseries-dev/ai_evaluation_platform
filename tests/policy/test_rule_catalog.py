from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from ai_eval_platform.policy.engine import (
    THRESHOLDED_POLICY_VERSION,
    DatasetCaseCoverage,
    ExecutionStatus,
    MetricMeasurement,
    MetricRegression,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
    rules_content_hash,
)
from ai_eval_platform.policy.rule_catalog import (
    DECISION_SEMANTICS_VERSION,
    LEGACY_DECISION_SEMANTICS_VERSION,
    PolicyFindingStatus,
    PolicyOutcome,
    PolicyRuleCategory,
    PolicyRuleId,
    catalog_for_version,
    category_for,
    outcome_for,
    serialize_findings,
)


def _subject(**overrides):
    payload = dict(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id="cand-1",
        baseline_version_id=None,
        total_cases=5,
        passed_cases=5,
        failed_cases=0,
        candidate_evidence_count=1,
        baseline_evidence_count=0,
        evidence_version_mismatches=(),
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
        metric_measurements=(),
        release_critical_metrics=(),
    )
    payload.update(overrides)
    return PolicySubject(**payload)


def _eval(subject, candidate=1.0, baseline=None, rules=None):
    return evaluate_release_policy(
        subject, candidate, baseline, rules=rules or PolicyRules()
    )


def _measurement(name="groundedness", mean=0.9, successful=5, total=5):
    return MetricMeasurement(
        metric_name=name,
        measured_rows=successful,
        total_rows=total,
        mean_score=mean,
        successful_rows=successful,
    )


def test_catalog_typed_outcome_and_categories():
    assert PolicyOutcome.INCONCLUSIVE == "inconclusive"
    assert PolicyOutcome.INCONCLUSIVE.value == "inconclusive"
    assert DECISION_SEMANTICS_VERSION == "2.0.0"
    assert LEGACY_DECISION_SEMANTICS_VERSION == "1.0.0"
    assert PolicyRuleId.CANDIDATE_CASE_FAILURES == "candidate_case_failures"
    assert category_for(PolicyRuleId.CANDIDATE_CASE_FAILURES, "2.0.0") is PolicyRuleCategory.HUMAN_REVIEW


def test_catalog_keeps_both_semantics_versions():
    assert outcome_for(PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED, "1.0.0") is PolicyOutcome.BLOCKED
    assert outcome_for(PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED, "2.0.0") is PolicyOutcome.INCONCLUSIVE
    assert outcome_for(PolicyRuleId.DATASET_CASE_COVERAGE_INCOMPLETE, "1.0.0") is PolicyOutcome.BLOCKED
    assert outcome_for(PolicyRuleId.DATASET_CASE_POPULATION_INVALID, "2.0.0") is PolicyOutcome.BLOCKED
    assert outcome_for(PolicyRuleId.DATASET_CASE_MEASUREMENT_INCOMPLETE, "2.0.0") is PolicyOutcome.INCONCLUSIVE
    assert outcome_for(PolicyRuleId.EVALUATION_SAMPLE_BELOW_FLOOR, "2.0.0") is PolicyOutcome.INCONCLUSIVE
    legacy = {e.rule_id for e in catalog_for_version("1.0.0")}
    current = {e.rule_id for e in catalog_for_version("2.0.0")}
    assert PolicyRuleId.DATASET_CASE_COVERAGE_INCOMPLETE in legacy
    assert PolicyRuleId.DATASET_CASE_COVERAGE_INCOMPLETE not in current
    assert PolicyRuleId.EVALUATION_SAMPLE_BELOW_FLOOR in current


def test_catalog_priorities_are_unique_and_total():
    entries = catalog_for_version(DECISION_SEMANTICS_VERSION)
    priorities = [e.priority for e in entries]
    assert priorities == sorted(priorities)
    assert len(set(priorities)) == len(priorities)
    assert {e.rule_id for e in entries} <= set(PolicyRuleId)


def test_rules_hash_preserved_for_default_and_thresholded():
    assert rules_content_hash(PolicyRules()) == "30e70e3db2fb30e1f58e4fff31630e8e7c80348cbbb19502215383e515172685"
    thresholded = PolicyRules(
        metric_thresholds={"groundedness": 0.7},
        policy_version=THRESHOLDED_POLICY_VERSION,
    )
    assert rules_content_hash(thresholded) == "34dee159405b548932ded8cce40ac2587a863a3b8360fa43e428788efae72564"
    dumped = PolicyRules().model_dump(mode="json")
    assert "decision_semantics_version" not in dumped
    assert "category" not in dumped
    assert "rule_category" not in dumped


def test_zero_cases_blocked_small_sample_inconclusive():
    zero = _eval(_subject(total_cases=0, passed_cases=0, failed_cases=0), candidate=None)
    assert zero.outcome is PolicyOutcome.BLOCKED
    assert zero.rule_id == PolicyRuleId.NO_EVALUATION_RESULTS
    assert zero.missing_requirements == ("evidence.evaluated_cases",)
    for total in (1, 2, 4):
        small = _eval(_subject(total_cases=total, passed_cases=total, failed_cases=0))
        assert small.outcome is PolicyOutcome.INCONCLUSIVE
        assert small.rule_id == PolicyRuleId.EVALUATION_SAMPLE_BELOW_FLOOR
        assert small.missing_requirements == ("evidence.evaluated_cases",)


def test_dataset_unknown_population_blocked_population_invalid():
    subject = _subject(
        dataset_case_coverage=(
            DatasetCaseCoverage(
                dataset_version_id="ds-1", declared_cases=None, selected_cases=5,
                executed_cases=5, measured_cases=5,
            ),
        )
    )
    evaluation = _eval(subject)
    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == PolicyRuleId.DATASET_CASE_POPULATION_INVALID
    assert evaluation.missing_requirements == ("dataset.case_count:ds-1",)


def test_dataset_measured_below_declared_inconclusive():
    subject = _subject(
        dataset_case_coverage=(
            DatasetCaseCoverage(
                dataset_version_id="ds-1", declared_cases=10, selected_cases=10,
                executed_cases=9, measured_cases=9,
            ),
        )
    )
    evaluation = _eval(subject)
    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id == PolicyRuleId.DATASET_CASE_MEASUREMENT_INCOMPLETE
    assert evaluation.missing_requirements == ("dataset.measured:ds-1",)


def test_minimal_empty_subject_collects_without_raising():
    subject = PolicySubject(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id="cand-1",
        total_cases=0,
        passed_cases=0,
        failed_cases=0,
        candidate_evidence_count=0,
        baseline_evidence_count=0,
    )
    evaluation = _eval(subject, candidate=None)
    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == PolicyRuleId.NO_EVALUATION_RESULTS
    assert evaluation.missing_requirements == ("evidence.evaluated_cases",)
    catalog_ids = [e.rule_id for e in catalog_for_version(DECISION_SEMANTICS_VERSION)]
    assert [f.rule_id for f in evaluation.findings] == catalog_ids
    for finding in evaluation.findings:
        assert finding.status in set(PolicyFindingStatus)
        if finding.status is PolicyFindingStatus.NOT_EVALUATED:
            assert finding.reason_codes
    serialized = serialize_findings(evaluation.findings)
    parsed = json.loads(serialized)
    assert [item["rule_id"] for item in parsed] == [str(r) for r in catalog_ids]


def test_review_wins_over_inconclusive():
    subject = _subject(
        total_cases=10, passed_cases=5, failed_cases=5,
        metric_measurements=(_measurement(successful=1, total=10),),
    )
    evaluation = _eval(subject, candidate=0.5)
    assert evaluation.outcome is PolicyOutcome.REVIEW
    assert evaluation.rule_id == PolicyRuleId.CANDIDATE_CASE_FAILURES


def test_blocked_wins_over_review_and_inconclusive():
    regression = MetricRegression(
        metric_name="groundedness",
        differential_analysis_id="diff-1",
        adjusted_p_value=0.01,
        alpha=0.05,
    )
    subject = _subject(
        total_cases=10, passed_cases=5, failed_cases=5,
        baseline_version_id="base-1", baseline_evidence_count=1,
        comparison_regressions=(regression,),
        metric_measurements=(_measurement(successful=1, total=10),),
    )
    evaluation = _eval(subject, candidate=0.5, baseline=0.9)
    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == PolicyRuleId.PASS_RATE_REGRESSION


def test_shuffled_evaluation_order_same_primary_and_bytes():
    subject = _subject(
        total_cases=10, passed_cases=5, failed_cases=5,
        metric_measurements=(_measurement(successful=1, total=10),),
        dataset_case_coverage=(
            DatasetCaseCoverage(
                dataset_version_id="ds-1", declared_cases=10, selected_cases=10,
                executed_cases=9, measured_cases=9,
            ),
        ),
    )
    normal = _eval(subject, candidate=0.5)
    catalog_ids = [e.rule_id for e in catalog_for_version(DECISION_SEMANTICS_VERSION)]
    shuffled = list(catalog_ids)
    random.Random(42).shuffle(shuffled)
    reversed_eval = evaluate_release_policy(
        subject, 0.5, None, rules=PolicyRules(),
        rule_evaluation_order=tuple(reversed(catalog_ids)),
    )
    shuffled_eval = evaluate_release_policy(
        subject, 0.5, None, rules=PolicyRules(),
        rule_evaluation_order=tuple(shuffled),
    )
    for other in (reversed_eval, shuffled_eval):
        assert other.outcome is normal.outcome
        assert other.rule_id == normal.rule_id
        assert serialize_findings(other.findings) == serialize_findings(normal.findings)
    assert [f.rule_id for f in normal.findings] == catalog_ids


def test_findings_trace_has_no_free_text_and_numeric_only():
    subject = _subject(evidence_version_mismatches=("secret-version-xyz",))
    evaluation = _eval(subject)
    serialized = serialize_findings(evaluation.findings)
    assert "secret-version-xyz" not in serialized
    for finding in evaluation.findings:
        trace = finding.trace_dict()
        assert set(trace) >= {"rule_id", "category", "outcome", "status", "reason_codes", "observed", "expected"}
        for value in trace["observed"].values():
            assert isinstance(value, (int, float)) and not isinstance(value, bool)
        for value in trace["expected"].values():
            assert isinstance(value, (int, float)) and not isinstance(value, bool)


def test_not_evaluated_findings_carry_reason_codes():
    evaluation = _eval(_subject())
    by_rule = {f.rule_id: f for f in evaluation.findings}
    assert by_rule[PolicyRuleId.PASS_RATE_REGRESSION].status is PolicyFindingStatus.NOT_EVALUATED
    assert by_rule[PolicyRuleId.PASS_RATE_REGRESSION].reason_codes
    assert by_rule[PolicyRuleId.BASELINE_DECLARED_METRIC_UNMEASURED].status is PolicyFindingStatus.NOT_EVALUATED


_SINGLE_FINDING_CASES = [
    ("execution", dict(execution_status=ExecutionStatus.RUNNING), PolicyOutcome.BLOCKED, PolicyRuleId.EXECUTION_NOT_COMPLETED, ("execution.completed",)),
    ("missing_evidence", dict(candidate_evidence_count=0), PolicyOutcome.BLOCKED, PolicyRuleId.MISSING_REQUIRED_EVIDENCE, ("evidence.candidate",)),
    ("mismatch", dict(evidence_version_mismatches=("v-x",)), PolicyOutcome.BLOCKED, PolicyRuleId.EVIDENCE_VERSION_MISMATCH, ("evidence.version_match",)),
    ("not_validated", dict(evidence_validation_status="invalid"), PolicyOutcome.BLOCKED, PolicyRuleId.EVIDENCE_NOT_VALIDATED, ("evidence.validated",)),
]


@pytest.mark.parametrize("name,overrides,outcome,rule_id,missing", _SINGLE_FINDING_CASES, ids=[c[0] for c in _SINGLE_FINDING_CASES])
def test_single_finding_primary_unchanged(name, overrides, outcome, rule_id, missing):
    evaluation = _eval(_subject(**overrides))
    assert evaluation.outcome is outcome
    assert evaluation.rule_id == rule_id
    assert evaluation.missing_requirements == missing


def test_single_finding_below_threshold_unchanged():
    rules = PolicyRules(metric_thresholds={"groundedness": 0.7})
    subject = _subject(metric_measurements=(_measurement(mean=0.1),), release_critical_metrics=("groundedness",))
    evaluation = _eval(subject, rules=rules)
    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == PolicyRuleId.METRIC_BELOW_THRESHOLD
    assert evaluation.missing_requirements == ("metric.threshold:groundedness",)


def test_single_finding_candidate_failures_unchanged():
    evaluation = _eval(_subject(failed_cases=1, passed_cases=4), candidate=0.8)
    assert evaluation.outcome is PolicyOutcome.REVIEW
    assert evaluation.rule_id == PolicyRuleId.CANDIDATE_CASE_FAILURES


def test_single_finding_allowed_unchanged():
    evaluation = _eval(_subject())
    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert evaluation.rule_id == PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert evaluation.decision_semantics_version == "2.0.0"
    assert evaluation.category is PolicyRuleCategory.ACCEPTANCE


def test_docs_cover_every_rule_id():
    root = Path(__file__).resolve().parents[2]
    rules_doc = (root / "docs" / "policy" / "rules.md").read_text(encoding="utf-8")
    changelog = (root / "docs" / "policy" / "semantics_changelog.md").read_text(encoding="utf-8")
    for rule_id in PolicyRuleId:
        assert f"## `{rule_id.value}`" in rules_doc, rule_id.value
        assert "unknown (pre-2.0.0)" in rules_doc
    assert "1.0.0" in changelog and "2.0.0" in changelog
    assert "evaluation_sample_below_floor" in changelog
