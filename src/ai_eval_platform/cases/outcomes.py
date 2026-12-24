"""Derive one case outcome from the separate measurement, judgment, verification and review axes.

This is the pure first-match table of ``docs/reports/R10_phase2b_plan.md``
section 11 (B3 to B5). It has no persistence; its only runtime caller is the
decision semantics 4.0.0 release evidence step. See ``docs/cases/case_outcomes.md``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from .classification import CaseClassification, ReviewRequirement, Risk

CASE_OUTCOME_VERSION = "case-outcome/1"


class CaseOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    INCONCLUSIVE = "INCONCLUSIVE"


class AgentExecution(StrEnum):
    COMPLETED = "COMPLETED"
    NO_OUTPUT = "NO_OUTPUT"
    FAILED = "FAILED"


class MeasurementStatus(StrEnum):
    MEASURED = "MEASURED"
    UNAVAILABLE = "UNAVAILABLE"
    ERROR = "ERROR"
    PARTIAL = "PARTIAL"


class ClaimVerdict(StrEnum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    AMBIGUOUS = "AMBIGUOUS"


class Judgment(StrEnum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    AMBIGUOUS = "AMBIGUOUS"
    NONE = "NONE"


class ContextEvidence(StrEnum):
    PRESENT = "PRESENT"
    ABSENT = "ABSENT"
    TRUNCATED_UNKNOWN = "TRUNCATED_UNKNOWN"


class VerificationStatus(StrEnum):
    VERIFIED_CORRECT = "VERIFIED_CORRECT"
    VERIFIED_INCORRECT = "VERIFIED_INCORRECT"
    NOT_VERIFIED = "NOT_VERIFIED"
    NOT_VERIFIABLE = "NOT_VERIFIABLE"
    NOT_REQUIRED = "NOT_REQUIRED"


class ReviewStatus(StrEnum):
    NOT_REQUIRED = "NOT_REQUIRED"
    PENDING = "PENDING"
    COMPLETED_PASS = "COMPLETED_PASS"
    COMPLETED_FAIL = "COMPLETED_FAIL"
    UNAVAILABLE = "UNAVAILABLE"
    EXPIRED = "EXPIRED"


class CaseOutcomeRule(StrEnum):
    AGENT_EXECUTION = "agent_execution"
    HUMAN_REVIEW = "human_review"
    TRUSTED_FAILURE = "trusted_failure"
    REVIEW_REQUIRED = "review_required"
    UNTRUSTED_MEASUREMENT = "untrusted_measurement"
    AMBIGUOUS_JUDGMENT = "ambiguous_judgment"
    VERIFICATION_INCOMPLETE = "verification_incomplete"
    ALL_PASSED = "all_passed"
    INDETERMINATE = "indeterminate"

    @property
    def row(self) -> int:
        return _RULE_ROWS[self]


_RULE_ROWS = {rule: index for index, rule in enumerate(CaseOutcomeRule, start=1)}


class CaseReasonCode(StrEnum):
    AGENT_NO_OUTPUT = "agent_no_output"
    AGENT_EXECUTION_FAILED = "agent_execution_failed"
    REVIEW_COMPLETED_PASS = "review_completed_pass"
    REVIEW_COMPLETED_FAIL = "review_completed_fail"
    REVIEW_OVERRIDES_DETERMINISTIC_FAILURE = "review_overrides_deterministic_failure"
    VERIFICATION_INCORRECT = "verification_incorrect"
    JUDGMENT_NOT_SUPPORTED = "judgment_not_supported"
    JUDGMENT_CONTRADICTED = "judgment_contradicted"
    REVIEW_REQUIRED_HIGH_RISK = "review_required_high_risk"
    REVIEW_REQUIRED_GENERAL = "review_required_general"
    REVIEW_REQUIRED_EXPERT = "review_required_expert"
    REVIEW_REQUESTED = "review_requested"
    REVIEW_PENDING = "review_pending"
    REVIEWER_UNAVAILABLE = "reviewer_unavailable"
    REVIEW_EXPIRED = "review_expired"
    MEASUREMENT_ERROR = "measurement_error"
    MEASUREMENT_UNAVAILABLE = "measurement_unavailable"
    MEASUREMENT_PARTIAL = "measurement_partial"
    CONTEXT_EVIDENCE_ABSENT = "context_evidence_absent"
    CONTEXT_EVIDENCE_TRUNCATED_UNKNOWN = "context_evidence_truncated_unknown"
    JUDGE_NOT_VALIDATED = "judge_not_validated"
    JUDGMENT_MISSING = "judgment_missing"
    JUDGMENT_AMBIGUOUS = "judgment_ambiguous"
    VERIFICATION_NOT_RUN = "verification_not_run"
    VERIFICATION_NOT_POSSIBLE = "verification_not_possible"
    ALL_CHECKS_PASSED = "all_checks_passed"
    CORRECTNESS_NOT_VERIFIED = "correctness_not_verified"
    NO_PASSING_EVIDENCE = "no_passing_evidence"


_OUTSTANDING_REVIEW = frozenset({ReviewStatus.PENDING, ReviewStatus.UNAVAILABLE, ReviewStatus.EXPIRED})

_MEASUREMENT_CODES = {
    MeasurementStatus.ERROR: CaseReasonCode.MEASUREMENT_ERROR,
    MeasurementStatus.UNAVAILABLE: CaseReasonCode.MEASUREMENT_UNAVAILABLE,
    MeasurementStatus.PARTIAL: CaseReasonCode.MEASUREMENT_PARTIAL,
}

_CONTEXT_CODES = {
    ContextEvidence.ABSENT: CaseReasonCode.CONTEXT_EVIDENCE_ABSENT,
    ContextEvidence.TRUNCATED_UNKNOWN: CaseReasonCode.CONTEXT_EVIDENCE_TRUNCATED_UNKNOWN,
}


def _require(value: object, kind: type, name: str) -> None:
    if not isinstance(value, kind):
        raise TypeError(f"{name} must be a {kind.__name__}; got {type(value).__name__}.")


def _require_bool(value: object, name: str) -> None:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool; got {type(value).__name__}.")


@dataclass(frozen=True)
class CaseEvidence:
    """Everything one classified case contributes to its outcome.

    ``claim_verdicts`` come from a support judge that produced a reading;
    ``judge_validated`` says whether that judge is validated. The
    ``verification_status`` axis is the deterministic reference or derivation
    check, so ``VERIFIED_INCORRECT`` is a trusted failure.
    """

    classification: CaseClassification
    agent_execution: AgentExecution
    measurement_status: MeasurementStatus
    judgment_required: bool
    judge_validated: bool
    claim_verdicts: tuple[ClaimVerdict, ...]
    context_evidence: ContextEvidence
    verification_status: VerificationStatus
    review_status: ReviewStatus
    reviewer_available: bool

    def __post_init__(self) -> None:
        _require(self.classification, CaseClassification, "classification")
        _require(self.agent_execution, AgentExecution, "agent_execution")
        _require(self.measurement_status, MeasurementStatus, "measurement_status")
        _require_bool(self.judgment_required, "judgment_required")
        _require_bool(self.judge_validated, "judge_validated")
        if type(self.claim_verdicts) is not tuple or not all(
            isinstance(verdict, ClaimVerdict) for verdict in self.claim_verdicts
        ):
            raise TypeError("claim_verdicts must be a tuple of ClaimVerdict.")
        _require(self.context_evidence, ContextEvidence, "context_evidence")
        _require(self.verification_status, VerificationStatus, "verification_status")
        _require(self.review_status, ReviewStatus, "review_status")
        _require_bool(self.reviewer_available, "reviewer_available")


@dataclass(frozen=True)
class CaseOutcomeResult:
    outcome: CaseOutcome
    rule: CaseOutcomeRule
    judgment: Judgment
    reason_codes: tuple[CaseReasonCode, ...]
    version: str = CASE_OUTCOME_VERSION


def aggregate_judgment(claim_verdicts: Iterable[ClaimVerdict]) -> Judgment:
    verdicts = set(claim_verdicts)
    if ClaimVerdict.CONTRADICTED in verdicts:
        return Judgment.CONTRADICTED
    if ClaimVerdict.NOT_SUPPORTED in verdicts:
        return Judgment.NOT_SUPPORTED
    if ClaimVerdict.AMBIGUOUS in verdicts:
        return Judgment.AMBIGUOUS
    if verdicts:
        return Judgment.SUPPORTED
    return Judgment.NONE


def _result(outcome: CaseOutcome, rule: CaseOutcomeRule, judgment: Judgment, codes: Iterable[CaseReasonCode]) -> CaseOutcomeResult:
    return CaseOutcomeResult(
        outcome=outcome,
        rule=rule,
        judgment=judgment,
        reason_codes=tuple(sorted(set(codes))),
    )


def _review_requirement_codes(classification: CaseClassification) -> list[CaseReasonCode]:
    if not classification.review_required:
        return [CaseReasonCode.REVIEW_REQUESTED]
    high_risk = classification.risk is Risk.HIGH
    codes = [CaseReasonCode.REVIEW_REQUIRED_HIGH_RISK] if high_risk else []
    if classification.review_requirement is ReviewRequirement.EXPERT:
        codes.append(CaseReasonCode.REVIEW_REQUIRED_EXPERT)
    elif not high_risk:
        codes.append(CaseReasonCode.REVIEW_REQUIRED_GENERAL)
    return codes


def derive_case_outcome(evidence: CaseEvidence) -> CaseOutcomeResult:
    """The single outcome of a classified case; the first matching row decides."""
    _require(evidence, CaseEvidence, "evidence")
    classification = evidence.classification
    verdicts = set(evidence.claim_verdicts)
    judgment = aggregate_judgment(verdicts)
    judge_consulted = evidence.judgment_required or bool(verdicts)
    judge_trusted = evidence.judge_validated and evidence.context_evidence is ContextEvidence.PRESENT

    trusted_failures = []
    if evidence.verification_status is VerificationStatus.VERIFIED_INCORRECT:
        trusted_failures.append(CaseReasonCode.VERIFICATION_INCORRECT)
    if judge_trusted and ClaimVerdict.NOT_SUPPORTED in verdicts:
        trusted_failures.append(CaseReasonCode.JUDGMENT_NOT_SUPPORTED)
    if judge_trusted and ClaimVerdict.CONTRADICTED in verdicts:
        trusted_failures.append(CaseReasonCode.JUDGMENT_CONTRADICTED)

    if evidence.agent_execution is AgentExecution.NO_OUTPUT:
        return _result(CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.AGENT_EXECUTION, judgment, [CaseReasonCode.AGENT_NO_OUTPUT])
    if evidence.agent_execution is AgentExecution.FAILED:
        return _result(
            CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.AGENT_EXECUTION, judgment, [CaseReasonCode.AGENT_EXECUTION_FAILED]
        )

    if evidence.review_status is ReviewStatus.COMPLETED_PASS:
        codes = [CaseReasonCode.REVIEW_COMPLETED_PASS, *trusted_failures]
        if CaseReasonCode.VERIFICATION_INCORRECT in trusted_failures:
            codes.append(CaseReasonCode.REVIEW_OVERRIDES_DETERMINISTIC_FAILURE)
        return _result(CaseOutcome.PASS, CaseOutcomeRule.HUMAN_REVIEW, judgment, codes)
    if evidence.review_status is ReviewStatus.COMPLETED_FAIL:
        return _result(
            CaseOutcome.FAIL, CaseOutcomeRule.HUMAN_REVIEW, judgment, [CaseReasonCode.REVIEW_COMPLETED_FAIL, *trusted_failures]
        )

    if trusted_failures:
        return _result(CaseOutcome.FAIL, CaseOutcomeRule.TRUSTED_FAILURE, judgment, trusted_failures)

    if classification.review_required or evidence.review_status in _OUTSTANDING_REVIEW:
        codes = _review_requirement_codes(classification)
        if evidence.review_status is ReviewStatus.EXPIRED:
            codes.append(CaseReasonCode.REVIEW_EXPIRED)
            return _result(CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.REVIEW_REQUIRED, judgment, codes)
        if evidence.review_status is ReviewStatus.UNAVAILABLE or not evidence.reviewer_available:
            codes.append(CaseReasonCode.REVIEWER_UNAVAILABLE)
            return _result(CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.REVIEW_REQUIRED, judgment, codes)
        if evidence.review_status is ReviewStatus.PENDING:
            codes.append(CaseReasonCode.REVIEW_PENDING)
        return _result(CaseOutcome.REVIEW_REQUIRED, CaseOutcomeRule.REVIEW_REQUIRED, judgment, codes)

    untrusted = []
    if evidence.measurement_status is not MeasurementStatus.MEASURED:
        untrusted.append(_MEASUREMENT_CODES[evidence.measurement_status])
    if judge_consulted:
        if evidence.context_evidence is not ContextEvidence.PRESENT:
            untrusted.append(_CONTEXT_CODES[evidence.context_evidence])
        if not evidence.judge_validated:
            untrusted.append(CaseReasonCode.JUDGE_NOT_VALIDATED)
        if evidence.judgment_required and not verdicts:
            untrusted.append(CaseReasonCode.JUDGMENT_MISSING)
    if untrusted:
        return _result(CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.UNTRUSTED_MEASUREMENT, judgment, untrusted)

    if judgment is Judgment.AMBIGUOUS:
        if evidence.reviewer_available:
            return _result(
                CaseOutcome.REVIEW_REQUIRED, CaseOutcomeRule.AMBIGUOUS_JUDGMENT, judgment, [CaseReasonCode.JUDGMENT_AMBIGUOUS]
            )
        return _result(
            CaseOutcome.INCONCLUSIVE,
            CaseOutcomeRule.AMBIGUOUS_JUDGMENT,
            judgment,
            [CaseReasonCode.JUDGMENT_AMBIGUOUS, CaseReasonCode.REVIEWER_UNAVAILABLE],
        )

    verified = evidence.verification_status is VerificationStatus.VERIFIED_CORRECT
    verification_required = classification.verification_possible or classification.risk is not Risk.LOW
    if verification_required and not verified:
        code = (
            CaseReasonCode.VERIFICATION_NOT_POSSIBLE
            if not classification.verification_possible
            or evidence.verification_status is VerificationStatus.NOT_VERIFIABLE
            else CaseReasonCode.VERIFICATION_NOT_RUN
        )
        return _result(CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.VERIFICATION_INCOMPLETE, judgment, [code])

    if verified or judgment is Judgment.SUPPORTED:
        codes = [CaseReasonCode.ALL_CHECKS_PASSED]
        if not verified:
            codes.append(CaseReasonCode.CORRECTNESS_NOT_VERIFIED)
        return _result(CaseOutcome.PASS, CaseOutcomeRule.ALL_PASSED, judgment, codes)

    return _result(CaseOutcome.INCONCLUSIVE, CaseOutcomeRule.INDETERMINATE, judgment, [CaseReasonCode.NO_PASSING_EVIDENCE])


__all__ = [
    "CASE_OUTCOME_VERSION",
    "AgentExecution",
    "CaseEvidence",
    "CaseOutcome",
    "CaseOutcomeResult",
    "CaseOutcomeRule",
    "CaseReasonCode",
    "ClaimVerdict",
    "ContextEvidence",
    "Judgment",
    "MeasurementStatus",
    "ReviewStatus",
    "VerificationStatus",
    "aggregate_judgment",
    "derive_case_outcome",
]
