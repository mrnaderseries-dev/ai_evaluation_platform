"""Worker skip/reclaim outcomes, metrics, logs and correlation ids."""

from __future__ import annotations

import io
import json
import logging
from datetime import datetime, timezone

from ai_eval_platform.observability import metrics
from ai_eval_platform.observability.logging import reset_logging, setup_logging
from ai_eval_platform.storage.models import (
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    utc_now,
)
from ai_eval_platform.storage.repositories import (
    JOB_STATUS_COMPLETED,
    JOB_STATUS_PENDING,
    JOB_STATUS_RUNNING,
)
from ai_eval_platform.release.domain import LiveLeaseRefusal
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.observability.helpers import value
from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
)

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _plan(factory, plan_id: str) -> None:
    with factory() as session:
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


def _job(factory, *, plan_id: str, execution_id: str, **fields) -> None:
    with factory() as session:
        session.add(
            PersistedPlanExecution(
                execution_id=execution_id,
                plan_id=plan_id,
                status=fields.pop("status", JOB_STATUS_PENDING),
                attempt_count=fields.pop("attempt_count", 0),
                max_attempts=fields.pop("max_attempts", 3),
                evaluation_run_ids=[],
                **fields,
            )
        )


def _row(factory, execution_id: str):
    with factory() as session:
        return session.get(PersistedPlanExecution, execution_id)


class CompletingService:
    def renew_lease(self, execution_id: str) -> datetime:
        return BASE

    def execute(self, execution_id: str) -> object:
        with self._factory() as session:
            row = session.get(PersistedPlanExecution, execution_id)
            row.status = JOB_STATUS_COMPLETED
            row.completed_at = utc_now()
            row.lease_owner = None
            row.lease_expires_at = None
        return object()

    def __init__(self, factory) -> None:
        self._factory = factory


class LiveLeaseService:
    def renew_lease(self, execution_id: str) -> datetime:
        return BASE

    def execute(self, execution_id: str) -> object:
        raise LiveLeaseRefusal(
            f"execution {execution_id} is running under a live lease"
        )


def test_expired_running_lease_is_reclaimed_and_counted(session_factory):
    _plan(session_factory, "plan-reclaim")
    _job(
        session_factory,
        plan_id="plan-reclaim",
        execution_id="exec-reclaim",
        status=JOB_STATUS_RUNNING,
        lease_owner="dead-worker",
        lease_expires_at=BASE.replace(year=2025),
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=CompletingService(session_factory),
        clock=lambda: BASE,
        lease_seconds=60,
    )

    expirations = value(metrics.LEASE_EXPIRATIONS.name, component="worker")
    reclaims = value(metrics.LEASE_RECLAIMS.name, component="worker")
    report = worker.run_once()

    assert report.completed == 1
    assert (
        value(metrics.LEASE_EXPIRATIONS.name, component="worker")
        == expirations + 1
    )
    assert value(metrics.LEASE_RECLAIMS.name, component="worker") == reclaims + 1
    assert _row(session_factory, "exec-reclaim").status == JOB_STATUS_COMPLETED


def test_a_live_lease_skip_consumes_no_retry_budget(session_factory):
    _plan(session_factory, "plan-live")
    _job(
        session_factory,
        plan_id="plan-live",
        execution_id="exec-live",
        attempt_count=1,
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=LiveLeaseService(),
        clock=lambda: BASE,
    )

    retries = value(metrics.JOB_RETRIES.name)
    lost = value(metrics.LEASE_LOST.name, component="worker")
    report = worker.run_once()

    assert report.skipped == 1
    assert value(metrics.JOB_RETRIES.name) == retries
    assert value(metrics.LEASE_LOST.name, component="worker") == lost + 1

    row = _row(session_factory, "exec-live")
    assert row.status == JOB_STATUS_PENDING
    assert row.attempt_count == 1


def test_success_log_carries_the_job_correlation_id(session_factory):
    _plan(session_factory, "plan-cid")
    _job(
        session_factory,
        plan_id="plan-cid",
        execution_id="exec-cid",
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=CompletingService(session_factory),
        clock=lambda: BASE,
    )

    reset_logging()
    buffer = io.StringIO()
    setup_logging("worker", stream=buffer, log_format="json")

    try:
        worker.run_once()
    finally:
        reset_logging()

    records = [
        json.loads(line)
        for line in buffer.getvalue().splitlines()
        if line.strip()
    ]
    completed = [
        record
        for record in records
        if record["message"] == "evaluation job completed"
    ]

    assert completed
    assert completed[-1]["execution_id"] == "exec-cid"
    assert completed[-1]["correlation_id"] == "job-exec-cid"
    assert "CANARY" not in json.dumps(completed)
