"""An agent type without a strategy is planned from its stored profile; one with a strategy is planned as before."""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.planning.domain import AgentDescriptor
from ai_eval_platform.planning.planner import EvaluationPlanner, PlanRequest
from ai_eval_platform.planning.strategies import AgenticRAGStrategy, StrategyRegistry, UnsupportedAgentTypeError
from ai_eval_platform.schemas.agent_profile import AgentProfile, StoredAgentProfile
from ai_eval_platform.storage.agent_profiles import profile_content_hash

from tests.planning.test_requested_metrics import RECORDED
from tests.release.conftest import build_changes, build_dataset

NAMES = ("tools", "retrieval", "planning", "memory", "multi_turn", "multi_agent")
ALL_NO = dict.fromkeys(NAMES, "NO")
READ = {"name": "find_order", "effect": "READ"}
WRITE = {"name": "cancel_order", "effect": "WRITE"}
TYPES = {
    "answer_correctness", "groundedness", "retrieval_recall", "tool_execution_correctness", "tool_selection",
    "answer_text", "expected_actions",
}
METRICS = {"exact_match", "groundedness", "citation", "retrieval", "expected_actions", "tool_usage", "answer_text"}


def stored(*tools, version="1", **capabilities):
    profile = AgentProfile(
        profile_version=version, visibility_level="V2", tools=list(tools),
        capabilities={**ALL_NO, **capabilities},
    )
    return StoredAgentProfile(profile=profile, content_hash=profile_content_hash(profile))


def planned(profile, *, agent_type="tool_agent", requested=None, capabilities=(), **dataset):
    fields = {
        "requirement_types_covered": frozenset(TYPES), "metrics_covered": frozenset(METRICS),
        "capabilities_covered": frozenset({"retrieval", "grounding", "tool_use"}), **dataset,
    }
    return EvaluationPlanner(StrategyRegistry([AgenticRAGStrategy()])).plan(PlanRequest(
        agent=AgentDescriptor(
            agent_id="agent-1", agent_type=agent_type, requested_metrics=requested, capabilities=frozenset(capabilities)
        ),
        changes=build_changes(), datasets=[build_dataset(**fields)], policy_version="recorded", profile=profile,
    ))


def required(plan):
    return {item.requirement_type: set(item.required_metrics) for item in plan.requirements}


def gaps(plan):
    return {item["code"] for item in plan.metadata["capability_gaps"]}


ANSWER = {"answer_correctness": {"exact_match"}}
ACTIONS = {"tool_execution_correctness": {"expected_actions"}}
SELECTION = {"tool_selection": {"tool_usage"}}
RETRIEVAL = {"retrieval_recall": {"retrieval"}, "groundedness": {"groundedness", "citation"}}


@pytest.mark.parametrize(("profile", "expected"), [
    pytest.param(stored(), ANSWER, id="nothing"),
    pytest.param(stored(WRITE, READ, tools="YES"), {**ANSWER, **ACTIONS}, id="write"),
    pytest.param(stored(READ, tools="YES"), {**ANSWER, **SELECTION}, id="read"),
    pytest.param(stored(tools="YES"), {**ANSWER, **ACTIONS}, id="tools-without-names"),
    pytest.param(stored(WRITE), {**ANSWER, **ACTIONS}, id="named-tools-beat-no"),
    pytest.param(stored(WRITE, tools="UNKNOWN"), {**ANSWER, **ACTIONS}, id="named-tools-beat-unknown"),
    pytest.param(stored(retrieval="YES"), {**ANSWER, **RETRIEVAL}, id="retrieval"),
    pytest.param(stored(WRITE, tools="YES", retrieval="YES"), {**ANSWER, **ACTIONS, **RETRIEVAL}, id="both"),
])
def test_the_profile_selects_the_requirements(profile, expected):
    plan = planned(profile)
    assert required(plan) == expected
    assert (plan.status, plan.strategy_name, plan.agent_type) == ("ready", "capability_profile", "tool_agent")
    assert gaps(plan) == set()


@pytest.mark.parametrize("name", NAMES)
def test_an_unknown_capability_is_a_visible_gap_and_not_a_no(name):
    plan = planned(stored(**{name: "UNKNOWN"}))
    assert plan.status == "ready"
    assert gaps(plan) == {f"CAPABILITY_UNKNOWN.{name}"}
    assert any(name in line and "UNKNOWN" in line for line in plan.limitations)
    assert planned(stored()).metadata["capability_gaps"] == []


@pytest.mark.parametrize("name", ["planning", "memory", "multi_turn", "multi_agent"])
def test_a_capability_that_nothing_measures_is_a_visible_gap(name):
    plan = planned(stored(**{name: "YES"}))
    assert gaps(plan) == {f"CAPABILITY_NOT_MEASURED.{name}"}
    assert any(name in line and "no evaluator" in line for line in plan.limitations)


def test_a_profile_that_says_nothing_has_six_gaps():
    profile = AgentProfile(profile_version="1", visibility_level="V0")
    plan = planned(StoredAgentProfile(profile=profile, content_hash=profile_content_hash(profile)))
    assert gaps(plan) == {f"CAPABILITY_UNKNOWN.{name}" for name in NAMES}


def test_listed_metrics_replace_exact_match_but_never_a_capability_check():
    plan = planned(stored(WRITE, tools="YES"), requested=("answer_text",))
    assert required(plan) == {"answer_text": {"answer_text"}, **ACTIONS}


def test_a_dataset_that_does_not_cover_a_capability_check_blocks():
    plan = planned(stored(WRITE, tools="YES"), requirement_types_covered=frozenset({"answer_correctness"}))
    assert plan.status == "blocked"
    assert [gap.requirement_type for gap in plan.coverage_gaps] == ["tool_execution_correctness"]


def test_the_profile_is_part_of_the_plan_identity():
    first = planned(stored(WRITE, tools="YES"))
    again = planned(stored(WRITE, tools="YES"))
    other = planned(stored(WRITE, tools="YES", version="2"))
    assert first == again
    assert first.plan_id != other.plan_id
    assert first.metadata["agent_profile"]["profile_version"] == "1"


def test_without_a_strategy_and_without_a_profile_there_is_no_plan():
    with pytest.raises(UnsupportedAgentTypeError):
        planned(None)


@pytest.mark.parametrize("capabilities", RECORDED)
def test_a_profile_does_not_change_a_plan_of_a_type_with_a_strategy(capabilities):
    dataset = build_dataset()
    plan = planned(
        stored(WRITE, tools="YES", retrieval="UNKNOWN"), agent_type="agentic_rag", capabilities=capabilities,
        requirement_types_covered=dataset.requirement_types_covered, metrics_covered=dataset.metrics_covered,
        capabilities_covered=dataset.capabilities_covered,
    )
    assert content_hash(plan.model_dump(mode="json")) == RECORDED[capabilities]
