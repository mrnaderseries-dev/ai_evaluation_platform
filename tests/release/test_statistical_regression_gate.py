"""A persisted statistical regression blocks a release.

The statistics layer records ``regressed`` outcomes and the policy engine
ignored them. These tests hold the new gate to the property that makes it
honest: it blocks on **persisted evidence**, and it introduces no threshold of
its own — the p-value is compared to the alpha the comparison recorded.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.policy.engine import (
    ExecutionStatus,
    MetricMeasurement,
    MetricRegression,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
)
from ai_eval_platform.release import ReleaseEvaluationService
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import (
    Analysis,
    DifferentialAnalysis,
    EvaluationRun,
    PolicyDecision,
    new_id,
)

from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION, build_plan
from tests.release.test_release_slice import correct_answers


def _regression(
    metric_name: str = "groundedness",
    *,
    adjusted_p_value: float = 0.004,
    alpha: float = 0.05,
    differential_analysis_id: str = "diff-1",
    median_difference: float | None = -0.4,
) -> MetricRegression:
    return MetricRegression(
        metric_name=metric_name,
        differential_analysis_id=differential_analysis_id,
        adjusted_p_value=adjusted_p_value,
        alpha=alpha,
        median_difference=median_difference,
        rank_biserial_correlation=-0.85,
        baseline_median=0.9,
        candidate_median=0.5,
    )


def _subject(**overrides) -> PolicySubject:
    payload = dict(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id=CANDIDATE_VERSION,
        baseline_version_id=BASELINE_VERSION,
        total_cases=5,
        passed_cases=2,
        failed_cases=0,
        candidate_evidence_count=1,
        baseline_evidence_count=1,
        evidence_version_mismatches=(),
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
        metric_measurements=(
            MetricMeasurement(
                metric_name="exact_match",
                measured_rows=2,
                total_rows=2,
                mean_score=1.0,
            ),
        ),
    )
    payload.update(overrides)
    return PolicySubject(**payload)


# -- the rule itself ------------------------------------------------------


def test_a_persisted_regression_blocks_even_when_the_pass_rate_holds():
    evaluation = evaluate_release_policy(
        _subject(comparison_regressions=(_regression(),)),
        1.0,
        1.0,
        rules=PolicyRules(),
    )

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "statistical_metric_regression"
    assert evaluation.missing_requirements == ("metric.regression:groundedness",)

    (reason,) = evaluation.reasons
    assert "groundedness" in reason
    # The reason states the p-value and the alpha the comparison applied, so a
    # reader can tell the rule added no severity threshold of its own.
    assert "0.0040" in reason
    assert "0.0500" in reason
    assert "-0.4000" in reason

    observed = evaluation.metrics["comparison_regressions"]["groundedness"]
    assert observed["adjusted_p_value"] == pytest.approx(0.004)
    assert observed["alpha"] == pytest.approx(0.05)
    assert observed["differential_analysis_id"] == "diff-1"


def test_without_a_regression_the_same_release_is_allowed():
    assert (
        evaluate_release_policy(_subject(), 1.0, 1.0, rules=PolicyRules()).outcome.value
        == "allowed"
    )


def test_the_rule_is_on_by_default_and_can_only_be_disabled_explicitly():
    assert PolicyRules().block_on_statistical_regression is True

    evaluation = evaluate_release_policy(
        _subject(comparison_regressions=(_regression(),)),
        1.0,
        1.0,
        rules=PolicyRules(block_on_statistical_regression=False),
    )

    assert evaluation.outcome.value == "allowed"


def test_a_non_significant_comparison_cannot_be_recorded_as_a_regression():
    with pytest.raises(ValueError, match="significant under its own recorded alpha"):
        _regression(adjusted_p_value=0.2, alpha=0.05)


def test_regressions_are_named_in_a_stable_order():
    evaluation = evaluate_release_policy(
        _subject(
            comparison_regressions=(
                _regression("groundedness", adjusted_p_value=0.01),
                _regression("semantic_similarity", adjusted_p_value=0.03),
            )
        ),
        1.0,
        1.0,
        rules=PolicyRules(),
    )

    assert evaluation.missing_requirements == (
        "metric.regression:groundedness",
        "metric.regression:semantic_similarity",
    )
    assert [reason.split("'")[1] for reason in evaluation.reasons] == [
        "groundedness",
        "semantic_similarity",
    ]


def test_evidence_rules_still_run_first():
    evaluation = evaluate_release_policy(
        _subject(
            evidence_validation_status="unknown",
            comparison_regressions=(_regression(),),
        ),
        1.0,
        1.0,
        rules=PolicyRules(),
    )

    # A regression is a performance fact; unvalidated evidence makes every
    # number untrustworthy, so that is the reason reported.
    assert evaluation.rule_id == "evidence_not_validated"


def test_unsorted_or_duplicated_regressions_are_rejected():
    with pytest.raises(ValueError, match="sorted by metric name"):
        _subject(
            comparison_regressions=(
                _regression("semantic_similarity"),
                _regression("groundedness"),
            )
        )

    with pytest.raises(ValueError, match="at most once"):
        _subject(
            comparison_regressions=(
                _regression("groundedness"),
                _regression("groundedness", differential_analysis_id="diff-2"),
            )
        )


# -- the production path --------------------------------------------------

REGRESSED_METRIC = {
    "metric_name": "groundedness",
    "observation_unit": "case",
    "design": "independent",
    "method": "mann_whitney_u",
    "metric_direction": "higher_is_better",
    "direction": "candidate_lower",
    "status": "regressed",
    "baseline_sample_size": 6,
    "candidate_sample_size": 6,
    "median_difference": -0.4,
    "difference_convention": "candidate_minus_baseline",
    "effect_size_definition": "kerby_rank_biserial_candidate_oriented",
    "rank_biserial_correlation": -0.85,
    "raw_p_value": 0.002,
    "adjusted_p_value": 0.004,
    "decision_p_value": 0.004,
    "decision_p_value_source": "adjusted_p_value",
    "statistically_significant": True,
    "baseline_median": 0.9,
    "candidate_median": 0.5,
}


def _persist_comparison(session_factory, run_ids, plan, *, metric=None):
    """Write the rows the statistical stage writes, for this execution's runs."""
    with session_factory() as session:
        versions = {
            row.agent_version_id: row.evaluation_run_id
            for row in session.scalars(
                select(EvaluationRun).where(
                    EvaluationRun.evaluation_run_id.in_(list(run_ids))
                )
            )
        }

    baseline_run_id = versions[plan.from_agent_version_id]
    candidate_run_id = versions[plan.to_agent_version_id]
    analysis_id = new_id()
    differential_analysis_id = new_id()

    payload = {
        "baseline_evaluation_run_id": baseline_run_id,
        "candidate_evaluation_run_id": candidate_run_id,
        "config": {"alpha": 0.05, "confidence_level": 0.95},
        "metrics": [metric if metric is not None else REGRESSED_METRIC],
    }

    with session_factory() as session:
        session.add(
            Analysis(
                analysis_id=analysis_id,
                analysis_type="evaluation_run_comparison",
                status="completed",
                source_evaluation_run_id=candidate_run_id,
                summary="baseline versus candidate",
                findings={},
                metrics={"comparison": payload},
            )
        )
        session.add(
            DifferentialAnalysis(
                differential_analysis_id=differential_analysis_id,
                analysis_id=analysis_id,
                baseline_evaluation_run_id=baseline_run_id,
                candidate_evaluation_run_id=candidate_run_id,
                metric_deltas={
                    "groundedness": {
                        "median_difference": -0.4,
                        "direction": "candidate_lower",
                        "status": "regressed",
                    }
                },
                slice_deltas={},
                statistical_tests={
                    "groundedness": metric or REGRESSED_METRIC,
                },
            )
        )

    return differential_analysis_id


class ComparingExecutor(FixtureAgentExecutor):
    """A real executor that also persists a comparison, like the stage does."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.metric = REGRESSED_METRIC
        self.differential_analysis_id: str | None = None

    def execute(self, *, plan, execution_id, session_factory):
        run_ids = super().execute(
            plan=plan, execution_id=execution_id, session_factory=session_factory
        )
        self.differential_analysis_id = _persist_comparison(
            session_factory, run_ids, plan, metric=self.metric
        )
        return run_ids


def test_the_release_service_reads_the_persisted_comparison(
    session_factory, seeded
):
    plan = build_plan()
    executor = ComparingExecutor(answers=correct_answers())
    service = ReleaseEvaluationService(
        session_factory=session_factory, executor=executor
    )

    result = service.run(plan, idempotency_key="regression-persisted")

    assert result.outcome == "blocked"
    assert result.rule_id == "statistical_metric_regression"
    assert "groundedness" in " ".join(result.reasons)

    with session_factory() as session:
        (decision,) = session.scalars(select(PolicyDecision))

    assert decision.rule_id == "statistical_metric_regression"
    assert "metric.regression:groundedness" in decision.details[
        "missing_requirements"
    ]
    recorded = decision.details["comparison_regressions"]
    assert recorded[0]["metric_name"] == "groundedness"
    assert recorded[0]["differential_analysis_id"] == (
        executor.differential_analysis_id
    )
    assert recorded[0]["alpha"] == pytest.approx(0.05)
    assert decision.details["block_on_statistical_regression"] is True


def test_a_bare_regressed_label_is_not_evidence(session_factory, seeded):
    """Status alone must not block: significance has to be recorded."""
    plan = build_plan()
    unproven = dict(REGRESSED_METRIC)
    unproven.pop("adjusted_p_value")
    unproven.pop("decision_p_value")
    unproven.pop("decision_p_value_source")
    unproven["statistically_significant"] = False

    executor = ComparingExecutor(answers=correct_answers())
    executor.metric = unproven
    service = ReleaseEvaluationService(
        session_factory=session_factory, executor=executor
    )

    result = service.run(plan, idempotency_key="regression-unproven")

    assert result.rule_id != "statistical_metric_regression"

    with session_factory() as session:
        (decision,) = session.scalars(select(PolicyDecision))

    assert decision.details["comparison_regressions"] == []


def test_an_execution_without_a_comparison_is_unchanged(session_factory, seeded):
    plan = build_plan()
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
    )

    result = service.run(plan, idempotency_key="regression-absent")

    assert result.rule_id != "statistical_metric_regression"

    with session_factory() as session:
        (decision,) = session.scalars(select(PolicyDecision))

    assert decision.details["comparison_regressions"] == []
