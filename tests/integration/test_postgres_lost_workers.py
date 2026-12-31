"""On real PostgreSQL: a lost worker is counted once, whoever finds its job first."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import text

from tests.evaluation.repeat_support import declare
from tests.evaluation.test_run_attempts import SECRET
from tests.integration.postgres_support import SessionFactory, apply_migrations, fresh_database, requires_postgres
from tests.release.semantics4_support import TENANT, seed
from tests.worker.kept_answer_support import CASES, OLD, CountingAgent, begin, result_of, times
from tests.worker.lost_worker_support import (
    a_later_job,
    a_lost_job,
    a_sweep_passes_a_bad_job,
    a_worker_passes_a_bad_job,
    dies_while_asking,
    recovered_once_by_two_workers_and_a_sweep,
    rows_of_job,
    silent_at,
    state_of,
    sweep,
    two_lost_jobs,
)
from tests.worker.repeat_support import play, requests_of

pytestmark = requires_postgres

ROUNDS = 6


@contextmanager
def _database(tenant_id=None, profile=True):
    with fresh_database("ai_eval_h3d") as url:
        apply_migrations(url)
        factory = SessionFactory(url)
        try:
            seed(factory, n=CASES, tenant_id=tenant_id)
            if profile:
                declare(factory)
            yield url, factory
        finally:
            factory.dispose()


@pytest.mark.parametrize("_round", range(ROUNDS))
def test_two_workers_and_a_sweep_count_one_loss_once(_round):
    with _database() as (url, factory):
        recovered_once_by_two_workers_and_a_sweep(url, factory)


def test_a_worker_that_always_dies_asks_three_times():
    with _database() as (_url, factory):
        execution_id, agent = begin(factory), CountingAgent(silent_at(3))
        for _lost in range(3):
            assert dies_while_asking(factory, agent, execution_id)
        play(factory, agent, passes=2)
        assert agent.times[(OLD, 3)] == 3
        assert [row[1] for row in requests_of(factory)] == ["WORKER_LOST"] * 3
        assert state_of(factory, execution_id) == ("failed", 3)


@pytest.mark.parametrize("tenant_id", [None, TENANT])
def test_a_worker_that_dies_once_leaves_a_job_with_a_decision(tenant_id):
    with _database(tenant_id) as (_url, factory):
        execution_id, agent = a_lost_job(factory, tenant_id=tenant_id)
        play(factory, agent, passes=1)
        assert agent.times == times(old_3=2)
        assert state_of(factory, execution_id) == ("completed", 1)
        assert len(result_of(factory, execution_id).decisions) == 1


def _refuse_the_recovery_of(factory, execution_id):
    (run_id,) = [key for key, row in rows_of_job(factory, execution_id)[2].items() if row["status"] == "running"]
    with factory() as session:
        session.execute(text(
            "CREATE FUNCTION refuse_recovery() RETURNS trigger LANGUAGE plpgsql AS "
            f"$$ BEGIN RAISE EXCEPTION '{SECRET}'; END $$"
        ))
        session.execute(text(
            "CREATE TRIGGER refuse_recovery BEFORE INSERT ON events FOR EACH ROW "
            f"WHEN (NEW.event_type = 'run_failed' AND NEW.run_id = '{run_id}') "
            "EXECUTE FUNCTION refuse_recovery()"
        ))


def test_a_worker_passes_a_bad_job_and_takes_a_waiting_one(caplog):
    with _database() as (_url, factory):
        bad, _agent = a_lost_job(factory)
        good = a_later_job(factory)
        _refuse_the_recovery_of(factory, bad)
        a_worker_passes_a_bad_job(factory, bad, good, caplog, SECRET)


@pytest.mark.parametrize("passes", [a_worker_passes_a_bad_job, a_sweep_passes_a_bad_job], ids=["worker", "sweep"])
def test_a_bad_job_does_not_stop_the_recovery_of_the_next(caplog, passes):
    with _database() as (_url, factory):
        bad, good = two_lost_jobs(factory)
        _refuse_the_recovery_of(factory, bad)
        passes(factory, bad, good, caplog, SECRET)


def test_without_a_profile_a_sweep_ends_the_lost_job():
    with _database(profile=False) as (_url, factory):
        execution_id, _agent = a_lost_job(factory)
        agent = CountingAgent()
        (result,) = sweep(factory, agent).results
        assert result.action == "ended" and "NOT_PROVEN_HARMLESS" in result.reason
        assert agent.asked == [] and state_of(factory, execution_id) == ("failed", 1)
