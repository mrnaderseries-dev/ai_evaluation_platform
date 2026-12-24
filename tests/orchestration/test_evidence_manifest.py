"""Phase 8 — cumulative evidence manifest consumed by the barrier and policy."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.orchestration import detector_component_id
from ai_eval_platform.release import CompletionBarrierError
from ai_eval_platform.release.evidence_manifest import (
    manifest_content_hash,
    validate_manifest,
)
from ai_eval_platform.release.matrix import (
    ComponentKind,
    ComponentStatus,
    ExpectedComponent,
)
from ai_eval_platform.storage.models import (
    EvaluationComponentState,
    PersistedEvidenceBundle,
)

from tests.orchestration.conftest import binding, make_orchestrator


def _manifest(orchestrator, bundle_id: str) -> dict:
    snapshot = orchestrator.service.snapshot_from_bundle(bundle_id)
    manifest = snapshot.context["component_evidence_manifest"]
    assert isinstance(manifest, dict)
    return manifest


def test_manifest_covers_every_expected_component(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )

    result = orchestrator.run(plan, idempotency_key="manifest-1")
    manifest = _manifest(orchestrator, result.release.bundle_id)

    entries = {entry["component_id"]: entry for entry in manifest["entries"]}
    states = orchestrator.component_states(result.execution_id)

    assert set(entries) == set(states)
    assert manifest["complete"] is True
    assert manifest["unsatisfied_required_components"] == []
    assert manifest["execution_id"] == result.execution_id
    assert manifest["content_hash"] == manifest_content_hash(manifest)

    detector_entry = entries[detector_component_id("drift")]
    assert detector_entry["status"] == ComponentStatus.SUCCEEDED.value
    assert detector_entry["signal_ids"]
    assert detector_entry["evidence_hash"]
    assert detector_entry["attempt_count"] == 1
    assert detector_entry["input_fingerprint"]


def test_empty_output_is_recorded_not_treated_as_missing(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift", findings=0),)
    )

    result = orchestrator.run(plan, idempotency_key="manifest-2")
    manifest = _manifest(orchestrator, result.release.bundle_id)

    entries = {entry["component_id"]: entry for entry in manifest["entries"]}
    entry = entries[detector_component_id("drift")]

    assert entry["status"] == ComponentStatus.SUCCEEDED_NO_FINDINGS.value
    assert entry["result_ref"]
    assert entry["signal_ids"] == []
    assert manifest["complete"] is True


def test_evidence_from_every_stage_is_preserved_side_by_side(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory,
        plan,
        detectors=(binding("drift"),),
        require_rca=True,
    )

    result = orchestrator.run(plan, idempotency_key="manifest-3")
    manifest = _manifest(orchestrator, result.release.bundle_id)

    entries = {entry["component_id"]: entry for entry in manifest["entries"]}

    assert entries[detector_component_id("drift")]["signal_ids"]
    assert entries["analysis:statistical"]["evidence_references"]
    assert entries["rca"]["evidence_references"]

    # RCA adds its own evidence; it does not replace its sources.
    assert entries["rca"]["result_ref"] == f"rca:{result.execution_id}"
    assert entries[detector_component_id("drift")]["result_ref"]


def test_repeated_collection_does_not_duplicate_evidence(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )

    result = orchestrator.run(plan, idempotency_key="manifest-4")

    first = orchestrator.service.snapshot_evidence(result.execution_id)
    second = orchestrator.service.snapshot_evidence(result.execution_id)

    assert first.bundle_id == second.bundle_id

    with session_factory() as session:
        bundles = int(
            session.scalar(
                select(func.count()).select_from(PersistedEvidenceBundle)
            )
            or 0
        )

    assert bundles == 1


def test_evidence_changed_after_the_bundle_invalidates_the_decision(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )

    result = orchestrator.run(plan, idempotency_key="manifest-5")

    with session_factory() as session:
        state = session.scalar(
            select(EvaluationComponentState).where(
                EvaluationComponentState.component_id
                == detector_component_id("drift")
            )
        )
        # A later worker records a different output for the same component.
        state.evidence_hash = "f" * 64

    with pytest.raises(CompletionBarrierError) as excinfo:
        orchestrator.service.decide(result.release.bundle_id)

    assert "manifest.content" in excinfo.value.unmet_requirements


def test_manifest_rejects_a_different_execution_scope(seeded, plan):
    from ai_eval_platform.storage.models import utc_now
    from ai_eval_platform.release.matrix import build_expected_matrix

    matrix = build_expected_matrix(
        plan,
        execution_id="exec-a",
        created_at=utc_now(),
        extra_components=(
            ExpectedComponent(
                component_id="detector:x",
                kind=ComponentKind.DETECTOR,
                description="Detector.",
            ),
        ),
        policy_content_hash="0" * 64,
    )

    manifest = {
        "schema_version": "1.0",
        "matrix_id": matrix.matrix_id,
        "matrix_content_hash": matrix.content_hash,
        "plan_id": matrix.plan_id,
        "execution_id": "exec-b",
        "candidate_version_id": matrix.candidate_version_id,
        "baseline_version_id": matrix.baseline_version_id,
        "policy_version": matrix.policy_version,
        "policy_content_hash": matrix.policy_content_hash,
        "entries": [],
        "unsatisfied_required_components": ["detector:x"],
        "complete": False,
    }
    manifest["content_hash"] = manifest_content_hash(manifest)

    problems = validate_manifest(manifest, matrix)

    assert "manifest.execution" in problems
    assert "detector:x.manifest" in problems


def test_manifest_entry_status_tampering_is_detected():
    from ai_eval_platform.release.matrix import build_expected_matrix
    from ai_eval_platform.storage.models import utc_now
    from tests.release.conftest import build_plan

    matrix = build_expected_matrix(
        build_plan(),
        execution_id="exec-c",
        created_at=utc_now(),
        policy_content_hash="0" * 64,
    )

    manifest = {
        "schema_version": "1.0",
        "matrix_id": matrix.matrix_id,
        "matrix_content_hash": matrix.content_hash,
        "plan_id": matrix.plan_id,
        "execution_id": matrix.execution_id,
        "candidate_version_id": matrix.candidate_version_id,
        "baseline_version_id": matrix.baseline_version_id,
        "policy_version": matrix.policy_version,
        "policy_content_hash": matrix.policy_content_hash,
        "entries": [],
        "unsatisfied_required_components": [],
        "complete": True,
    }
    manifest["content_hash"] = manifest_content_hash(manifest)

    # Edit a required claim without re-hashing: the digest no longer matches.
    manifest["complete"] = False

    assert "manifest.content_hash" in validate_manifest(manifest, matrix)
