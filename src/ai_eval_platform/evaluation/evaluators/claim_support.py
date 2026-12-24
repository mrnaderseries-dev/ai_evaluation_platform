"""Claim support: split the agent answer into sentence claims, then ask the claim support judge once.

The row carries no score, value or pass verdict. The per-claim verdicts are
evidence for case outcomes, from a judge that is not validated on sentence
claims of real agent answers. See ``docs/evaluation/claim_support_evaluator.md``.
"""

from __future__ import annotations

from ..claim_extraction import (
    CLAUSE_RULE_VERSION,
    EXTRACTOR_VERSION,
    ClaimExtraction,
    ClaimExtractionError,
    extract_claims,
)
from ..domain import EvaluationMeasurement, EvaluationStatus, EvaluationTarget
from ..engines.claim_support_judge import (
    MAX_CLAIM_CHARS,
    MAX_CLAIMS,
    ClaimSupportJudge,
    ContextState,
)
from ..evaluator import Evaluator
from ..failures import MeasurementFailureKind, failure_kind_of
from ..manifest import EvaluatorManifest

EVALUATOR_VERSION = "claim_support_evaluator/1"
RESULT_SCHEMA_VERSION = "claim_support_result/1"
PINNED_PROMPT_VERSION = 3
CLAIM_SOURCE = "agent_answer_sentences"
PAYLOAD_KEY = "claim_support"


class ClaimSupportEvaluator(Evaluator):
    metric_name = "claim_support"

    def __init__(self, model) -> None:
        self._judge = ClaimSupportJudge(model, prompt_version=PINNED_PROMPT_VERSION)

    @property
    def prompt_version(self) -> int:
        return self._judge.prompt_version

    @property
    def manifest(self) -> EvaluatorManifest:
        judge = self._judge.manifest
        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=(
                f"{EVALUATOR_VERSION}|judge={judge.implementation_version}"
                f"|extractor={EXTRACTOR_VERSION}|clauses={CLAUSE_RULE_VERSION}"
            ),
            engine_kind=judge.engine_kind,
            model_id=judge.model_id,
            provider_host=judge.provider_host,
            prompt_template_hash=judge.prompt_template_hash,
            decoding={**judge.decoding, "prompt_version": self._judge.prompt_version},
            preprocessing=judge.preprocessing,
            output_schema_version=f"{RESULT_SCHEMA_VERSION}|verdicts={judge.output_schema_version}",
        )

    def _base_payload(self) -> dict[str, object]:
        return {
            "result_schema_version": RESULT_SCHEMA_VERSION,
            "prompt_version": self._judge.prompt_version,
            "judge_implementation_version": self._judge.manifest.implementation_version,
            "claim_source": CLAIM_SOURCE,
        }

    def _refused(
        self,
        status: EvaluationStatus,
        feedback: str,
        kind: MeasurementFailureKind | None,
        payload: dict[str, object],
        error_type: str | None = None,
    ) -> EvaluationMeasurement:
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=status,
            feedback=feedback,
            error_type=error_type,
            metadata={PAYLOAD_KEY: {**self._base_payload(), **payload}},
            failure_kind=kind,
        )

    def evaluate(self, target: EvaluationTarget) -> EvaluationMeasurement:
        output = target.context.output
        question = target.context.input
        context_source = target.context.context_source

        if not isinstance(output, str) or not output.strip():
            return self._refused(
                EvaluationStatus.UNAVAILABLE, "Model output is unavailable.", MeasurementFailureKind.MISSING_INPUT, {}
            )
        if not isinstance(question, str) or not question.strip():
            return self._refused(
                EvaluationStatus.UNAVAILABLE, "The question is unavailable.", MeasurementFailureKind.MISSING_INPUT, {}
            )
        if context_source is None or not context_source.contents:
            return self._refused(
                EvaluationStatus.UNAVAILABLE,
                "Retrieved context text is unavailable; claim support cannot be judged.",
                MeasurementFailureKind.UNAVAILABLE_CONTEXT,
                {"context_state": ContextState.ABSENT.value},
            )

        try:
            extraction = extract_claims(output, max_claims=MAX_CLAIMS, max_claim_chars=MAX_CLAIM_CHARS)
        except ClaimExtractionError as exc:
            return self._refused(
                EvaluationStatus.ERROR,
                f"Claim extraction was refused: {exc}",
                exc.failure_kind,
                {
                    "extractor": {"version": EXTRACTOR_VERSION, "clause_rule_version": CLAUSE_RULE_VERSION},
                    "error": {"stage": "extraction", "reason": exc.reason},
                },
                error_type=type(exc).__name__,
            )

        return self._judged(question, output, extraction, context_source.contents)

    def _judged(
        self, question: str, answer: str, extraction: ClaimExtraction, contents: tuple[str, ...]
    ) -> EvaluationMeasurement:
        try:
            result = self._judge.judge(question=question, answer=answer, claims=extraction.claims, context=contents)
        except Exception as exc:
            kind = failure_kind_of(exc)
            payload: dict[str, object] = {
                "extractor": extraction.as_payload(),
                "error": {"stage": "judge", "error_type": type(exc).__name__},
            }
            if kind is MeasurementFailureKind.UNAVAILABLE_CONTEXT:
                payload["context_state"] = ContextState.ABSENT.value
            raw_reply = getattr(exc, "raw_reply", None)
            if isinstance(raw_reply, str):
                payload["raw_judge_reply"] = raw_reply
                payload["raw_judge_reply_chars"] = getattr(exc, "raw_reply_chars", None)
            return self._refused(
                EvaluationStatus.ERROR, "Claim support evaluation failed.", kind, payload, error_type=type(exc).__name__
            )

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=None,
            score=None,
            passed=None,
            metadata={
                PAYLOAD_KEY: {
                    **self._base_payload(),
                    "extractor": extraction.as_payload(),
                    "context_state": result.context_state.value,
                    "truncation": result.truncation.as_payload(),
                    "max_tokens": result.max_tokens,
                    "judgments": [
                        {
                            "claim_id": judgment.claim_id,
                            "verdict": judgment.verdict.value,
                            "reason": judgment.reason,
                            "quote": judgment.quote,
                            "quote_found": judgment.quote_found,
                            "verdict_last": judgment.verdict_last,
                        }
                        for judgment in result.judgments
                    ],
                }
            },
        )


__all__ = [
    "CLAIM_SOURCE",
    "EVALUATOR_VERSION",
    "PAYLOAD_KEY",
    "PINNED_PROMPT_VERSION",
    "RESULT_SCHEMA_VERSION",
    "ClaimSupportEvaluator",
]
