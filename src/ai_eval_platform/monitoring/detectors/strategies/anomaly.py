from datetime import datetime, timezone
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..base import Detector, DetectorPolicy
from ..inputs import AnomalyDetectionInput
from ...signals import (
    LatencyAnomalyPayload,
    Signal,
    SignalScope,
    SignalType,
)

MAD_TO_SIGMA = 0.6744897501960817


class AnomalyDetectorPolicy(DetectorPolicy):
    method: Literal["absolute_deviation", "robust_zscore"] = "absolute_deviation"
    absolute_threshold: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
    )
    robust_zscore_threshold: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
    )

    @model_validator(mode="after")
    def robust_method_requires_a_threshold(self) -> "AnomalyDetectorPolicy":
        if self.method == "robust_zscore" and self.robust_zscore_threshold is None:
            raise ValueError(
                "robust_zscore_threshold is required when method is robust_zscore"
            )
        return self


class AnomalyAssessmentStatus(StrEnum):
    ANOMALY_DETECTED = "anomaly_detected"
    WITHIN_EXPECTED_VARIATION = "within_expected_variation"
    INSUFFICIENT_DATA = "insufficient_data"
    TEST_NOT_APPLICABLE = "test_not_applicable"
    TEST_FAILED = "test_failed"


class AnomalyAssessment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: AnomalyAssessmentStatus
    method: Literal["absolute_deviation", "robust_zscore"]
    observed_value: float
    center_value: float
    baseline_value: float
    baseline_mad: float | None = None
    deviation: float | None = None
    threshold: float | None = None
    limitation: str | None = None


def deviation_exceeds_threshold(
    observed: float,
    expected: float,
    threshold: float,
) -> tuple[bool, float]:
    deviation = abs(observed - expected)
    return deviation > threshold, deviation


def assess_anomaly(
    input_data: AnomalyDetectionInput,
    policy: AnomalyDetectorPolicy,
) -> AnomalyAssessment:
    if input_data.sample_count < policy.minimum_samples:
        return AnomalyAssessment(
            status=AnomalyAssessmentStatus.INSUFFICIENT_DATA,
            method=policy.method,
            observed_value=input_data.observed_value,
            center_value=(
                input_data.baseline_value
                if policy.method == "robust_zscore"
                else input_data.expected_value
            ),
            baseline_value=input_data.baseline_value,
            baseline_mad=input_data.baseline_mad,
            limitation=(
                f"{input_data.sample_count} observation(s) are available; "
                f"{policy.minimum_samples} are required"
            ),
        )

    if policy.method == "robust_zscore":
        if input_data.baseline_mad is None:
            return AnomalyAssessment(
                status=AnomalyAssessmentStatus.INSUFFICIENT_DATA,
                method=policy.method,
                observed_value=input_data.observed_value,
                center_value=input_data.baseline_value,
                baseline_value=input_data.baseline_value,
                limitation="A positive baseline MAD is required for a robust z-score",
            )
        threshold = float(policy.robust_zscore_threshold)
        deviation = (
            MAD_TO_SIGMA
            * abs(input_data.observed_value - input_data.baseline_value)
            / input_data.baseline_mad
        )
        center = input_data.baseline_value
    else:
        threshold = (
            policy.absolute_threshold
            if policy.absolute_threshold is not None
            else input_data.threshold
        )
        deviation = abs(input_data.observed_value - input_data.expected_value)
        center = input_data.expected_value

    return AnomalyAssessment(
        status=(
            AnomalyAssessmentStatus.ANOMALY_DETECTED
            if deviation > threshold
            else AnomalyAssessmentStatus.WITHIN_EXPECTED_VARIATION
        ),
        method=policy.method,
        observed_value=input_data.observed_value,
        center_value=center,
        baseline_value=input_data.baseline_value,
        baseline_mad=input_data.baseline_mad,
        deviation=deviation,
        threshold=threshold,
        limitation=(
            "An anomaly is a statistical signal, not proof of an operational "
            "incident or model degradation."
        ),
    )


class AnomalyDetector(Detector[AnomalyDetectionInput, AnomalyDetectorPolicy]):
    def __init__(self, policy: AnomalyDetectorPolicy):
        self.policy = policy

    @property
    def name(self) -> str:
        return "anomaly"

    def assess(self, input_data: AnomalyDetectionInput) -> AnomalyAssessment:
        return assess_anomaly(input_data, self.policy)

    def detect(self, input_data: AnomalyDetectionInput) -> list[Signal]:
        if not self.policy.enabled:
            return []

        assessment = self.assess(input_data)
        if assessment.status is not AnomalyAssessmentStatus.ANOMALY_DETECTED:
            return []

        payload = LatencyAnomalyPayload(
            metric=input_data.metric_name,
            observed_value=input_data.observed_value,
            expected_value=assessment.center_value,
            deviation=float(assessment.deviation),
            threshold=float(assessment.threshold),
            baseline_window=input_data.baseline_window,
            method=assessment.method,
        )

        scope = self.scope_for(input_data)
        signal_kwargs: dict[str, object] = {
            "signal_id": str(uuid4()),
            "agent_id": input_data.agent_id,
            "signal_type": SignalType.LATENCY_ANOMALY,
            "scope": scope,
            "detected_at": datetime.now(timezone.utc),
            "payload": payload,
        }

        if input_data.run_id is not None:
            signal_kwargs["run_id"] = input_data.run_id
        elif input_data.evaluation_run_id is not None:
            signal_kwargs["evaluation_run_id"] = input_data.evaluation_run_id
        else:
            signal_kwargs["window_start"] = input_data.window_start
            signal_kwargs["window_end"] = input_data.window_end

        return [Signal(**signal_kwargs)]

    def scope_for(self, input_data: AnomalyDetectionInput) -> SignalScope:
        if input_data.run_id is not None:
            return SignalScope.RUN
        if input_data.evaluation_run_id is not None:
            return SignalScope.EVALUATION
        return SignalScope.WINDOW


__all__ = [
    "AnomalyAssessment",
    "AnomalyAssessmentStatus",
    "AnomalyDetector",
    "AnomalyDetectorPolicy",
    "assess_anomaly",
    "deviation_exceeds_threshold",
]
