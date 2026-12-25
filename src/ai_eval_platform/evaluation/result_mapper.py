from __future__ import annotations

from typing import Any

from ai_eval_platform.storage.models import EvaluationResult, new_id

from .domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
    TokenUsage,
)
from .failures import MeasurementFailureKind
from .latency_contract import normalize_total_latency_ms

AGENT_REFUSED = "AGENT_REFUSED"
REFUSAL_FEEDBACK = (
    "Not measured: the agent refused (stop_reason AGENT_REFUSED), so this "
    "metric is not a measurement of an answer."
)


def _token_usage_payload(
    token_usage: TokenUsage | None,
) -> dict[str, Any]:
    if token_usage is None:
        return {}

    return {
        name: value
        for name, value in (
            ("input_tokens", token_usage.input_tokens),
            ("output_tokens", token_usage.output_tokens),
            ("total_tokens", token_usage.total_tokens),
        )
        if value is not None
    }


def _persisted_latency(value: object) -> int | None:
    latency_ms, error = normalize_total_latency_ms(value)
    return None if error is not None else latency_ms


def _metrics_payload(
    measurement: EvaluationMeasurement,
) -> dict[str, Any]:
    payload = {
        **measurement.metadata,
        "status": measurement.status.value,
        "value": measurement.value,
    }

    if measurement.failure_kind is not None:
        payload["failure_kind"] = measurement.failure_kind.value

    return payload


def _refused_unmeasured(
    measurement: EvaluationMeasurement,
) -> EvaluationMeasurement:
    if measurement.passed is False or measurement.status is EvaluationStatus.ERROR:
        return measurement

    return EvaluationMeasurement(
        metric_name=measurement.metric_name,
        status=EvaluationStatus.UNAVAILABLE,
        feedback=REFUSAL_FEEDBACK,
        error_type=AGENT_REFUSED,
        failure_kind=MeasurementFailureKind.AGENT_REFUSED,
    )


def measurement_to_result(
    measurement: EvaluationMeasurement,
    target: EvaluationTarget,
    *,
    evaluation_run_id: str | None = None,
    case_id: str | None = None,
    evaluator_manifest_hash: str | None = None,
) -> EvaluationResult:
    if target.context.refused:
        measurement = _refused_unmeasured(measurement)

    latency_ms = _persisted_latency(target.context.latency_ms)

    if (
        measurement.metric_name == "latency"
        and measurement.status is EvaluationStatus.ERROR
    ):
        latency_ms = None

    return EvaluationResult(
        evaluation_result_id=new_id(),
        evaluation_run_id=evaluation_run_id,
        case_id=case_id,
        run_id=target.run_id,
        metric_name=measurement.metric_name,
        predicted_answer=target.context.output,
        passed=measurement.passed,
        score=measurement.score,
        latency_ms=latency_ms,
        token_usage=_token_usage_payload(target.context.token_usage),
        evaluator_feedback=measurement.feedback,
        failure_category=measurement.error_type,
        metrics=_metrics_payload(measurement),
        evaluator_manifest_hash=evaluator_manifest_hash,
    )
