"""Phase 8 — the Completion Barrier over signal-driven components."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from ai_eval_platform.monitoring.signals import (
    LatencyAnomalyPayload,
    Signal,
    SignalScope,
    SignalType,
)
from ai_eval_platform.orchestration import detector_component_id
from ai_eval_platform.orchestration.signals import persist_detector_signals
from ai_eval_platform.release import CompletionBarrierError
from ai_eval_platform.storage.models import (
    Agent,
    EvaluationComponentState,
    PersistedEvidenceBundle,
    PersistedSignal,
    PolicyDecision,
)

from tests.orchestration.conftest import binding, make_orchestrator


def _state(session, component_id: str) -> EvaluationComponentState:
    row = session.scalar(
        select(EvaluationComponentState).where(
            EvaluationComponentState.component_id == component_id
        )
    )
    assert row is not None, component_id
    return row


def _count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def test_running_required_component_blocks_the_decision(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    result = orchestrator.run(plan, idempotency_key="bar-8-1")

    with session_factory() as session:
        state = _state(session, detector_component_id("drift"))
        state.status = "running"
        state.completed_at = None

    with pytest.raises(CompletionBarrierError) as excinfo:
        orchestrator.service.assert_completion_barrier(result.execution_id)

    assert f"{detector_component_id('drift')}.succeeded" in (
        excinfo.value.unmet_requirements
    )


def test_pending_component_without_a_result_blocks(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    result = orchestrator.run(plan, idempotency_key="bar-8-2")

    with session_factory() as session:
        state = _state(session, detector_component_id("drift"))
        state.status = "pending"
        state.result_ref = None

    with pytest.raises(CompletionBarrierError) as excinfo:
        orchestrator.service.decide(result.release.bundle_id)

    assert f"{detector_component_id('drift')}.succeeded" in (
        excinfo.value.unmet_requirements
    )


def test_failed_required_component_prevents_any_decision(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift", fail=True),)
    )

    with pytest.raises(CompletionBarrierError):
        orchestrator.run(plan, idempotency_key="bar-8-3")

    assert _count(session_factory, PolicyDecision) == 0
    assert _count(session_factory, PersistedEvidenceBundle) == 0


def test_blocked_component_is_reported_explicitly(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory,
        plan,
        detectors=(binding("drift", fail=True),),
        require_rca=True,
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        orchestrator.run(plan, idempotency_key="bar-8-4")

    assert "rca.succeeded" in excinfo.value.unmet_requirements

    with session_factory() as session:
        rca_state = _state(session, "rca")
        assert rca_state.status == "blocked"
        assert rca_state.error_category == "DependencyNotSatisfied"


def test_missing_component_evidence_blocks(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    result = orchestrator.run(plan, idempotency_key="bar-8-5")

    with session_factory() as session:
        _state(session, detector_component_id("drift")).evidence_hash = None

    with pytest.raises(CompletionBarrierError) as excinfo:
        orchestrator.service.decide(result.release.bundle_id)

    assert f"{detector_component_id('drift')}.evidence" in (
        excinfo.value.unmet_requirements
    )


def test_signal_from_another_agent_blocks(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    result = orchestrator.run(plan, idempotency_key="bar-8-6")

    with session_factory() as session:
        evaluation_run_id = (
            session.scalar(
                select(EvaluationComponentState.result_ref).where(
                    EvaluationComponentState.component_id
                    == f"evaluation:v2:ds-1"
                )
            )
        )
        session.add(Agent(agent_id="agent-2", name="Other Agent"))
        session.flush()

        foreign = Signal(
            signal_id="sig-foreign",
            agent_id="agent-2",
            signal_type=SignalType.LATENCY_ANOMALY,
            scope=SignalScope.EVALUATION,
            evaluation_run_id=evaluation_run_id,
            detected_at=datetime.now(timezone.utc),
            payload=LatencyAnomalyPayload(
                metric="latency_ms",
                observed_value=10.0,
                expected_value=1.0,
                deviation=9.0,
                threshold=1.0,
                baseline_window="p95",
            ),
        )
        persist_detector_signals(
            session,
            detector_name="drift",
            agent_id="agent-2",
            signals=[foreign],
            evaluation_run_id=evaluation_run_id,
        )

        _state(session, detector_component_id("drift")).output_signal_ids = [
            "sig-foreign"
        ]

    with pytest.raises(CompletionBarrierError) as excinfo:
        orchestrator.service.decide(result.release.bundle_id)

    assert any(
        item.startswith(f"{detector_component_id('drift')}.signal_agent:")
        for item in excinfo.value.unmet_requirements
    )
    assert _count(session_factory, PersistedSignal) == 2


def test_retry_produces_exactly_one_logical_decision(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )

    first = orchestrator.run(plan, idempotency_key="bar-8-7")
    second = orchestrator.run(plan, idempotency_key="bar-8-7")

    assert first.release.decision_id == second.release.decision_id
    assert first.release.bundle_id == second.release.bundle_id

    assert _count(session_factory, PolicyDecision) == 1
    assert _count(session_factory, PersistedEvidenceBundle) == 1


def test_policy_engine_cannot_be_reached_after_evidence_regressed(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )
    result = orchestrator.run(plan, idempotency_key="bar-8-8")

    with session_factory() as session:
        state = _state(session, detector_component_id("drift"))
        state.status = "failed"

    with pytest.raises(CompletionBarrierError):
        orchestrator.service.decide(result.release.bundle_id)

    assert _count(session_factory, PolicyDecision) == 1
