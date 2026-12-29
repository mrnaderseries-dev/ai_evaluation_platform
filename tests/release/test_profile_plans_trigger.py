"""A tool agent under its own type is planned from its stored profile and reaches a decision."""

from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.plan_executor import AgentToolCall
from ai_eval_platform.evaluation.refusals import RefusalCode, refusal_code_of
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService, TriggerNotReady
from ai_eval_platform.orchestration.change_trigger import ACTION_EVALUATED, ACTION_REFUSED, ChangeTrigger
from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedEvaluationPlan,
    PolicyDecision,
)

from tests.release.semantics4_support import Invoker, evaluators
from tests.release.test_evaluation_refusal_gaps import _gaps

RULES = PolicyRules(policy_version="5.0.0-profile-test", run_evidence="enforced")
ALL_NO = dict.fromkeys(("retrieval", "planning", "memory", "multi_turn", "multi_agent"), "NO")


class ToolInvoker(Invoker):
    def invoke(self, **options):
        answer = super().invoke(**options)
        call = AgentToolCall(name="cancel_order", arguments={"order_id": "O-1"}, result="done", latency_ms=1, success=True)
        return dataclasses.replace(answer, tool_calls=(call,), context_resources=(), context_contents=(), citations=())


def prepared(factory, *, agent_type="tool_agent", profile=True, **capabilities):
    with factory() as session:
        session.add(Agent(agent_id="shop", name="Shop", metadata_json={"agent_type": agent_type}))
        for number in ("1", "2"):
            session.add(AgentVersion(
                agent_version_id=f"shop-{number}", agent_id="shop", version=f"{number}.0",
                prompt_version=f"p{number}", code_hash="code", config={"tools": {"names": ["cancel_order"]}},
                parent_version_id="shop-1" if number == "2" else None,
            ))
        session.add(Dataset(dataset_id="ds", name="Shop"))
        session.add(DatasetVersion(
            dataset_version_id="ds-1", dataset_id="ds", version="1", case_count=5, metadata_json={
                "requirement_types_covered": ["answer_correctness", "tool_execution_correctness"],
                "metrics_covered": ["exact_match", "expected_actions"], "capabilities_covered": ["tool_use"],
                "quality_status": "validated", "is_active": True,
            },
        ))
        for index in range(1, 6):
            session.add(EvaluationCase(
                case_id=f"case-{index}", dataset_version_id="ds-1", external_case_id=f"q{index}",
                question=f"What is {index} + {index}?", expected_answer=str(2 * index),
                metadata_json={"evaluation_criteria": {"expected_actions": EXPECTED}},
            ))
        session.flush()
        finalize_dataset_version(session, "ds-1")
        if profile:
            for number in ("1", "2"):
                AgentProfileRepository(session).create(f"shop-{number}", AgentProfile(
                    profile_version="1", visibility_level="V2", write_handling="STAND_IN",
                    tools=[{"name": "cancel_order", "effect": "WRITE"}],
                    capabilities={**ALL_NO, "tools": "YES", **capabilities},
                ))


EXPECTED = {"write_tools": ["cancel_order"], "actions": [{"tool": "cancel_order", "arguments": {"order_id": "O-1"}}]}


def trigger(factory):
    return ApiTriggerService(session_factory=factory, invoker=ToolInvoker(), evaluators=evaluators(), rules=RULES)


def decided(factory):
    service = trigger(factory)
    start = service.begin(service.plan_for("shop-2"))
    result = service.execute(start.execution_id)
    with factory() as session:
        return session.scalar(select(PolicyDecision)), result, start


def test_a_type_without_a_strategy_reaches_a_decision_through_its_profile(session_factory):
    prepared(session_factory, retrieval="UNKNOWN", memory="YES")
    decision, _result, start = decided(session_factory)
    assert (decision.outcome, decision.rule_id) == ("allowed", "all_requirements_satisfied")
    lines = decision.details["limitations"]
    assert any("expected_actions" in line and "reported about itself" in line for line in lines)
    assert any("retrieval" in line and "UNKNOWN" in line for line in lines)
    assert any("memory" in line and "no evaluator" in line for line in lines)
    rows = _gaps(session_factory, "NOT_OBSERVABLE")
    assert {(row.code, row.stage, row.source_key, row.agent_version_id, row.profile_version) for row in rows} == {
        (code, "trigger", start.plan_id, "shop-2", "1")
        for code in ("CAPABILITY_UNKNOWN.retrieval", "CAPABILITY_NOT_MEASURED.memory")
    }


def test_a_second_trigger_records_no_second_gap(session_factory):
    prepared(session_factory, retrieval="UNKNOWN")
    service = trigger(session_factory)
    for _ in range(2):
        service.begin(service.plan_for("shop-2"))
    assert len(_gaps(session_factory, "NOT_OBSERVABLE")) == 1


def test_without_strategy_and_profile_the_trigger_refuses_with_a_clear_message(session_factory):
    prepared(session_factory, profile=False)
    with pytest.raises(TriggerNotReady) as raised:
        trigger(session_factory).plan_for("shop-2")
    assert refusal_code_of(raised.value) is RefusalCode.PROFILE_MISSING
    assert "tool_agent" in str(raised.value) and "profile" in str(raised.value)
    (gap,) = _gaps(session_factory)
    assert (gap.code, gap.stage) == ("PROFILE_MISSING", "trigger")
    with session_factory() as session:
        assert session.scalar(select(PersistedEvaluationPlan)) is None


def test_an_agentic_rag_agent_keeps_its_strategy_and_gets_no_capability_gap(session_factory):
    prepared(session_factory, agent_type="agentic_rag", retrieval="UNKNOWN")
    service = trigger(session_factory)
    plan = service.plan_for("shop-2")
    assert plan.strategy_name == "agentic_rag"
    assert not {"capability_gaps", "agent_profile"} & set(plan.metadata)
    service._plans.persist_plan(plan)
    assert _gaps(session_factory, "NOT_OBSERVABLE") == []


def polled(factory):
    from tests.release.conftest import build_dataset

    dataset = build_dataset(
        dataset_version_id="ds-1", dataset_id="ds", capabilities_covered=frozenset({"tool_use"}),
        requirement_types_covered=frozenset({"answer_correctness", "tool_execution_correctness"}),
        metrics_covered=frozenset({"exact_match", "expected_actions"}),
    )
    executor = EvaluationPlanExecutor(invoker=ToolInvoker(), evaluators=evaluators())
    (outcome,) = ChangeTrigger(factory, executor, datasets=(dataset,), rules=RULES).poll_once().outcomes
    return outcome


def test_the_change_trigger_plans_from_the_profile_too(session_factory):
    prepared(session_factory, retrieval="UNKNOWN")
    outcome = polled(session_factory)
    assert (outcome.action, outcome.decision_outcome) == (ACTION_EVALUATED, "allowed"), outcome.reason
    assert [row.code for row in _gaps(session_factory, "NOT_OBSERVABLE")] == ["CAPABILITY_UNKNOWN.retrieval"]


def test_the_change_trigger_refuses_without_strategy_and_profile(session_factory):
    prepared(session_factory, profile=False)
    outcome = polled(session_factory)
    assert outcome.action == ACTION_REFUSED
    assert "tool_agent" in outcome.reason and "profile" in outcome.reason
