"""An agent version lists its metrics by name; a plan without the list is the recorded one."""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.planning.domain import AgentDescriptor
from ai_eval_platform.planning.planner import EvaluationPlanner, PlanRequest
from ai_eval_platform.planning.strategies import AgenticRAGStrategy, StrategyRegistry

from tests.release.conftest import build_changes, build_dataset

NEW = ("answer_text", "expected_actions")
TYPES = frozenset({"answer_correctness", "groundedness", "ranking_quality", "retrieval_latency", "retrieval_recall"})
METRICS = frozenset({"exact_match", "groundedness", "citation", "retrieval", "latency"})
RECORDED = {
    (): "f80c8190cfd914574da4508118c366f87bb66322c5a49f191e94083709d57e6e",
    ("grounding", "retrieval"): "6c8a755d7617a948317ebb70dd83563b94a39ef3231d1839e1e3ac2947910aa8",
    ("generation", "memory", "planning", "tool_use"): "f80c8190cfd914574da4508118c366f87bb66322c5a49f191e94083709d57e6e",
}


def planned(*capabilities, requested=None, **dataset):
    listed = {} if requested is None else {"requested_metrics": tuple(requested)}
    return EvaluationPlanner(StrategyRegistry([AgenticRAGStrategy()])).plan(PlanRequest(
        agent=AgentDescriptor(agent_id="agent-1", agent_type="agentic_rag", capabilities=frozenset(capabilities),
                              **listed),
        changes=build_changes(), datasets=[build_dataset(**dataset)], policy_version="recorded",
    ))


def requests(plan):
    return {item.requirement_type: item.required_metrics for item in plan.requirements if item.requirement_type in NEW}


@pytest.mark.parametrize("capabilities", RECORDED)
def test_a_plan_without_the_request_is_the_recorded_one(capabilities):
    plan = planned(*capabilities)
    assert requests(plan) == {}
    assert content_hash(plan.model_dump(mode="json")) == RECORDED[capabilities]


def covering(*names):
    return {"requirement_types_covered": TYPES | set(names), "metrics_covered": METRICS | set(names)}


def required(plan):
    return {metric for item in plan.requirements for metric in item.required_metrics}


@pytest.mark.parametrize("names", [NEW[:1], NEW[1:], NEW])
def test_the_list_requests_its_metrics_and_only_a_listed_exact_match(names):
    plan = planned(requested=names, **covering(*names))
    assert requests(plan) == {name: (name,) for name in names}
    assert required(plan) == set(names)
    assert plan.status == "ready"
    assert any("exact_match" in line for line in plan.limitations)
    listed = planned(requested=("exact_match", *names), **covering(*names))
    assert required(listed) == {"exact_match", *names}
    assert listed.status == "ready" and not any("exact_match" in line for line in listed.limitations)


def test_the_other_required_metrics_stay():
    capabilities = ("grounding", "retrieval")
    before = required(planned(*capabilities))
    after = planned(*capabilities, requested=NEW, **covering(*NEW))
    assert "exact_match" in before
    assert required(after) == (before - {"exact_match"}) | set(NEW)


def test_a_listed_metric_that_is_required_anyway_changes_nothing():
    capabilities = ("grounding", "retrieval")
    same = planned(*capabilities, requested=("exact_match", "groundedness"))
    assert same == planned(*capabilities)


def test_a_known_metric_without_a_requirement_of_its_own_can_be_listed():
    plan = planned(requested=("exact_match", "retrieval"), **covering("retrieval"))
    assert required(plan) == {"exact_match", "retrieval"}


def test_a_dataset_that_does_not_cover_the_request_is_a_gap():
    plan = planned(requested=NEW)
    assert plan.status != "ready"
    assert {gap.requirement_type for gap in plan.coverage_gaps} >= set(NEW)


def test_a_capability_never_requests_a_metric():
    plan = planned(*NEW, **covering(*NEW))
    assert requests(plan) == {}
    assert required(plan) == {"exact_match"}


def test_the_order_of_the_list_does_not_matter():
    assert planned(requested=NEW, **covering(*NEW)) == planned(requested=NEW[::-1], **covering(*NEW))


@pytest.mark.parametrize("names", [(), ("answer_txt",), ("answer_text", "answer_text"), ("",)])
def test_a_planner_does_not_accept_a_wrong_list(names):
    with pytest.raises(ValueError, match="requested_metrics"):
        planned(requested=names)
