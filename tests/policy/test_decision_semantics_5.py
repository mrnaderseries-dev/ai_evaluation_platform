"""Decision semantics 5.0.0: a run with a hole never supports ALLOWED, on every base ruleset."""

from __future__ import annotations

import json

import pytest

from ai_eval_platform.policy.engine import (
    AffectedRun,
    PolicyRules,
    ProfileEvidence,
    RunEvidence,
    RunEvidenceVersion,
    decision_semantics_version_for,
    evaluate_release_policy,
    rules_content_hash,
    rules_from_environment,
)
from ai_eval_platform.policy.rule_catalog import (
    CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS,
    DEPLOYABLE_DECISION_SEMANTICS_VERSIONS,
    SUPPORTED_DECISION_SEMANTICS_VERSIONS,
    PolicyFindingStatus,
    PolicyOutcome,
    PolicyRuleId,
    catalog_for_version,
)

from tests.policy.test_decision_semantics_4_engine import case, counts, coverage
from tests.policy.test_statistical_gate_engine import _all_noninferior, _rules, _subject

V5 = "5.0.0"
SWITCH = "AI_EVAL_POLICY_RUN_EVIDENCE"
VERSION = "AI_EVAL_POLICY_VERSION"
CANDIDATE, BASELINE = "v2", "v1"
RECORDED = {
    "2.0.0": "30e70e3db2fb30e1f58e4fff31630e8e7c80348cbbb19502215383e515172685",
}


def plain(**fields):
    return PolicyRules(policy_version="5-plain", run_evidence="enforced", **fields)


def gated():
    return _rules(policy_version="5-gated", run_evidence="enforced")


def classified():
    return _rules(policy_version="5-cases", run_evidence="enforced", case_outcomes=coverage())


def affected(completeness, number=1, role="candidate", causes=("SEQUENCE_MISSING",)):
    return AffectedRun(
        role=role, agent_version_id=CANDIDATE if role == "candidate" else BASELINE,
        version="2.0" if role == "candidate" else "1.0", dataset_version_id="ds-1",
        case_id=f"c{number:03d}", external_case_id=f"q{number}", run_id=f"run-{role}-{number}",
        completeness=completeness, causes=causes,
    )


def evidence(*runs, total=100, roles=("candidate", "baseline")):
    versions = []
    for role in roles:
        own = [item for item in runs if item.role == role]
        holes = [item for item in own if item.completeness != "UNKNOWN"]
        versions.append(RunEvidenceVersion(
            role=role, agent_version_id=CANDIDATE if role == "candidate" else BASELINE,
            version="2.0" if role == "candidate" else "1.0", total_runs=total,
            incomplete_runs=len(holes), unknown_runs=len(own) - len(holes),
            measured_passes=total, counted_passes=total - len(own),
        ))
    return RunEvidence(versions=tuple(versions), affected=tuple(runs))


def subject(rules, run_evidence, **overrides):
    fields = dict(run_evidence=run_evidence)
    if rules.case_outcomes is not None:
        fields.update(
            case_outcomes=(case("c001", "LOW", "PASS"), case("c002", "LOW", "PASS")),
            dataset_classification=(counts(low=2),),
        )
    built = _subject(_all_noninferior(), **{**fields, **overrides})
    if rules.statistical_gate is None:
        built = built.model_copy(update={"statistical_gate": None})
    return built.model_copy(update={"candidate_version_id": CANDIDATE, "baseline_version_id": BASELINE})


def decided(rules, run_evidence, **overrides):
    return evaluate_release_policy(subject(rules, run_evidence, **overrides), 1.0, 1.0, rules=rules)


def finding(evaluation, rule_id):
    return next(item for item in evaluation.findings if item.rule_id is rule_id)


BASES = pytest.mark.parametrize("rules", [plain, gated, classified])


def test_only_the_switch_selects_5_0_0_and_absent_it_leaves_no_trace():
    assert decision_semantics_version_for(PolicyRules()) == "2.0.0"
    assert "run_evidence" not in PolicyRules().model_dump(mode="json")
    assert rules_content_hash(PolicyRules()) == RECORDED["2.0.0"]
    for rules in (plain(), gated(), classified()):
        assert decision_semantics_version_for(rules) == V5
        assert rules.model_dump(mode="json")["run_evidence"] == "enforced"


def test_5_0_0_is_supported_deployable_and_checked_against_its_catalog():
    for versions in (
        SUPPORTED_DECISION_SEMANTICS_VERSIONS,
        DEPLOYABLE_DECISION_SEMANTICS_VERSIONS,
        CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS,
    ):
        assert V5 in versions


def test_the_catalog_holds_every_rule_of_2_0_0_to_4_0_0_unchanged_and_four_new_ones():
    entries = {entry.rule_id: entry for entry in catalog_for_version(V5)}
    earlier = {}
    for version in ("2.0.0", "3.0.0", "4.0.0"):
        earlier.update({entry.rule_id: entry for entry in catalog_for_version(version)})
    new = set(entries) - set(earlier)
    assert new == {
        PolicyRuleId.RUN_EVIDENCE_INCOMPLETE, PolicyRuleId.RUN_COMPLETENESS_UNKNOWN,
        PolicyRuleId.PROFILE_CAPABILITY_UNKNOWN, PolicyRuleId.PROFILE_CHECK_REMOVED,
    }
    assert {rule: entries[rule] for rule in earlier} == earlier
    assert entries[PolicyRuleId.RUN_EVIDENCE_INCOMPLETE].outcome is PolicyOutcome.INCONCLUSIVE
    assert entries[PolicyRuleId.RUN_COMPLETENESS_UNKNOWN].outcome is PolicyOutcome.REVIEW


@BASES
def test_complete_runs_are_allowed(rules):
    result = decided(rules(), evidence().model_copy(update={"profiles": ProfileEvidence()}))
    assert (result.outcome, result.decision_semantics_version) == (PolicyOutcome.ALLOWED, V5)


@BASES
@pytest.mark.parametrize("role", ["candidate", "baseline"])
@pytest.mark.parametrize("mark", ["INCOMPLETE", "CONTRADICTORY"])
def test_one_run_with_a_hole_is_inconclusive_and_named(rules, role, mark):
    result = decided(rules(), evidence(affected(mark, 7, role)))
    assert result.outcome is PolicyOutcome.INCONCLUSIVE
    assert result.rule_id is PolicyRuleId.RUN_EVIDENCE_INCOMPLETE
    text = " ".join(result.reasons)
    for part in ("q7", role, mark, "SEQUENCE_MISSING", "2.0" if role == "candidate" else "1.0"):
        assert part in text


@BASES
@pytest.mark.parametrize("role", ["candidate", "baseline"])
def test_one_unknown_run_is_a_review(rules, role):
    result = decided(rules(), evidence(affected("UNKNOWN", 3, role, ("NOT_ASSESSED",))))
    assert result.outcome is PolicyOutcome.REVIEW
    assert result.rule_id is PolicyRuleId.RUN_COMPLETENESS_UNKNOWN
    assert "q3" in " ".join(result.reasons)


@BASES
def test_missing_run_evidence_is_never_allowed(rules):
    built = rules()
    for given in (None, evidence(roles=("candidate",)), evidence(roles=("baseline",)), evidence(total=99)):
        result = decided(built, given)
        assert result.outcome is PolicyOutcome.INCONCLUSIVE
        assert result.rule_id is PolicyRuleId.RUN_EVIDENCE_INCOMPLETE


def test_a_first_release_needs_no_baseline_runs():
    rules = plain()
    first = subject(rules, evidence(roles=("candidate",))).model_copy(update={"baseline_version_id": None})
    result = evaluate_release_policy(first, 1.0, None, rules=rules)
    assert finding(result, PolicyRuleId.RUN_EVIDENCE_INCOMPLETE).status is PolicyFindingStatus.NOT_MATCHED


def test_a_failure_in_a_run_with_a_hole_still_counts():
    rules = plain()
    given = evidence(affected("INCOMPLETE", 1))
    built = subject(rules, given, passed_cases=99, failed_cases=1)
    worse = evaluate_release_policy(built, 0.99, 1.0, rules=rules)
    assert (worse.outcome, worse.rule_id) == (PolicyOutcome.BLOCKED, PolicyRuleId.PASS_RATE_REGRESSION)
    same = evaluate_release_policy(built, 0.99, 0.99, rules=rules)
    assert (same.outcome, same.rule_id) == (PolicyOutcome.INCONCLUSIVE, PolicyRuleId.RUN_EVIDENCE_INCOMPLETE)
    assert finding(same, PolicyRuleId.CANDIDATE_CASE_FAILURES).status is PolicyFindingStatus.MATCHED


def test_a_pass_with_a_hole_is_not_a_resolved_case():
    result = decided(classified(), evidence(affected("INCOMPLETE", 1)))
    found = finding(result, PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT)
    assert found.status is PolicyFindingStatus.MATCHED
    assert found.metrics["coverage"]["LOW"]["resolved"] == 1
    whole = decided(classified(), evidence(affected("INCOMPLETE", 1, "baseline")))
    assert finding(whole, PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT).metrics["coverage"]["LOW"]["resolved"] == 2


def test_the_rules_of_another_base_say_why_they_do_not_apply():
    without_gate = decided(plain(), evidence())
    with_gate = decided(gated(), evidence())
    for result, rule in (
        (without_gate, PolicyRuleId.METRIC_MEANINGFUL_REGRESSION),
        (without_gate, PolicyRuleId.CASE_OUTCOME_FAILED),
        (with_gate, PolicyRuleId.PASS_RATE_REGRESSION),
        (decided(classified(), evidence()), PolicyRuleId.CANDIDATE_CASE_FAILURES),
    ):
        found = finding(result, rule)
        assert found.status is PolicyFindingStatus.NOT_EVALUATED
        assert found.reason_codes and all(code.startswith("precondition_unmet:") for code in found.reason_codes)


def test_many_cases_are_cut_in_the_text_and_whole_in_the_metrics():
    result = decided(plain(), evidence(*(affected("INCOMPLETE", number) for number in range(1, 31))))
    text = " ".join(result.reasons)
    assert "q10 " in text and "q11 " not in text and "20 more" in text
    assert len(result.metrics["affected_runs"]) == 30


def test_run_evidence_without_the_switch_is_an_error():
    with pytest.raises(ValueError, match="run evidence"):
        evaluate_release_policy(subject(PolicyRules(), evidence()), 1.0, 1.0, rules=PolicyRules())


def test_run_evidence_must_agree_with_itself():
    good = evidence(affected("INCOMPLETE", 1))
    with pytest.raises(ValueError):
        RunEvidence(versions=good.versions, affected=())


@pytest.mark.parametrize("value", [None, "", "  "])
def test_an_unset_switch_changes_no_ruleset(value):
    environ = {} if value is None else {SWITCH: value}
    assert rules_from_environment(environ) == PolicyRules()


def test_the_switch_works_alone_and_with_the_other_variables():
    alone = rules_from_environment({SWITCH: "enforced", VERSION: "5-env"})
    assert decision_semantics_version_for(alone) == V5
    gate = json.dumps({"gating_metrics": ["exact_match"], "margins": {"exact_match": 0.05}, "alpha": 0.05})
    minima = json.dumps({f"min_resolved_coverage_{risk}": 1.0 for risk in ("high", "medium", "low")})
    everything = rules_from_environment({
        SWITCH: "enforced", VERSION: "5-env",
        "AI_EVAL_POLICY_STATISTICAL_GATE": gate,
        "AI_EVAL_POLICY_CASE_OUTCOMES": minima,
        "AI_EVAL_POLICY_METRIC_THRESHOLDS": "exact_match=0.5",
        "AI_EVAL_POLICY_UNGATED_METRICS": "citation",
        "AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE": "false",
    })
    assert decision_semantics_version_for(everything) == V5
    assert everything.statistical_gate and everything.case_outcomes
    assert everything.metric_thresholds == {"exact_match": 0.5}
    assert everything.ungated_metrics == {"citation"}
    assert everything.review_on_candidate_case_failure is False


@pytest.mark.parametrize("environ", [
    {SWITCH: "enforced"},
    {SWITCH: "enforced", VERSION: "1.7.0"},
    {SWITCH: "true", VERSION: "5-env"},
    {SWITCH: "ENFORCED", VERSION: "5-env"},
])
def test_a_wrong_switch_stops_the_start(environ):
    with pytest.raises(ValueError, match=SWITCH) as raised:
        rules_from_environment(environ)
    assert "true" not in str(raised.value)


def test_case_outcomes_still_need_the_gate():
    minima = json.dumps({f"min_resolved_coverage_{risk}": 1.0 for risk in ("high", "medium", "low")})
    with pytest.raises(ValueError, match="AI_EVAL_POLICY_STATISTICAL_GATE"):
        rules_from_environment({SWITCH: "enforced", VERSION: "5-env", "AI_EVAL_POLICY_CASE_OUTCOMES": minima})
