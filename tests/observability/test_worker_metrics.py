"""Worker counters for success, retry and permanent failure (SQLite)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ai_eval_platform.observability import metrics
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
)
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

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
    max_attempts: int = 3,
) -> None:
    with session_factory() as session:
        session.add(
            PersistedPlanExecution(
                execution_id=execution_id,
                plan_id=plan_id,
                status=status,
                attempt_count=0,
                max_attempts=max_attempts,
                evaluation_run_ids=[],
            )
        )


def _row(session_factory, execution_id: str):
    with session_factory() as session:
        return session.get(PersistedPlanExecution, execution_id)


class JobService:
    def __init__(self, session_factory, *, fail_times: int = 0, error=None):
        self._session_factory = session_factory
        self._fail_times = fail_times
        self._error = error or RuntimeError("transient failure")
        self.calls: list[str] = []

    def renew_lease(self, execution_id: str) -> datetime:
        return BASE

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


def _counter(name: str, selector: str = "") -> float:
    body = metrics.render().decode("utf-8")

    for line in body.splitlines():
        if not line.startswith(name):
            continue

        if selector and selector not in line:
            continue

        if line.startswith(name + "{") or line.startswith(name + " "):
            return float(line.rsplit(" ", 1)[1])

    return 0.0


def _histogram_count(name: str, selector: str = "") -> float:
    return _counter(f"{name}_count", selector)


def test_success_increments_claimed_and_completed(session_factory):
    _plan(session_factory, "plan-success")
    _job(session_factory, plan_id="plan-success", execution_id="exec-success")
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
    )

    claimed_before = _counter("ai_eval_jobs_claimed_total")
    completed_before = _counter(
        "ai_eval_jobs_completed_total", 'outcome="completed"'
    )
    duration_before = _histogram_count(
        "ai_eval_job_duration_seconds", 'outcome="completed"'
    )

    report = worker.run_once()

    assert report.completed == 1
    assert _counter("ai_eval_jobs_claimed_total") == claimed_before + 1
    assert (
        _counter("ai_eval_jobs_completed_total", 'outcome="completed"')
        == completed_before + 1
    )
    assert (
        _histogram_count(
            "ai_eval_job_duration_seconds", 'outcome="completed"'
        )
        == duration_before + 1
    )
    assert _row(session_factory, "exec-success").status == JOB_STATUS_COMPLETED


def test_retry_increments_the_retry_counters(session_factory):
    _plan(session_factory, "plan-retry")
    _job(session_factory, plan_id="plan-retry", execution_id="exec-retry")
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory, fail_times=1),
        clock=lambda: BASE,
    )

    retries_before = _counter("ai_eval_job_retries_total")
    outcome_before = _counter(
        "ai_eval_jobs_completed_total", 'outcome="retry_pending"'
    )

    report = worker.run_once()

    assert report.retried == 1
    assert _counter("ai_eval_job_retries_total") == retries_before + 1
    assert (
        _counter("ai_eval_jobs_completed_total", 'outcome="retry_pending"')
        == outcome_before + 1
    )
    assert _row(session_factory, "exec-retry").status == JOB_STATUS_RETRY_PENDING


def test_permanent_failure_increments_the_failure_counter(session_factory):
    _plan(session_factory, "plan-failure")
    _job(
        session_factory,
        plan_id="plan-failure",
        execution_id="exec-failure",
        max_attempts=1,
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory, fail_times=10),
        clock=lambda: BASE,
    )

    failures_before = _counter(
        "ai_eval_job_failures_total", 'error_type="RuntimeError"'
    )
    outcome_before = _counter(
        "ai_eval_jobs_completed_total", 'outcome="failed"'
    )

    report = worker.run_once()

    assert report.failed == 1
    assert (
        _counter("ai_eval_job_failures_total", 'error_type="RuntimeError"')
        == failures_before + 1
    )
    assert (
        _counter("ai_eval_jobs_completed_total", 'outcome="failed"')
        == outcome_before + 1
    )
    assert _row(session_factory, "exec-failure").status == JOB_STATUS_FAILED


def test_broken_metric_backend_does_not_break_a_job(
    session_factory, monkeypatch
):
    class BrokenMetric:
        def labels(self, **kwargs):
            raise RuntimeError("metrics backend is down")

    monkeypatch.setattr(metrics, "JOBS_CLAIMED", BrokenMetric())
    monkeypatch.setattr(metrics, "JOBS_COMPLETED", BrokenMetric())
    monkeypatch.setattr(metrics, "JOB_DURATION", BrokenMetric())

    _plan(session_factory, "plan-broken")
    _job(session_factory, plan_id="plan-broken", execution_id="exec-broken")
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=JobService(session_factory),
        clock=lambda: BASE,
    )

    report = worker.run_once()

    assert report.completed == 1
    assert _row(session_factory, "exec-broken").status == JOB_STATUS_COMPLETED
