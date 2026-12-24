from __future__ import annotations

import unicodedata

from ..domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from ..evaluator import Evaluator
from ..failures import MeasurementFailureKind
from ..manifest import EvaluatorManifest, PreprocessingPolicy


def _normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    start = 0
    end = len(normalized)

    while start < end and (
        normalized[start].isspace()
        or unicodedata.category(normalized[start]).startswith("P")
    ):
        start += 1

    while end > start and (
        normalized[end - 1].isspace()
        or unicodedata.category(normalized[end - 1]).startswith("P")
    ):
        end -= 1

    return " ".join(normalized[start:end].split())


class ExactMatchEvaluator(Evaluator):
    metric_name = "exact_match"
    implementation_version = "exact_match/1"

    @property
    def manifest(self) -> EvaluatorManifest:
        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="deterministic",
            preprocessing=PreprocessingPolicy(
                policy_version="exact-match-normalization/1",
                normalizations=frozenset(
                    {
                        "nfkc",
                        "casefold",
                        "strip_edge_punctuation_and_space",
                        "collapse_whitespace",
                    }
                ),
            ),
            output_schema_version="boolean_pass/1",
        )

    def evaluate(
        self,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        output = target.context.output

        if output is None:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Model output is unavailable.",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        criteria = target.criteria

        if criteria is None or criteria.expected_output is None:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Expected output is unavailable.",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        passed = _normalize(output) == _normalize(criteria.expected_output)

        score = 1.0 if passed else 0.0

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=score,
            score=score,
            passed=passed,
        )