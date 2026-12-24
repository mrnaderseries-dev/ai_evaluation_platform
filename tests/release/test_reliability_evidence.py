"""Reliability evidence annex integration tests.

These tests hold the annex to the distinction that matters most: evidence can be
present, unavailable, incomplete or advisory without becoming a release rule.
The existing policy outcomes must remain unchanged.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.datasets.lifecycle import compute_content_hash
from ai_eval_platform.release import CompletionBarrierError, ReleaseEvaluationService
from ai_eval_platform.release.evidence_validation import ValidatedEvidenceReport
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.reliability_evidence import (
    EvidenceAvailability,
    ReliabilityEvidenceError,
    ReliabilityEvidenceReport,
    assemble_reliability_evidence,
    verify_reliability_evidence,
)
from ai_eval_platform.storage.models import (
    DatasetVersion,
    EvaluationCase,
    PersistedEvidenceBundle,
    PolicyDecision,
)

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
    engine,
    seeded,
    session_factory,
)
from tests.release.test_release_slice import correct_answers, make_service


def _completed_execution(session_factory, answers=None):
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=answers or correct_answers()),
    )
    plan = build_plan()
    result = service.run(plan, idempotency_key="reliability-test")
    return service, plan, result


def _annex(service, result):
    snapshot = service.snapshot_from_bundle(result.bundle_id)
    raw = snapshot.context["reliability_evidence"]
    return snapshot, ReliabilityEvidenceReport.model_validate(raw)


def test_snapshot_and_decision_carry_the_same_verifiable_annex(
    session_factory, seeded
):
    service, _plan, result = _completed_execution(session_factory)

    snapshot, report = _annex(service, result)
    report.verify()

    assert report.execution_id == result.execution_id
    assert report.plan_id == result.plan_id
    assert report.content_hash == snapshot.context["reliability_evidence_hash"]
    assert report.dataset_quality[0].dataset_version_id == DATASET_VERSION_ID
    assert report.dataset_quality[0].content_hash_matches is True
    assert report.dataset_quality[0].quality.case_count == 10
    assert report.statistical.status is EvidenceAvailability.UNAVAILABLE
    assert report.statistical.comparison_count == 0
    assert report.monitoring.status is EvidenceAvailability.NOT_APPLICABLE
    assert report.evaluation.candidate_case_count == 10
    assert report.evaluation.baseline_case_count == 10
    assert report.baseline_management_status == "not_implemented"

    with session_factory() as session:
        decision = session.get(PolicyDecision, result.decision_id)

    assert decision is not None
    assert decision.details["reliability_evidence_hash"] == report.content_hash
    assert decision.details["reliability_evidence"]["execution_id"] == result.execution_id


def test_annex_assembly_is_deterministic_for_unchanged_persisted_state(
    session_factory, seeded
):
    service, plan, result = _completed_execution(session_factory)

    with session_factory() as session:
        report = assemble_reliability_evidence(
            session,
            execution_id=result.execution_id,
            plan=plan,
            matrix=None,
            component_states={},
            validation_report=ValidatedEvidenceReport(
                evidence_validation_status="valid",
                completeness_status="complete",
            ),
        )
        again = assemble_reliability_evidence(
            session,
            execution_id=result.execution_id,
            plan=plan,
            matrix=None,
            component_states={},
            validation_report=ValidatedEvidenceReport(
                evidence_validation_status="valid",
                completeness_status="complete",
            ),
        )

    assert report.content_hash == again.content_hash
    assert report.dataset_quality == again.dataset_quality


def test_dataset_tampering_after_the_snapshot_blocks_the_decision(
    session_factory, seeded
):
    service, _plan, result = _completed_execution(session_factory)

    with session_factory() as session:
        case = session.get(EvaluationCase, "case-1")
        case.expected_answer = "tampered reference"
        cases = list(
            session.query(EvaluationCase)
            .filter(EvaluationCase.dataset_version_id == DATASET_VERSION_ID)
            .all()
        )
        session.get(DatasetVersion, DATASET_VERSION_ID).content_hash = (
            compute_content_hash(cases)
        )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert f"reliability.dataset:{DATASET_VERSION_ID}" in (
        excinfo.value.unmet_requirements
    )


def test_quality_failure_is_reported_without_changing_release_semantics(
    session_factory, seeded
):
    # A finalized dataset can still contain a blank external identifier. That
    # is a quality FAIL, not a lifecycle failure, and the current policy does
    # not consume quality findings.
    with session_factory() as session:
        case = session.get(EvaluationCase, "case-10")
        case.external_case_id = ""
        cases = list(
            session.query(EvaluationCase)
            .filter(EvaluationCase.dataset_version_id == DATASET_VERSION_ID)
            .all()
        )
        session.get(DatasetVersion, DATASET_VERSION_ID).content_hash = (
            compute_content_hash(cases)
        )

    service, _plan, result = _completed_execution(session_factory)

    snapshot = service.snapshot_from_bundle(result.bundle_id)
    report = ReliabilityEvidenceReport.model_validate(
        snapshot.context["reliability_evidence"]
    )
    quality = report.dataset_quality[0].quality

    assert quality.overall_status.value == "fail"
    assert any(
        finding.check_id == "structural.blank_external_identifier"
        and finding.status.value == "fail"
        for finding in quality.findings
    )
    assert result.outcome == "allowed"


def test_annex_verification_reproduces_quality_from_current_content(
    session_factory, seeded
):
    service, _plan, result = _completed_execution(session_factory)
    _snapshot, report = _annex(service, result)

    with session_factory() as session:
        verify_reliability_evidence(session, report)

        case = session.get(EvaluationCase, "case-1")
        case.expected_answer = "changed"
        with pytest.raises(
            ReliabilityEvidenceError,
            match="can no longer support its quality evidence",
        ):
            verify_reliability_evidence(session, report)


def test_only_one_bundle_is_created_when_the_annex_is_read_again(
    session_factory, seeded
):
    service, _plan, result = _completed_execution(session_factory)

    first = service.snapshot_evidence(result.execution_id)
    second = service.snapshot_evidence(result.execution_id)

    assert first.bundle_id == second.bundle_id

    with session_factory() as session:
        bundles = list(session.query(PersistedEvidenceBundle).all())

    assert len(bundles) == 1
