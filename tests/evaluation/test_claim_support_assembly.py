"""claim_support in production assembly, run identity and result mapping, with fake models only."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.domain import (
    ContextSource,
    EvaluationContext,
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from ai_eval_platform.evaluation.engines.groundedness_judge import GroundednessJudge
from ai_eval_platform.evaluation.errors import EvaluationConfigurationError
from ai_eval_platform.evaluation.evaluators import claim_support as evaluator_module
from ai_eval_platform.evaluation.evaluators.claim_support import PAYLOAD_KEY, ClaimSupportEvaluator
from ai_eval_platform.evaluation.evaluators.groundedness import GroundednessEvaluator
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    EvaluationPlanExecutor,
    default_evaluators,
    evaluators_from_environment,
    production_evaluators,
)
from ai_eval_platform.evaluation.result_mapper import measurement_to_result
from ai_eval_platform.storage.models import EvaluationResult, EvaluationRun, Run

from tests.evaluation.test_plan_executor import (  # noqa: F401  (pytest fixtures)
    RecordingInvoker,
    StubEvaluator,
    declared_metrics,
    plan,
    seeded,
)
from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
)

CONTEXT_TEXT = "The sum of 2 and 2 is 4. The sum of 3 and 3 is 6."


class FakeJudgeModel:
    model = "fake-judge"
    provider_host = "judge.invalid"

    def __init__(self):
        self.prompts = []

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        self.prompts.append(prompt)
        if prompt.startswith("You check each CLAIM"):
            return json.dumps({"c1": {"reason": "The context states the sum.", "quote": "is 4", "verdict": "SUPPORTED"}})
        return "1.0"


class ContextInvoker(RecordingInvoker):
    def invoke(self, **keywords):
        answer = super().invoke(**keywords)
        return AgentAnswer(
            content=answer.content,
            latency_ms=answer.latency_ms,
            model_name=answer.model_name,
            model_version=answer.model_version,
            model_provider=answer.model_provider,
            input_tokens=answer.input_tokens,
            output_tokens=answer.output_tokens,
            tool_calls=answer.tool_calls,
            context_resources=("doc-1",),
            context_contents=(CONTEXT_TEXT,),
        )


def claim_plan(base):
    first, *rest = base.requirements
    widened = first.model_copy(update={"required_metrics": (*first.required_metrics, "claim_support")})
    return base.model_copy(update={"requirements": (widened, *rest)})


def evaluators_for(target_plan, *, model=None, include_claim_support=True):
    configured = list(production_evaluators(chat_model=model)) if model is not None else list(default_evaluators())
    if not include_claim_support:
        configured = [evaluator for evaluator in configured if evaluator.metric_name != "claim_support"]
    names = {evaluator.metric_name for evaluator in configured}
    stubs = [StubEvaluator(metric) for metric in sorted(declared_metrics(target_plan) - names - {"claim_support"})]
    return tuple(configured + stubs)


def test_claim_support_is_assembled_only_when_a_judge_model_is_configured():
    without = production_evaluators()
    assert all(evaluator.metric_name != "claim_support" for evaluator in without)
    with_model = production_evaluators(chat_model=FakeJudgeModel())
    claim_support = [evaluator for evaluator in with_model if evaluator.metric_name == "claim_support"]
    assert len(claim_support) == 1
    assert isinstance(claim_support[0], ClaimSupportEvaluator)
    assert claim_support[0].prompt_version == 3
    assert [evaluator.metric_name for evaluator in with_model].count("groundedness") == 1


def test_an_unconfigured_environment_has_no_claim_support():
    assert all(evaluator.metric_name != "claim_support" for evaluator in evaluators_from_environment({}))


def test_groundedness_assembly_is_unchanged():
    model = FakeJudgeModel()
    assembled = [evaluator for evaluator in production_evaluators(chat_model=model) if evaluator.metric_name == "groundedness"]
    assert assembled[0].manifest == GroundednessEvaluator(GroundednessJudge(model)).manifest


def test_a_plan_requiring_claim_support_without_a_model_is_refused(session_factory, plan):  # noqa: F811
    target_plan = claim_plan(plan)
    executor = EvaluationPlanExecutor(invoker=ContextInvoker(), evaluators=evaluators_for(target_plan))

    with pytest.raises(EvaluationConfigurationError) as excinfo:
        executor.execute(plan=target_plan, execution_id="exec-1", session_factory=session_factory)

    assert "claim_support" in str(excinfo.value)
    assert "judge engine" in str(excinfo.value)
    with session_factory() as session:
        assert list(session.scalars(select(EvaluationRun))) == []
        assert list(session.scalars(select(Run))) == []


def test_a_fake_judge_gives_one_result_per_case_with_no_score_and_no_pass(session_factory, plan):  # noqa: F811
    target_plan = claim_plan(plan)
    model = FakeJudgeModel()
    evaluators = evaluators_for(target_plan, model=model)
    expected_hash = next(e for e in evaluators if e.metric_name == "claim_support").manifest.manifest_hash

    EvaluationPlanExecutor(invoker=ContextInvoker(), evaluators=evaluators).execute(
        plan=target_plan, execution_id="exec-1", session_factory=session_factory
    )

    with session_factory() as session:
        rows = [row for row in session.scalars(select(EvaluationResult)) if row.metric_name == "claim_support"]
        runs = list(session.scalars(select(EvaluationRun)))
        keys = {(row.evaluation_run_id, row.case_id) for row in rows}

    assert len(rows) == 4
    assert len(keys) == 4
    for row in rows:
        assert row.passed is None
        assert row.score is None
        assert row.metrics["status"] == "success"
        assert row.metrics["value"] is None
        assert "failure_kind" not in row.metrics
        assert row.evaluator_manifest_hash == expected_hash
        payload = row.metrics[PAYLOAD_KEY]
        assert payload["prompt_version"] == 3
        assert payload["context_state"] == "PRESENT"
        assert payload["extractor"]["claims"] == [{"claim_id": "c1", "text": row.predicted_answer, "multi_clause": False}]
        assert payload["extractor"]["multi_clause_claims"] == 0
        assert payload["judgments"] == [
            {
                "claim_id": "c1",
                "verdict": "SUPPORTED",
                "reason": "The context states the sum.",
                "quote": "is 4",
                "quote_found": True,
                "verdict_last": True,
            }
        ]
    for run in runs:
        assert run.metrics["evaluator_set"]["claim_support"] == expected_hash
    assert sum(1 for prompt in model.prompts if prompt.startswith("You check each CLAIM")) == 4


def test_a_plan_without_claim_support_keeps_its_evaluator_set_hash(session_factory, plan):  # noqa: F811
    model = FakeJudgeModel()
    EvaluationPlanExecutor(invoker=ContextInvoker(), evaluators=evaluators_for(plan, model=model)).execute(
        plan=plan, execution_id="exec-a", session_factory=session_factory
    )
    EvaluationPlanExecutor(
        invoker=ContextInvoker(), evaluators=evaluators_for(plan, model=model, include_claim_support=False)
    ).execute(plan=plan, execution_id="exec-b", session_factory=session_factory)

    with session_factory() as session:
        runs = list(session.scalars(select(EvaluationRun)))
        metrics = {row.metric_name for row in session.scalars(select(EvaluationResult))}

    assert len(runs) == 4
    assert len({run.evaluator_set_hash for run in runs}) == 1
    assert all("claim_support" not in run.metrics["evaluator_set"] for run in runs)
    assert "claim_support" not in metrics
    assert not any(prompt.startswith("You check each CLAIM") for prompt in model.prompts)


def test_a_changed_extractor_version_changes_the_evaluator_set_and_prevents_reuse(
    session_factory, plan, monkeypatch  # noqa: F811
):
    target_plan = claim_plan(plan)
    invoker = ContextInvoker()
    first = EvaluationPlanExecutor(invoker=invoker, evaluators=evaluators_for(target_plan, model=FakeJudgeModel())).execute(
        plan=target_plan, execution_id="exec-1", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)

    monkeypatch.setattr(evaluator_module, "EXTRACTOR_VERSION", "sentence-split/2")
    second = EvaluationPlanExecutor(invoker=invoker, evaluators=evaluators_for(target_plan, model=FakeJudgeModel())).resume(
        plan=target_plan, execution_id="exec-1", session_factory=session_factory, evaluation_run_ids=first
    )

    assert set(second).isdisjoint(first)
    assert len(invoker.calls) == calls_after_first * 2
    with session_factory() as session:
        hashes = {run.evaluator_set_hash for run in session.scalars(select(EvaluationRun))}
    assert len(hashes) == 2


def test_the_same_configuration_is_reused_on_resume(session_factory, plan):  # noqa: F811
    target_plan = claim_plan(plan)
    invoker = ContextInvoker()
    first = EvaluationPlanExecutor(invoker=invoker, evaluators=evaluators_for(target_plan, model=FakeJudgeModel())).execute(
        plan=target_plan, execution_id="exec-1", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)
    second = EvaluationPlanExecutor(invoker=invoker, evaluators=evaluators_for(target_plan, model=FakeJudgeModel())).resume(
        plan=target_plan, execution_id="exec-1", session_factory=session_factory, evaluation_run_ids=first
    )
    assert second == first
    assert len(invoker.calls) == calls_after_first


def _target():
    return EvaluationTarget(
        run_id="run-1",
        context=EvaluationContext(
            input="What is 2 + 2?",
            output="4",
            context_source=ContextSource(source="retrieval", items=("doc-1",), contents=(CONTEXT_TEXT,)),
        ),
    )


def test_the_result_mapper_keeps_the_payload_namespaced():
    measurement = ClaimSupportEvaluator(FakeJudgeModel()).evaluate(_target())
    row = measurement_to_result(measurement, _target(), evaluation_run_id="er-1", case_id="case-1", evaluator_manifest_hash="h")
    assert row.metric_name == "claim_support"
    assert (row.passed, row.score) == (None, None)
    assert set(row.metrics) == {PAYLOAD_KEY, "status", "value"}
    assert row.metrics["status"] == "success" and row.metrics["value"] is None
    assert row.metrics[PAYLOAD_KEY] == measurement.metadata[PAYLOAD_KEY]
    json.dumps(row.metrics, allow_nan=False)


def test_the_result_mapper_records_an_error_without_verdicts():
    measurement = EvaluationMeasurement(
        metric_name="claim_support",
        status=EvaluationStatus.ERROR,
        error_type="ClaimSupportJudgeError",
        metadata={PAYLOAD_KEY: {"error": {"stage": "judge", "error_type": "ClaimSupportJudgeError"}}},
        failure_kind=MeasurementFailureKind.INVALID_OUTPUT,
    )
    row = measurement_to_result(measurement, _target())
    assert row.metrics["status"] == "error"
    assert row.metrics["failure_kind"] == "invalid_output"
    assert row.failure_category == "ClaimSupportJudgeError"
    assert "judgments" not in row.metrics[PAYLOAD_KEY]
