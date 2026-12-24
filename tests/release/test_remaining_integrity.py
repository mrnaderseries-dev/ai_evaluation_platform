"""Remaining release-integrity regressions.

These tests cover the defects found after the first P0 remediation:

* a release could rest on one evaluated case;
* a dataset could declare far more cases than it contained;
* baseline evidence could be error-dominated while the candidate was clean;
* a retry could return a stale ``allowed`` after evidence changed;
* a null policy hash could be accepted by the low-level policy API.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import compute_content_hash
from ai_eval_platform.policy.engine import (
    MIN_RELEASE_CASES,
    CaseMeasurementCoverage,
    DatasetCaseCoverage,
    ExecutionStatus,
    MetricMeasurement,
    PolicyRules,
    PolicySubject,
    ensure_policy_version,
    evaluate_release_policy,
)
from ai_eval_platform.release import ReleaseEvaluationService, ReleasePersistenceError
from ai_eval_platform.release.matrix import CompletionBarrierError
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import (
    DatasetVersion,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    PolicyDecision,
)
from ai_eval_platform.storage.repositories import EvaluationResultRepository

from tests.release.conftest import (
    BASELINE_VERSION,
    build_plan,
)
from tests.release.test_release_slice import correct_answers, make_service


def measurement(
    metric_name: str = "exact_match",
    *,
    successful_rows: int = 10,
    total_rows: int = 10,
    measured_rows: int | None = None,
    mean_score: float | None = 1.0,
) -> MetricMeasurement:
    return MetricMeasurement(
        metric_name=metric_name,
        measured_rows=(
            successful_rows if measured_rows is None else measured_rows
        ),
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
        release_critical_metrics=(),
    )
    payload.update(overrides)
    return PolicySubject(**payload)


def evaluate(policy_subject: PolicySubject, rules: PolicyRules | None = None):
    return evaluate_release_policy(
        policy_subject,
        1.0,
        1.0 if policy_subject.baseline_version_id is not None else None,
        rules=rules or PolicyRules(),
    )


# -- minimum evidence -----------------------------------------------------


@pytest.mark.parametrize("total_cases", [0, 1, 2, 4])
def test_samples_below_the_release_floor_cannot_be_allowed(total_cases):
    evaluation = evaluate(
        subject(
            total_cases=total_cases,
            passed_cases=total_cases,
            failed_cases=0,
        )
    )

    if total_cases == 0:
        assert evaluation.outcome.value == "blocked"
        assert evaluation.rule_id == "no_evaluation_results"
    else:
        assert evaluation.outcome.value == "inconclusive"
        assert evaluation.rule_id == "evaluation_sample_below_floor"
    assert evaluation.missing_requirements == ("evidence.evaluated_cases",)


@pytest.mark.parametrize("total_cases", [MIN_RELEASE_CASES, MIN_RELEASE_CASES + 1])
def test_the_configured_minimum_and_above_can_be_allowed(total_cases):
    evaluation = evaluate(
        subject(
            total_cases=total_cases,
            passed_cases=total_cases,
            failed_cases=0,
        )
    )

    assert evaluation.outcome.value == "allowed"


def test_the_release_floor_is_explicit_and_independent_of_statistics():
    assert PolicyRules().min_total_cases == MIN_RELEASE_CASES
    assert MIN_RELEASE_CASES >= 2

    with pytest.raises(ValueError):
        PolicyRules(min_total_cases=0)

    with pytest.raises(ValueError):
        PolicyRules(min_total_cases=-1)


# -- declared dataset population -----------------------------------------


def coverage(
    *,
    declared: int | None = 10,
    selected: int = 10,
    executed: int = 10,
    measured: int = 10,
    duplicate: tuple[str, ...] = (),
) -> DatasetCaseCoverage:
    return DatasetCaseCoverage(
        dataset_version_id="ds-1",
        declared_cases=declared,
        selected_cases=selected,
        executed_cases=executed,
        measured_cases=measured,
        duplicate_case_ids=duplicate,
    )


def test_a_complete_declared_dataset_can_be_allowed():
    evaluation = evaluate(subject(dataset_case_coverage=(coverage(),)))

    assert evaluation.outcome.value == "allowed"


@pytest.mark.parametrize(
    "declared,selected,measured",
    [(10, 9, 9), (10, 1, 1), (10, 10, 9)],
)
def test_a_short_or_incompletely_measured_dataset_blocks(
    declared, selected, measured
):
    evaluation = evaluate(
        subject(
            dataset_case_coverage=(
                coverage(
                    declared=declared,
                    selected=selected,
                    executed=selected,
                    measured=measured,
                ),
            )
        )
    )

    if (declared, selected, measured) == (10, 10, 9):
        assert evaluation.outcome.value == "inconclusive"
        assert evaluation.rule_id == "dataset_case_measurement_incomplete"
        assert evaluation.missing_requirements == ("dataset.measured:ds-1",)
    else:
        assert evaluation.outcome.value == "blocked"
        assert evaluation.rule_id == "dataset_case_population_invalid"
        assert evaluation.missing_requirements == ("dataset.selected:ds-1",)


def test_an_unknown_dataset_case_count_is_not_full_coverage():
    evaluation = evaluate(
        subject(dataset_case_coverage=(coverage(declared=None),))
    )

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "dataset_case_population_invalid"
    assert "dataset.case_count:ds-1" in evaluation.missing_requirements


def test_duplicate_case_ids_block_even_when_the_counts_match():
    evaluation = evaluate(
        subject(
            dataset_case_coverage=(
                coverage(duplicate=("case-1",)),
            )
        )
    )

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "dataset_case_population_invalid"
    assert "dataset.duplicate_case:case-1" in evaluation.missing_requirements


def test_a_short_dataset_is_not_an_authorized_partial_evaluation():
    evaluation = evaluate(
        subject(
            dataset_case_coverage=(
                coverage(declared=10, selected=5, executed=5, measured=5),
            )
        )
    )

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "dataset_case_population_invalid"
    assert "dataset.selected:ds-1" in evaluation.missing_requirements


def test_a_population_at_the_former_page_limit_is_not_assumed_complete():
    """A 1001-case declaration is not satisfied by 1000 selected cases."""
    evaluation = evaluate(
        subject(
            dataset_case_coverage=(
                coverage(
                    declared=1001,
                    selected=1000,
                    executed=1000,
                    measured=1000,
                ),
            )
        )
    )

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "dataset_case_population_invalid"
    assert "dataset.selected:ds-1" in evaluation.missing_requirements


def test_more_stored_cases_than_declared_block_the_release():
    """A truncated selection would hide this mismatch; a full one exposes it."""
    evaluation = evaluate(
        subject(
            dataset_case_coverage=(
                coverage(
                    declared=1000,
                    selected=1001,
                    executed=1001,
                    measured=1001,
                ),
            )
        )
    )

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "dataset_case_population_invalid"
    assert "dataset.selected:ds-1" in evaluation.missing_requirements


def test_a_complete_population_above_one_thousand_can_be_allowed():
    evaluation = evaluate(
        subject(
            dataset_case_coverage=(
                coverage(
                    declared=1001,
                    selected=1001,
                    executed=1001,
                    measured=1001,
                ),
            )
        )
    )

    assert evaluation.outcome.value == "allowed"


def test_each_dataset_version_is_checked_separately():
    evaluation = evaluate(
        subject(
            dataset_case_coverage=(
                coverage(),
                DatasetCaseCoverage(
                    dataset_version_id="ds-2",
                    declared_cases=10,
                    selected_cases=10,
                    executed_cases=10,
                    measured_cases=9,
                ),
            )
        )
    )

    assert evaluation.outcome.value == "inconclusive"
    assert evaluation.rule_id == "dataset_case_measurement_incomplete"
    assert "dataset.measured:ds-2" in evaluation.missing_requirements


# -- baseline evidence -----------------------------------------------------


def test_error_dominated_baseline_measurements_block():
    evaluation = evaluate(
        subject(
            baseline_version_id="v1",
            baseline_evidence_count=10,
            release_critical_metrics=("exact_match",),
            baseline_metric_measurements=(
                measurement(successful_rows=1, total_rows=10, measured_rows=1),
            ),
        )
    )

    assert evaluation.outcome.value == "inconclusive"
    assert evaluation.rule_id == "baseline_measurement_success_ratio_insufficient"


def test_a_release_critical_metric_missing_from_the_baseline_blocks():
    evaluation = evaluate(
        subject(
            baseline_version_id="v1",
            baseline_evidence_count=10,
            release_critical_metrics=("exact_match", "groundedness"),
            metric_measurements=(
                measurement("exact_match"),
                measurement("groundedness"),
            ),
            baseline_metric_measurements=(measurement("exact_match"),),
        )
    )

    assert evaluation.outcome.value == "inconclusive"
    assert evaluation.rule_id == "baseline_declared_metric_unmeasured"
    assert evaluation.missing_requirements == (
        "baseline.metric.measured:groundedness",
    )


def test_baseline_case_coverage_is_enforced_separately():
    evaluation = evaluate(
        subject(
            baseline_version_id="v1",
            baseline_evidence_count=10,
            baseline_case_measurement_coverage=CaseMeasurementCoverage(
                expected_cases=10,
                measured_cases=9,
                missing_case_ids=("case-10",),
            ),
        )
    )

    assert evaluation.outcome.value == "inconclusive"
    assert evaluation.rule_id == "baseline_case_measurement_coverage_insufficient"


class BaselineErrorExecutor(FixtureAgentExecutor):
    """Leaves one successful row per baseline metric and errors the rest."""

    def execute(self, *, plan, execution_id, session_factory):
        run_ids = super().execute(
            plan=plan,
            execution_id=execution_id,
            session_factory=session_factory,
        )

        with session_factory() as session:
            for evaluation_run_id in run_ids:
                run = session.get(EvaluationRun, evaluation_run_id)

                if run is None or run.agent_version_id != BASELINE_VERSION:
                    continue

                seen: set[str] = set()
                for row in EvaluationResultRepository(session).list_for_run(
                    evaluation_run_id
                ):
                    if row.metric_name not in seen:
                        seen.add(row.metric_name)
                        continue
                    row.passed = None
                    row.score = None
                    row.metrics = {"status": "error", "value": None}

        return run_ids


def test_error_dominated_baseline_cannot_reach_allowed(session_factory, seeded):
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=BaselineErrorExecutor(answers=correct_answers()),
    )

    result = service.run(build_plan(), idempotency_key="baseline-errors")

    assert result.outcome == "inconclusive"
    assert result.rule_id in {
        "baseline_declared_metric_unmeasured",
        "baseline_measurement_success_ratio_insufficient",
    }


# -- actual release path: declared dataset size ---------------------------


def test_a_dataset_that_declares_ten_but_contains_five_blocks_the_release(
    session_factory, seeded
):
    with session_factory() as session:
        cases = list(
            session.scalars(
                select(EvaluationCase).where(
                    EvaluationCase.dataset_version_id == "ds-1"
                )
            )
        )
        for case in cases[MIN_RELEASE_CASES:]:
            session.delete(case)
        session.flush()
        remaining = list(
            session.scalars(
                select(EvaluationCase).where(
                    EvaluationCase.dataset_version_id == "ds-1"
                )
            )
        )
        session.get(DatasetVersion, "ds-1").content_hash = compute_content_hash(
            remaining
        )

    service = make_service(session_factory, answers=correct_answers())
    result = service.run(build_plan(), idempotency_key="short-dataset")

    assert result.outcome == "blocked"
    assert result.rule_id == "dataset_case_population_invalid"


def test_an_unknown_dataset_count_blocks_the_release(session_factory, seeded):
    with session_factory() as session:
        dataset = session.get(DatasetVersion, "ds-1")
        dataset.case_count = 0

    service = make_service(session_factory, answers=correct_answers())
    result = service.run(build_plan(), idempotency_key="unknown-dataset-count")

    assert result.outcome == "blocked"
    assert result.rule_id == "dataset_case_population_invalid"


# -- policy and decision integrity ----------------------------------------


def test_null_policy_hash_is_refused(session_factory):
    from ai_eval_platform.policy.engine import DEFAULT_RULES

    with session_factory() as session:
        version = ensure_policy_version(session, DEFAULT_RULES)
        version.content_hash = None

    with session_factory() as session:
        with pytest.raises(ValueError, match="no content hash"):
            ensure_policy_version(session, DEFAULT_RULES)


def test_decision_identity_has_a_unique_index():
    names = {
        index.name
        for index in PolicyDecision.__table__.indexes
    }

    assert "uq_policy_decision_bundle_version" in names


def test_a_retry_after_evidence_mutation_is_refused(session_factory, seeded):
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(build_plan(), idempotency_key="stale-retry")
    assert result.outcome == "allowed"

    with session_factory() as session:
        row = session.scalar(
            select(EvaluationResult).where(
                EvaluationResult.metric_name == "exact_match"
            )
        )
        row.score = 0.0
        row.passed = False

    with pytest.raises(CompletionBarrierError, match="evidence"):
        service.decide(result.bundle_id)


def test_a_decision_row_that_no_longer_matches_is_not_reused(
    session_factory, seeded
):
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(build_plan(), idempotency_key="stale-decision-row")
    assert result.outcome == "allowed"

    with session_factory() as session:
        decision = session.get(PolicyDecision, result.decision_id)
        decision.outcome = "blocked"

    with pytest.raises(ReleasePersistenceError, match="no longer supports"):
        service.decide(result.bundle_id)


# -- non-finite evidence --------------------------------------------------


def test_a_non_finite_score_is_not_a_usable_measurement():
    from ai_eval_platform.release.service import _measurement_is_usable

    class Row:
        metric_name = "exact_match"
        score = float("nan")
        metrics = {"status": "success", "value": None}

    assert _measurement_is_usable(Row(), "exact_match") is False


def test_a_score_metric_without_a_score_is_not_a_usable_measurement():
    from ai_eval_platform.release.service import _measurement_is_usable

    class Row:
        metric_name = "retrieval"
        score = None
        metrics = {"status": "success", "value": 3.0}

    assert _measurement_is_usable(Row(), "retrieval") is False
