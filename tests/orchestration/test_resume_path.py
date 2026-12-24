"""Phase 8 — resuming an interrupted execution without corrupting evidence.

The scenarios here are the failure modes the resume path exists for: a crash
during Stage B (after signals were persisted), a required component that failed
while its dependents were blocked, a stale worker that tries to downgrade a
recorded success, and a second live attempt for the same plan.

Resume reuses the persisted matrix and the persisted component outcomes; it
never rebuilds the expectation set and never re-records a success.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.orchestration import (
    DetectorBinding,
    DetectorStage,
    MemoryGateStage,
    OrchestrationRequirements,
    RelationshipStage,
    SignalDrivenOrchestrator,
    StatisticalStage,
    detector_component_id,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.orchestration.requirements import (
    RCA_COMPONENT_ID,
    RELATIONSHIP_COMPONENT_ID,
)
from ai_eval_platform.orchestration.stages import RcaStage
from ai_eval_platform.release import (
    CompletionBarrierError,
    ReleaseExecutionError,
)
from ai_eval_platform.release.matrix import ComponentKind
from ai_eval_platform.storage.models import (
    EvaluationComponentState,
    EvaluationRun,
    PersistedEvidenceBundle,
    PersistedPlanExecution,
    PersistedSignal,
    PolicyDecision,
)
from ai_eval_platform.storage.repositories import PersistedPlanExecutionRepository

from tests.orchestration.conftest import (
    ScriptedDetector,
    binding,
    evaluation_input,
    make_orchestrator,
)


class CrashOnceStage:
    """A stage that raises on its first run, then delegates to the real one.

    This is a crash, not a failed component: nothing is recorded for it and the
    execution is left failed, exactly as a killed process would leave it.
    """

    def __init__(self, inner, *, kind: ComponentKind, component_id: str) -> None:
        self._inner = inner
        self.kind = kind
        self.component_id = component_id
        self.calls = 0

    def run(self, context, outcomes):
        self.calls += 1

        if self.calls == 1:
            raise RuntimeError("simulated crash during Stage B")

        return self._inner.run(context, outcomes)


class CrashBeforeEvaluation:
    """An executor that dies before persisting any evaluation run."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.calls = 0

    def execute(self, *, plan, execution_id, session_factory):
        self.calls += 1

        if self.calls == 1:
            raise RuntimeError("simulated crash before evaluation")

        return self._inner.execute(
            plan=plan, execution_id=execution_id, session_factory=session_factory
        )


def _count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _only_execution_id(session_factory) -> str:
    with session_factory() as session:
        row = session.scalar(select(PersistedPlanExecution))
        assert row is not None
        return row.execution_id


def _state(session_factory, component_id: str) -> dict:
    with session_factory() as session:
        row = session.scalar(
            select(EvaluationComponentState).where(
                EvaluationComponentState.component_id == component_id
            )
        )
        assert row is not None
        return {
            "status": row.status,
            "attempt_count": row.attempt_count,
            "result_ref": row.result_ref,
            "signals": tuple(row.output_signal_ids or ()),
            "references": tuple(row.evidence_references or ()),
        }


def _crashing_orchestrator(session_factory, plan, detector_binding, crash_stage):
    stages = (
        DetectorStage(detector_binding, session_factory),
        RelationshipStage(session_factory),
        StatisticalStage(session_factory),
        MemoryGateStage(session_factory),
        crash_stage,
    )

    orchestrator = make_orchestrator(
        session_factory,
        plan,
        detectors=(detector_binding,),
        require_rca=True,
        stages=stages,
    )
    orchestrator.service.persist_plan(plan)

    with pytest.raises(ReleaseExecutionError, match="simulated crash"):
        orchestrator.service.execute_plan(
            plan.plan_id, idempotency_key="resume-crash"
        )

    return orchestrator


def test_resume_completes_an_execution_that_crashed_during_stage_b(
    session_factory, seeded, plan
):
    detector_binding = binding("drift", findings=2)
    crash_stage = CrashOnceStage(
        RcaStage(session_factory),
        kind=ComponentKind.RCA,
        component_id=RCA_COMPONENT_ID,
    )
    orchestrator = _crashing_orchestrator(
        session_factory, plan, detector_binding, crash_stage
    )
    execution_id = _only_execution_id(session_factory)

    with session_factory() as session:
        failed = session.get(PersistedPlanExecution, execution_id)
        assert failed is not None
        # The evaluation prefix survived the crash, so it can be reused.
        recorded_run_ids = tuple(failed.evaluation_run_ids or ())

    assert recorded_run_ids

    # The interrupted prefix must not be decidable.
    with pytest.raises(CompletionBarrierError):
        orchestrator.service.assert_completion_barrier(execution_id)

    prior_detector = _state(session_factory, detector_component_id("drift"))
    assert prior_detector["status"] == "succeeded"

    result = orchestrator.resume(execution_id)

    assert result.execution_id == execution_id
    assert result.release.decision_id

    with session_factory() as session:
        completed = session.get(PersistedPlanExecution, execution_id)
        assert completed is not None
        assert completed.status == "completed"
        assert completed.error_type is None
        assert tuple(completed.evaluation_run_ids) == recorded_run_ids

    # Evaluation was reused rather than repeated: one run per version.
    assert _count(session_factory, EvaluationRun) == 2

    # The detector succeeded before the crash, so it was replayed: same
    # signals, one attempt, no duplicated rows.
    replayed = _state(session_factory, detector_component_id("drift"))
    assert replayed["status"] == "succeeded"
    assert replayed["attempt_count"] == 1
    assert replayed["signals"] == prior_detector["signals"]
    assert _count(session_factory, PersistedSignal) == 2

    # Only the crashed stage ran again.
    assert crash_stage.calls == 2
    assert _state(session_factory, RCA_COMPONENT_ID)["status"] in {
        "succeeded",
        "succeeded_no_findings",
    }


def test_resume_retries_a_failed_component_and_unblocks_dependents(
    session_factory, seeded, plan
):
    detector = ScriptedDetector("drift", findings=1, fail=True)
    detector_binding = DetectorBinding(
        name="drift", detector=detector, input_factory=evaluation_input
    )
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(detector_binding,)
    )
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="resume-detector")

    assert _state(session_factory, detector_component_id("drift"))["status"] == (
        "failed"
    )
    assert _state(session_factory, RELATIONSHIP_COMPONENT_ID)["status"] == "blocked"

    with pytest.raises(CompletionBarrierError):
        service.assert_completion_barrier(execution.execution_id)

    # The transient cause is gone.
    detector._fail = False

    result = orchestrator.resume(execution.execution_id)

    assert result.release.decision_id

    retried = _state(session_factory, detector_component_id("drift"))
    assert retried["status"] == "succeeded"
    # The retry is recorded as a second attempt, not as the first one.
    assert retried["attempt_count"] == 2
    assert _state(session_factory, RELATIONSHIP_COMPONENT_ID)["status"] in {
        "succeeded",
        "succeeded_no_findings",
    }
    assert _count(session_factory, PersistedSignal) == 1


def test_resume_is_refused_after_the_evidence_bundle_exists(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    result = orchestrator.run(plan, idempotency_key="resume-bundle")

    assert _count(session_factory, PersistedEvidenceBundle) == 1

    with pytest.raises(ReleaseExecutionError, match="evidence bundle"):
        orchestrator.resume(result.execution_id)

    # The decision is still exactly one logical decision.
    bundle = orchestrator.service.snapshot_evidence(result.execution_id)
    again = orchestrator.service.decide(bundle.bundle_id)

    assert again.decision_id == result.release.decision_id
    assert _count(session_factory, PolicyDecision) == 1


def test_retry_cannot_overwrite_a_recorded_success(session_factory, seeded, plan):
    detector_binding = binding("drift", findings=1)
    crash_stage = CrashOnceStage(
        RcaStage(session_factory),
        kind=ComponentKind.RCA,
        component_id=RCA_COMPONENT_ID,
    )
    orchestrator = _crashing_orchestrator(
        session_factory, plan, detector_binding, crash_stage
    )
    execution_id = _only_execution_id(session_factory)
    service = orchestrator.service

    with pytest.raises(ReleaseExecutionError, match="success is final"):
        service.record_component_result(
            execution_id=execution_id,
            component_id=detector_component_id("drift"),
            status="failed",
            error_message="a stale worker tried to downgrade a success",
            retry=True,
        )

    assert _state(session_factory, detector_component_id("drift"))["status"] == (
        "succeeded"
    )


def test_resume_is_refused_while_another_execution_is_running(
    session_factory, seeded, plan
):
    detector_binding = binding("drift", findings=1)
    crash_stage = CrashOnceStage(
        RcaStage(session_factory),
        kind=ComponentKind.RCA,
        component_id=RCA_COMPONENT_ID,
    )
    orchestrator = _crashing_orchestrator(
        session_factory, plan, detector_binding, crash_stage
    )
    execution_id = _only_execution_id(session_factory)

    # Another worker is still holding a live attempt for the same plan.
    with session_factory() as session:
        PersistedPlanExecutionRepository(session).create(
            PersistedPlanExecution(
                execution_id="stale-other-worker",
                plan_id=plan.plan_id,
                status="running",
                evaluation_run_ids=[],
            )
        )

    with pytest.raises(ReleaseExecutionError, match="already running"):
        orchestrator.resume(execution_id)

    with session_factory() as session:
        still_failed = session.get(PersistedPlanExecution, execution_id)
        assert still_failed is not None
        assert still_failed.status == "failed"


def test_resume_evaluates_again_when_no_run_was_recorded(
    session_factory, seeded, plan
):
    """A crash before evaluation leaves no prefix, so evaluation is repeated."""
    from tests.release.test_release_slice import correct_answers

    detector_binding = binding("drift", findings=1)
    executor = CrashBeforeEvaluation(
        FixtureAgentExecutor(answers=correct_answers())
    )
    orchestrator = SignalDrivenOrchestrator(
        session_factory=session_factory,
        executor=executor,
        requirements=OrchestrationRequirements.for_plan(
            plan, detector_names=("drift",)
        ),
        detectors=(detector_binding,),
    )
    service = orchestrator.service
    service.persist_plan(plan)

    with pytest.raises(ReleaseExecutionError, match="crash before evaluation"):
        service.execute_plan(plan.plan_id, idempotency_key="resume-no-run")

    execution_id = _only_execution_id(session_factory)

    with session_factory() as session:
        failed = session.get(PersistedPlanExecution, execution_id)
        assert failed is not None
        assert failed.status == "failed"
        assert tuple(failed.evaluation_run_ids or ()) == ()

    assert _count(session_factory, EvaluationRun) == 0

    result = orchestrator.resume(execution_id)

    assert result.release.decision_id
    assert executor.calls == 2
    assert _count(session_factory, EvaluationRun) == 2
    assert _count(session_factory, PersistedSignal) == 1


def test_resume_requires_an_executor_that_can_resume(session_factory, seeded, plan):
    """The release slice alone has no stage graph, so it cannot be resumed."""
    from ai_eval_platform.release import ReleaseEvaluationService

    from tests.release.test_release_slice import correct_answers

    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
    )
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="no-resume")

    # No bundle was produced, so this reaches the executor capability check.
    with pytest.raises(ReleaseExecutionError, match="cannot resume"):
        service.resume_execution(execution.execution_id)
