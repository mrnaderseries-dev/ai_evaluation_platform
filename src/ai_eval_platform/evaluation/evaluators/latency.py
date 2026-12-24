from __future__ import annotations

from ..domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from ..evaluator import Evaluator
from ..failures import MeasurementFailureKind
from ..manifest import EvaluatorManifest
from ..latency_contract import (
    latency_phase_error,
    normalize_total_latency_ms,
)


class LatencyEvaluator(Evaluator):
    metric_name = "latency"
    implementation_version = "latency/1"

    @property
    def manifest(self) -> EvaluatorManifest:
        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="deterministic",
            output_schema_version="latency_ms/1",
        )

    def evaluate(
        self,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        latency_ms = target.context.latency_ms
        phases = target.context.latency_phases

        if latency_ms is None:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Total latency is unavailable.",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        latency_ms, total_error = normalize_total_latency_ms(latency_ms)

        if total_error is not None or latency_ms is None:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.ERROR,
                error_type=total_error,
                feedback=(
                    "Total latency must be a finite, non-negative whole "
                    "number of milliseconds."
                ),
                failure_kind=MeasurementFailureKind.INVALID_OUTPUT,
            )

        for phase in phases:
            phase_error = latency_phase_error(phase.duration_ms)

            if phase_error is not None:
                return EvaluationMeasurement(
                    metric_name=self.metric_name,
                    status=EvaluationStatus.ERROR,
                    error_type=phase_error,
                    feedback=(
                        f"Latency phase '{phase.name}' must be a finite, "
                        "non-negative number of milliseconds."
                    ),
                    failure_kind=MeasurementFailureKind.INVALID_OUTPUT,
                )

        phase_data: dict[str, dict[str, object]] = {}

        for phase in phases:
            percentage = (
                (phase.duration_ms / latency_ms) * 100
                if latency_ms > 0
                else None
            )

            phase_data[phase.name] = {
                "duration_ms": phase.duration_ms,
                "percentage": percentage,
                "metadata": phase.metadata,
            }

        passed: bool | None = None

        if (
            target.criteria is not None
            and target.criteria.max_latency_ms is not None
        ):
            passed = latency_ms <= target.criteria.max_latency_ms

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=float(latency_ms),
            passed=passed,
            metadata={
                "total_latency_ms": latency_ms,
                "phases": phase_data,
            },
        )