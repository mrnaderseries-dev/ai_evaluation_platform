from __future__ import annotations

from ..domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from ..evaluator import Evaluator
from ..failures import MeasurementFailureKind
from ..manifest import EvaluatorManifest


class RetrievalEvaluator(Evaluator):
    metric_name = "retrieval"
    implementation_version = "retrieval/1"

    @property
    def manifest(self) -> EvaluatorManifest:
        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="deterministic",
            output_schema_version="recall_ratio/1",
        )

    def evaluate(
        self,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        context_source = target.context.context_source

        if context_source is None:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Retrieval context is unavailable.",
                failure_kind=MeasurementFailureKind.UNAVAILABLE_CONTEXT,
            )

        retrieved = {
            str(item)
            for item in context_source.items
        }

        criteria = target.criteria
        expected = (
            {
                str(source)
                for source in criteria.expected_context_sources
            }
            if criteria is not None
            else set()
        )

        if not expected:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                value=float(len(retrieved)),
                feedback=(
                    "No expected context sources were declared for this case, "
                    "so retrieval recall cannot be measured."
                ),
                metadata={
                    "retrieved_count": len(retrieved),
                    "expected_sources_available": False,
                },
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        matched = retrieved & expected

        recall = len(matched) / len(expected)

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=recall,
            score=recall,
            passed=None,
            feedback=(
                f"Retrieved {len(matched)} of "
                f"{len(expected)} expected sources."
            ),
            metadata={
                "retrieved_count": len(retrieved),
                "expected_count": len(expected),
                "matched_count": len(matched),
                "missing_sources": sorted(expected - retrieved),
                "expected_sources_available": True,
            },
        )