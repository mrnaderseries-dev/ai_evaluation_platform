"""Phase 3 — Expected Evaluation Matrix and completion barrier.

The barrier must be enforced by persisted state, not by call order:

* the matrix exists before the executor runs;
* a missing, failed or externally-asserted component keeps the policy engine
  unreachable;
* a matrix cannot be altered after execution;
* the decision is refused when the matrix was declared under a different
  policy version.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.release import (
    ComponentKind,
    CompletionBarrierError,
    ExpectedComponent,
    MatrixValidationError,
    ReleaseEvaluationService,
    ReleaseExecutionError,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.matrix import matrix_content_hash
from ai_eval_platform.storage.models import (
    EvaluationComponentState,
    PersistedEvaluationMatrix,
    PersistedEvidenceBundle,
    PolicyDecision,
)
from ai_eval_platform.storage.repositories import (
    PersistedEvaluationMatrixRepository,
)

from tests.release.conftest import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
)
from tests.release.test_release_slice import CandidateOnlyExecutor, correct_answers


def make_service(session_factory, *, executor=None, rules=None, extra=()):
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=executor or FixtureAgentExecutor(answers=correct_answers()),
        extra_required_components=extra,
        **({"rules": rules} if rules is not None else {}),
    )


def count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


class MatrixObservingExecutor:
    """Records the matrix that existed when execution started."""

    def __init__(self):
        self.seen_component_ids: set[str] | None = None
        self._inner = FixtureAgentExecutor(answers=correct_answers())

    def execute(self, *, plan, execution_id, session_factory):
        with session_factory() as session:
            matrix = PersistedEvaluationMatrixRepository(
                session
            ).get_for_execution(execution_id)
            assert matrix is not None, "matrix must exist before execution"
            self.seen_component_ids = {
                component["component_id"] for component in matrix.components
            }

        return self._inner.execute(
            plan=plan,
            execution_id=execution_id,
            session_factory=session_factory,
        )


def test_matrix_is_persisted_before_the_executor_runs(session_factory, seeded):
    executor = MatrixObservingExecutor()
    service = make_service(session_factory, executor=executor)

    service.run(build_plan(), idempotency_key="bar-1")

    assert executor.seen_component_ids == {
        f"evaluation:{BASELINE_VERSION}:{DATASET_VERSION_ID}",
        f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}",
    }


def test_missing_baseline_component_blocks_the_decision(session_factory, seeded):
    plan = build_plan()
    service = make_service(
        session_factory, executor=CandidateOnlyExecutor(answers=correct_answers())
    )
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="bar-2")

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.assert_completion_barrier(execution.execution_id)

    assert any(
        requirement.startswith(f"evaluation:{BASELINE_VERSION}:")
        for requirement in excinfo.value.unmet_requirements
    )

    # ``run`` refuses before any bundle or decision exists.
    with pytest.raises(CompletionBarrierError):
        service.run(plan, idempotency_key="bar-2b")

    assert count(session_factory, PersistedEvidenceBundle) == 0
    assert count(session_factory, PolicyDecision) == 0


def test_altered_matrix_is_rejected_before_the_decision(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory)
    result = service.run(plan, idempotency_key="bar-3")

    with session_factory() as session:
        matrix = session.scalar(
            select(PersistedEvaluationMatrix).where(
                PersistedEvaluationMatrix.execution_id == result.execution_id
            )
        )
        assert matrix is not None
        matrix.components = [
            component
            for component in matrix.components
            if component["component_id"]
            != f"evaluation:{BASELINE_VERSION}:{DATASET_VERSION_ID}"
        ]

    with pytest.raises(MatrixValidationError, match="content hash mismatch"):
        service.decide(result.bundle_id)


def test_external_required_component_must_succeed_with_a_result(
    session_factory, seeded
):
    ci_component = ExpectedComponent(
        component_id="ci_cd:build",
        kind=ComponentKind.CI_CD,
        required=True,
        description="The CI build that gates the candidate must succeed.",
    )
    plan = build_plan()
    service = make_service(session_factory, extra=(ci_component,))
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="bar-4")

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.assert_completion_barrier(execution.execution_id)

    assert "ci_cd:build.succeeded" in excinfo.value.unmet_requirements

    with pytest.raises(ReleaseExecutionError, match="must reference the result"):
        service.record_component_result(
            execution_id=execution.execution_id,
            component_id="ci_cd:build",
            status="succeeded",
        )

    service.record_component_result(
        execution_id=execution.execution_id,
        component_id="ci_cd:build",
        status="succeeded",
        result_ref="ci-build-42",
    )

    service.assert_completion_barrier(execution.execution_id)

    bundle = service.snapshot_evidence(execution.execution_id)
    decision = service.decide(bundle.bundle_id)

    assert decision.outcome == "allowed"


def test_skipped_external_component_blocks_the_decision(session_factory, seeded):
    ci_component = ExpectedComponent(
        component_id="ci_cd:build",
        kind=ComponentKind.CI_CD,
        required=True,
        description="The CI build that gates the candidate must succeed.",
    )
    plan = build_plan()
    service = make_service(session_factory, extra=(ci_component,))
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="bar-5")

    service.record_component_result(
        execution_id=execution.execution_id,
        component_id="ci_cd:build",
        status="skipped",
        error_message="CI was skipped by configuration.",
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.assert_completion_barrier(execution.execution_id)

    assert "ci_cd:build.succeeded" in excinfo.value.unmet_requirements


def test_evaluation_component_outcome_cannot_be_recorded_externally(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory)
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="bar-6")

    with pytest.raises(ReleaseExecutionError, match="derived from persisted"):
        service.record_component_result(
            execution_id=execution.execution_id,
            component_id=(
                f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}"
            ),
            status="succeeded",
            result_ref="fabricated-run",
        )


def test_component_evidence_hash_tampering_is_detected(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory)
    result = service.run(plan, idempotency_key="bar-7")

    with session_factory() as session:
        state = session.scalar(
            select(EvaluationComponentState).where(
                EvaluationComponentState.component_id
                == f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}"
            )
        )
        assert state is not None
        state.evidence_hash = "0" * 64

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert any(
        requirement.endswith(".evidence")
        for requirement in excinfo.value.unmet_requirements
    )


def test_decision_is_refused_under_a_different_policy_version(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory)
    result = service.run(plan, idempotency_key="bar-8")

    with session_factory() as session:
        matrix = session.scalar(
            select(PersistedEvaluationMatrix).where(
                PersistedEvaluationMatrix.execution_id == result.execution_id
            )
        )
        assert matrix is not None
        components = tuple(
            ExpectedComponent.model_validate(item)
            for item in matrix.components
        )
        matrix.policy_version = "2.0.0"
        matrix.content_hash = matrix_content_hash(
            plan_id=matrix.plan_id,
            execution_id=matrix.execution_id,
            candidate_version_id=matrix.candidate_version_id,
            baseline_version_id=matrix.baseline_version_id,
            policy_version=matrix.policy_version,
            policy_content_hash=matrix.policy_content_hash,
            components=components,
        )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert "matrix.policy_version" in excinfo.value.unmet_requirements
