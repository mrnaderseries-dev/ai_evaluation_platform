"""Phase 5 — release-path reliability hardening.

Each test states the invariant it proves:

* the policy ruleset is pinned and persisted *before* the executor runs;
* a pin mismatch (version or content hash) fails closed at execution time,
  again at the completion barrier, and again at decision time;
* at most one running execution exists per plan, enforced by the database;
* an external component result is idempotent on replay and refused when it
  conflicts with an already-recorded terminal result.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.policy.engine import (
    DEFAULT_RULES,
    PolicyRules,
    ensure_policy_version,
    rules_content_hash,
)
from ai_eval_platform.release import (
    CompletionBarrierError,
    ReleaseEvaluationService,
    ReleaseExecutionError,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.matrix import (
    ComponentKind,
    ExpectedComponent,
    matrix_content_hash,
)
from ai_eval_platform.storage.models import (
    EvaluationComponentState,
    PersistedEvaluationMatrix,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    PolicyVersion,
)
from ai_eval_platform.storage.repositories import (
    EvaluationComponentStateRepository,
    PersistedEvaluationMatrixRepository,
)

from tests.release.conftest import (
    CANDIDATE_VERSION,
    build_plan,
)
from tests.release.test_release_slice import correct_answers, make_service

CI_COMPONENT = ExpectedComponent(
    component_id="ci_cd:build",
    kind=ComponentKind.CI_CD,
    required=True,
    description="The CI build that gates the candidate must succeed.",
)


def count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


class RecordingExecutor:
    """Records what the matrix looked like when execution actually started."""

    def __init__(self):
        self.calls = 0
        self.seen: dict[str, object] = {}
        self._inner = FixtureAgentExecutor(answers=correct_answers())

    def execute(self, *, plan, execution_id, session_factory):
        self.calls += 1
        with session_factory() as session:
            matrix = PersistedEvaluationMatrixRepository(
                session
            ).get_for_execution(execution_id)
            self.seen["policy_version"] = matrix.policy_version
            self.seen["policy_content_hash"] = matrix.policy_content_hash
        return self._inner.execute(
            plan=plan,
            execution_id=execution_id,
            session_factory=session_factory,
        )


# ---------------------------------------------------------------------------
# Concurrent plan execution (scenario B)
# ---------------------------------------------------------------------------


def test_second_running_execution_for_one_plan_is_refused(
    session_factory, seeded
):
    """A concurrent second execution must not start, and must leave no trace."""
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())
    service.persist_plan(plan)

    # A concurrent request already committed a running execution.
    with session_factory() as session:
        session.add(
            PersistedPlanExecution(
                execution_id="exec-already-running",
                plan_id=plan.plan_id,
                status="running",
                evaluation_run_ids=[],
            )
        )

    with pytest.raises(
        ReleaseExecutionError, match="already has a running execution"
    ):
        service.execute_plan(plan.plan_id, idempotency_key="phase5-second")

    with session_factory() as session:
        executions = list(session.scalars(select(PersistedPlanExecution)))
        assert [row.execution_id for row in executions] == [
            "exec-already-running"
        ]

        # The failed transaction was rolled back completely.
        plan_row = session.get(PersistedEvaluationPlan, plan.plan_id)
        assert plan_row.status == "planned"
        assert (
            session.scalar(
                select(func.count()).select_from(PersistedEvaluationMatrix)
            )
            == 0
        )


def test_two_running_executions_for_one_plan_are_refused_by_the_database(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory)
    service.persist_plan(plan)

    with pytest.raises(IntegrityError):
        with session_factory() as session:
            for execution_id in ("exec-a", "exec-b"):
                session.add(
                    PersistedPlanExecution(
                        execution_id=execution_id,
                        plan_id=plan.plan_id,
                        status="running",
                        evaluation_run_ids=[],
                    )
                )
            session.flush()

    # Completed executions are still allowed: re-running a finished plan works.
    service.run(plan, idempotency_key="phase5-rerun-1")
    service.run(plan, idempotency_key="phase5-rerun-2")
    with session_factory() as session:
        statuses = sorted(
            row.status
            for row in session.scalars(select(PersistedPlanExecution))
        )
    assert statuses == ["completed", "completed"]


# ---------------------------------------------------------------------------
# Policy-version pinning (Phase 5 of the brief)
# ---------------------------------------------------------------------------


def test_plan_from_a_different_policy_version_is_refused_before_execution(
    session_factory, seeded
):
    plan = build_plan()  # produced under policy version "1.0.0"
    executor = RecordingExecutor()
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=executor,
        rules=PolicyRules(policy_version="9.9.9"),
    )
    service.persist_plan(plan)

    with pytest.raises(
        ReleaseExecutionError, match="produced under policy version"
    ):
        service.execute_plan(plan.plan_id, idempotency_key="pin-1")

    assert executor.calls == 0
    assert count(session_factory, PersistedPlanExecution) == 0


def test_mutated_persisted_ruleset_is_refused_before_execution(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory)
    service.persist_plan(plan)

    with session_factory() as session:
        ensure_policy_version(session, DEFAULT_RULES)

    # Someone edited the stored rules under the unchanged version string.
    with session_factory() as session:
        version = session.scalar(
            select(PolicyVersion).where(
                PolicyVersion.version == DEFAULT_RULES.policy_version
            )
        )
        version.content_hash = "f" * 64

    with pytest.raises(ReleaseExecutionError, match="could not be pinned"):
        service.execute_plan(plan.plan_id, idempotency_key="pin-2")

    assert count(session_factory, PersistedPlanExecution) == 0


def test_policy_pin_is_persisted_before_the_executor_runs(
    session_factory, seeded
):
    executor = RecordingExecutor()
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=executor,
    )
    plan = build_plan()

    result = service.run(plan, idempotency_key="pin-3")

    assert executor.calls == 1
    assert executor.seen["policy_version"] == plan.policy_version
    assert executor.seen["policy_content_hash"] == rules_content_hash(
        DEFAULT_RULES
    )
    assert plan.policy_version == DEFAULT_RULES.policy_version

    decision = service.get_decision(result.decision_id)
    assert (
        decision.details["policy_content_hash"]
        == rules_content_hash(DEFAULT_RULES)
    )


def test_tampered_policy_pin_is_refused_by_the_barrier(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory)
    result = service.run(plan, idempotency_key="pin-4")

    # Rewrite both the pin and the matrix hash so the row is self-consistent:
    # only the comparison against the live rules can catch this.
    with session_factory() as session:
        matrix = session.scalar(
            select(PersistedEvaluationMatrix).where(
                PersistedEvaluationMatrix.execution_id
                == result.execution_id
            )
        )
        tampered_hash = "f" * 64
        components = tuple(
            ExpectedComponent.model_validate(item)
            for item in matrix.components
        )
        matrix.policy_content_hash = tampered_hash
        matrix.content_hash = matrix_content_hash(
            plan_id=matrix.plan_id,
            execution_id=matrix.execution_id,
            candidate_version_id=matrix.candidate_version_id,
            baseline_version_id=matrix.baseline_version_id,
            policy_version=matrix.policy_version,
            policy_content_hash=tampered_hash,
            components=components,
        )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert (
        "matrix.policy_content_hash" in excinfo.value.unmet_requirements
    )


def test_persisted_policy_version_mismatch_blocks_the_decision(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory)
    result = service.run(plan, idempotency_key="pin-5")

    with session_factory() as session:
        version = session.scalar(
            select(PolicyVersion).where(
                PolicyVersion.version == DEFAULT_RULES.policy_version
            )
        )
        version.content_hash = "e" * 64

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert (
        "matrix.persisted_policy_version"
        in excinfo.value.unmet_requirements
    )


def test_matrix_without_a_policy_pin_fails_the_barrier(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory)
    result = service.run(plan, idempotency_key="pin-6")

    with session_factory() as session:
        matrix = session.scalar(
            select(PersistedEvaluationMatrix).where(
                PersistedEvaluationMatrix.execution_id
                == result.execution_id
            )
        )
        components = tuple(
            ExpectedComponent.model_validate(item)
            for item in matrix.components
        )
        matrix.policy_content_hash = None
        matrix.content_hash = matrix_content_hash(
            plan_id=matrix.plan_id,
            execution_id=matrix.execution_id,
            candidate_version_id=matrix.candidate_version_id,
            baseline_version_id=matrix.baseline_version_id,
            policy_version=matrix.policy_version,
            policy_content_hash=None,
            components=components,
        )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert "matrix.policy_content_hash" in excinfo.value.unmet_requirements


# ---------------------------------------------------------------------------
# Component completion idempotency (scenario D)
# ---------------------------------------------------------------------------


def _ci_service(session_factory):
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
        extra_required_components=(CI_COMPONENT,),
    )


def test_identical_component_result_is_recorded_once(session_factory, seeded):
    plan = build_plan()
    service = _ci_service(session_factory)
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="comp-1")

    service.record_component_result(
        execution_id=execution.execution_id,
        component_id="ci_cd:build",
        status="succeeded",
        result_ref="ci-build-1",
    )
    # A retry of the same submission must not raise and must not duplicate.
    service.record_component_result(
        execution_id=execution.execution_id,
        component_id="ci_cd:build",
        status="succeeded",
        result_ref="ci-build-1",
    )

    with session_factory() as session:
        rows = list(
            session.scalars(
                select(EvaluationComponentState).where(
                    EvaluationComponentState.component_id == "ci_cd:build"
                )
            )
        )
    assert len(rows) == 1
    assert rows[0].status == "succeeded"
    assert rows[0].result_ref == "ci-build-1"

    service.assert_completion_barrier(execution.execution_id)


def test_conflicting_component_result_is_refused(session_factory, seeded):
    plan = build_plan()
    service = _ci_service(session_factory)
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="comp-2")

    service.record_component_result(
        execution_id=execution.execution_id,
        component_id="ci_cd:build",
        status="succeeded",
        result_ref="ci-build-1",
    )

    with pytest.raises(ReleaseExecutionError, match="conflicting duplicate"):
        service.record_component_result(
            execution_id=execution.execution_id,
            component_id="ci_cd:build",
            status="succeeded",
            result_ref="ci-build-2",
        )

    with pytest.raises(ReleaseExecutionError, match="conflicting duplicate"):
        service.record_component_result(
            execution_id=execution.execution_id,
            component_id="ci_cd:build",
            status="failed",
            result_ref="ci-build-1",
        )


def test_component_record_converges_when_another_writer_wins(
    session_factory, seeded, monkeypatch
):
    """Simulates the check-then-insert race deterministically.

    The first lookup pretends not to see the existing row, so the INSERT hits
    the unique (matrix_id, component_id) constraint; the bounded retry then
    re-reads and converges on the already-recorded identical result.
    """
    plan = build_plan()
    service = _ci_service(session_factory)
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="comp-3")

    service.record_component_result(
        execution_id=execution.execution_id,
        component_id="ci_cd:build",
        status="succeeded",
        result_ref="ci-build-1",
    )

    original_find = EvaluationComponentStateRepository.find
    lookups = {"count": 0}

    def blind_first_lookup(self, matrix_id, component_id, **kwargs):
        if lookups["count"] == 0:
            lookups["count"] += 1
            return None
        return original_find(self, matrix_id, component_id, **kwargs)

    monkeypatch.setattr(
        EvaluationComponentStateRepository, "find", blind_first_lookup
    )

    service.record_component_result(
        execution_id=execution.execution_id,
        component_id="ci_cd:build",
        status="succeeded",
        result_ref="ci-build-1",
    )

    assert lookups["count"] == 1
    with session_factory() as session:
        rows = list(
            session.scalars(
                select(EvaluationComponentState).where(
                    EvaluationComponentState.component_id == "ci_cd:build"
                )
            )
        )
    assert len(rows) == 1
    assert rows[0].result_ref == "ci-build-1"
