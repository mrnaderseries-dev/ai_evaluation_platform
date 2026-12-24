"""Phase 8 — the Expected Evaluation Matrix is derived, not hard-coded."""

from __future__ import annotations

import pytest

from ai_eval_platform.orchestration import (
    CI_COMPONENT_ID,
    MEMORY_GATE_COMPONENT_ID,
    RCA_COMPONENT_ID,
    RELATIONSHIP_COMPONENT_ID,
    STATISTICAL_COMPONENT_ID,
    OrchestrationRequirements,
    detector_component_id,
)
from ai_eval_platform.release import (
    ComponentKind,
    ExpectedComponent,
    MatrixValidationError,
)
from ai_eval_platform.release.matrix import build_expected_matrix
from ai_eval_platform.storage.repositories import (
    PersistedEvaluationMatrixRepository,
)
from ai_eval_platform.storage.models import utc_now

from tests.orchestration.conftest import (
    binding,
    make_orchestrator,
    requirements_for,
)
from tests.release.conftest import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
)
from tests.release.test_release_slice import correct_answers


def test_requirements_are_derived_from_plan_and_wiring(plan):
    requirement = requirements_for(plan, detectors=(binding("drift"),))

    components = requirement.components(plan)
    by_id = {component.component_id: component for component in components}

    assert set(by_id) == {
        detector_component_id("drift"),
        RELATIONSHIP_COMPONENT_ID,
        STATISTICAL_COMPONENT_ID,
        MEMORY_GATE_COMPONENT_ID,
    }
    assert by_id[STATISTICAL_COMPONENT_ID].dependency_keys == (
        detector_component_id("drift"),
        f"evaluation:{BASELINE_VERSION}:{DATASET_VERSION_ID}",
        f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}",
    )
    assert RCA_COMPONENT_ID not in by_id
    assert CI_COMPONENT_ID not in by_id
    assert requirement.reasons[STATISTICAL_COMPONENT_ID]
    assert "CI" in requirement.reasons[CI_COMPONENT_ID]


def test_risk_bearing_change_requires_rca(plan):
    risky = plan.model_copy(update={"metadata": {"change_kind": "regression"}})
    requirement = requirements_for(risky, detectors=(binding("drift"),))

    assert requirement.require_rca is True

    by_id = {
        component.component_id: component
        for component in requirement.components(risky)
    }

    assert by_id[RCA_COMPONENT_ID].kind is ComponentKind.RCA
    assert by_id[RCA_COMPONENT_ID].required is True
    assert set(by_id[RCA_COMPONENT_ID].dependency_keys) == {
        detector_component_id("drift"),
        RELATIONSHIP_COMPONENT_ID,
        STATISTICAL_COMPONENT_ID,
        MEMORY_GATE_COMPONENT_ID,
    }


def test_optional_ci_component_is_declared_but_not_required(plan):
    requirement = OrchestrationRequirements.for_plan(
        plan, declare_ci=True, require_ci=False
    )

    ci = {
        component.component_id: component
        for component in requirement.components(plan)
    }[CI_COMPONENT_ID]

    assert ci.required is False


def test_ci_cannot_be_required_without_being_declared():
    with pytest.raises(ValueError, match="declare_ci"):
        OrchestrationRequirements(declare_ci=False, require_ci=True)


def test_duplicate_detector_names_are_rejected():
    with pytest.raises(ValueError, match="unique"):
        OrchestrationRequirements(detector_names=("drift", "drift"))


def test_matrix_is_persisted_with_the_declared_components(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )

    result = orchestrator.run(plan, idempotency_key="matrix-1")

    with session_factory() as session:
        row = PersistedEvaluationMatrixRepository(session).get_for_execution(
            result.execution_id
        )

    assert row is not None
    component_ids = {item["component_id"] for item in row.components}

    assert component_ids == {
        detector_component_id("drift"),
        RELATIONSHIP_COMPONENT_ID,
        STATISTICAL_COMPONENT_ID,
        MEMORY_GATE_COMPONENT_ID,
        f"evaluation:{BASELINE_VERSION}:{DATASET_VERSION_ID}",
        f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}",
    }


def test_component_ids_must_be_unique_in_the_matrix(plan):
    colliding = ExpectedComponent(
        component_id=f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}",
        kind=ComponentKind.ANALYSIS,
        description="Collides with a derived evaluation component.",
    )

    with pytest.raises(MatrixValidationError, match="collides"):
        build_expected_matrix(
            plan,
            execution_id="exec-1",
            created_at=utc_now(),
            extra_components=(colliding,),
            policy_content_hash="0" * 64,
        )


def test_unknown_dependency_is_rejected(plan):
    broken = ExpectedComponent(
        component_id="rca",
        kind=ComponentKind.RCA,
        dependency_keys=("analysis:does-not-exist",),
        description="Depends on work that was never expected.",
    )

    with pytest.raises(MatrixValidationError, match="unknown dependency"):
        build_expected_matrix(
            plan,
            execution_id="exec-1",
            created_at=utc_now(),
            extra_components=(broken,),
            policy_content_hash="0" * 64,
        )


def test_dependency_cycles_are_rejected(plan):
    first = ExpectedComponent(
        component_id="analysis:one",
        kind=ComponentKind.ANALYSIS,
        dependency_keys=("analysis:two",),
        description="Cycle participant.",
    )
    second = ExpectedComponent(
        component_id="analysis:two",
        kind=ComponentKind.ANALYSIS,
        dependency_keys=("analysis:one",),
        description="Cycle participant.",
    )

    with pytest.raises(MatrixValidationError, match="cycle"):
        build_expected_matrix(
            plan,
            execution_id="exec-1",
            created_at=utc_now(),
            extra_components=(first, second),
            policy_content_hash="0" * 64,
        )


def test_zero_finding_detector_gives_no_decision_shortfall(
    session_factory, seeded, plan
):
    """An empty detector result is a completed detection, not missing work."""
    orchestrator = make_orchestrator(
        session_factory,
        plan,
        detectors=(binding("drift", findings=0),),
        answers=correct_answers(),
    )

    result = orchestrator.run(plan, idempotency_key="matrix-2")

    states = orchestrator.component_states(result.execution_id)

    assert states[detector_component_id("drift")] == "succeeded_no_findings"
    assert result.release.outcome == "allowed"
