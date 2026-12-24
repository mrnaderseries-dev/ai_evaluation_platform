"""Phase 2 — evidence integrity.

Covers the three P0 guarantees:

* one canonical digest is used when a bundle is created and when it is
  validated, so integrity checks actually agree;
* a subject whose evidence was not validated as valid/complete can never be
  allowed (the validation fields ``PolicySubject`` now carries are enforced);
* a declared baseline that produced no usable pass rate is blocked instead of
  silently skipping the regression comparison.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.policy.engine import (
    ExecutionStatus,
    PolicyOutcome,
    PolicySubject,
    evaluate_release_policy,
)
from ai_eval_platform.release.evidence_validator import (
    DatabaseEvidenceResolver,
    EvidenceIntegrityError,
    EvidenceIntegrityValidator,
)
from ai_eval_platform.storage.models import EvaluationResult, PolicyDecision

from tests.release.conftest import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    build_plan,
)
from tests.release.test_release_slice import correct_answers, make_service


def test_bundle_references_validate_with_the_same_digest(session_factory, seeded):
    """Creation and validation must use one field set, not two."""
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(plan, idempotency_key="integrity-1")

    snapshot = service.snapshot_from_bundle(result.bundle_id)
    assert snapshot.evidence_refs

    with session_factory() as session:
        validator = EvidenceIntegrityValidator(DatabaseEvidenceResolver(session))
        verified = validator.validate_all(snapshot.evidence_refs)

    assert verified == tuple(ref.content_hash for ref in snapshot.evidence_refs)


def test_tampering_with_a_result_is_detected_by_the_canonical_digest(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(plan, idempotency_key="integrity-2")

    snapshot = service.snapshot_from_bundle(result.bundle_id)
    reference = snapshot.evidence_refs[0]

    with session_factory() as session:
        row = session.get(EvaluationResult, reference.artifact_ref)
        assert row is not None
        row.score = (row.score or 0.0) + 0.5

    with session_factory() as session:
        validator = EvidenceIntegrityValidator(DatabaseEvidenceResolver(session))
        with pytest.raises(EvidenceIntegrityError, match="content hash mismatch"):
            validator.validate(reference)


def _subject(**overrides) -> PolicySubject:
    payload = dict(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id=CANDIDATE_VERSION,
        baseline_version_id=BASELINE_VERSION,
        total_cases=10,
        passed_cases=10,
        failed_cases=0,
        candidate_evidence_count=4,
        baseline_evidence_count=4,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
    )
    payload.update(overrides)
    return PolicySubject(**payload)


def test_invalid_evidence_validation_status_cannot_be_allowed():
    evaluation = evaluate_release_policy(
        _subject(
            evidence_validation_status="invalid",
            evidence_completeness_status="incomplete",
        ),
        1.0,
        1.0,
    )

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == "evidence_not_validated"
    assert set(evaluation.missing_requirements) == {
        "evidence.validated",
        "evidence.complete",
    }


def test_unproven_evidence_validation_defaults_to_blocked():
    """A caller that omits the validation fields cannot obtain ``allowed``."""
    subject = PolicySubject(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id=CANDIDATE_VERSION,
        baseline_version_id=BASELINE_VERSION,
        total_cases=10,
        passed_cases=10,
        failed_cases=0,
        candidate_evidence_count=4,
        baseline_evidence_count=4,
    )

    evaluation = evaluate_release_policy(subject, 1.0, 1.0)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == "evidence_not_validated"


def test_baseline_evidence_without_a_pass_rate_is_blocked():
    """Evidence rows exist, but the baseline yields no pass rate.

    The regression rule is skipped when either pass rate is ``None``; without
    this guard a baseline with no usable results would be treated as no
    regression rather than as missing evidence.
    """
    evaluation = evaluate_release_policy(_subject(), 1.0, None)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == "missing_required_evidence"
    assert "evidence.baseline" in evaluation.missing_requirements


def test_service_records_the_validated_evidence_status(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(plan, idempotency_key="integrity-3")

    with session_factory() as session:
        decision = session.get(PolicyDecision, result.decision_id)
        assert decision.details["evidence_validation_status"] == "valid"
        assert decision.details["evidence_completeness_status"] == "complete"

    assert result.outcome == "allowed"
