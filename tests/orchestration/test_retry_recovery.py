"""Phase 8 — retries, replays and crash recovery must not corrupt state."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.orchestration import detector_component_id
from ai_eval_platform.orchestration.stages import (
    DetectorStage,
    RcaStage,
    StageContext,
)
from ai_eval_platform.release import ReleaseExecutionError
from ai_eval_platform.storage.models import (
    EvaluationComponentState,
    PersistedEvaluationMatrix,
    PersistedPlanExecution,
    PersistedSignal,
)

from tests.orchestration.conftest import (
    binding,
    evaluation_input,
    make_orchestrator,
)


def _count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def test_detector_signal_persistence_is_idempotent(session_factory, seeded, plan):
    """Re-running a detector after a crash must not duplicate its signals."""
    detector_binding = binding("drift", findings=2)
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(detector_binding,)
    )
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="retry-sig")

    stage = DetectorStage(detector_binding, session_factory)
    context = StageContext(
        plan=plan,
        execution_id=execution.execution_id,
        evaluation_run_ids=tuple(execution.evaluation_run_ids or ()),
        agent_id=plan.agent_id,
    )

    assert evaluation_input(context) is not None

    first = stage.run(context, {})
    second = stage.run(context, {})

    assert first.status.value == "succeeded"
    assert first.output_signal_ids == second.output_signal_ids
    assert len(first.output_signal_ids) == 2
    assert _count(session_factory, PersistedSignal) == 2


def test_replayed_component_recording_is_idempotent(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="retry-1")

    with session_factory() as session:
        state = session.scalar(
            select(EvaluationComponentState).where(
                EvaluationComponentState.component_id
                == detector_component_id("drift")
            )
        )
        payload = dict(
            result_ref=state.result_ref,
            output_signal_ids=tuple(state.output_signal_ids or ()),
            evidence_references=tuple(state.evidence_references or ()),
            status=state.status,
        )

    # The same terminal payload replayed is a no-op...
    service.record_component_result(
        execution_id=execution.execution_id,
        component_id=detector_component_id("drift"),
        **payload,
    )

    with session_factory() as session:
        state = session.scalar(
            select(EvaluationComponentState).where(
                EvaluationComponentState.component_id
                == detector_component_id("drift")
            )
        )
        assert state.attempt_count == 1
        assert state.status == "succeeded"

    # ...but a *different* payload for a terminal component is refused.
    with pytest.raises(ReleaseExecutionError, match="terminal result"):
        service.record_component_result(
            execution_id=execution.execution_id,
            component_id=detector_component_id("drift"),
            status="failed",
            error_message="a stale worker tried to overwrite the result",
        )

    with session_factory() as session:
        state = session.scalar(
            select(EvaluationComponentState).where(
                EvaluationComponentState.component_id
                == detector_component_id("drift")
            )
        )
        assert state.status == "succeeded"


def test_resumed_execution_reuses_the_same_matrix(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    service = orchestrator.service
    service.persist_plan(plan)

    first = service.execute_plan(plan.plan_id, idempotency_key="resume-1")
    second = service.execute_plan(plan.plan_id, idempotency_key="resume-1")

    assert first.execution_id == second.execution_id
    assert _count(session_factory, PersistedPlanExecution) == 1
    assert _count(session_factory, PersistedEvaluationMatrix) == 1

    with session_factory() as session:
        matrix = session.scalar(select(PersistedEvaluationMatrix))
        assert matrix is not None
        original_components = matrix.components

    # A resumed run reconstructs the same expected work.
    third = service.execute_plan(plan.plan_id, idempotency_key="resume-1")

    assert third.execution_id == first.execution_id

    with session_factory() as session:
        matrix = session.scalar(select(PersistedEvaluationMatrix))
        assert matrix.components == original_components


def test_component_recording_survives_a_crash_after_signal_persistence(
    session_factory, seeded, plan
):
    """Signals persisted before a crash are reused, not duplicated, on retry."""
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="crash-1")

    with session_factory() as session:
        state = session.scalar(
            select(EvaluationComponentState).where(
                EvaluationComponentState.component_id
                == detector_component_id("drift")
            )
        )
        signal_ids = list(state.output_signal_ids or ())

    assert signal_ids
    assert _count(session_factory, PersistedSignal) == 1

    # Replaying the persisted signal through the same helper is a no-op.
    from datetime import timezone

    from ai_eval_platform.monitoring.signals import (
        LatencyAnomalyPayload,
        Signal,
    )
    from ai_eval_platform.orchestration.signals import persist_detector_signals

    with session_factory() as session:
        stored = session.get(PersistedSignal, signal_ids[0])
        assert stored is not None
        detected_at = stored.detected_at
        if detected_at.tzinfo is None:
            detected_at = detected_at.replace(tzinfo=timezone.utc)
        replayed = Signal(
            signal_id=stored.signal_id,
            agent_id=stored.agent_id,
            signal_type=stored.signal_type,
            scope=stored.scope,
            evaluation_run_id=stored.evaluation_run_id,
            detected_at=detected_at,
            payload=LatencyAnomalyPayload(**stored.payload),
        )

        canonical = persist_detector_signals(
            session,
            detector_name=stored.detector_name or "drift",
            agent_id=stored.agent_id,
            signals=[replayed],
        )

    assert canonical == (stored.signal_id,)
    assert _count(session_factory, PersistedSignal) == 1


def test_rca_reuses_its_investigation_on_replay(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory,
        plan,
        detectors=(binding("drift"),),
        require_rca=True,
    )
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="rca-replay")

    stage = RcaStage(session_factory)
    context = StageContext(
        plan=plan,
        execution_id=execution.execution_id,
        evaluation_run_ids=tuple(execution.evaluation_run_ids or ()),
        agent_id=plan.agent_id,
    )

    first = stage.run(context, {})
    second = stage.run(context, {})

    assert first.result_ref == second.result_ref
    assert "already exists" in (second.summary or "")
