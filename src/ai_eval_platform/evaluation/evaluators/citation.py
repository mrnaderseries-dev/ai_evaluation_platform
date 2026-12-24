from __future__ import annotations

from ..domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from ..evaluator import Evaluator
from ..failures import MeasurementFailureKind
from ..manifest import EvaluatorManifest


class CitationEvaluator(Evaluator):
    metric_name = "citation"
    implementation_version = "citation/1"

    @property
    def manifest(self) -> EvaluatorManifest:
        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="deterministic",
            output_schema_version="citation_validity_ratio/1",
        )

    def evaluate(
        self,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        citations = target.context.citations

        if not citations:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="No citations are available.",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        context_source = target.context.context_source

        if context_source is None or not context_source.items:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback=(
                    "Retrieved context sources are unavailable; citations "
                    "cannot be validated."
                ),
                failure_kind=MeasurementFailureKind.UNAVAILABLE_CONTEXT,
            )

        retrieved = {str(item) for item in context_source.items}
        valid_count = 0
        invalid_count = 0
        unmatched_sources: list[str] = []

        for citation in citations:
            if citation.source.strip() in retrieved:
                valid_count += 1
            else:
                invalid_count += 1
                unmatched_sources.append(citation.source)

        total = len(citations)

        score = valid_count / total if total else 0.0

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=float(total),
            score=score,
            passed=None,
            feedback=(
                f"{valid_count} of {total} citations "
                "refer to a retrieved context source."
            ),
            metadata={
                "citation_count": total,
                "valid_count": valid_count,
                "invalid_count": invalid_count,
                "unmatched_sources": unmatched_sources,
                "retrieved_source_count": len(retrieved),
            },
        )