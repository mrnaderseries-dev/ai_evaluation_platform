"""Durable job queue and worker state transitions (SQLite).

These tests prove the queue logic and the retry/lease state machine. They do
not prove mutual exclusion: SQLite has no row locks, so concurrent claiming is
covered only by ``tests/worker/test_job_claim_postgres.py``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy.orm import Session

from ai_eval_platform.storage.models import (
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    utc_now,
)
from ai_eval_platform.storage.repositories import (
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_PENDING,
    JOB_STATUS_RETRY_PENDING,
    JOB_STATUS_RUNNING,
    PersistedPlanExecutionRepository,
)
from ai_eval_platform.worker.evaluation_worker import (
    EvaluationWorker,
    _count_reclaimed,
)

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
)

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _plan(session_factory, plan_id: str) -> None:
    with session_factory() as session:
        session.add(
            PersistedEvaluationPlan(
                plan_id=plan_id,
                agent_id="agent-1",
                agent_type="agentic_rag",
                from_agent_version_id="v1",
                to_agent_version_id="v2",
                change_id=f"change-{plan_id}",
                strategy_name="agentic_rag",
                strategy_version="1",
                policy_version="policy-1",
                content_hash="hash",
                plan_payload={},
            )
        )


def _job(
    session_factory,
    *,
    plan_id: str,
    execution_id: str,
    status: str = JOB_STATUS_PENDING,
    attempt_count: int = 0,
    max_attempts: int = 3,
    available_at=None,
    lease_owner: str | None = None,
    lease_expires_at=None,
) -> None:
    with session_factory() as session:
        session.add(
            PersistedPlanExecution(
                execution_id=execution_id,
                plan_id=plan_id,
                status=status,
                attempt_count=attempt_count,
                max_attempts=max_attempts,
                available_at=available_at,
                lease_owner=lease_owner,
                lease_expires_at=lease_expires_at,
                evaluation_run_ids=[],
            )
        )


def _row(session_factory, execution_id: str) -> PersistedPlanExecution:
    with session_factory() as session:
        return session.get(PersistedPlanExecution, execution_id)


class JobService:
    """Mimics what ``ReleaseEvaluationService`` writes on success/failure."""

    def __init__(self, session_factory, *, fail_times: int = 0, error=None):
        self._session_factory = session_factory
        self._fail_times = fail_times
        self._error = error or RuntimeError("transient failure")
        self.calls: list[str] = []

    def renew_lease(self, execution_id: str) -> datetime:
        return datetime.now(timezone.utc)

    def execute(self, execution_id: str) -> Any:
        self.calls.append(execution_id)

        if self._fail_times > 0:
            self._fail_times -= 1
            raise self._error

        with self._session_factory() as session:
            row = session.get(PersistedPlanExecution, execution_id)
            row.status = JOB_STATUS_COMPLETED
            row.completed_at = utc_now()
            row.evaluation_run_ids = ["run-1"]
            row.lease_owner = None
            row.lease_expires_at = None

        return object()


def test_a_pending_job_is_claimed_and_completed(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-1")
    service = JobService(session_factory)
    worker = EvaluationWorker(
        session_factory=session_factory, service=service, clock=lambda: BASE
    )

    report = worker.run_once()

    assert report.claimed == ("exec-1",)
    assert report.completed == 1
    row = _row(session_factory, "exec-1")
    assert row.status == JOB_STATUS_COMPLETED
    assert row.evaluation_run_ids == ["run-1"]
    assert service.calls == ["exec-1"]


def test_a_live_claim_hides_the_job_from_another_worker(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-1")
    service = JobService(session_factory)
    first = EvaluationWorker(
        session_factory=session_factory, service=service, clock=lambda: BASE
    )
    second = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
    )

    assert first.claim() == ("exec-1",)
    assert second.claim() == ()


def test_an_expired_claim_is_recoverable(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-1")
    service = JobService(session_factory)
    first = EvaluationWorker(
        session_factory=session_factory, service=service, clock=lambda: BASE
    )
    later = BASE + timedelta(minutes=5)
    second = EvaluationWorker(
        session_factory=session_factory,
        service=service,
        clock=lambda: later,
    )

    assert first.claim() == ("exec-1",)

    report = second.run_once()
    assert report.claimed == ("exec-1",)
    assert report.completed == 1


class _BrokenSession:

    def scalars(self, *args, **kwargs):
        raise RuntimeError("database unavailable while counting reclaimed leases")


def test_reclaimed_count_failure_is_logged_and_reported_as_zero(caplog):
    with caplog.at_level(
        logging.WARNING, logger="ai_eval_platform.worker.evaluation_worker"
    ):
        assert _count_reclaimed(_BrokenSession(), ("exec-1",), BASE) == 0

    records = [
        record
        for record in caplog.records
        if record.message == "reclaimed lease count unavailable"
    ]

    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].fields == {
        "error_type": "RuntimeError",
        "component": "worker",
    }


def test_a_running_job_with_an_expired_lease_is_reclaimed(session_factory):
    _plan(session_factory, "plan-1")
    _job(
        session_factory,
        plan_id="plan-1",
        execution_id="exec-1",
        status=JOB_STATUS_RUNNING,
        lease_owner="dead-worker",
        lease_expires_at=BASE - timedelta(minutes=1),
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
    )

    report = worker.run_once()

    assert report.claimed == ("exec-1",)
    assert report.completed == 1


def test_a_running_job_with_a_live_lease_is_not_claimed(session_factory):
    _plan(session_factory, "plan-1")
    _job(
        session_factory,
        plan_id="plan-1",
        execution_id="exec-1",
        status=JOB_STATUS_RUNNING,
        lease_owner="live-worker",
        lease_expires_at=BASE + timedelta(minutes=5),
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
    )

    assert worker.claim() == ()


def test_a_transient_failure_schedules_a_retry_then_succeeds(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-1")
    failing = JobService(session_factory, fail_times=1)
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=failing,
        clock=lambda: BASE,
        retry_delay_seconds=0.0,
    )

    first = worker.run_once()

    assert first.retried == 1
    row = _row(session_factory, "exec-1")
    assert row.status == JOB_STATUS_RETRY_PENDING
    assert row.attempt_count == 1
    assert row.lease_owner is None

    succeeding = JobService(session_factory)
    second = EvaluationWorker(
        session_factory=session_factory,
        service=succeeding,
        clock=lambda: BASE + timedelta(seconds=1),
    ).run_once()

    assert second.completed == 1
    assert succeeding.calls == ["exec-1"]


def test_a_retry_is_not_claimable_before_available_at(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-1")
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory, fail_times=1),
        clock=lambda: BASE,
        retry_delay_seconds=60.0,
    )

    assert worker.run_once().retried == 1

    too_soon = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE + timedelta(seconds=30),
    )
    assert too_soon.claim() == ()

    due = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE + timedelta(seconds=61),
    )
    assert due.claim() == ("exec-1",)


def test_permanent_failure_stops_at_the_attempt_bound(session_factory):
    _plan(session_factory, "plan-1")
    _job(
        session_factory,
        plan_id="plan-1",
        execution_id="exec-1",
        max_attempts=2,
    )
    service = JobService(session_factory, fail_times=10)
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=service,
        clock=lambda: BASE,
        retry_delay_seconds=0.0,
    )

    first = worker.run_once()
    assert first.retried == 1

    second = EvaluationWorker(
        session_factory=session_factory,
        service=service,
        clock=lambda: BASE + timedelta(seconds=1),
        retry_delay_seconds=0.0,
    ).run_once()

    assert second.failed == 1
    row = _row(session_factory, "exec-1")
    assert row.status == JOB_STATUS_FAILED
    assert row.attempt_count == 2
    assert service.calls == ["exec-1", "exec-1"]


def test_a_completed_job_is_not_claimable_again(session_factory):
    _plan(session_factory, "plan-1")
    _job(
        session_factory,
        plan_id="plan-1",
        execution_id="exec-1",
        status=JOB_STATUS_COMPLETED,
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
    )

    assert worker.claim() == ()


def test_a_claimed_but_unstarted_job_can_be_released(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-1")
    first = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
    )

    assert first.claim() == ("exec-1",)
    assert first.release_claim("exec-1") is True

    row = _row(session_factory, "exec-1")
    assert row.status == JOB_STATUS_PENDING
    assert row.lease_owner is None

    second = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
    )
    assert second.claim() == ("exec-1",)


def test_a_new_worker_discovers_a_job_accepted_before_it_started(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-1")
    service = JobService(session_factory)

    worker = EvaluationWorker(
        session_factory=session_factory, service=service, clock=lambda: BASE
    )
    report = worker.run_once()

    assert report.completed == 1
    assert _row(session_factory, "exec-1").status == JOB_STATUS_COMPLETED


def test_a_pending_row_is_what_persistence_means_by_accepted(session_factory):
    _plan(session_factory, "plan-1")
    _job(session_factory, plan_id="plan-1", execution_id="exec-1")

    with session_factory() as session:
        queued = PersistedPlanExecutionRepository(session).get_required("exec-1")
        assert queued.status == JOB_STATUS_PENDING
        assert queued.attempt_count == 0
        assert queued.available_at is None
