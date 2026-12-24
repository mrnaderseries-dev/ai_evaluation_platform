"""P0-2 regression tests: completed execution is not sufficient evidence.

A run used to count a metric as measured as soon as one result row succeeded,
and summarization discarded ``passed=None`` rows. An error-dominated run could
therefore reach ``allowed`` on a single success. These tests pin the explicit
evidence-sufficiency policy at the release decision boundary.
"""

from __future__ import annotations

from ai_eval_platform.release import ReleaseEvaluationService
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.repositories import EvaluationResultRepository

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    build_plan,
    engine,
    seeded,
    session_factory,
)

from ai_eval_platform.policy.engine import (
    CaseMeasurementCoverage,
    ExecutionStatus,
    MetricMeasurement,
    PolicyOutcome,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
)


def measurement(
    metric_name: str = "exact_match",
    *,
    successful_rows: int = 10,
    measured_rows: int = 10,
    total_rows: int = 10,
    mean_score: float | None = 1.0,
) -> MetricMeasurement:
    return MetricMeasurement(
        metric_name=metric_name,
        measured_rows=measured_rows,
        total_rows=total_rows,
        successful_rows=successful_rows,
        mean_score=mean_score,
    )


def subject(**overrides) -> PolicySubject:
    payload = dict(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id="v2",
        baseline_version_id=None,
        total_cases=10,
        passed_cases=10,
        failed_cases=0,
        candidate_evidence_count=10,
        baseline_evidence_count=0,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
        metric_measurements=(measurement(),),
        release_critical_metrics=("exact_match",),
        case_measurement_coverage=CaseMeasurementCoverage(
            expected_cases=10,
            measured_cases=10,
        ),
    )
    payload.update(overrides)
    return PolicySubject(**payload)


def evaluate(policy_subject: PolicySubject, rules: PolicyRules | None = None):
    return evaluate_release_policy(
        policy_subject,
        1.0,
        None,
        rules=rules or PolicyRules(),
    )


def test_one_success_among_ninety_nine_errors_does_not_allow():
    evaluation = evaluate(
        subject(
            total_cases=100,
            passed_cases=1,
            metric_measurements=(
                measurement(successful_rows=1, measured_rows=1, total_rows=100),
            ),
        )
    )

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id == "measurement_success_ratio_insufficient"


def test_zero_successes_among_one_hundred_errors_does_not_allow():
    evaluation = evaluate(
        subject(
            total_cases=100,
            passed_cases=0,
            metric_measurements=(
                measurement(
                    successful_rows=0,
                    measured_rows=0,
                    total_rows=100,
                    mean_score=None,
                ),
            ),
        )
    )

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE


def test_five_successes_five_errors_follows_the_configured_ratio():
    policy_subject = subject(
        total_cases=10,
        passed_cases=5,
        metric_measurements=(
            measurement(successful_rows=5, measured_rows=5, total_rows=10),
        ),
    )

    assert evaluate(policy_subject).outcome is PolicyOutcome.INCONCLUSIVE

    explicit = PolicyRules(min_measurement_success_ratio=0.5)
    assert evaluate(policy_subject, explicit).outcome is PolicyOutcome.ALLOWED


def test_ninety_successes_ten_errors_follows_the_configured_ratio():
    policy_subject = subject(
        total_cases=100,
        passed_cases=90,
        metric_measurements=(
            measurement(
                successful_rows=90,
                measured_rows=90,
                total_rows=100,
            ),
        ),
    )

    assert evaluate(policy_subject).outcome is PolicyOutcome.INCONCLUSIVE

    explicit = PolicyRules(min_measurement_success_ratio=0.9)
    assert evaluate(policy_subject, explicit).outcome is PolicyOutcome.ALLOWED


def test_one_case_without_usable_measurement_breaks_coverage():
    evaluation = evaluate(
        subject(
            case_measurement_coverage=CaseMeasurementCoverage(
                expected_cases=10,
                measured_cases=9,
                missing_case_ids=("case-10",),
            )
        )
    )

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id == "case_measurement_coverage_insufficient"
    assert evaluation.missing_requirements == ("case.measured:case-10",)


def test_all_measurements_unavailable_does_not_allow():
    evaluation = evaluate(
        subject(
            total_cases=100,
            passed_cases=0,
            metric_measurements=(
                measurement(
                    successful_rows=0,
                    measured_rows=0,
                    total_rows=100,
                    mean_score=None,
                ),
            ),
            case_measurement_coverage=CaseMeasurementCoverage(
                expected_cases=100,
                measured_cases=0,
                missing_case_ids=("case-1",),
            ),
        )
    )

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE


def test_a_declared_release_metric_without_successful_evidence_blocks():
    evaluation = evaluate(
        subject(
            release_critical_metrics=("exact_match", "citation"),
            metric_measurements=(measurement("exact_match"),),
        )
    )

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id == "declared_metric_unmeasured"
    assert evaluation.missing_requirements == ("metric.measured:citation",)


def test_zero_failed_cases_with_an_error_measurement_does_not_allow():
    evaluation = evaluate(
        subject(
            total_cases=10,
            passed_cases=9,
            failed_cases=0,
            metric_measurements=(
                measurement(
                    successful_rows=9,
                    measured_rows=9,
                    total_rows=10,
                ),
            ),
            case_measurement_coverage=CaseMeasurementCoverage(
                expected_cases=10,
                measured_cases=9,
                missing_case_ids=("case-10",),
            ),
        )
    )

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id == "measurement_success_ratio_insufficient"


def test_zero_failed_cases_with_an_unmeasured_case_does_not_allow():
    evaluation = evaluate(
        subject(
            total_cases=10,
            passed_cases=9,
            failed_cases=0,
            metric_measurements=(
                measurement(
                    successful_rows=9,
                    measured_rows=9,
                    total_rows=9,
                ),
            ),
            case_measurement_coverage=CaseMeasurementCoverage(
                expected_cases=10,
                measured_cases=9,
                missing_case_ids=("case-10",),
            ),
        )
    )

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id == "case_measurement_coverage_insufficient"


def test_a_genuine_failed_evaluation_keeps_its_review_semantics():
    evaluation = evaluate(
        subject(
            passed_cases=8,
            failed_cases=2,
            metric_measurements=(
                measurement(successful_rows=10, measured_rows=10),
            ),
        )
    )

    assert evaluation.outcome is PolicyOutcome.REVIEW
    assert evaluation.rule_id == "candidate_case_failures"


def test_all_required_measurements_valid_and_sufficient_allow():
    evaluation = evaluate(subject())

    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert evaluation.rule_id == "all_requirements_satisfied"


def test_a_high_aggregate_score_cannot_override_insufficient_evidence():
    rules = PolicyRules(
        metric_thresholds={"exact_match": 0.9},
        ungated_metrics=frozenset(),
    )

    evaluation = evaluate(
        subject(
            total_cases=100,
            passed_cases=1,
            metric_measurements=(
                measurement(successful_rows=1, measured_rows=1, total_rows=100),
            ),
            case_measurement_coverage=CaseMeasurementCoverage(
                expected_cases=100,
                measured_cases=1,
                missing_case_ids=("case-2",),
            ),
        ),
        rules,
    )

    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id == "measurement_success_ratio_insufficient"
    assert evaluation.metrics["measurement_success_ratio"]["exact_match"] == {
        "successful_rows": 1,
        "total_rows": 100,
    }


class ErrorDominatedExecutor(FixtureAgentExecutor):
    """Leaves one successful measurement per run and turns the rest into errors."""

    def execute(self, *, plan, execution_id, session_factory):
        run_ids = super().execute(
            plan=plan,
            execution_id=execution_id,
            session_factory=session_factory,
        )

        with session_factory() as session:
            for evaluation_run_id in run_ids:
                rows = EvaluationResultRepository(session).list_for_run(
                    evaluation_run_id
                )
                seen: set[str] = set()
                for row in rows:
                    if row.metric_name not in seen:
                        seen.add(row.metric_name)
                        continue
                    row.passed = None
                    row.score = None
                    row.metrics = {"status": "error", "value": None}

        return run_ids


def test_error_dominated_release_pipeline_cannot_reach_allowed(
    session_factory, seeded
):
    plan = build_plan()
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=ErrorDominatedExecutor(
            answers={
                BASELINE_VERSION: {"q1": "4", "q2": "6"},
                CANDIDATE_VERSION: {"q1": "4", "q2": "6"},
            }
        ),
    )

    result = service.run(plan)

    assert result.outcome == "inconclusive"
    assert result.rule_id == "measurement_success_ratio_insufficient"
