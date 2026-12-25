from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.domain import (
    EvaluationContext,
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
    measurement_status,
)
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.result_mapper import measurement_to_result


def _target(refused: bool) -> EvaluationTarget:
    return EvaluationTarget(
        run_id="run-1",
        context=EvaluationContext(
            input="What is 2 + 2?",
            output="4",
            latency_ms=12,
            refused=refused,
        ),
    )


def _comparable(result):
    return {
        "metric_name": result.metric_name,
        "passed": result.passed,
        "score": result.score,
        "latency_ms": result.latency_ms,
        "token_usage": result.token_usage,
        "evaluator_feedback": result.evaluator_feedback,
        "failure_category": result.failure_category,
        "metrics": result.metrics,
        "predicted_answer": result.predicted_answer,
    }


PASSING = EvaluationMeasurement(
    metric_name="exact_match",
    status=EvaluationStatus.SUCCESS,
    value=1.0,
    score=1.0,
    passed=True,
    feedback="Exact match.",
    metadata={"normalized": True},
)

NO_VERDICT = EvaluationMeasurement(
    metric_name="semantic_similarity",
    status=EvaluationStatus.SUCCESS,
    value=0.83,
    score=0.83,
    passed=None,
)

ALREADY_UNAVAILABLE = EvaluationMeasurement(
    metric_name="groundedness",
    status=EvaluationStatus.UNAVAILABLE,
    feedback="Context text is unavailable.",
    failure_kind=MeasurementFailureKind.UNAVAILABLE_CONTEXT,
)

FAILING = EvaluationMeasurement(
    metric_name="exact_match",
    status=EvaluationStatus.SUCCESS,
    value=0.0,
    score=0.0,
    passed=False,
    feedback="No match.",
)

ERRORED = EvaluationMeasurement(
    metric_name="groundedness",
    status=EvaluationStatus.ERROR,
    feedback="Judge failed.",
    error_type="JudgeError",
    failure_kind=MeasurementFailureKind.PROVIDER_ERROR,
)


@pytest.mark.parametrize(
    "measurement",
    [PASSING, NO_VERDICT, ALREADY_UNAVAILABLE],
    ids=["would-pass", "no-verdict", "already-unavailable"],
)
def test_a_refused_measurement_that_would_pass_or_has_no_verdict_is_not_measured(
    measurement,
):
    result = measurement_to_result(measurement, _target(refused=True))

    assert measurement_status(result.metrics) is EvaluationStatus.UNAVAILABLE
    assert result.metrics["status"] == "unavailable"
    assert result.metrics["value"] is None
    assert result.metrics["failure_kind"] == "agent_refused"
    assert result.score is None
    assert result.passed is None
    assert result.failure_category == "AGENT_REFUSED"
    assert "AGENT_REFUSED" in result.evaluator_feedback
    assert result.metric_name == measurement.metric_name


@pytest.mark.parametrize("measurement", [FAILING, ERRORED], ids=["failing", "error"])
def test_a_refused_failing_measurement_stays_as_it_is(measurement):
    refused = measurement_to_result(measurement, _target(refused=True))
    answered = measurement_to_result(measurement, _target(refused=False))

    assert _comparable(refused) == _comparable(answered)


@pytest.mark.parametrize(
    "measurement",
    [PASSING, NO_VERDICT, ALREADY_UNAVAILABLE, FAILING, ERRORED],
    ids=["would-pass", "no-verdict", "already-unavailable", "failing", "error"],
)
def test_without_a_refusal_every_measurement_is_stored_as_measured(measurement):
    result = measurement_to_result(measurement, _target(refused=False))

    assert result.score == measurement.score
    assert result.passed is measurement.passed
    assert result.metrics["status"] == measurement.status.value
    assert result.metrics["value"] == measurement.value
    assert result.failure_category == measurement.error_type
    assert result.evaluator_feedback == measurement.feedback


def test_agent_refused_is_a_measurement_failure_kind():
    assert MeasurementFailureKind("agent_refused") is MeasurementFailureKind.AGENT_REFUSED
