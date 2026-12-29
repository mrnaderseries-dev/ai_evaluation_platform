"""5.0.0: every combination of holes, unknown runs and profile findings with the outcome of the other rules."""

from __future__ import annotations

import itertools

import pytest

from ai_eval_platform.policy.engine import ProfileEvidence, RemovedCheck, evaluate_release_policy
from ai_eval_platform.policy.rule_catalog import (
    PolicyFindingStatus,
    PolicyOutcome,
    PolicyRuleId,
    catalog_entry,
    catalog_for_version,
    outcome_precedence,
)

from tests.policy.test_decision_semantics_5 import affected, classified, decided, evidence, finding, gated, plain, subject

ALLOWED, REVIEW, INCONCLUSIVE, BLOCKED = (
    PolicyOutcome.ALLOWED, PolicyOutcome.REVIEW, PolicyOutcome.INCONCLUSIVE, PolicyOutcome.BLOCKED,
)
OTHERS = (ALLOWED, REVIEW, INCONCLUSIVE, BLOCKED)
CHECK = RemovedCheck(check="retrieval_recall", metrics=("retrieval",))
NONE = ProfileEvidence()
FINDINGS = {
    "unknown-tools": ProfileEvidence(unknown_capabilities=("tools",)),
    "unknown-retrieval": ProfileEvidence(unknown_capabilities=("retrieval",)),
    "removed-check": ProfileEvidence(removed_checks=(CHECK,)),
    "both": ProfileEvidence(unknown_capabilities=("tools",), removed_checks=(CHECK,)),
    "no-profile": None,
}
HOLES = (affected("INCOMPLETE", 1), affected("CONTRADICTORY", 1), affected("INCOMPLETE", 1, "baseline"))
UNKNOWNS = (affected("UNKNOWN", 2), affected("UNKNOWN", 2, "baseline"))
RUNS = {
    "complete": ((),),
    "hole": tuple((run,) for run in HOLES),
    "unknown": tuple((run,) for run in UNKNOWNS),
    "both": tuple(itertools.product(HOLES, UNKNOWNS)),
}
TABLE = {
    ("complete", False): (ALLOWED, REVIEW, INCONCLUSIVE, BLOCKED),
    ("complete", True): (REVIEW, REVIEW, INCONCLUSIVE, BLOCKED),
    ("hole", False): (INCONCLUSIVE, INCONCLUSIVE, INCONCLUSIVE, BLOCKED),
    ("hole", True): (INCONCLUSIVE, INCONCLUSIVE, INCONCLUSIVE, BLOCKED),
    ("unknown", False): (REVIEW, REVIEW, INCONCLUSIVE, BLOCKED),
    ("unknown", True): (REVIEW, REVIEW, INCONCLUSIVE, BLOCKED),
    ("both", False): (INCONCLUSIVE, INCONCLUSIVE, INCONCLUSIVE, BLOCKED),
    ("both", True): (INCONCLUSIVE, INCONCLUSIVE, INCONCLUSIVE, BLOCKED),
}


def with_profiles(given, profiles):
    return given.model_copy(update={"profiles": profiles})


def plain_result(other, runs, profiles):
    total, failed, baseline = {
        ALLOWED: (100, 0, 1.0), REVIEW: (100, 1, 0.99), INCONCLUSIVE: (4, 0, 1.0), BLOCKED: (100, 1, 1.0),
    }[other]
    given = with_profiles(evidence(*runs, total=total), profiles)
    rules = plain()
    built = subject(rules, given, total_cases=total, passed_cases=total - failed, failed_cases=failed)
    return evaluate_release_policy(built, (total - failed) / total, baseline, rules=rules)


ROWS = [
    pytest.param(runs, profiles, other, expected, id=f"{state}-{name}-{other.value}")
    for (state, found), outcomes in TABLE.items()
    for name, profiles in (FINDINGS.items() if found else (("none", NONE),))
    for other, expected in zip(OTHERS, outcomes)
    for runs in (RUNS[state],)
]


@pytest.mark.parametrize(("runs", "profiles", "other", "expected"), ROWS)
def test_the_table(runs, profiles, other, expected):
    for given in runs:
        assert plain_result(other, given, profiles).outcome is expected


def test_the_other_rules_alone_give_the_column_they_stand_for():
    for other in OTHERS:
        assert plain_result(other, (), NONE).outcome is other


@pytest.mark.parametrize("rules", [plain, gated, classified])
def test_every_base_ruleset_follows_the_first_column(rules):
    for (state, found), outcomes in TABLE.items():
        for profiles in FINDINGS.values() if found else (NONE,):
            for runs in RUNS[state]:
                assert decided(rules(), with_profiles(evidence(*runs), profiles)).outcome is outcomes[0]


STRICTNESS = {ALLOWED: 0, REVIEW: 1, INCONCLUSIVE: 2, BLOCKED: 3}
MORE_RUNS = tuple(
    affected(completeness, 3, role)
    for completeness in ("INCOMPLETE", "CONTRADICTORY", "UNKNOWN")
    for role in ("candidate", "baseline")
)


def merged(first, second):
    if first is None or second is None:
        return None
    return ProfileEvidence(
        unknown_capabilities=tuple(sorted({*first.unknown_capabilities, *second.unknown_capabilities})),
        removed_checks=tuple(dict.fromkeys((*first.removed_checks, *second.removed_checks))),
    )


def never_softer(outcome_of):
    for runs in itertools.chain.from_iterable(RUNS.values()):
        for profiles in (NONE, *FINDINGS.values()):
            before = STRICTNESS[outcome_of(runs, profiles)]
            for run in MORE_RUNS:
                assert STRICTNESS[outcome_of((*runs, run), profiles)] >= before, (runs, profiles, run)
            for added in FINDINGS.values():
                assert STRICTNESS[outcome_of(runs, merged(profiles, added))] >= before, (runs, profiles, added)


@pytest.mark.parametrize("other", OTHERS)
def test_less_evidence_never_gives_a_softer_outcome(other):
    never_softer(lambda runs, profiles: plain_result(other, runs, profiles).outcome)


@pytest.mark.parametrize("rules", [gated, classified])
@pytest.mark.parametrize(("total", "failed"), [(100, 0), (100, 1), (4, 0)])
def test_less_evidence_never_gives_a_softer_outcome_on_the_other_bases(rules, total, failed):
    def outcome_of(runs, profiles):
        given = with_profiles(evidence(*runs, total=total), profiles)
        counted = {"total_cases": total, "passed_cases": total - failed, "failed_cases": failed}
        return decided(rules(), given, **counted).outcome

    never_softer(outcome_of)


def test_the_decision_names_the_hole_and_keeps_the_unknown_run_as_a_finding():
    result = decided(plain(), evidence(affected("INCOMPLETE", 1), affected("UNKNOWN", 2)))
    assert result.rule_id is PolicyRuleId.RUN_EVIDENCE_INCOMPLETE
    assert finding(result, PolicyRuleId.RUN_COMPLETENESS_UNKNOWN).status is PolicyFindingStatus.MATCHED


def test_a_version_without_run_evidence_counts_as_a_hole():
    result = decided(plain(), evidence(affected("UNKNOWN", 2), roles=("candidate",)))
    assert (result.outcome, result.rule_id) == (INCONCLUSIVE, PolicyRuleId.RUN_EVIDENCE_INCOMPLETE)


def test_an_unknown_capability_is_named():
    result = decided(plain(), with_profiles(evidence(), FINDINGS["unknown-tools"]))
    assert (result.outcome, result.rule_id) == (REVIEW, PolicyRuleId.PROFILE_CAPABILITY_UNKNOWN)
    assert "tools" in " ".join(result.reasons) and result.missing_requirements == ("agent_profile.capability:tools",)


def test_a_removed_check_is_named():
    result = decided(plain(), with_profiles(evidence(), FINDINGS["removed-check"]))
    assert (result.outcome, result.rule_id) == (REVIEW, PolicyRuleId.PROFILE_CHECK_REMOVED)
    assert "retrieval_recall" in " ".join(result.reasons)
    assert result.missing_requirements == ("agent_profile.check:retrieval_recall",)


def test_a_candidate_without_a_profile_has_unknown_tools_and_retrieval():
    result = decided(plain(), with_profiles(evidence(), None))
    assert (result.outcome, result.rule_id) == (REVIEW, PolicyRuleId.PROFILE_CAPABILITY_UNKNOWN)
    assert "no stored profile" in " ".join(result.reasons)
    assert result.missing_requirements == ("agent_profile.capability:tools", "agent_profile.capability:retrieval")
    found = finding(result, PolicyRuleId.PROFILE_CHECK_REMOVED)
    assert (found.status, found.reason_codes) == (
        PolicyFindingStatus.NOT_EVALUATED, ("precondition_unmet:profile_evidence_missing",),
    )


def test_the_new_rules_exist_only_in_5_0_0_and_the_shared_precedence_is_unchanged():
    new = {PolicyRuleId.PROFILE_CAPABILITY_UNKNOWN, PolicyRuleId.PROFILE_CHECK_REMOVED}
    for rule in new:
        assert catalog_entry(rule, "5.0.0").outcome is REVIEW
    for version in ("1.0.0", "2.0.0", "3.0.0", "4.0.0"):
        assert not new & {entry.rule_id for entry in catalog_for_version(version)}
    assert sorted(OTHERS, key=outcome_precedence) == [BLOCKED, REVIEW, INCONCLUSIVE, ALLOWED]
