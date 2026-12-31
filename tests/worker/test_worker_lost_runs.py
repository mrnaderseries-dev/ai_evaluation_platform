from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy import select

from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationSuccess,
)
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.event_order import order_events
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Event,
    PersistedPlanExecution,
    Run,
)
from ai_eval_platform.storage.repositories import (
    JOB_STATUS_RUNNING,
    EventRepository,
)
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.repeat_support import READ_ONLY
from tests.release.conftest import engine, session_factory
from tests.worker.test_evaluation_worker import BASE, JobService, _job, _plan

STARTED = BASE - timedelta(minutes=10)


def _open_run(session_factory, run_id: str, execution_id: str, *, status="running"):
    with session_factory() as session:
        if session.get(Agent, "agent-1") is None:
            session.add(Agent(agent_id="agent-1", name="agent-1"))
            session.flush()
            session.add(AgentVersion(agent_version_id="v1", agent_id="agent-1", version="v1"))
            session.flush()
            AgentProfileRepository(session).create("v1", AgentProfile(profile_version="1", visibility_level="V3", **READ_ONLY))
        session.add(
            Run(
                run_id=run_id,
                agent_id="agent-1",
                agent_version_id="v1",
                status=status,
                started_at=STARTED,
                metadata_json={
                    "source": "change_trigger_evaluation",
                    "evaluation_execution_id": execution_id,
                    "plan_id": "plan-1",
                },
            )
        )
        session.flush()
        result = EventValidator().validate(
            json.dumps(
                {
                    "event_id": f"{run_id}:started",
                    "schema_version": "1.1",
                    "system_id": "ai-eval-platform",
                    "system_version": "v1",
                    "run_id": run_id,
                    "event_type": "run_started",
                    "timestamp": STARTED.isoformat(),
                    "payload": {},
                    "producer_id": "worker",
                    "evidence_basis": "OBSERVED",
                }
            ).encode("utf-8")
        )
        assert isinstance(result, ValidationSuccess), result
        EventRepository(session).insert_from_envelope(result.event)
        session.commit()


def _worker(session_factory, owner: str) -> EvaluationWorker:
    return EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
        owner=owner,
    )


def _run(session_factory, run_id: str) -> Run:
    with session_factory() as session:
        return session.get(Run, run_id)


def _events(session_factory, run_id: str):
    with session_factory() as session:
        return order_events(
            session.scalars(select(Event).where(Event.run_id == run_id))
        ).events


def _lapse(session_factory, execution_id: str) -> None:
    with session_factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)
        row.status = JOB_STATUS_RUNNING
        row.lease_expires_at = BASE - timedelta(seconds=1)
        session.commit()


def _seed(session_factory) -> None:
    _plan(session_factory, "plan-lost")
    _plan(session_factory, "plan-live")
    _job(
        session_factory,
        plan_id="plan-lost",
        execution_id="exec-lost",
        status=JOB_STATUS_RUNNING,
        lease_owner="dead-worker",
        lease_expires_at=BASE - timedelta(minutes=1),
    )
    _job(
        session_factory,
        plan_id="plan-live",
        execution_id="exec-live",
        status=JOB_STATUS_RUNNING,
        lease_owner="live-worker",
        lease_expires_at=BASE + timedelta(minutes=5),
    )
    _open_run(session_factory, "run-lost", "exec-lost")
    _open_run(session_factory, "run-done", "exec-lost", status="completed")
    _open_run(session_factory, "run-live", "exec-live")


def test_a_takeover_closes_the_open_runs_of_the_lapsed_execution(session_factory):
    _seed(session_factory)

    assert _worker(session_factory, "next-worker").claim() == ("exec-lost",)

    lost = _run(session_factory, "run-lost")
    assert lost.status == "failed"
    assert lost.completeness == "UNKNOWN"
    assert lost.error_type is None
    assert lost.completed_at is not None
    events = _events(session_factory, "run-lost")
    assert [
        (e.event_type, e.producer_id, e.evidence_basis, e.sequence_number)
        for e in events
    ] == [
        ("run_started", "worker", "OBSERVED", 1),
        ("run_failed", "worker", "OBSERVED", 2),
    ]
    assert events[-1].payload == {"stop_reason": "WORKER_LOST"}
    assert events[-1].parent_event_id == "run-lost:started"


def test_a_run_owned_by_a_live_lease_is_never_closed(session_factory):
    _seed(session_factory)

    _worker(session_factory, "next-worker").claim()

    live = _run(session_factory, "run-live")
    assert live.status == "running"
    assert live.completed_at is None
    assert [e.event_type for e in _events(session_factory, "run-live")] == [
        "run_started"
    ]


def test_a_finished_run_of_the_lapsed_execution_is_left_alone(session_factory):
    _seed(session_factory)

    _worker(session_factory, "next-worker").claim()

    done = _run(session_factory, "run-done")
    assert done.status == "completed"
    assert [e.event_type for e in _events(session_factory, "run-done")] == [
        "run_started"
    ]


def test_a_repeated_takeover_closes_a_lost_run_only_once(session_factory):
    _seed(session_factory)

    _worker(session_factory, "next-worker").claim()
    _lapse(session_factory, "exec-lost")
    assert _worker(session_factory, "third-worker").claim() == ("exec-lost",)
    _lapse(session_factory, "exec-lost")
    _worker(session_factory, "fourth-worker").claim()

    finals = [
        e for e in _events(session_factory, "run-lost") if e.event_type == "run_failed"
    ]
    assert len(finals) == 1
    assert _run(session_factory, "run-lost").status == "failed"


def test_a_pending_job_claim_closes_nothing(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-new")
    _open_run(session_factory, "run-other", "exec-new")

    assert _worker(session_factory, "next-worker").claim() == ("exec-new",)

    assert _run(session_factory, "run-other").status == "running"
