"""A failed attempt is counted together with its failed state, so a job with attempts left is never stuck."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select

from ai_eval_platform.release import ReleaseExecutionError
from ai_eval_platform.storage.models import Base, PersistedPlanExecution, PolicyDecision
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.integration.postgres_support import (
    SessionFactory,
    apply_migrations,
    fresh_database,
    requires_postgres,
    seed_release_data,
)
from tests.release.conftest import build_plan, engine, seeded, session_factory  # noqa: F401
from tests.worker.dying_worker import (
    READY_LINE,
    URL_VARIABLE,
    AfterFailure,
    FailingInvoker,
    healthy_worker,
    trigger,
)

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=requires_postgres)])
def database(request, tmp_path):
    if request.param == "sqlite":
        url = f"sqlite+pysqlite:///{(tmp_path / 'jobs.db').as_posix()}"
        created = create_engine(url, future=True)
        Base.metadata.create_all(created)
        created.dispose()
        yield from _seeded(url)
        return
    with fresh_database("ai_eval_stuck") as url:
        apply_migrations(url)
        yield from _seeded(url)


def _seeded(url):
    factory = SessionFactory(url)
    try:
        seed_release_data(factory)
        yield url, factory
    finally:
        factory.dispose()


def _begin(factory, *, attempts=0):
    execution_id = trigger(factory, FailingInvoker("ERROR"), "api").begin(build_plan()).execution_id
    with factory() as session:
        session.get(PersistedPlanExecution, execution_id).attempt_count = attempts
    return execution_id


def _values(factory, execution_id):
    with factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)
        return {column.key: getattr(row, column.key) for column in PersistedPlanExecution.__table__.columns}


def _job(factory, execution_id):
    row = _values(factory, execution_id)
    return row["status"], row["attempt_count"], row["max_attempts"]


def _killed_after_failed(url, kind):
    child = subprocess.Popen(
        [sys.executable, "-m", "tests.worker.dying_worker", kind],
        cwd=REPO, env={**os.environ, URL_VARIABLE: url},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        line = child.stdout.readline()
        if line.strip() != READY_LINE:
            child.wait(timeout=60)
            pytest.fail(f"the worker did not fail its job: {child.stderr.read()}")
    finally:
        child.kill()
        child.communicate(timeout=60)
    assert child.returncode != 0


def _later():
    return datetime.now(timezone.utc) + timedelta(hours=1)


def test_a_worker_killed_after_failed_leaves_a_job_that_the_next_worker_finishes(database):
    url, factory = database
    execution_id = _begin(factory)

    _killed_after_failed(url, "ERROR")

    row = _values(factory, execution_id)
    assert (row["status"], row["attempt_count"], row["max_attempts"]) == ("retry_pending", 1, 3)
    assert (row["lease_owner"], row["error_type"]) == (None, "ReleaseExecutionError")
    assert row["error_message"] == f"Resumed execution '{execution_id}' failed again: the agent is broken"
    assert row["available_at"] is not None

    report = healthy_worker(factory, "next-worker", _later).run_once()
    assert (report.claimed, report.completed) == ((execution_id,), 1)
    assert _job(factory, execution_id) == ("completed", 1, 3)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(PolicyDecision)) == 1


@pytest.mark.parametrize(("kind", "before", "after"), [("STEP_LIMIT", 0, 1), ("CLAIMED", 0, 1), ("ERROR", 2, 3)])
def test_a_job_that_must_stay_failed_stays_failed_after_a_killed_worker(database, kind, before, after):
    url, factory = database
    execution_id = _begin(factory, attempts=before)

    _killed_after_failed(url, kind)

    assert _job(factory, execution_id) == ("failed", after, 3)
    assert healthy_worker(factory, "next-worker", _later).run_once().claimed == ()
    assert _job(factory, execution_id) == ("failed", after, 3)


def _with_a_failed_renewal(factory, kind):
    service = AfterFailure(
        trigger(factory, FailingInvoker(kind), "worker-a"), lambda self: self.renewal_failed.wait(timeout=30)
    )
    worker = EvaluationWorker(session_factory=factory, service=service, lease_renew_seconds=0.01)
    report = worker.run_once()
    assert service.renewal_failed.is_set()
    return report


def test_a_renewal_that_fails_after_the_failure_does_not_lose_the_attempt(session_factory, seeded):
    execution_id = _begin(session_factory)

    report = _with_a_failed_renewal(session_factory, "ERROR")

    assert _job(session_factory, execution_id) == ("retry_pending", 1, 3)
    assert (report.retried, report.skipped) == (1, 0)
    assert healthy_worker(session_factory, "next-worker", _later).run_once().completed == 1


@pytest.mark.parametrize(("kind", "before", "after"), [("STEP_LIMIT", 0, 1), ("CLAIMED", 0, 1), ("ERROR", 2, 3)])
def test_a_failed_renewal_revives_no_job_that_must_stay_failed(session_factory, seeded, kind, before, after):
    execution_id = _begin(session_factory, attempts=before)

    report = _with_a_failed_renewal(session_factory, kind)

    assert (_job(session_factory, execution_id), report.failed) == (("failed", after, 3), 1)
    assert healthy_worker(session_factory, "next-worker", _later).run_once().claimed == ()


def test_a_worker_that_lost_its_lease_writes_nothing(session_factory, seeded):
    execution_id = _begin(session_factory)
    taken = {}

    class TakenOver(FailingInvoker):
        def invoke(self, **options):
            with session_factory() as session:
                row = session.get(PersistedPlanExecution, execution_id)
                row.lease_owner, row.lease_token = "worker-b", row.lease_token + 1
            taken.update(_values(session_factory, execution_id))
            return super().invoke(**options)

    service = trigger(session_factory, TakenOver("ERROR"), "worker-a")
    report = EvaluationWorker(session_factory=session_factory, service=service).run_once()

    assert report.skipped == 1
    assert _values(session_factory, execution_id) == taken


def test_a_living_worker_counts_a_failed_attempt_once(session_factory, seeded):
    execution_id = _begin(session_factory)
    invoker = FailingInvoker("ERROR")
    now = [datetime.now(timezone.utc)]
    worker = EvaluationWorker(
        session_factory=session_factory, service=trigger(session_factory, invoker, "worker-a"), clock=lambda: now[0],
        retry_delay_seconds=30.0,
    )
    seen = []
    for _ in range(4):
        worker.run_once()
        seen.append(_job(session_factory, execution_id)[:2])
        if len(seen) == 1:
            available = _values(session_factory, execution_id)["available_at"].replace(tzinfo=timezone.utc)
            assert available == now[0] + timedelta(seconds=30)
        now[0] += timedelta(hours=1)

    assert seen == [("retry_pending", 1), ("retry_pending", 2), ("failed", 3), ("failed", 3)]
    assert invoker.asked == 3


def test_an_execution_outside_a_worker_stays_failed_and_is_counted(session_factory, seeded):
    execution_id = _begin(session_factory)

    with pytest.raises(ReleaseExecutionError, match="failed again"):
        trigger(session_factory, FailingInvoker("ERROR"), "operator").execute(execution_id)

    row = _values(session_factory, execution_id)
    assert (row["status"], row["attempt_count"], row["error_type"]) == ("failed", 1, "RuntimeError")
