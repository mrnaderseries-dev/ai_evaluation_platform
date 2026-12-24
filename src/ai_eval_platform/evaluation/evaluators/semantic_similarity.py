from __future__ import annotations

from ..domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from ..evaluator import Evaluator
from ..engines.embedding_similarity import EmbeddingSimilarityEngine
from ..failures import MeasurementFailureKind, failure_kind_of
from ..manifest import EvaluatorManifest, model_identity

IMPLEMENTATION_VERSION = "semantic_similarity/1"
OUTPUT_SCHEMA_VERSION = "cosine_similarity/1"


class SemanticSimilarityEvaluator(Evaluator):
    metric_name = "semantic_similarity"
    implementation_version = IMPLEMENTATION_VERSION

    def __init__(self, engine: EmbeddingSimilarityEngine):
        self._engine = engine

    @property
    def manifest(self) -> EvaluatorManifest:
        model_id, host = model_identity(getattr(self._engine, "embedder", None))

        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="embedding",
            model_id=model_id,
            provider_host=host,
            output_schema_version=OUTPUT_SCHEMA_VERSION,
        )

    def evaluate(
        self,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        output = target.context.output

        if not output:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Model output is unavailable.",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        if target.criteria is None:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Evaluation criteria are unavailable.",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        expected = target.criteria.expected_output

        if not expected:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Expected output is unavailable.",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        try:
            similarity = self._engine.compare(
                output,
                expected,
            )
        except Exception as exc:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.ERROR,
                error_type=type(exc).__name__,
                feedback="Semantic similarity computation failed.",
                failure_kind=failure_kind_of(exc),
            )

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=similarity,
            score=similarity,
        )