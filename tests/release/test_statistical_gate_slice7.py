from __future__ import annotations

import pytest

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.policy.rule_catalog import PolicyOutcome, PolicyRuleId
from ai_eval_platform.policy.statistical_gate import StatisticalGateRules
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.release.statistical_gate import CONTEXT_KEY, StatisticalGateReport
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PolicyDecision,
)

from tests.release.conftest import (
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_ID,
    DATASET_VERSION_ID,
    build_plan,
)

N_CASES = 100
FAILED_CASES = 20
UNGATED = frozenset({"citation", "groundedness", "retrieval"})


@pytest.fixture()
def seeded_100(session_factory):
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Agent One"))
        for version in (BASELINE_VERSION, CANDIDATE_VERSION):
            session.add(AgentVersion(agent_version_id=version, agent_id=AGENT_ID, version=version))
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(DatasetVersion(dataset_version_id=DATASET_VERSION_ID, dataset_id=DATASET_ID, version="1", case_count=N_CASES))
        for index in range(1, N_CASES + 1):
            session.add(
                EvaluationCase(
                    case_id=f"case-{index:03d}",
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=f"q{index}",
                    question=f"What is {index} + {index}?",
                    expected_answer=str(2 * index),
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)
    return True


def _gate(ungated=UNGATED):
    return StatisticalGateRules(
        gating_metrics=frozenset({"exact_match"}),
        margins={"exact_match": 0.05},
        alpha=0.05,
        statistically_ungated_metrics=frozenset(ungated),
    )


def _rules(policy_version, *, review, ungated=UNGATED):
    return PolicyRules(
        policy_version=policy_version,
        review_on_candidate_case_failure=review,
        metric_thresholds={"exact_match": 0.75},
        ungated_metrics=UNGATED,
        statistical_gate=_gate(ungated),
    )


def _same_failures_on_both_sides():
    wrong = {f"q{index}": "wrong" for index in range(1, FAILED_CASES + 1)}
    return {BASELINE_VERSION: dict(wrong), CANDIDATE_VERSION: dict(wrong)}


def _run(session_factory, rules, key):
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=_same_failures_on_both_sides()),
        rules=rules,
    )
    plan = build_plan().model_copy(update={"policy_version": rules.policy_version})
    return service, service.run(plan, idempotency_key=key)


def _details(session_factory, result):
    with session_factory() as session:
        return session.get(PolicyDecision, result.decision_id).details


def _finding(details, rule_id):
    return next(f for f in details["findings"] if f["rule_id"] == rule_id.value)


def test_an_unchanged_agent_at_80_percent_is_allowed_under_3_0_0_with_review_disabled(session_factory, seeded_100):
    _service, result = _run(session_factory, _rules("3.0.0-d3-review-off", review=False), "d3-review-off")

    assert result.outcome is PolicyOutcome.ALLOWED
    assert result.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert result.decision_semantics_version == "3.0.0"
    details = _details(session_factory, result)
    metric = next(m for m in details["statistical_gate"]["metrics"] if m["metric_name"] == "exact_match")
    assert metric["status"] == "NON_INFERIOR"
    assert metric["n_pairs"] == N_CASES
    assert (metric["baseline_only"], metric["candidate_only"]) == (0, 0)
    descriptive = details["statistical_gate"]["descriptive"]
    assert descriptive["candidate"] == {"total_cases": N_CASES, "passed_cases": N_CASES - FAILED_CASES, "pass_rate": pytest.approx(0.8)}
    assert descriptive["baseline"] == {"total_cases": N_CASES, "passed_cases": N_CASES - FAILED_CASES, "pass_rate": pytest.approx(0.8)}
    assert _finding(details, PolicyRuleId.CANDIDATE_CASE_FAILURES)["status"] == "not_evaluated"
    assert _finding(details, PolicyRuleId.METRIC_BELOW_THRESHOLD)["status"] == "not_matched"


def test_the_same_data_with_review_enabled_is_review(session_factory, seeded_100):
    _service, result = _run(session_factory, _rules("3.0.0-d3-review-on", review=True), "d3-review-on")

    assert result.outcome is PolicyOutcome.REVIEW
    assert result.rule_id is PolicyRuleId.CANDIDATE_CASE_FAILURES
    details = _details(session_factory, result)
    assert details["metrics"]["failed_cases"] == FAILED_CASES
    assert details["metrics"]["total_cases"] == N_CASES
    assert _finding(details, PolicyRuleId.CANDIDATE_CASE_FAILURES)["status"] == "matched"
    assert _finding(details, PolicyRuleId.ALL_REQUIREMENTS_SATISFIED)["status"] == "not_matched"


def test_the_waiver_is_visible_in_the_decision_and_the_persisted_report(session_factory, seeded_100):
    service, result = _run(session_factory, _rules("3.0.0-d2-waiver", review=False), "d2-waiver")

    details = _details(session_factory, result)
    assert details["statistical_gate"]["statistically_ungated_metrics"] == ["citation", "groundedness", "retrieval"]
    assert result.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert details["metrics"]["statistically_ungated_metrics"] == ["citation", "groundedness", "retrieval"]
    config = _finding(details, PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID)
    assert config["status"] == "not_matched"
    assert config["observed"]["undecided_release_critical_metric_count"] == 0
    report = StatisticalGateReport.model_validate(dict(service.snapshot_from_bundle(result.bundle_id).context)[CONTEXT_KEY])
    assert report.configuration["statistically_ungated_metrics"] == ["citation", "groundedness", "retrieval"]


def test_an_undecided_release_critical_metric_blocks_end_to_end(session_factory, seeded_100):
    _service, result = _run(session_factory, _rules("3.0.0-d2-undecided", review=False, ungated={"citation"}), "d2-undecided")

    assert result.outcome is PolicyOutcome.BLOCKED
    assert result.rule_id is PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID
    details = _details(session_factory, result)
    assert details["metrics"]["undecided_release_critical_metrics"] == ["groundedness", "retrieval"]
    assert details["metrics"]["statistically_ungated_metrics"] == ["citation"]
    assert details["missing_requirements"] == ["statistical_gate.metric_decided:groundedness", "statistical_gate.metric_decided:retrieval"]
    assert any("'groundedness'" in reason for reason in details["reasons"])
    assert any("'retrieval'" in reason for reason in details["reasons"])
    assert _finding(details, PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID)["observed"]["undecided_release_critical_metric_count"] == 2
