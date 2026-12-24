"""The pure case-outcome function: amended table B3, axes B4, review states B5."""

from __future__ import annotations

import ast
import itertools
import pathlib
from dataclasses import FrozenInstanceError, replace

import pytest

from ai_eval_platform.cases.classification import (
    CaseClassification,
    ReviewRequirement,
    Risk,
)
from ai_eval_platform.cases.outcomes import (
    CASE_OUTCOME_VERSION,
    AgentExecution,
    CaseEvidence,
    CaseOutcome,
    CaseOutcomeRule,
    CaseReasonCode,
    ClaimVerdict,
    ContextEvidence,
    Judgment,
    MeasurementStatus,
    ReviewStatus,
    VerificationStatus,
    aggregate_judgment,
    derive_case_outcome,
)

R = CaseReasonCode

LOW_PLAIN = CaseClassification(Risk.LOW, False, False, ReviewRequirement.NONE)
MEDIUM_REF = CaseClassification(Risk.MEDIUM, True, False, ReviewRequirement.NONE)
HIGH_REF = CaseClassification(Risk.HIGH, True, False, ReviewRequirement.NONE)


def evidence(**overrides) -> CaseEvidence:
    fields = dict(
        classification=MEDIUM_REF,
        agent_execution=AgentExecution.COMPLETED,
        measurement_status=MeasurementStatus.MEASURED,
        judgment_required=True,
        judge_validated=True,
        claim_verdicts=(ClaimVerdict.SUPPORTED,),
        context_evidence=ContextEvidence.PRESENT,
        verification_status=VerificationStatus.VERIFIED_CORRECT,
        review_status=ReviewStatus.NOT_REQUIRED,
        reviewer_available=False,
    )
    fields.update(overrides)
    return CaseEvidence(**fields)


def test_the_vocabularies_are_the_approved_ones():
    assert [item.value for item in CaseOutcome] == ["PASS", "FAIL", "REVIEW_REQUIRED", "INCONCLUSIVE"]
    assert {item.value for item in VerificationStatus} == {
        "VERIFIED_CORRECT",
        "VERIFIED_INCORRECT",
        "NOT_VERIFIED",
        "NOT_VERIFIABLE",
        "NOT_REQUIRED",
    }
    assert {item.value for item in ReviewStatus} == {
        "NOT_REQUIRED",
        "PENDING",
        "COMPLETED_PASS",
        "COMPLETED_FAIL",
        "UNAVAILABLE",
        "EXPIRED",
    }
    assert {item.value for item in ClaimVerdict} == {"SUPPORTED", "CONTRADICTED", "NOT_SUPPORTED", "AMBIGUOUS"}
    assert {item.value for item in Judgment} == {"SUPPORTED", "CONTRADICTED", "NOT_SUPPORTED", "AMBIGUOUS", "NONE"}
    assert {item.value for item in MeasurementStatus} == {"MEASURED", "UNAVAILABLE", "ERROR", "PARTIAL"}
    assert {item.value for item in ContextEvidence} == {"PRESENT", "ABSENT", "TRUNCATED_UNKNOWN"}
    assert {item.value for item in AgentExecution} == {"COMPLETED", "NO_OUTPUT", "FAILED"}
    assert [rule.row for rule in CaseOutcomeRule] == list(range(1, 10))
    assert CASE_OUTCOME_VERSION == "case-outcome/1"


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        ((), Judgment.NONE),
        ((ClaimVerdict.SUPPORTED,), Judgment.SUPPORTED),
        ((ClaimVerdict.SUPPORTED, ClaimVerdict.AMBIGUOUS), Judgment.AMBIGUOUS),
        ((ClaimVerdict.AMBIGUOUS, ClaimVerdict.NOT_SUPPORTED), Judgment.NOT_SUPPORTED),
        ((ClaimVerdict.SUPPORTED, ClaimVerdict.CONTRADICTED), Judgment.CONTRADICTED),
        ((ClaimVerdict.NOT_SUPPORTED, ClaimVerdict.CONTRADICTED), Judgment.CONTRADICTED),
    ],
)
def test_claim_verdicts_aggregate_to_a_case_judgment(claims, expected):
    assert aggregate_judgment(claims) is expected


def test_row_1_no_agent_output_is_inconclusive():
    result = derive_case_outcome(
        evidence(agent_execution=AgentExecution.NO_OUTPUT, review_status=ReviewStatus.COMPLETED_FAIL)
    )
    assert (result.outcome, result.rule, result.reason_codes) == (
        CaseOutcome.INCONCLUSIVE,
        CaseOutcomeRule.AGENT_EXECUTION,
        (R.AGENT_NO_OUTPUT,),
    )


def test_row_1_an_agent_execution_failure_is_inconclusive():
    result = derive_case_outcome(
        evidence(agent_execution=AgentExecution.FAILED, verification_status=VerificationStatus.VERIFIED_INCORRECT)
    )
    assert (result.outcome, result.rule) == (CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.AGENT_EXECUTION)
    assert result.reason_codes == (R.AGENT_EXECUTION_FAILED,)


def test_row_2_a_completed_review_pass_overrides_the_judge():
    result = derive_case_outcome(
        evidence(
            classification=HIGH_REF,
            claim_verdicts=(ClaimVerdict.NOT_SUPPORTED,),
            review_status=ReviewStatus.COMPLETED_PASS,
        )
    )
    assert (result.outcome, result.rule) == (CaseOutcome.PASS, CaseOutcomeRule.HUMAN_REVIEW)
    assert R.REVIEW_COMPLETED_PASS in result.reason_codes
    assert R.JUDGMENT_NOT_SUPPORTED in result.reason_codes


def test_row_2_a_completed_review_fail_overrides_a_passing_case():
    result = derive_case_outcome(evidence(review_status=ReviewStatus.COMPLETED_FAIL))
    assert (result.outcome, result.rule, result.reason_codes) == (
        CaseOutcome.FAIL,
        CaseOutcomeRule.HUMAN_REVIEW,
        (R.REVIEW_COMPLETED_FAIL,),
    )


def test_row_2_a_review_that_contradicts_a_deterministic_failure_keeps_both():
    result = derive_case_outcome(
        evidence(verification_status=VerificationStatus.VERIFIED_INCORRECT, review_status=ReviewStatus.COMPLETED_PASS)
    )
    assert result.outcome is CaseOutcome.PASS
    assert set(result.reason_codes) == {
        R.REVIEW_COMPLETED_PASS,
        R.VERIFICATION_INCORRECT,
        R.REVIEW_OVERRIDES_DETERMINISTIC_FAILURE,
    }


def test_row_3_a_deterministic_reference_mismatch_fails():
    result = derive_case_outcome(evidence(verification_status=VerificationStatus.VERIFIED_INCORRECT))
    assert (result.outcome, result.rule, result.reason_codes) == (
        CaseOutcome.FAIL,
        CaseOutcomeRule.TRUSTED_FAILURE,
        (R.VERIFICATION_INCORRECT,),
    )


@pytest.mark.parametrize(
    ("verdict", "code"),
    [(ClaimVerdict.NOT_SUPPORTED, R.JUDGMENT_NOT_SUPPORTED), (ClaimVerdict.CONTRADICTED, R.JUDGMENT_CONTRADICTED)],
)
def test_row_3_a_validated_judge_failure_fails(verdict, code):
    result = derive_case_outcome(evidence(claim_verdicts=(ClaimVerdict.SUPPORTED, verdict)))
    assert (result.outcome, result.rule, result.reason_codes) == (CaseOutcome.FAIL, CaseOutcomeRule.TRUSTED_FAILURE, (code,))


def test_row_3_both_judge_failures_are_recorded():
    result = derive_case_outcome(evidence(claim_verdicts=(ClaimVerdict.CONTRADICTED, ClaimVerdict.NOT_SUPPORTED)))
    assert result.outcome is CaseOutcome.FAIL
    assert result.judgment is Judgment.CONTRADICTED
    assert set(result.reason_codes) == {R.JUDGMENT_CONTRADICTED, R.JUDGMENT_NOT_SUPPORTED}


def test_row_3_an_error_or_an_unvalidated_judge_elsewhere_does_not_hide_a_trusted_failure():
    result = derive_case_outcome(
        evidence(
            verification_status=VerificationStatus.VERIFIED_INCORRECT,
            measurement_status=MeasurementStatus.ERROR,
            judge_validated=False,
            claim_verdicts=(ClaimVerdict.AMBIGUOUS,),
            context_evidence=ContextEvidence.TRUNCATED_UNKNOWN,
        )
    )
    assert (result.outcome, result.rule) == (CaseOutcome.FAIL, CaseOutcomeRule.TRUSTED_FAILURE)


def test_row_3_a_trusted_failure_on_a_high_risk_case_fails_without_a_reviewer():
    result = derive_case_outcome(
        evidence(classification=HIGH_REF, claim_verdicts=(ClaimVerdict.NOT_SUPPORTED,), reviewer_available=False)
    )
    assert (result.outcome, result.rule) == (CaseOutcome.FAIL, CaseOutcomeRule.TRUSTED_FAILURE)


@pytest.mark.parametrize(
    ("classification", "code"),
    [
        (HIGH_REF, R.REVIEW_REQUIRED_HIGH_RISK),
        (CaseClassification(Risk.LOW, True, False, ReviewRequirement.GENERAL), R.REVIEW_REQUIRED_GENERAL),
        (CaseClassification(Risk.MEDIUM, True, False, ReviewRequirement.EXPERT), R.REVIEW_REQUIRED_EXPERT),
    ],
)
def test_row_4_a_required_review_with_a_reviewer_is_review_required(classification, code):
    result = derive_case_outcome(evidence(classification=classification, reviewer_available=True))
    assert (result.outcome, result.rule, result.reason_codes) == (
        CaseOutcome.REVIEW_REQUIRED,
        CaseOutcomeRule.REVIEW_REQUIRED,
        (code,),
    )


def test_row_4_a_pending_review_is_review_required():
    result = derive_case_outcome(
        evidence(classification=HIGH_REF, review_status=ReviewStatus.PENDING, reviewer_available=True)
    )
    assert result.outcome is CaseOutcome.REVIEW_REQUIRED
    assert set(result.reason_codes) == {R.REVIEW_REQUIRED_HIGH_RISK, R.REVIEW_PENDING}


def test_row_4_a_required_review_without_a_reviewer_is_inconclusive():
    result = derive_case_outcome(evidence(classification=HIGH_REF, reviewer_available=False))
    assert (result.outcome, result.rule) == (CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.REVIEW_REQUIRED)
    assert set(result.reason_codes) == {R.REVIEW_REQUIRED_HIGH_RISK, R.REVIEWER_UNAVAILABLE}


@pytest.mark.parametrize(
    ("status", "code"),
    [(ReviewStatus.UNAVAILABLE, R.REVIEWER_UNAVAILABLE), (ReviewStatus.EXPIRED, R.REVIEW_EXPIRED)],
)
def test_row_4_an_unavailable_or_expired_review_is_inconclusive_even_with_a_reviewer(status, code):
    result = derive_case_outcome(evidence(classification=HIGH_REF, review_status=status, reviewer_available=True))
    assert (result.outcome, result.rule) == (CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.REVIEW_REQUIRED)
    assert code in result.reason_codes


def test_row_4_an_outstanding_review_on_a_case_that_needs_none_still_blocks_pass():
    result = derive_case_outcome(evidence(review_status=ReviewStatus.EXPIRED))
    assert (result.outcome, result.rule) == (CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.REVIEW_REQUIRED)
    assert set(result.reason_codes) == {R.REVIEW_REQUESTED, R.REVIEW_EXPIRED}


@pytest.mark.parametrize(
    ("overrides", "codes"),
    [
        ({"measurement_status": MeasurementStatus.ERROR}, {R.MEASUREMENT_ERROR}),
        ({"measurement_status": MeasurementStatus.UNAVAILABLE}, {R.MEASUREMENT_UNAVAILABLE}),
        ({"measurement_status": MeasurementStatus.PARTIAL}, {R.MEASUREMENT_PARTIAL}),
        ({"context_evidence": ContextEvidence.TRUNCATED_UNKNOWN}, {R.CONTEXT_EVIDENCE_TRUNCATED_UNKNOWN}),
        ({"context_evidence": ContextEvidence.ABSENT}, {R.CONTEXT_EVIDENCE_ABSENT}),
        ({"judge_validated": False}, {R.JUDGE_NOT_VALIDATED}),
        ({"claim_verdicts": ()}, {R.JUDGMENT_MISSING}),
    ],
)
def test_row_5_an_untrusted_required_measurement_is_inconclusive(overrides, codes):
    result = derive_case_outcome(evidence(**overrides))
    assert (result.outcome, result.rule) == (CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.UNTRUSTED_MEASUREMENT)
    assert set(result.reason_codes) == codes


def test_row_5_an_unvalidated_judge_cannot_be_ignored_even_when_not_required():
    result = derive_case_outcome(
        evidence(judgment_required=False, judge_validated=False, claim_verdicts=(ClaimVerdict.NOT_SUPPORTED,))
    )
    assert (result.outcome, result.rule) == (CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.UNTRUSTED_MEASUREMENT)
    assert result.reason_codes == (R.JUDGE_NOT_VALIDATED,)


def test_row_5_a_not_supported_claim_under_truncated_context_is_not_a_trusted_failure():
    result = derive_case_outcome(
        evidence(claim_verdicts=(ClaimVerdict.NOT_SUPPORTED,), context_evidence=ContextEvidence.TRUNCATED_UNKNOWN)
    )
    assert (result.outcome, result.rule) == (CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.UNTRUSTED_MEASUREMENT)


@pytest.mark.parametrize(
    ("available", "outcome", "codes"),
    [
        (True, CaseOutcome.REVIEW_REQUIRED, {R.JUDGMENT_AMBIGUOUS}),
        (False, CaseOutcome.INCONCLUSIVE, {R.JUDGMENT_AMBIGUOUS, R.REVIEWER_UNAVAILABLE}),
    ],
)
def test_row_6_an_ambiguous_judgment_goes_to_review_or_is_inconclusive(available, outcome, codes):
    result = derive_case_outcome(
        evidence(claim_verdicts=(ClaimVerdict.SUPPORTED, ClaimVerdict.AMBIGUOUS), reviewer_available=available)
    )
    assert (result.outcome, result.rule) == (outcome, CaseOutcomeRule.AMBIGUOUS_JUDGMENT)
    assert set(result.reason_codes) == codes


@pytest.mark.parametrize(
    ("classification", "status", "code"),
    [
        (MEDIUM_REF, VerificationStatus.NOT_VERIFIED, R.VERIFICATION_NOT_RUN),
        (MEDIUM_REF, VerificationStatus.NOT_REQUIRED, R.VERIFICATION_NOT_RUN),
        (MEDIUM_REF, VerificationStatus.NOT_VERIFIABLE, R.VERIFICATION_NOT_POSSIBLE),
        (CaseClassification(Risk.MEDIUM, False, False, ReviewRequirement.NONE), VerificationStatus.NOT_REQUIRED, R.VERIFICATION_NOT_POSSIBLE),
    ],
)
def test_row_7_required_verification_that_did_not_run_or_cannot_run_is_inconclusive(classification, status, code):
    result = derive_case_outcome(evidence(classification=classification, verification_status=status))
    assert (result.outcome, result.rule, result.reason_codes) == (
        CaseOutcome.INCONCLUSIVE,
        CaseOutcomeRule.VERIFICATION_INCOMPLETE,
        (code,),
    )


def test_row_8_everything_trusted_and_passing_is_pass():
    result = derive_case_outcome(evidence())
    assert (result.outcome, result.rule, result.reason_codes) == (
        CaseOutcome.PASS,
        CaseOutcomeRule.ALL_PASSED,
        (R.ALL_CHECKS_PASSED,),
    )
    assert result.version == CASE_OUTCOME_VERSION


def test_row_8_a_low_risk_unverifiable_case_passes_on_trusted_support_with_the_limitation_recorded():
    result = derive_case_outcome(
        evidence(classification=LOW_PLAIN, verification_status=VerificationStatus.NOT_VERIFIABLE)
    )
    assert (result.outcome, result.rule) == (CaseOutcome.PASS, CaseOutcomeRule.ALL_PASSED)
    assert set(result.reason_codes) == {R.ALL_CHECKS_PASSED, R.CORRECTNESS_NOT_VERIFIED}


def test_row_8_a_verified_case_without_a_judgment_requirement_passes():
    result = derive_case_outcome(evidence(judgment_required=False, claim_verdicts=()))
    assert (result.outcome, result.rule) == (CaseOutcome.PASS, CaseOutcomeRule.ALL_PASSED)


def test_row_9_nothing_positive_was_measured_is_inconclusive():
    result = derive_case_outcome(
        evidence(
            classification=LOW_PLAIN,
            judgment_required=False,
            claim_verdicts=(),
            verification_status=VerificationStatus.NOT_REQUIRED,
        )
    )
    assert (result.outcome, result.rule, result.reason_codes) == (
        CaseOutcome.INCONCLUSIVE,
        CaseOutcomeRule.INDETERMINATE,
        (R.NO_PASSING_EVIDENCE,),
    )


def test_the_loophole_a_claim_absent_from_context_fails_under_a_validated_judge():
    claim_absent_from_context = ClaimVerdict.NOT_SUPPORTED
    result = derive_case_outcome(
        evidence(
            classification=LOW_PLAIN,
            claim_verdicts=(ClaimVerdict.SUPPORTED, ClaimVerdict.SUPPORTED, claim_absent_from_context),
            judge_validated=True,
            context_evidence=ContextEvidence.PRESENT,
            verification_status=VerificationStatus.NOT_VERIFIABLE,
        )
    )
    assert result.outcome is CaseOutcome.FAIL
    assert result.outcome is not CaseOutcome.INCONCLUSIVE
    assert result.reason_codes == (R.JUDGMENT_NOT_SUPPORTED,)


def test_unclassified_cases_never_enter_the_table():
    with pytest.raises(TypeError, match="classification"):
        evidence(classification=None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"agent_execution": "COMPLETED"},
        {"measurement_status": "MEASURED"},
        {"judgment_required": 1},
        {"judge_validated": "true"},
        {"claim_verdicts": [ClaimVerdict.SUPPORTED]},
        {"claim_verdicts": ("SUPPORTED",)},
        {"context_evidence": "PRESENT"},
        {"verification_status": "VERIFIED_CORRECT"},
        {"review_status": "NOT_REQUIRED"},
        {"reviewer_available": None},
    ],
)
def test_inputs_are_typed_strictly(overrides):
    with pytest.raises(TypeError):
        evidence(**overrides)


def test_the_result_and_the_evidence_are_immutable():
    item = evidence()
    with pytest.raises(FrozenInstanceError):
        item.reviewer_available = True
    with pytest.raises(FrozenInstanceError):
        derive_case_outcome(item).outcome = CaseOutcome.FAIL


def test_the_module_imports_only_the_standard_library_and_the_cases_package():
    tree = ast.parse(pathlib.Path("src/ai_eval_platform/cases/outcomes.py").read_text(encoding="utf-8"))
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(("." * node.level) + (node.module or ""))
    assert modules <= {"__future__", "collections.abc", "dataclasses", "enum", "typing", ".classification"}


CASE_OUTCOME_STORAGE_FILES = frozenset({"src/ai_eval_platform/storage/repositories.py"})
CASE_OUTCOME_RELEASE_FILES = frozenset({"src/ai_eval_platform/release/case_outcome_evidence.py"})
RUNTIME_LAYERS = frozenset({"release", "policy", "api", "worker", "orchestration", "deployment", "evaluation"})


def test_only_the_4_0_0_release_evidence_step_calls_the_function_and_only_storage_persists_it():
    offenders = []
    for path in sorted(pathlib.Path("src/ai_eval_platform").rglob("*.py")):
        if path.parts[-2] == "cases" or "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if path.as_posix() in CASE_OUTCOME_STORAGE_FILES:
            assert "derive_case_outcome" not in text, path
            continue
        if path.as_posix() in CASE_OUTCOME_RELEASE_FILES:
            assert "derive_case_outcome(" in text, path
            continue
        if "cases.outcomes" in text or "derive_case_outcome" in text:
            offenders.append(str(path))
    assert offenders == []


def test_only_the_4_0_0_release_evidence_step_reads_or_writes_case_outcome_rows():
    offenders = []
    for path in sorted(pathlib.Path("src/ai_eval_platform").rglob("*.py")):
        if "__pycache__" in path.parts or len(path.parts) < 4 or path.parts[2] not in RUNTIME_LAYERS:
            continue
        text = path.read_text(encoding="utf-8")
        if path.as_posix() in CASE_OUTCOME_RELEASE_FILES:
            assert "CaseOutcomeRepository" in text, path
            continue
        if "CaseOutcomeRepository" in text or "PersistedCaseOutcome" in text:
            offenders.append(str(path))
    assert offenders == []


CLASSIFICATIONS = tuple(
    CaseClassification(risk, reference, derivable, requirement)
    for risk in Risk
    for reference in (False, True)
    for derivable in (False, True)
    for requirement in ReviewRequirement
)

CLAIM_SETS = tuple(
    tuple(verdict for verdict, present in zip(ClaimVerdict, mask) if present)
    for mask in itertools.product((False, True), repeat=len(ClaimVerdict))
)


def _oracle(e: CaseEvidence):
    """Table B3 read literally, as an independent first-match list."""
    claims = set(e.claim_verdicts)
    consulted = e.judgment_required or bool(claims)
    judge_trusted = e.judge_validated and e.context_evidence is ContextEvidence.PRESENT
    trusted_failure = e.verification_status is VerificationStatus.VERIFIED_INCORRECT or (
        judge_trusted and bool(claims & {ClaimVerdict.NOT_SUPPORTED, ClaimVerdict.CONTRADICTED})
    )
    review_needed = e.classification.review_required or e.review_status in (
        ReviewStatus.PENDING,
        ReviewStatus.UNAVAILABLE,
        ReviewStatus.EXPIRED,
    )
    reviewer_usable = e.reviewer_available and e.review_status not in (ReviewStatus.UNAVAILABLE, ReviewStatus.EXPIRED)
    untrusted = e.measurement_status is not MeasurementStatus.MEASURED or (
        consulted
        and (
            e.context_evidence is not ContextEvidence.PRESENT
            or not e.judge_validated
            or (e.judgment_required and not claims)
        )
    )
    ambiguous = ClaimVerdict.AMBIGUOUS in claims
    verification_required = e.classification.verification_possible or e.classification.risk is not Risk.LOW
    supported = bool(claims) and claims <= {ClaimVerdict.SUPPORTED}
    positive = e.verification_status is VerificationStatus.VERIFIED_CORRECT or supported

    table = [
        (e.agent_execution is not AgentExecution.COMPLETED, 1, CaseOutcome.INCONCLUSIVE),
        (e.review_status is ReviewStatus.COMPLETED_PASS, 2, CaseOutcome.PASS),
        (e.review_status is ReviewStatus.COMPLETED_FAIL, 2, CaseOutcome.FAIL),
        (trusted_failure, 3, CaseOutcome.FAIL),
        (review_needed and reviewer_usable, 4, CaseOutcome.REVIEW_REQUIRED),
        (review_needed, 4, CaseOutcome.INCONCLUSIVE),
        (untrusted, 5, CaseOutcome.INCONCLUSIVE),
        (ambiguous and e.reviewer_available, 6, CaseOutcome.REVIEW_REQUIRED),
        (ambiguous, 6, CaseOutcome.INCONCLUSIVE),
        (verification_required and e.verification_status is not VerificationStatus.VERIFIED_CORRECT, 7, CaseOutcome.INCONCLUSIVE),
        (positive, 8, CaseOutcome.PASS),
        (True, 9, CaseOutcome.INCONCLUSIVE),
    ]
    matched = [(row, outcome) for condition, row, outcome in table if condition]
    return matched[0], trusted_failure


AXES = tuple(
    itertools.product(
        AgentExecution,
        MeasurementStatus,
        CLAIM_SETS,
        (False, True),
        (False, True),
        ContextEvidence,
        VerificationStatus,
        ReviewStatus,
        (False, True),
    )
)


def _violations(item: CaseEvidence, result, row: int, outcome: CaseOutcome, trusted_failure: bool) -> list[str]:
    found = []
    if not isinstance(result.outcome, CaseOutcome) or (result.rule.row, result.outcome) != (row, outcome):
        found.append("table")
    if not result.reason_codes or result.reason_codes != tuple(sorted(set(result.reason_codes))):
        found.append("reason codes")
    if result.judgment is not aggregate_judgment(item.claim_verdicts):
        found.append("judgment")
    if item.review_status in (ReviewStatus.UNAVAILABLE, ReviewStatus.EXPIRED) and result.outcome is CaseOutcome.PASS:
        found.append("unavailable or expired review gave PASS")
    if (
        item.classification.risk is Risk.HIGH
        and result.outcome is CaseOutcome.PASS
        and item.review_status is not ReviewStatus.COMPLETED_PASS
    ):
        found.append("HIGH risk PASS without a completed review")
    if trusted_failure and not (result.rule.row in (1, 2) or (result.rule.row == 3 and result.outcome is CaseOutcome.FAIL)):
        found.append("a row other than 1 or 2 took precedence over a trusted failure")
    if (
        item.measurement_status is not MeasurementStatus.MEASURED
        and result.rule.row not in (1, 2, 4)
        and (result.outcome is CaseOutcome.PASS or (result.outcome is CaseOutcome.FAIL and not trusted_failure))
    ):
        found.append("an untrusted measurement decided PASS or FAIL")
    return found


def test_every_axis_combination_returns_exactly_one_table_outcome():
    failures: list[tuple[CaseEvidence, list[str]]] = []
    reached: set[CaseReasonCode] = set()
    combinations = 0

    for classification in CLASSIFICATIONS:
        for index, (
            agent_execution,
            measurement_status,
            claims,
            judge_validated,
            judgment_required,
            context_evidence,
            verification_status,
            review_status,
            reviewer_available,
        ) in enumerate(AXES):
            item = CaseEvidence(
                classification,
                agent_execution,
                measurement_status,
                judgment_required,
                judge_validated,
                claims,
                context_evidence,
                verification_status,
                review_status,
                reviewer_available,
            )
            result = derive_case_outcome(item)
            combinations += 1
            (row, outcome), trusted_failure = _oracle(item)
            found = _violations(item, result, row, outcome, trusted_failure)
            if index % 997 == 0 and derive_case_outcome(replace(item)) != result:
                found.append("not deterministic")
            if found and len(failures) < 20:
                failures.append((item, found))
            reached.update(result.reason_codes)

    assert failures == []
    assert combinations == 36 * 3 * 4 * 16 * 2 * 2 * 3 * 5 * 6 * 2
    assert reached == set(CaseReasonCode)
