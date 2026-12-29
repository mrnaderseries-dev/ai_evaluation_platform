"""5.0.0 through the release service: the stored profiles of both versions, for a type with a strategy and one without."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.release.matrix import CompletionBarrierError
from ai_eval_platform.release.profile_comparison import compare_profiles, profile_limitations
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository, profile_content_hash
from ai_eval_platform.storage.models import AgentProfileRecord, PersistedEvidenceBundle, PolicyDecision

from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION, build_plan
from tests.release.test_profile_plans_trigger import ALL_NO, prepared, trigger
from tests.release.test_run_evidence_release import Reporting, decided, executed, mark

NO = {"tools": "NO", **ALL_NO}
READ = {"name": "find_order", "effect": "READ"}
WRITE = {"name": "cancel_order", "effect": "WRITE"}


def store(factory, version, *tools, number="1", limits=None, **capabilities):
    with factory() as session:
        AgentProfileRepository(session).create(version, AgentProfile(
            profile_version=number, visibility_level="V2", tools=list(tools), limits=limits or {},
            write_handling="STAND_IN", capabilities={**NO, **capabilities},
        ))


def compared(factory, baseline, candidate, invoker=None):
    service, execution_id = executed(factory, invoker or Reporting())
    for version, given in ((BASELINE_VERSION, baseline), (CANDIDATE_VERSION, candidate)):
        if given is not None:
            tools, options = given
            store(factory, version, *tools, **options)
    decision, details = decided(factory, service, execution_id)
    return decision, details["run_evidence"]["profile_comparison"], details


def said(details, *words):
    return [line for line in details["limitations"] if all(word in line for word in words)]


@pytest.mark.parametrize("name", ["tools", "retrieval"])
def test_unknown_tools_or_retrieval_is_a_review_for_a_type_with_a_strategy(session_factory, name):
    decision, comparison, details = compared(session_factory, ((), {name: "UNKNOWN"}), ((), {name: "UNKNOWN"}))
    assert (decision.outcome, decision.rule_id) == ("review", "profile_capability_unknown")
    assert comparison["unknown_capabilities"] == [name]
    assert said(details, "UNKNOWN", name)


@pytest.mark.parametrize("name", ["planning", "memory", "multi_turn", "multi_agent"])
def test_another_unknown_capability_stays_a_limitation(session_factory, name):
    decision, comparison, details = compared(session_factory, ((), {name: "UNKNOWN"}), ((), {name: "UNKNOWN"}))
    assert decision.outcome == "allowed"
    assert comparison["unknown_capabilities"] == []
    assert said(details, "UNKNOWN", name)


def test_named_tools_beat_unknown_as_in_the_plan(session_factory):
    given = ((READ,), {"tools": "UNKNOWN"})
    decision, comparison, _details = compared(session_factory, given, given)
    assert (decision.outcome, comparison["unknown_capabilities"]) == ("allowed", [])


def test_every_change_is_shown_and_a_removed_check_is_named(session_factory):
    decision, comparison, details = compared(
        session_factory,
        ((READ, WRITE), {"tools": "YES", "retrieval": "YES", "limits": {"max_steps": 5}}),
        (
            ({**READ, "effect": "WRITE"}, {"name": "send_mail", "effect": "WRITE"}),
            {"tools": "YES", "retrieval": "NO", "limits": {"max_steps": 9, "max_time_seconds": 2.5}},
        ),
    )
    assert (decision.outcome, decision.rule_id) == ("review", "profile_check_removed")
    assert comparison["status"] == "COMPARED"
    assert comparison["changes"] == {
        "capabilities": [{"name": "retrieval", "baseline": "YES", "candidate": "NO"}],
        "tools_added": [{"name": "send_mail", "effect": "WRITE"}],
        "tools_removed": [{"name": "cancel_order", "effect": "WRITE"}],
        "tool_effects": [{"name": "find_order", "baseline": "READ", "candidate": "WRITE"}],
        "limits": [
            {"name": "max_steps", "baseline": 5, "candidate": 9},
            {"name": "max_time_seconds", "baseline": None, "candidate": 2.5},
        ],
    }
    assert comparison["removed_checks"] == [
        {"check": "retrieval_recall", "metrics": ["retrieval"]},
        {"check": "groundedness", "metrics": ["groundedness", "citation"]},
    ]
    assert said(details, "retrieval YES to NO", "send_mail", "cancel_order", "find_order READ to WRITE", "max_steps 5 to 9")
    assert said(details, "no longer selected", "retrieval_recall", "groundedness")


def test_a_read_tool_that_becomes_write_replaces_its_check(session_factory):
    decision, comparison, _details = compared(
        session_factory, ((READ,), {"tools": "YES"}), (({**READ, "effect": "WRITE"},), {"tools": "YES"})
    )
    assert (decision.outcome, decision.rule_id) == ("review", "profile_check_removed")
    assert comparison["removed_checks"] == [{"check": "tool_selection", "metrics": ["tool_usage"]}]


def test_a_new_check_and_a_new_limit_are_shown_without_a_review(session_factory):
    decision, comparison, details = compared(
        session_factory, ((), {}), ((), {"retrieval": "YES", "limits": {"max_steps": 9}})
    )
    assert (decision.outcome, comparison["removed_checks"]) == ("allowed", [])
    assert said(details, "retrieval NO to YES", "max_steps not set to 9")


def test_equal_profiles_have_no_change(session_factory):
    decision, comparison, details = compared(session_factory, ((WRITE,), {}), ((WRITE,), {}))
    assert (decision.outcome, comparison["status"]) == ("allowed", "COMPARED")
    assert not any(comparison["changes"].values())
    assert not said(details, "agent profile")


@pytest.mark.parametrize(("baseline", "candidate", "missing", "outcome", "unknown"), [
    (None, ((), {}), ["baseline"], "allowed", []),
    (((), {"retrieval": "YES"}), None, ["candidate"], "review", ["tools", "retrieval"]),
    (None, None, ["candidate", "baseline"], "review", ["tools", "retrieval"]),
])
def test_a_missing_profile_is_unknown_and_never_no_change(
    session_factory, baseline, candidate, missing, outcome, unknown
):
    decision, comparison, details = compared(session_factory, baseline, candidate)
    assert (decision.outcome, comparison["unknown_capabilities"]) == (outcome, unknown)
    assert (comparison["status"], comparison["changes"], comparison["removed_checks"]) == ("UNKNOWN", None, None)
    assert bool(said(details, "candidate", "tools and retrieval count as UNKNOWN")) is (candidate is None)
    assert comparison["versions_without_profile"] == missing
    assert said(details, "unknown", "no stored profile", *missing)
    assert not said(details, "no change")


def test_a_missing_baseline_profile_does_not_hide_an_unknown_capability(session_factory):
    decision, comparison, _details = compared(session_factory, None, ((), {"tools": "UNKNOWN"}))
    assert (decision.outcome, comparison["status"]) == ("review", "UNKNOWN")


def test_a_first_release_has_nothing_to_compare(session_factory):
    plan = build_plan().model_copy(update={"from_agent_version_id": None})
    with session_factory() as session:
        report = compare_profiles(session, plan)
    assert (report["status"], report["changes"]) == ("NO_BASELINE_VERSION", None)
    assert any("tools and retrieval count as UNKNOWN" in line for line in profile_limitations(report))


def test_a_hole_and_an_unknown_run_are_inconclusive(session_factory):
    service, execution_id = executed(session_factory, Reporting(holes={(CANDIDATE_VERSION, 4)}))
    mark(session_factory, BASELINE_VERSION, "UNKNOWN")
    decision, details = decided(session_factory, service, execution_id)
    assert (decision.outcome, decision.rule_id) == ("inconclusive", "run_evidence_incomplete")
    assert {item["completeness"] for item in details["run_evidence"]["affected"]} == {"INCOMPLETE", "UNKNOWN"}


@pytest.mark.parametrize(("wrong", "outcome", "rule"), [
    ((), "inconclusive", "run_evidence_incomplete"),
    ({(CANDIDATE_VERSION, 4)}, "blocked", "pass_rate_regression"),
])
def test_a_harder_decision_stays_and_the_removed_check_is_still_named(session_factory, wrong, outcome, rule):
    invoker = Reporting(holes={(CANDIDATE_VERSION, 4)}, wrong=wrong)
    decision, _comparison, details = compared(
        session_factory, ((), {"retrieval": "YES"}), ((), {"tools": "UNKNOWN"}), invoker
    )
    assert (decision.outcome, decision.rule_id) == (outcome, rule)
    assert said(details, "no longer selected", "retrieval_recall") and said(details, "UNKNOWN", "tools")


@pytest.mark.parametrize("version", [CANDIDATE_VERSION, BASELINE_VERSION])
def test_a_profile_stored_after_the_snapshot_stops_the_decision(session_factory, version):
    service, execution_id = executed(session_factory, Reporting())
    for name in (BASELINE_VERSION, CANDIDATE_VERSION):
        store(session_factory, name)
    bundle = service.snapshot_evidence(execution_id)
    store(session_factory, version, number="2", retrieval="YES")
    with pytest.raises(CompletionBarrierError, match="run_evidence.unchanged"):
        service.decide(bundle.bundle_id)


def test_a_profile_changed_in_place_stops_the_decision(session_factory):
    service, execution_id = executed(session_factory, Reporting())
    store(session_factory, CANDIDATE_VERSION)
    bundle = service.snapshot_evidence(execution_id)
    with session_factory() as session:
        row = session.scalar(select(AgentProfileRecord))
        row.content = {**row.content, "write_handling": "ISOLATED_COPY"}
    with pytest.raises(CompletionBarrierError, match="run_evidence.unchanged"):
        service.decide(bundle.bundle_id)


def test_the_old_rules_ignore_the_profiles(session_factory):
    service, execution_id = executed(session_factory, Reporting(), PolicyRules(), build_plan())
    store(session_factory, CANDIDATE_VERSION, tools="UNKNOWN")
    decision, details = decided(session_factory, service, execution_id)
    assert (decision.outcome, decision.decision_semantics_version) == ("allowed", "2.0.0")
    assert "run_evidence" not in details


def planned_from_profile(factory, change):
    prepared(factory)
    service = trigger(factory)
    start = service.begin(service.plan_for("shop-2"))
    change(factory)
    return service, start


def test_the_plan_decides_which_candidate_profile_is_compared(session_factory):
    service, start = planned_from_profile(
        session_factory, lambda factory: store(factory, "shop-2", WRITE, number="2", retrieval="UNKNOWN")
    )
    service.execute(start.execution_id)
    with session_factory() as session:
        decision = session.scalar(select(PolicyDecision))
        assert decision.outcome == "allowed"
        assert decision.details["run_evidence"]["profile_comparison"]["candidate"]["profile_version"] == "1"


def test_a_planned_profile_that_no_longer_matches_its_hash_gives_no_decision(session_factory):
    def tamper(factory):
        with factory() as session:
            row = session.scalar(select(AgentProfileRecord).where(AgentProfileRecord.agent_version_id == "shop-2"))
            content = {**row.content, "capabilities": {**row.content["capabilities"], "retrieval": "YES"}}
            row.content = content
            row.content_hash = profile_content_hash(AgentProfile.model_validate(content))

    service, start = planned_from_profile(session_factory, tamper)
    with pytest.raises(Exception, match="run_evidence.planned_profile"):
        service.execute(start.execution_id)
    with session_factory() as session:
        assert session.scalar(select(PolicyDecision)) is None
        assert session.scalar(select(PersistedEvidenceBundle)) is None
