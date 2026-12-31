"""Workers that really die, and what is left of their job."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from ai_eval_platform.storage.models import AgentCallAttempt, PersistedPlanExecution, Run
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.test_agent_failure_codes import SILENT, serving
from tests.evaluation.test_http_invoker import invoker
from tests.integration.postgres_support import SessionFactory
from tests.worker.dying_worker import URL_VARIABLE, trigger
from tests.worker.kept_answer_support import OLD, REPO, CountingAgent, begin, stored
from tests.worker.test_stuck_failed_jobs import _killed_after_failed

ANY_TIME = tuple(range(1, 20))


def silent_at(number, version=OLD, times=ANY_TIME):
    return {(version, number, time_): SILENT for time_ in times}


def job_values(factory, execution_id):
    return stored(factory, PersistedPlanExecution)[execution_id]


def state_of(factory, execution_id):
    row = job_values(factory, execution_id)
    return row["status"], row["attempt_count"]


def lapse(factory, execution_id):
    with factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)
        assert row.status == "running"
        row.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)


def dies_while_asking(factory, agent, execution_id):
    """A real worker process is killed while its silent request is open."""
    with serving(agent) as (agent_url, _seen):
        child = subprocess.Popen(
            [sys.executable, "-m", "tests.worker.killed_http_worker", agent_url],
            cwd=REPO, env={**os.environ, URL_VARIABLE: factory.url},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 60
            while not _is_waiting(agent):
                if child.poll() is not None:
                    return False
                assert time.monotonic() < deadline
                time.sleep(0.02)
        finally:
            child.kill()
            child.wait(timeout=60)
    agent.special[(*agent.asked[-1], agent.asked.count(agent.asked[-1]))] = None
    lapse(factory, execution_id)
    return True


def _is_waiting(agent):
    if not agent.asked:
        return False
    last = agent.asked[-1]
    return agent.special.get((*last, agent.asked.count(last))) is SILENT


def dies_before_asking(factory, execution_id):
    _killed_after_failed(factory.url, "BEFORE")
    lapse(factory, execution_id)


def a_lost_job(factory, number=3, tenant_id=None):
    execution_id = begin(factory, tenant_id=tenant_id)
    agent = CountingAgent(silent_at(number, times=(1,)))
    assert dies_while_asking(factory, agent, execution_id)
    return execution_id, agent


def operator(factory, url, name="operator", **settings):
    return trigger(factory, invoker(url, **settings), name)._release


def sweep(factory, agent, name="operator", **settings):
    with serving(agent) as (url, _seen):
        return operator(factory, url, name, **settings).reconcile()


def lost_runs(factory):
    return [row for row in stored(factory, AgentCallAttempt).values() if row["failure_code"] == "WORKER_LOST"]


def statuses_of_runs(factory):
    return sorted(row["status"] for row in stored(factory, Run).values())


def recovered_once_by_two_workers_and_a_sweep(url, factory):
    execution_id, _agent = a_lost_job(factory)
    start, errors, reports = threading.Barrier(3, timeout=30), [], []
    agent = CountingAgent()
    factories = [SessionFactory(url) for _ in range(3)]

    def together(action):
        try:
            start.wait()
            reports.append(action())
        except Exception as error:
            errors.append(error)

    with serving(agent) as (agent_url, seen):
        workers = [
            EvaluationWorker(session_factory=own, service=trigger(own, invoker(agent_url), f"racer-{number}"))
            for number, own in enumerate(factories[:2])
        ]
        actions = [worker.run_once for worker in workers]
        actions.append(operator(factories[2], agent_url, "sweeper").reconcile)
        threads = [threading.Thread(target=together, args=(action,)) for action in actions]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        assert len(seen) == len(agent.asked)
    for own in factories:
        own.dispose()

    assert errors == [] and len(reports) == 3
    assert state_of(factory, execution_id) == ("completed", 1)
    assert len(lost_runs(factory)) == 1
    assert set(agent.times.values()) == {1} and len(agent.asked) == 8
