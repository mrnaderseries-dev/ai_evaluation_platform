"""The claim_support evaluator: sentence extraction, then one claim support judge call."""

from __future__ import annotations

import ast
import json
import pathlib

import pytest

from ai_eval_platform.evaluation import claim_extraction
from ai_eval_platform.evaluation.domain import (
    ContextSource,
    EvaluationContext,
    EvaluationStatus,
    EvaluationTarget,
)
from ai_eval_platform.evaluation.engines import claim_support_judge as engine
from ai_eval_platform.evaluation.evaluators import claim_support as evaluator_module
from ai_eval_platform.evaluation.evaluators.claim_support import (
    CLAIM_SOURCE,
    EVALUATOR_VERSION,
    PAYLOAD_KEY,
    PINNED_PROMPT_VERSION,
    RESULT_SCHEMA_VERSION,
    ClaimSupportEvaluator,
)
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.manifest import EvaluatorManifest, manifest_for
from ai_eval_platform.evaluation.metric_semantics import (
    METRIC_SEMANTICS,
    is_score_metric,
    threshold_rejection_reason,
)
from ai_eval_platform.evaluation.metrics import EVALUATOR_TYPES, RESOLVABLE_METRIC_NAMES

EVALUATOR_PATH = pathlib.Path("src/ai_eval_platform/evaluation/evaluators/claim_support.py")
V3_PROMPT_HASH = "cf7df31f7f544ce3649a7de16683c6df42f528ead9660716f931dc241cbf3399"
QUESTION = "What does the contract say about the fee?"
ANSWER = "The fee is 10 euros. It is paid yearly and it is refundable."
CONTEXT = ("The fee is 10 euros. The fee is paid every year. Fees are never refunded.",)


class FakeModel:
    def __init__(self, reply="", *, model="fake-judge", provider_host="judge.invalid"):
        self.reply = reply
        self.calls = []
        self.model = model
        self.provider_host = provider_host

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        self.calls.append({"prompt": prompt, "temperature": temperature, "max_tokens": max_tokens})
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


class ProviderFailure(RuntimeError):
    failure_kind = MeasurementFailureKind.PROVIDER_ERROR


def reply(*entries):
    return json.dumps(
        {claim_id: {"reason": f"Reason for {claim_id}.", "quote": quote, "verdict": verdict} for claim_id, verdict, quote in entries}
    )


GOOD_REPLY = reply(("c1", "SUPPORTED", "The fee is 10 euros."), ("c2", "CONTRADICTED", "Fees are never refunded."))


def target(output=ANSWER, question=QUESTION, contents=CONTEXT, source=True):
    context_source = ContextSource(source="retrieval", items=("doc-1",), contents=contents) if source else None
    return EvaluationTarget(
        run_id="run-1",
        context=EvaluationContext(input=question, output=output, context_source=context_source),
    )


def evaluate(model_reply=GOOD_REPLY, **target_fields):
    model = FakeModel(model_reply)
    measurement = ClaimSupportEvaluator(model).evaluate(target(**target_fields))
    return model, measurement


def test_the_metric_is_registered_once_with_non_score_semantics():
    assert "claim_support" in RESOLVABLE_METRIC_NAMES
    assert [kind for kind in EVALUATOR_TYPES if kind.metric_name == "claim_support"] == [ClaimSupportEvaluator]
    semantics = METRIC_SEMANTICS["claim_support"]
    assert semantics.is_score is False
    assert semantics.scale == "unbounded"
    assert not semantics.has_declared_bounds
    assert not is_score_metric("claim_support")
    assert "cannot carry a score threshold" in threshold_rejection_reason("claim_support")


def test_the_evaluator_pins_prompt_version_three():
    evaluator = ClaimSupportEvaluator(FakeModel())
    assert PINNED_PROMPT_VERSION == 3
    assert evaluator.prompt_version == 3
    manifest = evaluator.manifest
    assert manifest.prompt_template_hash == V3_PROMPT_HASH
    assert manifest.decoding["prompt_version"] == 3
    assert "judge=claim_support/3" in manifest.implementation_version
    with pytest.raises(TypeError):
        ClaimSupportEvaluator(FakeModel(), prompt_version=4)


def test_the_manifest_names_the_evaluator_judge_extractor_and_model():
    evaluator = ClaimSupportEvaluator(FakeModel(model="judge-a", provider_host="judge.example"))
    manifest = evaluator.manifest
    judge = engine.ClaimSupportJudge(FakeModel(model="judge-a", provider_host="judge.example")).manifest
    assert isinstance(manifest, EvaluatorManifest)
    assert manifest_for(evaluator) == manifest
    assert manifest.metric_name == "claim_support"
    assert manifest.engine_kind == "llm_judge"
    assert (manifest.model_id, manifest.provider_host) == ("judge-a", "judge.example")
    assert manifest.implementation_version == (
        f"{EVALUATOR_VERSION}|judge=claim_support/3|extractor=sentence-split/1|clauses=clause-markers/1"
    )
    assert manifest.output_schema_version == f"{RESULT_SCHEMA_VERSION}|verdicts=claim_support_verdicts/2"
    assert manifest.preprocessing == judge.preprocessing
    assert {key: value for key, value in manifest.decoding.items() if key != "prompt_version"} == dict(judge.decoding)
    assert manifest.manifest_hash != judge.manifest_hash


@pytest.mark.parametrize(
    ("module", "name", "value"),
    [
        (evaluator_module, "PINNED_PROMPT_VERSION", 4),
        (evaluator_module, "EXTRACTOR_VERSION", "sentence-split/2"),
        (evaluator_module, "CLAUSE_RULE_VERSION", "clause-markers/2"),
        (evaluator_module, "EVALUATOR_VERSION", "claim_support_evaluator/2"),
        (evaluator_module, "RESULT_SCHEMA_VERSION", "claim_support_result/2"),
        (engine, "MAX_REASON_CHARS", 700),
        (engine, "TRUNCATION_POLICY_VERSION", "claim-support-truncation/2"),
    ],
)
def test_every_identity_input_changes_the_manifest_hash(monkeypatch, module, name, value):
    before = ClaimSupportEvaluator(FakeModel()).manifest.manifest_hash
    monkeypatch.setattr(module, name, value)
    assert ClaimSupportEvaluator(FakeModel()).manifest.manifest_hash != before


def test_the_model_identity_changes_the_manifest_hash():
    base = ClaimSupportEvaluator(FakeModel()).manifest.manifest_hash
    assert ClaimSupportEvaluator(FakeModel(model="other")).manifest.manifest_hash != base
    assert ClaimSupportEvaluator(FakeModel(provider_host="other.invalid")).manifest.manifest_hash != base


def test_the_manifest_is_stable_for_the_same_configuration():
    assert ClaimSupportEvaluator(FakeModel()).manifest.manifest_hash == ClaimSupportEvaluator(FakeModel()).manifest.manifest_hash


def test_the_answer_is_split_then_judged_in_one_call():
    model, measurement = evaluate()
    assert len(model.calls) == 1
    prompt = model.calls[0]["prompt"]
    assert "The fee is 10 euros." in prompt and "It is paid yearly and it is refundable." in prompt
    assert QUESTION in prompt
    assert measurement.metric_name == "claim_support"
    assert measurement.status is EvaluationStatus.SUCCESS
    assert (measurement.value, measurement.score, measurement.passed) == (None, None, None)
    assert measurement.failure_kind is None


def test_the_success_payload_holds_ordered_claims_and_judgments():
    _, measurement = evaluate()
    payload = measurement.metadata[PAYLOAD_KEY]
    assert set(measurement.metadata) == {PAYLOAD_KEY}
    assert payload["result_schema_version"] == RESULT_SCHEMA_VERSION
    assert payload["prompt_version"] == 3
    assert payload["judge_implementation_version"] == "claim_support/3"
    assert payload["claim_source"] == CLAIM_SOURCE == "agent_answer_sentences"
    assert payload["extractor"] == claim_extraction.extract_claims(ANSWER).as_payload()
    assert payload["extractor"]["multi_clause_claims"] == 1
    assert payload["context_state"] == "PRESENT"
    assert payload["truncation"]["evidence_retained"] == "all"
    assert payload["max_tokens"] == engine.MAX_TOKENS_BASE + 2 * engine.MAX_TOKENS_PER_CLAIM
    assert payload["judgments"] == [
        {
            "claim_id": "c1",
            "verdict": "SUPPORTED",
            "reason": "Reason for c1.",
            "quote": "The fee is 10 euros.",
            "quote_found": True,
            "verdict_last": True,
        },
        {
            "claim_id": "c2",
            "verdict": "CONTRADICTED",
            "reason": "Reason for c2.",
            "quote": "Fees are never refunded.",
            "quote_found": True,
            "verdict_last": True,
        },
    ]
    assert "error" not in payload


def test_a_successful_reply_is_not_stored():
    _, measurement = evaluate()
    rendered = json.dumps(measurement.metadata)
    assert "raw_judge_reply" not in rendered and "raw_reply" not in rendered
    assert GOOD_REPLY not in rendered


def test_truncated_context_is_recorded_as_unknown():
    long_context = ("The fee is 10 euros. " + "x" * engine.MAX_CONTEXT_CHARS,)
    _, measurement = evaluate(
        reply(("c1", "SUPPORTED", "The fee is 10 euros."), ("c2", "NOT_SUPPORTED", "")), contents=long_context
    )
    assert measurement.status is EvaluationStatus.SUCCESS
    assert measurement.metadata[PAYLOAD_KEY]["context_state"] == "TRUNCATED_UNKNOWN"
    assert measurement.metadata[PAYLOAD_KEY]["truncation"]["evidence_retained"] == "unknown"


@pytest.mark.parametrize(
    ("fields", "kind"),
    [
        ({"output": None}, MeasurementFailureKind.MISSING_INPUT),
        ({"output": "   "}, MeasurementFailureKind.MISSING_INPUT),
        ({"question": None}, MeasurementFailureKind.MISSING_INPUT),
        ({"question": " "}, MeasurementFailureKind.MISSING_INPUT),
        ({"source": False}, MeasurementFailureKind.UNAVAILABLE_CONTEXT),
        ({"contents": ()}, MeasurementFailureKind.UNAVAILABLE_CONTEXT),
    ],
)
def test_missing_input_is_unavailable_without_a_model_call(fields, kind):
    model, measurement = evaluate(**fields)
    assert model.calls == []
    assert measurement.status is EvaluationStatus.UNAVAILABLE
    assert measurement.failure_kind is kind
    payload = measurement.metadata[PAYLOAD_KEY]
    assert "judgments" not in payload
    assert payload["prompt_version"] == 3
    if kind is MeasurementFailureKind.UNAVAILABLE_CONTEXT:
        assert payload["context_state"] == "ABSENT"
    else:
        assert "context_state" not in payload


def test_whitespace_only_context_is_an_error_with_absent_context():
    model, measurement = evaluate(contents=("   ", "\n"))
    assert model.calls == []
    assert measurement.status is EvaluationStatus.ERROR
    assert measurement.failure_kind is MeasurementFailureKind.UNAVAILABLE_CONTEXT
    payload = measurement.metadata[PAYLOAD_KEY]
    assert payload["context_state"] == "ABSENT"
    assert "judgments" not in payload


def test_an_extraction_refusal_is_an_error_without_a_model_call():
    answer = " ".join(f"Sentence {index}." for index in range(engine.MAX_CLAIMS + 1))
    model, measurement = evaluate(output=answer)
    assert model.calls == []
    assert measurement.status is EvaluationStatus.ERROR
    assert measurement.error_type == "ClaimExtractionError"
    assert measurement.failure_kind is MeasurementFailureKind.MISSING_INPUT
    payload = measurement.metadata[PAYLOAD_KEY]
    assert payload["error"] == {"stage": "extraction", "reason": "too_many_claims"}
    assert payload["extractor"] == {"version": "sentence-split/1", "clause_rule_version": "clause-markers/1"}
    assert "judgments" not in payload


def test_an_answer_without_claim_text_is_an_extraction_error():
    model, measurement = evaluate(output="...")
    assert model.calls == []
    assert measurement.status is EvaluationStatus.ERROR
    assert measurement.metadata[PAYLOAD_KEY]["error"]["reason"] == "no_claim_text"


@pytest.mark.parametrize(
    "bad_reply",
    [
        "not json at all",
        reply(("c1", "SUPPORTED", "The fee is 10 euros.")),
        reply(("c1", "SUPPORTED", "The fee is 10 euros."), ("c2", "MAYBE", "x")),
        "",
    ],
)
def test_an_unreadable_reply_is_an_error_with_no_verdicts(bad_reply):
    model, measurement = evaluate(bad_reply)
    assert len(model.calls) == 1
    assert measurement.status is EvaluationStatus.ERROR
    assert measurement.error_type == "ClaimSupportJudgeError"
    assert measurement.failure_kind is MeasurementFailureKind.INVALID_OUTPUT
    payload = measurement.metadata[PAYLOAD_KEY]
    assert "judgments" not in payload
    assert payload["error"]["stage"] == "judge"
    assert payload["extractor"]["claim_count"] == 2
    if bad_reply:
        assert len(payload["raw_judge_reply"]) <= engine.RAW_REPLY_MAX_CHARS
        assert payload["raw_judge_reply_chars"] == len(bad_reply)


def test_a_long_unreadable_reply_is_capped():
    _, measurement = evaluate("x" * 5000)
    payload = measurement.metadata[PAYLOAD_KEY]
    assert len(payload["raw_judge_reply"]) == engine.RAW_REPLY_MAX_CHARS
    assert payload["raw_judge_reply_chars"] == 5000


def test_a_provider_failure_is_an_error_with_its_failure_kind():
    model, measurement = evaluate(ProviderFailure("the provider is down"))
    assert len(model.calls) == 1
    assert measurement.status is EvaluationStatus.ERROR
    assert measurement.error_type == "ProviderFailure"
    assert measurement.failure_kind is MeasurementFailureKind.PROVIDER_ERROR
    assert "judgments" not in measurement.metadata[PAYLOAD_KEY]


def test_the_evaluator_imports_no_case_policy_release_or_validation_code():
    modules = set()
    for node in ast.walk(ast.parse(EVALUATOR_PATH.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(("." * node.level) + (node.module or ""))
    assert modules <= {
        "__future__",
        "..claim_extraction",
        "..domain",
        "..engines.claim_support_judge",
        "..evaluator",
        "..failures",
        "..manifest",
    }
