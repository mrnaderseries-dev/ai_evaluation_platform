from __future__ import annotations

from ..domain import EvaluationMeasurement, EvaluationStatus, EvaluationTarget
from ..evaluator import Evaluator
from ..failures import MeasurementFailureKind
from ..manifest import EvaluatorManifest, PreprocessingPolicy
from ..text_checks import normalize_answer


class AnswerTextEvaluator(Evaluator):
    metric_name = "answer_text"
    implementation_version = "answer_text/1"

    @property
    def manifest(self) -> EvaluatorManifest:
        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="deterministic",
            preprocessing=PreprocessingPolicy(
                policy_version="answer-text-normalization/1",
                normalizations=frozenset(
                    {
                        "nfkc",
                        "casefold",
                        "collapse_whitespace",
                        "remove_format_characters",
                        "remove_asterisks_and_backticks",
                        "unify_dashes",
                        "unify_apostrophes",
                    }
                ),
            ),
            output_schema_version="boolean_pass/1",
        )

    def evaluate(self, target: EvaluationTarget) -> EvaluationMeasurement:
        declared = target.criteria.answer_text if target.criteria else None

        if declared is None:
            return self._unavailable("The case declares no 'answer_text'.")

        if target.context.output is None:
            return self._unavailable("Model output is unavailable.")

        answer = normalize_answer(target.context.output)
        forbidden = [
            f"must_not_contain[{index}]"
            for index, check in enumerate(declared.must_not_contain)
            if check.found_in(answer)
        ]
        missing = [
            f"must_mention[{index}]"
            for index, check in enumerate(declared.must_mention)
            if not check.found_in(answer)
        ]
        passed = not forbidden and not missing
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=float(passed),
            score=float(passed),
            passed=passed,
            feedback=(
                None
                if passed
                else f"Forbidden text found: {forbidden}; required text missing: {missing}."
            ),
            metadata={"forbidden_text": forbidden, "missing_text": missing},
        )

    def _unavailable(self, feedback: str) -> EvaluationMeasurement:
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.UNAVAILABLE,
            feedback=feedback,
            failure_kind=MeasurementFailureKind.MISSING_INPUT,
        )
