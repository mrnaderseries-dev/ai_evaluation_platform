"""Only the metrics of the plan enter the evaluator set hash, the results and the decision."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

import pytest
from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.evaluation.metric_semantics import semantics_for
from ai_eval_platform.evaluation.metrics import RESOLVABLE_METRIC_NAMES
from ai_eval_platform.evaluation.plan_executor import (
    AgentToolCall,
    EvaluationPlanExecutor,
    evaluators_from_environment,
)
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.release.matrix import CompletionBarrierError
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
)

from tests.release.conftest import build_plan
from tests.release.semantics4_support import NOW, Invoker, classification, evaluators, release, seed
from tests.release.test_gaps_never_change_a_release import SEMANTICS, _measured, second_factory

NEW = ("answer_text", "expected_actions")
SET_HASH = "0138ceb295f015bb88987702befa30808ed9fd1441ee8e07c0eb7bd1dfa0b161"
METRICS_HASH = "e0fb17357058bbecaa798618804d2c261dd72f6f06ea803d650589bf0c39a9b5"
RECORDED = {
    "2.0.0": (SET_HASH, METRICS_HASH, "ae07d05d92f7004328dde43fd7448bf5cc7cc45fd55561773a0e8888a747577d"),
    "3.0.0": (SET_HASH, METRICS_HASH, "c80933e051b70208dd2bc9a841c7689a11e69cfe104a675c5c4b915a7a970dcd"),
    "4.0.0": (SET_HASH, METRICS_HASH, "a5fd9f498e0e7b655992b272a812d5f7783fccf91f3c200adb434a2448ea213d"),
}
NOT_REQUESTING = [pytest.param(*item.values[:2], RECORDED[item.id], id=item.id) for item in SEMANTICS]


def requested(plan):
    return {metric for item in plan.requirements for metric in item.required_metrics}


def result(session_factory, rules, plan, configured):
    seed(session_factory, n=30)
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=Invoker(wrong={("v2", 3)}), evaluators=configured),
        rules=rules, clock=lambda: NOW,
    )
    _bundle, decision = release(service, plan, "requested-metrics")
    with session_factory() as session:
        (stored,) = set(session.scalars(select(EvaluationRun.evaluator_set_hash)))
    return (
        stored,
        content_hash(_measured(session_factory)),
        content_hash([decision.outcome, decision.rule_id, list(decision.reasons), decision.decision_semantics_version]),
    )


@pytest.mark.parametrize(("rules", "plan", "recorded"), NOT_REQUESTING)
def test_a_plan_that_does_not_request_them_keeps_hash_metrics_and_decision(session_factory, rules, plan, recorded):
    built = plan()
    assert not requested(built) & set(NEW)
    assert result(session_factory, rules(), built, evaluators()) == recorded


@pytest.mark.parametrize(("rules", "plan", "recorded"), NOT_REQUESTING)
def test_a_configured_evaluator_that_the_plan_does_not_request_leaves_no_trace(session_factory, rules, plan, recorded):
    built = plan()
    needed = tuple(item for item in evaluators() if item.metric_name in requested(built))
    assert len(needed) < len(evaluators())
    assert result(session_factory, rules(), built, needed) == recorded


CANCEL = {"write_tools": ["cancel"], "actions": [{"tool": "cancel", "arguments": {"n": 1}}]}
DECLARED = {"expected_actions": CANCEL, "answer_text": {"must_mention": ["done"]}}
SIX = 6
GATED_CASES = 100


class Cancelling(Invoker):
    def __init__(self, extra_write=None):
        super().__init__()
        self.extra_write = extra_write

    def invoke(self, **kwargs):
        index = int(kwargs["question"].split()[2])
        repeat = 2 if (kwargs["agent_version_id"], index) == self.extra_write else 1
        call = AgentToolCall(name="cancel", arguments={"n": 1}, result="ok", latency_ms=1, success=True)
        return replace(super().invoke(**kwargs), content=f"{2 * index} done", tool_calls=(call,) * repeat)


def released(session_factory, rules, plan, invoker, *, undeclared=(), cases=SIX):
    with session_factory() as session:
        session.add(Agent(agent_id="agent-1", name="Agent One"))
        for version in ("v1", "v2"):
            session.add(AgentVersion(agent_version_id=version, agent_id="agent-1", version=version))
        session.add(Dataset(dataset_id="ds", name="Golden Set"))
        session.add(DatasetVersion(dataset_version_id="ds-1", dataset_id="ds", version="1", case_count=cases))
        for index in range(1, cases + 1):
            session.add(EvaluationCase(
                case_id=f"case-{index}", dataset_version_id="ds-1", external_case_id=f"q{index}",
                question=f"What is {index} + {index}?", expected_answer=f"{2 * index} done",
                metadata_json={
                    "case_classification": classification(),
                    **({} if index in undeclared else {"evaluation_criteria": DECLARED}),
                },
            ))
        session.flush()
        finalize_dataset_version(session, "ds-1")
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=invoker, evaluators=evaluators()),
        rules=rules, clock=lambda: NOW,
    )
    first, *rest = plan.requirements
    first = first.model_copy(update={"required_metrics": (*first.required_metrics, *NEW)})
    _bundle, decision = release(service, plan.model_copy(update={"requirements": (first, *rest)}), "requesting")
    with session_factory() as session:
        rows = Counter(
            (row.metric_name, row.metrics["status"], row.score)
            for row in session.scalars(select(EvaluationResult).where(EvaluationResult.metric_name.in_(NEW)))
        )
        (stored,) = set(session.scalars(select(EvaluationRun.evaluator_set_hash)))
    return decision, dict(rows), stored


def test_a_deployment_without_any_engine_can_produce_both():
    assert set(NEW) <= RESOLVABLE_METRIC_NAMES
    executor = EvaluationPlanExecutor.from_environment(Invoker(), evaluators=evaluators_from_environment({}))
    assert set(NEW) <= executor.capabilities.available


@pytest.mark.parametrize("name", NEW)
def test_both_are_binary_scores(name):
    semantics = semantics_for(name)
    assert (semantics.scale, semantics.is_score, semantics.direction) == ("binary", True, "higher_is_better")
    assert semantics.bounds_text == "[0, 1]"


def test_a_requesting_plan_measures_both_and_can_be_allowed(session_factory):
    decision, rows, stored = released(session_factory, PolicyRules(), build_plan(), Cancelling())
    assert rows == {(name, "success", 1.0): 2 * SIX for name in NEW}
    assert (decision.outcome, decision.rule_id) == ("allowed", "all_requirements_satisfied")
    assert stored != SET_HASH


def test_a_repeated_write_of_the_new_version_is_not_allowed(session_factory):
    decision, rows, _stored = released(session_factory, PolicyRules(), build_plan(), Cancelling(("v2", 1)))
    assert rows[("expected_actions", "success", 0.0)] == 1
    assert decision.outcome != "allowed"


def naming_both(rules):
    gate = rules.statistical_gate
    if gate is None:
        return rules
    named = gate.model_copy(update={"statistically_ungated_metrics": gate.statistically_ungated_metrics | set(NEW)})
    return rules.model_copy(update={"statistical_gate": named})


@pytest.mark.parametrize(("rules", "plan"), [pytest.param(*item.values[:2], id=item.id) for item in SEMANTICS])
@pytest.mark.parametrize("undeclared", [(), (3,)], ids=["all declared", "one undeclared"])
def test_one_case_without_a_declaration_turns_allowed_into_inconclusive(session_factory, rules, plan, undeclared):
    ruleset = naming_both(rules())
    cases = SIX if ruleset.statistical_gate is None else GATED_CASES
    decision, rows, _stored = released(
        session_factory, ruleset, plan(), Cancelling(), undeclared=undeclared, cases=cases
    )
    for name in NEW:
        assert rows.get((name, "unavailable", None), 0) == 2 * len(undeclared)
        assert rows[(name, "success", 1.0)] == 2 * (cases - len(undeclared))
    if not undeclared:
        assert (decision.outcome, decision.rule_id) == ("allowed", "all_requirements_satisfied")
        return
    assert (decision.outcome, decision.rule_id) == ("inconclusive", "measurement_success_ratio_insufficient")
    assert all(f"'{name}' has {cases - 1} successful" in " ".join(decision.reasons) for name in NEW)


@pytest.mark.parametrize(("rules", "plan"), [pytest.param(*i.values[:2], id=i.id) for i in SEMANTICS[1:]])
def test_a_gated_ruleset_that_does_not_name_them_blocks(session_factory, rules, plan):
    decision, _rows, _stored = released(session_factory, rules(), plan(), Cancelling())
    assert (decision.outcome, decision.rule_id) == ("blocked", "statistical_gate_configuration_invalid")
    assert all(name in " ".join(decision.reasons) for name in NEW)


def test_a_metric_that_no_case_declares_never_reaches_a_decision(session_factory):
    with pytest.raises(CompletionBarrierError, match="answer_text"):
        released(session_factory, PolicyRules(), build_plan(), Cancelling(), undeclared=set(range(1, SIX + 1)))
