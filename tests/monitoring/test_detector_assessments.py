from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from ai_eval_platform.monitoring.detectors.inputs import (
    AnomalyDetectionInput,
    DriftDetectionInput,
)
from ai_eval_platform.monitoring.detectors.strategies import (
    AnomalyAssessmentStatus,
    AnomalyDetector,
    AnomalyDetectorPolicy,
    DriftAssessmentStatus,
    DriftDetector,
    DriftDetectorPolicy,
)


def _window():
    end = datetime.now(timezone.utc)
    return end - timedelta(hours=1), end


def _anomaly(**overrides):
    values = {
        "agent_id": "agent-1",
        "run_id": "run-1",
        "metric_name": "latency_ms",
        "observed_value": 900.0,
        "expected_value": 100.0,
        "baseline_value": 100.0,
        "baseline_window": "baseline-7d",
        "threshold": 10.0,
    }
    values.update(overrides)
    return AnomalyDetectionInput(**values)


def _drift(**overrides):
    reference_start = datetime.now(timezone.utc) - timedelta(days=14)
    reference_end = datetime.now(timezone.utc) - timedelta(days=7)
    current_start, current_end = _window()
    values = {
        "agent_id": "agent-1",
        "reference_window_start": reference_start,
        "reference_window_end": reference_end,
        "current_window_start": current_start,
        "current_window_end": current_end,
        "reference_distribution": {"search": 1.0},
        "current_distribution": {"search": 0.0},
        "drift_metric": "absolute_delta",
        "threshold": 0.1,
    }
    values.update(overrides)
    return DriftDetectionInput(**values)


def test_absolute_anomaly_remains_supported():
    detector = AnomalyDetector(AnomalyDetectorPolicy())
    assessment = detector.assess(_anomaly())
    signals = detector.detect(_anomaly())

    assert assessment.status is AnomalyAssessmentStatus.ANOMALY_DETECTED
    assert assessment.method == "absolute_deviation"
    assert signals[0].payload.method == "absolute_deviation"


def test_robust_zscore_uses_baseline_and_mad_not_absolute_delta():
    policy = AnomalyDetectorPolicy(
        method="robust_zscore",
        absolute_threshold=10000.0,
        robust_zscore_threshold=3.5,
    )
    detector = AnomalyDetector(policy)
    input_data = _anomaly(
        observed_value=10.0,
        baseline_value=2.0,
        expected_value=1000.0,
        baseline_mad=1.0,
    )

    assessment = detector.assess(input_data)
    signals = detector.detect(input_data)

    assert assessment.status is AnomalyAssessmentStatus.ANOMALY_DETECTED
    assert assessment.method == "robust_zscore"
    assert assessment.deviation == pytest.approx(0.6744897501960817 * 8.0)
    assert signals[0].payload.method == "robust_zscore"
    assert signals[0].payload.expected_value == 2.0


def test_robust_zscore_without_mad_is_insufficient_data():
    detector = AnomalyDetector(
        AnomalyDetectorPolicy(
            method="robust_zscore",
            robust_zscore_threshold=3.5,
        )
    )
    assessment = detector.assess(_anomaly())

    assert assessment.status is AnomalyAssessmentStatus.INSUFFICIENT_DATA
    assert detector.detect(_anomaly()) == []


def test_robust_policy_requires_an_explicit_threshold():
    with pytest.raises(ValidationError, match="robust_zscore_threshold"):
        AnomalyDetectorPolicy(method="robust_zscore")


def test_total_feature_disappearance_with_observations_is_drift():
    detector = DriftDetector(DriftDetectorPolicy(drift_threshold=0.1))
    input_data = _drift(
        current_distribution={},
        reference_observation_count=10,
        current_observation_count=10,
    )

    assessment = detector.assess(input_data)
    signals = detector.detect(input_data)

    assert assessment.status is DriftAssessmentStatus.DRIFT_DETECTED
    assert assessment.findings[0].feature == "search"
    assert assessment.findings[0].current_frequency == 0.0
    assert len(signals) == 1


def test_empty_current_distribution_without_counts_is_insufficient():
    detector = DriftDetector(DriftDetectorPolicy(drift_threshold=0.1))
    input_data = _drift(current_distribution={})

    assessment = detector.assess(input_data)

    assert assessment.status is DriftAssessmentStatus.INSUFFICIENT_DATA
    assert detector.detect(input_data) == []


def test_empty_reference_distribution_is_baseline_unavailable():
    detector = DriftDetector(DriftDetectorPolicy(drift_threshold=0.1))
    assessment = detector.assess(
        _drift(reference_distribution={}, current_distribution={"search": 1.0})
    )

    assert assessment.status is DriftAssessmentStatus.BASELINE_UNAVAILABLE


def test_observation_counts_enforce_the_sampling_floor():
    detector = DriftDetector(
        DriftDetectorPolicy(drift_threshold=0.1, minimum_samples=5)
    )
    assessment = detector.assess(
        _drift(
            reference_observation_count=10,
            current_observation_count=1,
        )
    )

    assert assessment.status is DriftAssessmentStatus.INSUFFICIENT_DATA


def test_no_drift_is_distinct_from_insufficient_data():
    detector = DriftDetector(DriftDetectorPolicy(drift_threshold=0.1))
    assessment = detector.assess(
        _drift(
            reference_distribution={"search": 0.5},
            current_distribution={"search": 0.5},
        )
    )

    assert assessment.status is DriftAssessmentStatus.NO_DRIFT_DETECTED


def test_unsupported_drift_metric_is_not_applicable():
    detector = DriftDetector(DriftDetectorPolicy(drift_threshold=0.1))
    assessment = detector.assess(_drift(drift_metric="psi"))

    assert assessment.status is DriftAssessmentStatus.TEST_NOT_APPLICABLE


def test_negative_frequency_and_asymmetric_counts_are_rejected():
    with pytest.raises(ValidationError, match="finite and non-negative"):
        _drift(reference_distribution={"search": -0.1})
    with pytest.raises(ValidationError, match="supplied together"):
        _drift(reference_observation_count=10)
