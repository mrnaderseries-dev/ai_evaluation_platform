"""On real PostgreSQL: one rule for every repeat, and never more than three requests for one question."""

from __future__ import annotations

import threading
from contextlib import contextmanager

import pytest

from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.integration.postgres_support import SessionFactory, apply_migrations, fresh_database, requires_postgres
from tests.release.semantics4_support import TENANT, seed
from tests.worker.kept_answer_support import CASES, NEW, OLD, CountingAgent, begin, says, times
from tests.worker.repeat_support import BUSY, always, declare, job_of, one_pass, play, requests_of

pytestmark = requires_postgres


@contextmanager
def _database(tenant_id=None):
    with fresh_database("ai_eval_h3b") as url:
        apply_migrations(url)
        factory = SessionFactory(url)
        try:
            seed(factory, n=CASES, tenant_id=tenant_id)
            yield url, factory
        finally:
            factory.dispose()


@pytest.mark.parametrize("tenant_id", [None, TENANT])
def test_a_harmless_question_gets_its_answer_from_the_repeated_job(tenant_id):
    with _database(tenant_id) as (_url, factory):
        declare(factory)
        execution_id = begin(factory, tenant_id=tenant_id)
        agent = CountingAgent({(OLD, 3, 1): BUSY, (OLD, 3, 2): BUSY, (NEW, 2, 1): answer(500)})
        play(factory, agent)
        assert agent.times == times(old_3=3, new_2=2)
        assert job_of(factory, execution_id).state == ("completed", 1)
        assert [row[0] for row in requests_of(factory)] == ["FIRST", "HTTP", "JOB"]


@pytest.mark.parametrize("tool", [None, "delete_everything"], ids=["no profile", "undeclared tool"])
def test_a_question_that_is_not_proven_harmless_is_asked_once(tool):
    with _database() as (_url, factory):
        special = {(OLD, 3, 1): BUSY}
        if tool:
            declare(factory)
            special[(OLD, 1, 1)] = says("2", tool_calls=[{"name": tool, "success": True}])
        execution_id, agent = begin(factory), CountingAgent(special)
        play(factory, agent)
        assert agent.times[(OLD, 3)] == 1
        job = job_of(factory, execution_id)
        assert job.state == ("failed", 1)
        assert "NOT_PROVEN_HARMLESS" in job.message and "First failure: SERVICE_UNAVAILABLE, HTTP 503." in job.message


def test_two_workers_together_send_three_requests_at_most():
    with _database() as (url, factory):
        declare(factory)
        execution_id, agent = begin(factory), CountingAgent(always(BUSY))
        factories = [SessionFactory(url) for _ in range(2)]
        try:
            with serving(agent) as (agent_url, seen):
                for hour in range(4):
                    together, errors = threading.Barrier(2, timeout=30), []

                    def work(own, number):
                        try:
                            together.wait()
                            one_pass(own, agent_url, hour, name=f"worker-{number}-{hour}")
                        except Exception as error:
                            errors.append(error)

                    threads = [
                        threading.Thread(target=work, args=(own, number)) for number, own in enumerate(factories)
                    ]
                    for thread in threads:
                        thread.start()
                    for thread in threads:
                        thread.join(timeout=120)
                    assert errors == [] and not any(thread.is_alive() for thread in threads)
                assert len(seen) == 5
        finally:
            for own in factories:
                own.dispose()
        assert agent.times == {(OLD, 1): 1, (OLD, 2): 1, (OLD, 3): 3}
        assert len(requests_of(factory)) == 3
        assert job_of(factory, execution_id).state == ("failed", 2)
