"""Groundedness measured only from judge output that is a real, finite number.

A judge is an external model. A non-finite result (``NaN``, ``inf``) is not a
score, and coercing it through a clamp would turn a failed judgement into a
perfect one. Such output is recorded as ``ERROR`` so the completion barrier
treats the metric as unmeasured rather than passing it.
"""

from __future__ import annotations

import math
from numbers import Real

from ..domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from ..evaluator import Evaluator
from ..engines.groundedness_judge import capped_reply
from ..failures import MeasurementFailureKind, failure_kind_of
from ..manifest import EvaluatorManifest


class GroundednessEvaluator(Evaluator):
    metric_name = "groundedness"

    def __init__(self, groundedness_function):
        self._groundedness_function = groundedness_function

    @property
    def manifest(self) -> EvaluatorManifest | None:
        declared = getattr(self._groundedness_function, "manifest", None)
        return declared if isinstance(declared, EvaluatorManifest) else None

    def evaluate(
        self,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        output = target.context.output
        context_source = target.context.context_source

        if not output:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Model output is unavailable.",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        if context_source is None:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="Retrieved context is unavailable.",
                failure_kind=MeasurementFailureKind.UNAVAILABLE_CONTEXT,
            )

        # Grade the retrieved *text*, never the resource identifiers. An id can
        # only tell a judge which chunk was fetched; asking whether an answer is
        # supported by "doc-1" is a question with no answer, and any number a
        # model returned for it would be recorded as a real measurement. If no
        # text reached the platform, this metric is unmeasurable — which the
        # completion barrier reports as `unmeasured`, not as a pass.
        if not context_source.contents:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback=(
                    "Retrieved context text is unavailable; groundedness "
                    "cannot be measured from resource identifiers."
                ),
                failure_kind=MeasurementFailureKind.UNAVAILABLE_CONTEXT,
            )

        judge = getattr(self._groundedness_function, "judge", None)
        evidence: dict[str, object] = {}

        try:
            if callable(judge):
                verdict = judge(output, context_source.contents)
                raw_score = verdict.score
                reply, reply_chars = capped_reply(verdict.raw_reply)
                evidence = {
                    "raw_judge_reply": reply,
                    "raw_judge_reply_chars": reply_chars,
                    "truncation": verdict.truncation.as_payload(),
                }
            else:
                raw_score = self._groundedness_function.evaluate(
                    output,
                    context_source.contents,
                )
        except Exception as exc:
            failure_evidence: dict[str, object] = {}
            reply, reply_chars = capped_reply(getattr(exc, "raw_reply", None))
            if reply is not None:
                failure_evidence = {
                    "raw_judge_reply": reply,
                    "raw_judge_reply_chars": reply_chars,
                }
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.ERROR,
                error_type=type(exc).__name__,
                feedback="Groundedness evaluation failed.",
                metadata=failure_evidence,
                failure_kind=failure_kind_of(exc),
            )

        if isinstance(raw_score, bool) or not isinstance(raw_score, Real):
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.ERROR,
                error_type="InvalidGroundednessScore",
                feedback=(
                    "Groundedness judge returned a non-numeric score; no "
                    "measurement was recorded."
                ),
                metadata=evidence,
                failure_kind=MeasurementFailureKind.INVALID_OUTPUT,
            )

        score = float(raw_score)

        if not math.isfinite(score):
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.ERROR,
                error_type="NonFiniteGroundednessScore",
                feedback=(
                    "Groundedness judge returned a non-finite score; no "
                    "measurement was recorded."
                ),
                metadata=evidence,
                failure_kind=MeasurementFailureKind.INVALID_OUTPUT,
            )

        score = max(0.0, min(1.0, score))

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=score,
            score=score,
            passed=None,
            metadata={
                "context_items": len(context_source.contents),
                "context_item_ids": len(context_source.items),
                **evidence,
            },
        )