from datetime import datetime, timezone
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ..base import Detector, DetectorPolicy
from ..inputs import DriftDetectionInput
from ...signals import (
    Signal,
    SignalScope,
    SignalType,
    ToolUsageDriftPayload,
)


class DriftDetectorPolicy(DetectorPolicy):
    drift_threshold: float = Field(ge=0, allow_inf_nan=False)


class DriftAssessmentStatus(StrEnum):
    DRIFT_DETECTED = "drift_detected"
    NO_DRIFT_DETECTED = "no_drift_detected"
    INSUFFICIENT_DATA = "insufficient_data"
    BASELINE_UNAVAILABLE = "baseline_unavailable"
    TEST_NOT_APPLICABLE = "test_not_applicable"
    TEST_FAILED = "test_failed"


class FeatureDriftFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: str
    reference_frequency: float
    current_frequency: float
    delta: float


class DriftAssessment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: DriftAssessmentStatus
    drift_metric: str
    threshold: float
    findings: tuple[FeatureDriftFinding, ...] = ()
    reference_observation_count: int | None = None
    current_observation_count: int | None = None
    limitation: str | None = None


def drifted_features(
    reference: dict[str, float],
    current: dict[str, float],
    threshold: float,
) -> list[tuple[str, float, float, float]]:
    names = set(reference) | set(current)
    findings: list[tuple[str, float, float, float]] = []
    for name in sorted(names):
        reference_value = reference.get(name, 0.0)
        current_value = current.get(name, 0.0)
        delta = abs(current_value - reference_value)
        if delta > threshold:
            findings.append((name, reference_value, current_value, delta))
    return findings


def assess_drift(
    input_data: DriftDetectionInput,
    policy: DriftDetectorPolicy,
) -> DriftAssessment:
    if input_data.drift_metric != "absolute_delta":
        return DriftAssessment(
            status=DriftAssessmentStatus.TEST_NOT_APPLICABLE,
            drift_metric=input_data.drift_metric,
            threshold=policy.drift_threshold,
            reference_observation_count=input_data.reference_observation_count,
            current_observation_count=input_data.current_observation_count,
            limitation=(
                "Only the absolute frequency-delta comparison is implemented for "
                "this input contract."
            ),
        )

    if not input_data.reference_distribution:
        return DriftAssessment(
            status=DriftAssessmentStatus.BASELINE_UNAVAILABLE,
            drift_metric=input_data.drift_metric,
            threshold=policy.drift_threshold,
            reference_observation_count=input_data.reference_observation_count,
            current_observation_count=input_data.current_observation_count,
            limitation="No reference distribution was supplied.",
        )

    reference_count = input_data.reference_observation_count
    current_count = input_data.current_observation_count
    if reference_count is not None and current_count is not None:
        if reference_count == 0:
            return DriftAssessment(
                status=DriftAssessmentStatus.BASELINE_UNAVAILABLE,
                drift_metric=input_data.drift_metric,
                threshold=policy.drift_threshold,
                reference_observation_count=reference_count,
                current_observation_count=current_count,
                limitation="The reference window has no observations.",
            )
        if (
            reference_count < policy.minimum_samples
            or current_count < policy.minimum_samples
        ):
            return DriftAssessment(
                status=DriftAssessmentStatus.INSUFFICIENT_DATA,
                drift_metric=input_data.drift_metric,
                threshold=policy.drift_threshold,
                reference_observation_count=reference_count,
                current_observation_count=current_count,
                limitation=(
                    "Observation counts are below the configured minimum of "
                    f"{policy.minimum_samples} per window."
                ),
            )
        if current_count == 0:
            return DriftAssessment(
                status=DriftAssessmentStatus.INSUFFICIENT_DATA,
                drift_metric=input_data.drift_metric,
                threshold=policy.drift_threshold,
                reference_observation_count=reference_count,
                current_observation_count=current_count,
                limitation=(
                    "The current window has no observations, so disappearance "
                    "cannot be distinguished from missing data."
                ),
            )
        count_limitation = (
            "Minimum sampling was evaluated against observation counts."
        )
    else:
        if not input_data.current_distribution:
            return DriftAssessment(
                status=DriftAssessmentStatus.INSUFFICIENT_DATA,
                drift_metric=input_data.drift_metric,
                threshold=policy.drift_threshold,
                limitation=(
                    "An empty current distribution without an observation count "
                    "cannot distinguish no observations from total feature "
                    "disappearance."
                ),
            )
        feature_count = len(
            set(input_data.reference_distribution)
            | set(input_data.current_distribution)
        )
        if feature_count < policy.minimum_samples:
            return DriftAssessment(
                status=DriftAssessmentStatus.INSUFFICIENT_DATA,
                drift_metric=input_data.drift_metric,
                threshold=policy.drift_threshold,
                limitation=(
                    f"{feature_count} feature key(s) are available; "
                    f"{policy.minimum_samples} are required when observation "
                    "counts are absent. This is a feature-count proxy, not an "
                    "observation count."
                ),
            )
        count_limitation = (
            "Observation counts were not supplied; minimum sampling used the "
            "number of feature keys as a fallback."
        )

    findings = tuple(
        FeatureDriftFinding(
            feature=name,
            reference_frequency=reference_value,
            current_frequency=current_value,
            delta=delta,
        )
        for name, reference_value, current_value, delta in drifted_features(
            input_data.reference_distribution,
            input_data.current_distribution,
            policy.drift_threshold,
        )
    )

    return DriftAssessment(
        status=(
            DriftAssessmentStatus.DRIFT_DETECTED
            if findings
            else DriftAssessmentStatus.NO_DRIFT_DETECTED
        ),
        drift_metric=input_data.drift_metric,
        threshold=policy.drift_threshold,
        findings=findings,
        reference_observation_count=reference_count,
        current_observation_count=current_count,
        limitation=(
            count_limitation
            + " Absolute frequency delta is not a distribution test and does not "
            "prove performance degradation."
        ),
    )


class DriftDetector(Detector[DriftDetectionInput, DriftDetectorPolicy]):
    def __init__(self, policy: DriftDetectorPolicy):
        self.policy = policy

    @property
    def name(self) -> str:
        return "drift"

    def assess(self, input_data: DriftDetectionInput) -> DriftAssessment:
        return assess_drift(input_data, self.policy)

    def detect(self, input_data: DriftDetectionInput) -> list[Signal]:
        if not self.policy.enabled:
            return []

        assessment = self.assess(input_data)
        if assessment.status is not DriftAssessmentStatus.DRIFT_DETECTED:
            return []

        signals: list[Signal] = []
        for finding in assessment.findings:
            payload = ToolUsageDriftPayload(
                tool_name=finding.feature,
                reference_frequency=finding.reference_frequency,
                current_frequency=finding.current_frequency,
                delta=finding.delta,
                drift_score=finding.delta,
                drift_metric=input_data.drift_metric,
                reference_window_start=input_data.reference_window_start,
                reference_window_end=input_data.reference_window_end,
            )

            signals.append(
                Signal(
                    signal_id=str(uuid4()),
                    agent_id=input_data.agent_id,
                    signal_type=SignalType.TOOL_USAGE_DRIFT,
                    scope=SignalScope.WINDOW,
                    window_start=input_data.current_window_start,
                    window_end=input_data.current_window_end,
                    detected_at=datetime.now(timezone.utc),
                    payload=payload,
                )
            )

        return signals


__all__ = [
    "DriftAssessment",
    "DriftAssessmentStatus",
    "DriftDetector",
    "DriftDetectorPolicy",
    "FeatureDriftFinding",
    "assess_drift",
    "drifted_features",
]
