"""Decision semantics 4.0.0 pure engine: case outcomes, classification and per-risk coverage."""

from __future__ import annotations

import hashlib
import json
import math
import pathlib
import random

import pytest
from pydantic import ValidationError

from ai_eval_platform.cases.classification import Risk
from ai_eval_platform.cases.outcomes import CaseOutcome
from ai_eval_platform.policy import engine as policy_engine
from ai_eval_platform.policy.engine import (
    CASE_OUTCOME_VALUES,
    CASE_RISK_LEVELS,
    GATEABLE_LLM_JUDGE_METRICS,
    CaseOutcomeRecord,
    CaseOutcomeRules,
    DatasetClassificationCounts,
    PolicyRules,
    decision_semantics_version_for,
    rules_content_hash,
    rules_from_environment,
)
from ai_eval_platform.policy.rule_catalog import (
    PolicyFindingStatus,
    PolicyOutcome,
    PolicyRuleId,
    catalog_for_version,
    serialize_findings,
)
from ai_eval_platform.policy.statistical_gate import StatisticalGateRules

from tests.policy.test_statistical_gate_engine import (
    ALPHA,
    _all_noninferior,
    _evaluate,
    _evidence,
    _metric,
    _rules,
    _subject,
)

V4 = "4.0.0"
FAILED = PolicyRuleId.CASE_OUTCOME_FAILED
REVIEW = PolicyRuleId.CASE_REVIEW_REQUIRED
INCONCLUSIVE = PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE
COVERAGE = PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT
CLASSIFIED = PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED
ALL = PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
CASE_RULES = (FAILED, REVIEW, INCONCLUSIVE, COVERAGE, CLASSIFIED)

DEFAULT_HASH = "30e70e3db2fb30e1f58e4fff31630e8e7c80348cbbb19502215383e515172685"
THRESHOLDED_HASH = "34dee159405b548932ded8cce40ac2587a863a3b8360fa43e428788efae72564"
GATED_HASH = "c8022be65deb90697e6ecec1237c94bc89f51d4ee137aaca8a9aadf2413aa82f"
SUBJECT_DUMP_HASHES = (
    "5b92fed3c8af74f2bad68dcf994ad7833aef8182de6b56f9a1c023c5c490518d",
    "7a4a52335256cb4370bf007cdec6a2f1b0db883e5b53142d70d425dc7ce44bb1",
)


def coverage(high=1.0, medium=1.0, low=1.0):
    return CaseOutcomeRules(min_resolved_coverage_high=high, min_resolved_coverage_medium=medium, min_resolved_coverage_low=low)


def rules4(**minimums):
    return _rules(policy_version="4.0.0-test", case_outcomes=coverage(**minimums))


def counts(dataset="ds-1", high=0, medium=0, low=0, unclassified=0):
    return DatasetClassificationCounts(
        dataset_version_id=dataset, declared_high=high, declared_medium=medium, declared_low=low, unclassified_cases=unclassified
    )


def case(case_id, risk, outcome, dataset="ds-1", codes=()):
    return CaseOutcomeRecord(dataset_version_id=dataset, case_id=case_id, risk=risk, outcome=outcome, reason_codes=codes)


def outcomes(*specs, dataset="ds-1"):
    return tuple(sorted((case(f"c{index:03d}", risk, outcome, dataset) for index, (risk, outcome) in enumerate(specs)), key=lambda r: (r.dataset_version_id, r.case_id)))


def subject4(records, classification, evidence=None, **overrides):
    return _subject(evidence or _all_noninferior(), case_outcomes=records, dataset_classification=classification, **overrides)


def clean(low=4, medium=0, high=0):
    specs = [("LOW", "PASS")] * low + [("MEDIUM", "PASS")] * medium + [("HIGH", "PASS")] * high
    return subject4(outcomes(*specs), (counts(low=low, medium=medium, high=high),))


def evaluate4(subject, rules=None, order=None):
    return _evaluate(subject, rules=rules or rules4(), order=order)


def finding(evaluation, rule_id):
    return next(f for f in evaluation.findings if f.rule_id is rule_id)


def matched(evaluation):
    return {f.rule_id for f in evaluation.findings if f.status is PolicyFindingStatus.MATCHED}


class FakeModel:
    model = "fake"
    provider_host = "fake.invalid"

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        return "1.0"

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


def test_the_vocabularies_equal_the_case_outcome_enums():
    assert set(CASE_RISK_LEVELS) == {risk.value for risk in Risk}
    assert set(CASE_OUTCOME_VALUES) == {outcome.value for outcome in CaseOutcome}


def test_the_engine_does_not_import_the_cases_package():
    text = pathlib.Path(policy_engine.__file__).read_text(encoding="utf-8")
    assert "ai_eval_platform.cases" not in text


def test_4_0_0_is_selected_only_by_explicit_case_outcome_configuration():
    assert decision_semantics_version_for(PolicyRules()) == "2.0.0"
    assert decision_semantics_version_for(_rules()) == "3.0.0"
    assert decision_semantics_version_for(rules4()) == V4
    assert rules_from_environment({}).case_outcomes is None
    gate = json.dumps({"gating_metrics": ["exact_match"], "margins": {"exact_match": 0.05}, "alpha": ALPHA})
    from_environment = rules_from_environment({"AI_EVAL_POLICY_STATISTICAL_GATE": gate, "AI_EVAL_POLICY_VERSION": "3.0.0-env"})
    assert decision_semantics_version_for(from_environment) == "3.0.0"
    with pytest.raises(ValueError):
        rules_from_environment({"AI_EVAL_POLICY_STATISTICAL_GATE": json.dumps({**json.loads(gate), "case_outcomes": {}}), "AI_EVAL_POLICY_VERSION": "x"})


@pytest.mark.parametrize("missing", ["min_resolved_coverage_high", "min_resolved_coverage_medium", "min_resolved_coverage_low"])
def test_a_missing_minimum_refuses_the_ruleset(missing):
    payload = {"min_resolved_coverage_high": 1.0, "min_resolved_coverage_medium": 0.5, "min_resolved_coverage_low": 0.5}
    payload.pop(missing)
    with pytest.raises(ValidationError):
        CaseOutcomeRules(**payload)
    with pytest.raises(ValidationError):
        PolicyRules(policy_version="4.0.0-test", statistical_gate=_rules().statistical_gate, case_outcomes=payload)


@pytest.mark.parametrize("value", [-0.01, 1.01, math.nan, math.inf, True, False, "0.5", None, [0.5]])
def test_an_invalid_minimum_refuses_the_ruleset(value):
    with pytest.raises(ValidationError):
        coverage(low=value)


def test_boundary_minimums_are_accepted_and_extra_fields_refused():
    assert coverage(0.0, 0.0, 0.0).min_resolved_coverage_low == 0.0
    assert coverage(1, 1, 1).min_resolved_coverage_high == 1.0
    with pytest.raises(ValidationError):
        CaseOutcomeRules(min_resolved_coverage_high=1.0, min_resolved_coverage_medium=1.0, min_resolved_coverage_low=1.0, default=0.5)


def test_4_0_0_needs_the_statistical_gate():
    with pytest.raises(ValidationError) as excinfo:
        PolicyRules(policy_version="4.0.0-test", case_outcomes=coverage())
    assert "statistical_gate" in str(excinfo.value)


def test_a_gate_on_an_llm_judge_metric_is_refused_under_4_0_0():
    gate = StatisticalGateRules(gating_metrics=frozenset({"groundedness"}), margins={"groundedness": 0.05}, alpha=ALPHA)
    assert PolicyRules(policy_version="3.0.0-test", statistical_gate=gate).statistical_gate is gate
    with pytest.raises(ValidationError) as excinfo:
        PolicyRules(policy_version="4.0.0-test", statistical_gate=gate, case_outcomes=coverage())
    assert "groundedness" in str(excinfo.value) and "llm_judge" in str(excinfo.value)


def test_every_llm_judge_metric_is_either_refused_by_r4_or_ungateable():
    from ai_eval_platform.evaluation.plan_executor import production_evaluators

    evaluators = production_evaluators(chat_model=FakeModel(), embedder=FakeModel())
    judged = {e.metric_name for e in evaluators if e.manifest is not None and e.manifest.engine_kind == "llm_judge"}
    assert judged == {"claim_support", "groundedness"}
    assert GATEABLE_LLM_JUDGE_METRICS <= judged
    for name in sorted(judged - GATEABLE_LLM_JUDGE_METRICS):
        with pytest.raises(ValidationError):
            StatisticalGateRules(gating_metrics=frozenset({name}), margins={name: 0.05}, alpha=ALPHA)
    for name in sorted(GATEABLE_LLM_JUDGE_METRICS):
        gate = StatisticalGateRules(gating_metrics=frozenset({name}), margins={name: 0.05}, alpha=ALPHA)
        with pytest.raises(ValidationError):
            PolicyRules(policy_version="4.0.0-test", statistical_gate=gate, case_outcomes=coverage())


def test_pinned_rules_hashes_are_unchanged_and_the_new_field_is_omitted():
    assert rules_content_hash(PolicyRules()) == DEFAULT_HASH
    assert rules_content_hash(PolicyRules(metric_thresholds={"groundedness": 0.7}, policy_version="1.7.1")) == THRESHOLDED_HASH
    assert rules_content_hash(_rules()) == GATED_HASH
    for rules in (PolicyRules(), _rules()):
        assert "case_outcomes" not in rules.model_dump(mode="json")
        assert "case_outcomes" not in rules.model_dump()


def test_a_4_0_0_ruleset_dumps_its_minimums_and_reloads_to_the_same_hash():
    rules = rules4(high=1.0, medium=0.5, low=0.25)
    dumped = rules.model_dump(mode="json")
    assert dumped["case_outcomes"] == {"min_resolved_coverage_high": 1.0, "min_resolved_coverage_medium": 0.5, "min_resolved_coverage_low": 0.25}
    reloaded = PolicyRules.model_validate(json.loads(json.dumps(dumped)))
    assert rules_content_hash(reloaded) == rules_content_hash(rules)
    assert rules_content_hash(rules) != rules_content_hash(_rules(policy_version="4.0.0-test"))
    assert rules_content_hash(rules) != rules_content_hash(rules4(high=1.0, medium=0.5, low=0.3))


def test_new_subject_fields_default_empty_and_are_omitted_from_the_dump():
    for subject, pinned in zip((_subject(), _subject(_all_noninferior())), SUBJECT_DUMP_HASHES, strict=True):
        assert subject.case_outcomes == () and subject.dataset_classification == ()
        dumped = subject.model_dump(mode="json")
        assert "case_outcomes" not in dumped and "dataset_classification" not in dumped
        assert hashlib.sha256(json.dumps(dumped, sort_keys=True, separators=(",", ":")).encode()).hexdigest() == pinned


@pytest.mark.parametrize(
    "golden",
    [
        ("allowed", {}, "56cef44220d01c72523e937cce4b4d259ce0ab0b8781413275bf4a4b757896d1"),
        ("failed_cases", {"passed_cases": 97, "failed_cases": 3}, "66212be0279079dbf7c4a5bab476faf79eca1625e2a7ecfc93d9e46da3cfa760"),
    ],
)
def test_3_0_0_golden_outputs_are_byte_identical(golden):
    _name, overrides, pinned = golden
    evaluation = _evaluate(_subject(_all_noninferior(), **overrides))
    blob = serialize_findings(evaluation.findings) + "|" + evaluation.model_dump_json()
    assert hashlib.sha256(blob.encode()).hexdigest() == pinned


def test_3_0_0_regression_golden_output_is_byte_identical():
    evidence = _evidence(_metric("exact_match", "MEANINGFUL_REGRESSION"), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = _evaluate(_subject(evidence))
    blob = serialize_findings(evaluation.findings) + "|" + evaluation.model_dump_json()
    assert hashlib.sha256(blob.encode()).hexdigest() == "c89dfc8e1471e196c3cd37bd8858dda1bd11f197a942c4238c1dcd70964ed9de"


@pytest.mark.parametrize("rules", [PolicyRules(), _rules()], ids=["2.0.0", "3.0.0"])
def test_case_evidence_under_an_earlier_version_is_refused(rules):
    for fields in (
        {"case_outcomes": outcomes(("LOW", "PASS")), "dataset_classification": (counts(low=1),)},
        {"dataset_classification": (counts(low=1),)},
    ):
        subject = _subject(_all_noninferior() if rules.statistical_gate else None, **fields)
        with pytest.raises(ValueError) as excinfo:
            _evaluate(subject, rules=rules)
        assert "case_outcomes" in str(excinfo.value)


def test_case_rules_never_appear_in_earlier_evaluations():
    for rules, evidence in ((PolicyRules(), None), (_rules(), _all_noninferior())):
        evaluation = _evaluate(_subject(evidence), rules=rules)
        assert not {f.rule_id for f in evaluation.findings} & set(CASE_RULES)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("risk", "low"),
        ("risk", "CRITICAL"),
        ("outcome", "pass"),
        ("outcome", "PASSED"),
        ("case_id", ""),
        ("dataset_version_id", ""),
    ],
)
def test_a_malformed_case_outcome_record_is_refused(field, value):
    payload = {"dataset_version_id": "ds-1", "case_id": "c1", "risk": "LOW", "outcome": "PASS"}
    payload[field] = value
    with pytest.raises(ValidationError):
        CaseOutcomeRecord(**payload)


def test_subject_case_evidence_must_be_consistent_and_ordered():
    with pytest.raises(ValidationError):
        subject4((case("c1", "LOW", "PASS"), case("c1", "LOW", "FAIL")), (counts(low=2),))
    with pytest.raises(ValidationError):
        subject4((case("c2", "LOW", "PASS"), case("c1", "LOW", "PASS")), (counts(low=2),))
    with pytest.raises(ValidationError):
        subject4((case("c1", "LOW", "PASS", dataset="other"),), (counts(low=1),))
    with pytest.raises(ValidationError):
        subject4(outcomes(("LOW", "PASS"), ("LOW", "PASS")), (counts(low=1),))
    with pytest.raises(ValidationError):
        subject4(outcomes(("HIGH", "PASS")), (counts(low=1),))
    with pytest.raises(ValidationError):
        subject4((), (counts("ds-2", low=1), counts("ds-1", low=1)))
    with pytest.raises(ValidationError):
        subject4((), (counts(low=1), counts(low=1)))
    with pytest.raises(ValidationError):
        counts(low=-1)


def test_a_clean_all_classified_release_is_allowed():
    evaluation = evaluate4(clean(low=4, medium=2))
    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert evaluation.rule_id is ALL
    assert evaluation.decision_semantics_version == V4
    assert matched(evaluation) == {ALL}
    assert evaluation.metrics["case_outcomes"]["LOW"]["resolved"] == 4


def test_the_findings_cover_exactly_the_4_0_0_catalog():
    evaluation = evaluate4(clean())
    assert [f.rule_id for f in evaluation.findings] == [e.rule_id for e in catalog_for_version(V4)]
    assert PolicyRuleId.CANDIDATE_CASE_FAILURES not in {f.rule_id for f in evaluation.findings}


def test_b1_a_high_risk_fail_blocks():
    subject = subject4(outcomes(("HIGH", "FAIL"), ("LOW", "PASS")), (counts(high=1, low=1),))
    evaluation = evaluate4(subject)
    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is FAILED
    assert finding(evaluation, FAILED).reason_codes == ("high_risk_case_failed",)
    assert finding(evaluation, ALL).status is PolicyFindingStatus.NOT_MATCHED


def test_the_failed_case_reason_codes_are_carried_in_metrics():
    record = case("c1", "HIGH", "FAIL", codes=("verification_incorrect",))
    evaluation = evaluate4(subject4((record,), (counts(high=1),)))
    assert finding(evaluation, FAILED).metrics["high_risk_failed_cases"] == [
        {"dataset_version_id": "ds-1", "case_id": "c1", "case_reason_codes": ["verification_incorrect"]}
    ]


@pytest.mark.parametrize("risk", ["LOW", "MEDIUM"])
def test_b1_a_low_or_medium_fail_matches_no_case_rule_and_is_counted(risk):
    subject = subject4(outcomes((risk, "FAIL"), (risk, "PASS")), (counts(**{risk.lower(): 2}),), passed_cases=99, failed_cases=1)
    evaluation = evaluate4(subject)
    assert not matched(evaluation) & set(CASE_RULES)
    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert finding(evaluation, FAILED).metrics["failed_cases_by_risk"][risk] == 1
    assert evaluation.metrics["case_outcomes"][risk]["FAIL"] == 1


def test_a_3_0_0_case_failure_still_reviews_while_4_0_0_does_not():
    base = _subject(_all_noninferior(), passed_cases=99, failed_cases=1)
    assert _evaluate(base).rule_id is PolicyRuleId.CANDIDATE_CASE_FAILURES
    subject = subject4(outcomes(("LOW", "FAIL")), (counts(low=1),), passed_cases=99, failed_cases=1)
    assert evaluate4(subject).outcome is PolicyOutcome.ALLOWED


def test_b2_a_high_risk_inconclusive_case_is_inconclusive():
    subject = subject4(outcomes(("HIGH", "INCONCLUSIVE")), (counts(high=1),))
    evaluation = evaluate4(subject, rules4(high=0.0))
    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is INCONCLUSIVE
    assert finding(evaluation, INCONCLUSIVE).reason_codes == ("unresolved_high_risk_case",)


def test_b2_a_high_risk_case_without_an_outcome_is_inconclusive():
    evaluation = evaluate4(subject4(outcomes(("HIGH", "PASS")), (counts(high=2),)), rules4(high=0.0))
    assert evaluation.rule_id is INCONCLUSIVE
    assert finding(evaluation, INCONCLUSIVE).reason_codes == ("high_risk_case_outcome_missing",)


def test_b2_a_high_risk_review_required_case_is_review():
    evaluation = evaluate4(subject4(outcomes(("HIGH", "REVIEW_REQUIRED")), (counts(high=1),)), rules4(high=0.0))
    assert evaluation.outcome is PolicyOutcome.REVIEW
    assert evaluation.rule_id is REVIEW
    assert finding(evaluation, REVIEW).reason_codes == ("case_review_required",)
    assert finding(evaluation, INCONCLUSIVE).status is PolicyFindingStatus.NOT_MATCHED


@pytest.mark.parametrize("risk", ["LOW", "MEDIUM"])
@pytest.mark.parametrize("unresolved", ["INCONCLUSIVE", "REVIEW_REQUIRED"])
def test_b2_low_or_medium_unresolved_counts_only_in_coverage(risk, unresolved):
    specs = [(risk, "PASS")] * 3 + [(risk, unresolved)]
    subject = subject4(outcomes(*specs), (counts(**{risk.lower(): 4}),))
    met = evaluate4(subject, rules4(**{risk.lower(): 0.75}))
    assert met.outcome is PolicyOutcome.ALLOWED
    assert not matched(met) & set(CASE_RULES)
    below = evaluate4(subject, rules4(**{risk.lower(): 0.76}))
    assert below.outcome is PolicyOutcome.INCONCLUSIVE
    assert matched(below) & set(CASE_RULES) == {COVERAGE}
    assert finding(below, COVERAGE).reason_codes == ("risk_coverage_below_minimum",)


def test_r3_coverage_is_resolved_over_declared_and_fail_counts_as_resolved():
    subject = subject4(outcomes(("LOW", "PASS"), ("LOW", "FAIL"), ("LOW", "INCONCLUSIVE")), (counts(low=4),))
    evaluation = evaluate4(subject, rules4(low=0.5))
    payload = finding(evaluation, COVERAGE).metrics["coverage"]["LOW"]
    assert payload == {"applicable": True, "declared": 4, "resolved": 2, "unresolved": 2, "coverage": 0.5, "minimum": 0.5}
    assert evaluation.outcome is PolicyOutcome.ALLOWED
    assert evaluate4(subject, rules4(low=0.51)).rule_id is COVERAGE


def test_r3_a_risk_with_no_declared_cases_is_not_applicable():
    evaluation = evaluate4(clean(low=2), rules4(high=1.0, medium=1.0, low=1.0))
    payload = finding(evaluation, COVERAGE).metrics["coverage"]
    assert payload["HIGH"] == {"applicable": False, "declared": 0, "resolved": 0, "unresolved": 0, "coverage": None, "minimum": 1.0}
    assert payload["MEDIUM"]["applicable"] is False
    assert evaluation.outcome is PolicyOutcome.ALLOWED


def test_r3_minimum_zero_accepts_nothing_resolved_and_one_needs_everything():
    subject = subject4(outcomes(("LOW", "INCONCLUSIVE"), ("LOW", "INCONCLUSIVE")), (counts(low=2),))
    assert evaluate4(subject, rules4(low=0.0)).outcome is PolicyOutcome.ALLOWED
    assert evaluate4(subject, rules4(low=1.0)).rule_id is COVERAGE
    assert evaluate4(clean(low=3), rules4(low=1.0)).outcome is PolicyOutcome.ALLOWED


def test_r3_missing_outcomes_count_as_unresolved():
    subject = subject4(outcomes(("LOW", "PASS")), (counts(low=2),))
    assert finding(evaluate4(subject, rules4(low=1.0)), COVERAGE).metrics["coverage"]["LOW"]["resolved"] == 1
    assert evaluate4(subject, rules4(low=1.0)).rule_id is COVERAGE


def test_r3_high_coverage_is_also_checked():
    subject = subject4(outcomes(("HIGH", "PASS"), ("HIGH", "INCONCLUSIVE")), (counts(high=2),))
    evaluation = evaluate4(subject, rules4(high=1.0))
    assert {INCONCLUSIVE, COVERAGE} <= matched(evaluation)
    assert evaluation.rule_id is INCONCLUSIVE


def test_r2_a_mixed_dataset_is_blocked():
    evaluation = evaluate4(subject4(outcomes(("LOW", "PASS")), (counts(low=1, unclassified=1),)))
    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id is CLASSIFIED
    assert finding(evaluation, CLASSIFIED).reason_codes == ("unclassified_cases_present",)


def test_r2_an_all_unclassified_dataset_is_blocked():
    evaluation = evaluate4(subject4((), (counts(unclassified=5),)))
    assert evaluation.rule_id is CLASSIFIED
    assert set(finding(evaluation, CLASSIFIED).reason_codes) == {"unclassified_cases_present", "no_classified_cases"}


def test_r2_missing_classification_evidence_is_blocked():
    evaluation = evaluate4(subject4((), ()))
    assert evaluation.rule_id is CLASSIFIED
    assert finding(evaluation, CLASSIFIED).reason_codes == ("classification_evidence_missing",)


def test_r2_any_dataset_with_unclassified_cases_blocks():
    classification = (counts("ds-1", low=1), counts("ds-2", unclassified=1))
    evaluation = evaluate4(subject4(outcomes(("LOW", "PASS")), classification))
    assert evaluation.rule_id is CLASSIFIED
    assert finding(evaluation, CLASSIFIED).missing_requirements == ("dataset.fully_classified:ds-2",)


def test_precedence_blocked_over_review_over_inconclusive():
    both = subject4(outcomes(("HIGH", "FAIL"), ("HIGH", "REVIEW_REQUIRED"), ("HIGH", "INCONCLUSIVE")), (counts(high=3),))
    evaluation = evaluate4(both, rules4(high=1.0))
    assert {FAILED, REVIEW, INCONCLUSIVE, COVERAGE} <= matched(evaluation)
    assert evaluation.rule_id is FAILED
    review = subject4(outcomes(("HIGH", "REVIEW_REQUIRED"), ("HIGH", "INCONCLUSIVE")), (counts(high=2),))
    assert evaluate4(review, rules4(high=1.0)).rule_id is REVIEW
    unclassified = subject4(outcomes(("HIGH", "FAIL")), (counts(high=1, unclassified=1),))
    assert evaluate4(unclassified).rule_id is CLASSIFIED


def test_all_requirements_satisfied_only_when_nothing_else_matched():
    for subject in (
        subject4(outcomes(("HIGH", "FAIL")), (counts(high=1),)),
        subject4(outcomes(("HIGH", "INCONCLUSIVE")), (counts(high=1),)),
        subject4(outcomes(("LOW", "INCONCLUSIVE")), (counts(low=1),)),
        subject4((), ()),
        clean(low=4, high=1).model_copy(update={"evidence_validation_status": "unknown"}),
    ):
        evaluation = evaluate4(subject)
        assert finding(evaluation, ALL).status is PolicyFindingStatus.NOT_MATCHED
        assert evaluation.outcome is not PolicyOutcome.ALLOWED


def test_the_inherited_gate_still_decides_independently_of_case_outcomes():
    regression = _evidence(_metric("exact_match", "MEANINGFUL_REGRESSION"), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = evaluate4(subject4(outcomes(("LOW", "PASS")), (counts(low=1),), evidence=regression))
    assert evaluation.rule_id is PolicyRuleId.METRIC_MEANINGFUL_REGRESSION
    unmeasurable = _evidence(_metric("exact_match", "UNMEASURABLE"), _metric("semantic_similarity", "NON_INFERIOR"))
    evaluation = evaluate4(subject4(outcomes(("LOW", "PASS")), (counts(low=1),), evidence=unmeasurable))
    assert evaluation.rule_id is PolicyRuleId.METRIC_COMPARISON_UNMEASURABLE
    assert not matched(evaluation) & set(CASE_RULES)


def test_a_first_release_without_baseline_is_inconclusive_under_4_0_0():
    subject = clean().model_copy(update={"baseline_version_id": None, "baseline_metric_measurements": None})
    evaluation = evaluate4(subject)
    assert evaluation.outcome is PolicyOutcome.INCONCLUSIVE
    assert evaluation.rule_id is PolicyRuleId.METRIC_COMPARISON_UNMEASURABLE


def test_a_shuffled_rule_order_gives_the_same_primary_and_bytes():
    subject = subject4(outcomes(("HIGH", "FAIL"), ("LOW", "INCONCLUSIVE")), (counts(high=1, low=1),))
    reference = evaluate4(subject)
    ids = [e.rule_id for e in catalog_for_version(V4)]
    for seed in range(5):
        order = ids[:]
        random.Random(seed).shuffle(order)
        shuffled = evaluate4(subject, order=tuple(order))
        assert shuffled.rule_id is reference.rule_id
        assert serialize_findings(shuffled.findings) == serialize_findings(reference.findings)


def test_findings_traces_carry_only_numbers():
    evaluation = evaluate4(subject4(outcomes(("HIGH", "FAIL"), ("LOW", "PASS")), (counts(high=1, low=2),)), rules4(low=1.0))
    for item in json.loads(serialize_findings(evaluation.findings)):
        assert all(isinstance(value, (int, float)) for value in item["observed"].values())
        assert all(isinstance(value, (int, float)) for value in item["expected"].values())
