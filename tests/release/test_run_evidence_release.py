"""5.0.0 through the release service: holes, unknown runs, both shares and claimed metrics in one decision."""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from ai_eval_platform.evaluation.metric_semantics import EVENTS_READ_BY_METRIC
from ai_eval_platform.evaluation.metrics import RESOLVABLE_METRIC_NAMES
from ai_eval_platform.evaluation.plan_executor import AgentAnswer, EvaluationPlanExecutor
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.release.matrix import CompletionBarrierError
from ai_eval_platform.release.run_evidence import assemble_run_evidence
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import EvaluationResult, Event, PersistedEvidenceBundle, PersistedPlanExecution, Run

from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION, build_plan
from tests.release.semantics4_support import NOW, Invoker, decision_row, evaluators, execute, plan4, rules4, seed
from tests.release.test_gaps_never_change_a_release import second_factory
from tests.release.test_refusal_release import _reported

POLICY = "5.0.0-release-test"
CASES = 10


def rules5():
    return PolicyRules(policy_version=POLICY, run_evidence="enforced")


def plan5():
    return build_plan().model_copy(update={"policy_version": POLICY})


class Reporting(Invoker):
    accepts_run_context = True

    def __init__(self, *, holes=(), reused=(), wrong=()):
        super().__init__(wrong)
        self.holes, self.reused = frozenset(holes), frozenset(reused)

    def invoke(self, *, run, question, agent_version_id, **options):
        answer = super().invoke(question=question, agent_version_id=agent_version_id, **options)
        key = (agent_version_id, int(question.split()[2]))
        events = _reported(run, answer)
        if key in self.holes:
            events = tuple(item for item in events if item["sequence_number"] != 1)
        if key in self.reused:
            events = tuple({**item, "sequence_number": 1} for item in events)
        return AgentAnswer(content=answer.content, latency_ms=answer.latency_ms, events=events)


def executed(factory, invoker, rules=None, plan=None, n=CASES):
    seed(factory, n=n)
    service = ReleaseEvaluationService(
        session_factory=factory, executor=EvaluationPlanExecutor(invoker=invoker, evaluators=evaluators()),
        rules=rules or rules5(), clock=lambda: NOW,
    )
    return service, execute(service, plan or plan5(), "run-evidence")


def decided(factory, service, execution_id):
    bundle = service.snapshot_evidence(execution_id)
    decision = service.decide(bundle.bundle_id)
    return decision, decision_row(factory, decision.decision_id).details


def mark(factory, version, value, number=1):
    with factory() as session:
        run_id = session.scalar(
            select(Run.run_id).where(Run.agent_version_id == version).order_by(Run.run_id).offset(number - 1).limit(1)
        )
        session.execute(update(Run).where(Run.run_id == run_id).values(completeness=value))
        return run_id


def store_profiles(factory):
    names = ("tools", "retrieval", "planning", "memory", "multi_turn", "multi_agent")
    with factory() as session:
        for version in (BASELINE_VERSION, CANDIDATE_VERSION):
            AgentProfileRepository(session).create(version, AgentProfile(
                profile_version="1", visibility_level="V2", capabilities=dict.fromkeys(names, "NO"),
            ))


def test_complete_runs_are_allowed(session_factory):
    service, execution_id = executed(session_factory, Reporting())
    store_profiles(session_factory)
    decision, details = decided(session_factory, service, execution_id)
    assert (decision.outcome, decision.decision_semantics_version) == ("allowed", "5.0.0")
    assert details["run_evidence"]["affected"] == []
    assert not any("incomplete" in line.lower() for line in details["limitations"])


@pytest.mark.parametrize("version", [CANDIDATE_VERSION, BASELINE_VERSION])
@pytest.mark.parametrize(("option", "value", "cause"), [
    ("holes", "INCOMPLETE", "SEQUENCE_MISSING"), ("reused", "CONTRADICTORY", "SEQUENCE_REUSED"),
])
def test_a_hole_is_not_allowed_and_the_case_is_named(session_factory, version, option, value, cause):
    invoker = Reporting(**{option: {(version, 4)}})
    decision, details = decided(session_factory, *executed(session_factory, invoker))
    assert (decision.outcome, decision.rule_id) == ("inconclusive", "run_evidence_incomplete")
    (run,) = details["run_evidence"]["affected"]
    assert (run["external_case_id"], run["agent_version_id"], run["completeness"]) == ("q4", version, value)
    assert run["causes"] == [cause]
    by_role = {item["role"]: item for item in details["run_evidence"]["versions"]}
    hit, clean = ("candidate", "baseline") if version == CANDIDATE_VERSION else ("baseline", "candidate")
    assert (by_role[hit]["incomplete_runs"], by_role[hit]["measured_passes"], by_role[hit]["counted_passes"]) == (1, 10, 9)
    assert (by_role[clean]["incomplete_runs"], by_role[clean]["counted_passes"]) == (0, 10)
    shares = [line for line in details["limitations"] if "1 of 10" in line and "0 of 10" in line]
    assert len(shares) == 1


def test_equal_shares_are_not_reported_as_a_difference(session_factory):
    invoker = Reporting(holes={(CANDIDATE_VERSION, 4), (BASELINE_VERSION, 7)})
    _decision, details = decided(session_factory, *executed(session_factory, invoker))
    assert not any("1 of 10" in line for line in details["limitations"])
    assert {item["external_case_id"] for item in details["run_evidence"]["affected"]} == {"q4", "q7"}


@pytest.mark.parametrize("version", [CANDIDATE_VERSION, BASELINE_VERSION])
@pytest.mark.parametrize(("value", "cause"), [("UNKNOWN", "LAST_NUMBER_NOT_REPORTED"), (None, "NOT_ASSESSED")])
def test_an_unknown_run_is_a_review(session_factory, version, value, cause):
    service, execution_id = executed(session_factory, Reporting())
    run_id = mark(session_factory, version, value)
    decision, details = decided(session_factory, service, execution_id)
    assert (decision.outcome, decision.rule_id) == ("review", "run_completeness_unknown")
    (run,) = details["run_evidence"]["affected"]
    assert (run["run_id"], run["completeness"], run["causes"]) == (run_id, "UNKNOWN", [cause])


def test_a_failure_in_a_run_with_a_hole_still_blocks(session_factory):
    key = {(CANDIDATE_VERSION, 4)}
    decision, details = decided(session_factory, *executed(session_factory, Reporting(holes=key, wrong=key)))
    assert (decision.outcome, decision.rule_id) == ("blocked", "pass_rate_regression")
    assert any("q4" in line for line in details["limitations"])


def test_a_mark_that_changes_after_the_snapshot_stops_the_decision(session_factory):
    service, execution_id = executed(session_factory, Reporting(holes={(CANDIDATE_VERSION, 4)}))
    bundle = service.snapshot_evidence(execution_id)
    with session_factory() as session:
        session.execute(update(Run).values(completeness="COMPLETE"))
    with pytest.raises(CompletionBarrierError, match="run_evidence"):
        service.decide(bundle.bundle_id)


def test_the_old_rules_keep_the_known_gap_and_store_nothing_new(session_factory):
    invoker = Reporting(holes={(CANDIDATE_VERSION, 4)})
    service, execution_id = executed(session_factory, invoker, PolicyRules(), build_plan())
    decision, details = decided(session_factory, service, execution_id)
    assert (decision.outcome, decision.decision_semantics_version) == ("allowed", "2.0.0")
    assert not {"run_evidence", "limitations"} & set(details)
    with session_factory() as session:
        assert "run_evidence" not in session.scalar(select(PersistedEvidenceBundle)).context


def test_a_classified_case_with_a_hole_is_not_resolved(session_factory):
    rules = rules4().model_copy(update={"policy_version": POLICY, "run_evidence": "enforced"})
    plan = plan4().model_copy(update={"policy_version": POLICY})
    invoker = Reporting(holes={(CANDIDATE_VERSION, 4)})
    decision, details = decided(session_factory, *executed(session_factory, invoker, rules, plan, n=100))
    assert (decision.outcome, decision.decision_semantics_version) == ("inconclusive", "5.0.0")
    coverage = next(item for item in details["findings"] if item["rule_id"] == "case_risk_coverage_insufficient")
    assert (coverage["status"], coverage["observed"]["LOW.coverage"]) == ("matched", 0.99)


def test_every_metric_says_which_events_it_reads():
    assert set(EVENTS_READ_BY_METRIC) == set(RESOLVABLE_METRIC_NAMES)
    assert EVENTS_READ_BY_METRIC["expected_actions"] == EVENTS_READ_BY_METRIC["tool_usage"] == {
        "tool_called", "tool_completed",
    }
    assert EVENTS_READ_BY_METRIC["exact_match"] == EVENTS_READ_BY_METRIC["latency"] == frozenset()


def test_metrics_that_rest_on_claimed_events_are_named_and_change_nothing(session_factory, second_factory):
    service, execution_id = executed(session_factory, Reporting())
    store_profiles(session_factory)
    decision, details = decided(session_factory, service, execution_id)
    claimed = {item["metric_name"]: item for item in details["run_evidence"]["claimed_metrics"]}
    assert set(claimed) == {"citation", "groundedness", "retrieval"}
    assert all((item["claimed_runs"], item["runs"]) == (20, 20) for item in claimed.values())
    (line,) = [line for line in details["limitations"] if "reported about itself" in line]
    assert all(name in line for name in claimed) and "exact_match" not in line

    service, execution_id = executed(second_factory, Reporting())
    store_profiles(second_factory)
    with second_factory() as session:
        session.execute(update(Event).values(evidence_basis="OBSERVED"))
    observed, details = decided(second_factory, service, execution_id)
    assert (observed.outcome, observed.rule_id) == (decision.outcome, decision.rule_id) == (
        "allowed", "all_requirements_satisfied",
    )
    assert details["run_evidence"]["claimed_metrics"] == []


def test_an_event_without_a_basis_is_not_observed(session_factory):
    service, execution_id = executed(session_factory, Reporting())
    with session_factory() as session:
        session.execute(update(Event).values(evidence_basis=None))
    _decision, details = decided(session_factory, service, execution_id)
    assert {item["claimed_runs"] for item in details["run_evidence"]["claimed_metrics"]} == {20}


def test_a_tool_metric_without_any_tool_event_rests_on_the_agents_word(session_factory):
    _service, execution_id = executed(session_factory, Reporting())
    with session_factory() as session:
        session.execute(update(EvaluationResult).where(EvaluationResult.metric_name == "citation").values(
            metric_name="expected_actions"
        ))
    with session_factory() as session:
        execution = session.get(PersistedPlanExecution, execution_id)
        report = assemble_run_evidence(session, plan=plan5(), evaluation_run_ids=tuple(execution.evaluation_run_ids))
    claimed = {item["metric_name"]: item["claimed_runs"] for item in report["claimed_metrics"]}
    assert claimed["expected_actions"] == 20
