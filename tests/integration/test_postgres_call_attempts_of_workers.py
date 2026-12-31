"""On real PostgreSQL: a dead worker leaves one lost row, and two workers never leave an open one."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode, FailedRequest, ReachedAgent
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.run_attempts import RunAttempts
from ai_eval_platform.evaluation.run_lifecycle import EXECUTION_METADATA_KEY
from ai_eval_platform.release.job_recovery import recover_lost_job
from ai_eval_platform.storage.models import AgentCallAttempt, PersistedPlanExecution, Run
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.repeat_support import declare
from tests.integration.postgres_support import (
    SessionFactory,
    apply_migrations,
    fresh_database,
    requires_postgres,
    seed_release_data,
)
from tests.storage.attempt_support import seed_execution
from tests.worker.test_call_attempt_causes import a_dead_worker_leaves_one_lost_row
from tests.worker.test_evaluation_worker import JobService

pytestmark = requires_postgres

EXECUTION = "exec-t-1"
ROUNDS = 25


@pytest.fixture()
def database():
    with fresh_database("ai_eval_h2b") as url:
        apply_migrations(url)
        factory = SessionFactory(url)
        try:
            yield url, factory
        finally:
            factory.dispose()


def test_a_dead_worker_leaves_one_lost_row_and_the_next_worker_reclaims(database):
    url, factory = database
    seed_release_data(factory)
    a_dead_worker_leaves_one_lost_row(url, factory)


def _now():
    return datetime.now(timezone.utc)


def _running(factory, run_id, case_id="case-a-t-1"):
    attempts = RunAttempts(
        session_factory=factory, clock=_now, execution_id=EXECUTION, case_id=case_id, run_id=run_id
    )
    with factory() as session:
        job = session.get(PersistedPlanExecution, EXECUTION)
        job.status, job.lease_owner, job.attempt_count = "running", "slow-worker", 0
        job.lease_expires_at = _now() - timedelta(minutes=1)
        session.add(
            Run(
                run_id=run_id, agent_id="agent-t-1", agent_version_id="av-t-1", tenant_id="t-1", status="running",
                started_at=_now(), metadata_json={EXECUTION_METADATA_KEY: EXECUTION},
            )
        )
        session.flush()
        attempts.open_first(session, started_at=_now())
    return attempts


def _repeat(attempts, results):
    attempts.request_failed(FailedRequest(AgentFailureCode.SERVICE_UNAVAILABLE, 503, ReachedAgent.MAYBE))
    try:
        results.append(attempts.may_repeat())
    except EvaluationExecutionError as error:
        results.append("closed by another worker" in str(error))


def _claim_when_free(worker):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        found = worker.claim()
        if found:
            return found
        time.sleep(0.01)
    return ()


def _rows(factory, run_id):
    with factory() as session:
        return list(
            session.scalars(
                select(AgentCallAttempt).where(AgentCallAttempt.run_id == run_id)
                .order_by(AgentCallAttempt.attempt_number)
            )
        )


def test_two_workers_racing_on_one_run_never_leave_an_open_row(database):
    url, factory = database
    seed_execution(factory.engine, cases=tuple(f"race{number}" for number in range(ROUNDS)))
    declare(factory, versions=("av-t-1",))
    slow, fast = SessionFactory(url), SessionFactory(url)
    try:
        for number in range(ROUNDS):
            run_id, case_id = f"race-{number}", f"case-race{number}-t-1"
            _running(factory, run_id, case_id)
            attempts = RunAttempts(
                session_factory=slow, clock=_now, execution_id=EXECUTION, case_id=case_id, run_id=run_id
            )
            worker = EvaluationWorker(session_factory=fast, service=JobService(fast), owner=f"fast-{number}")
            start, results, claimed = threading.Barrier(2, timeout=30), [], []

            def repeat():
                start.wait()
                _repeat(attempts, results)

            def claim():
                start.wait()
                claimed.append(_claim_when_free(worker))

            threads = [threading.Thread(target=repeat), threading.Thread(target=claim)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)

            assert (results, claimed) == ([True], [(EXECUTION,)])
            found = _rows(factory, run_id)
            assert found[-1].failure_code == "WORKER_LOST"
            assert [row for row in found if row.ended_at is None] == []
            assert [row.cause for row in found][1:] in ([], ["HTTP"])
    finally:
        slow.dispose()
        fast.dispose()


def test_a_repeat_waits_for_a_claim_instead_of_blocking_it(database):
    url, factory = database
    seed_execution(factory.engine)
    declare(factory, versions=("av-t-1",))
    attempts = _running(factory, "run-slow")
    taker, results = SessionFactory(url), []
    thread = threading.Thread(target=_repeat, args=(attempts, results))
    try:
        with taker() as session:
            found = recover_lost_job(
                session, execution_id=EXECUTION, observed_token=0, owner="fast", now=_now(),
                lease_expires_at=_now() + timedelta(minutes=1),
            )
            thread.start()
            _wait_until_blocked(factory)
            assert (found.handed_over, found.closed_runs) == (True, ("run-slow",))
        thread.join(timeout=60)
    finally:
        taker.dispose()

    assert results == [True]
    (row,) = _rows(factory, "run-slow")
    assert (row.failure_code, row.ended_at is None) == ("WORKER_LOST", False)


def _wait_until_blocked(factory):
    deadline = time.monotonic() + 30
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    while time.monotonic() < deadline:
        with factory() as session:
            if session.scalar(waiting):
                return
        time.sleep(0.05)
    pytest.fail("the repeat did not wait for the claim")
