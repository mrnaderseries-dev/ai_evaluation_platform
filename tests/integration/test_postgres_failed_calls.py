"""On real PostgreSQL: a failed agent call is one ledger entry, however many workers close its run."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.run_lifecycle import close_lost_runs
from ai_eval_platform.storage.agent_call_numbers import call_numbers
from ai_eval_platform.storage.coverage_gaps import CoverageGapRepository, record_failed_call
from ai_eval_platform.storage.models import AgentCallAttempt, CoverageGapOccurrence, Run

from tests.evaluation.repeat_support import declare
from tests.integration.postgres_support import SessionFactory, requires_postgres
from tests.integration.test_postgres_call_attempts_of_workers import (  # noqa: F401
    EXECUTION,
    _now,
    _repeat,
    _running,
    database,
)
from tests.storage.attempt_support import seed_execution

pytestmark = requires_postgres


def _entries(factory):
    with factory() as session:
        return [
            (row.kind, row.code, row.run_id, row.tenant_id, row.agent_version_id)
            for row in session.scalars(select(CoverageGapOccurrence).order_by(CoverageGapOccurrence.run_id))
        ]


def test_the_ledger_takes_the_first_failure_and_only_once(database):
    _url, factory = database
    seed_execution(factory.engine)
    declare(factory, versions=("av-t-1",))
    results = []
    _repeat(_running(factory, "run-repeated"), results)
    with factory() as session:
        assert close_lost_runs(session, [EXECUTION], now=_now()) == ("run-repeated",)
    with factory() as session:
        record_failed_call(session, session.get(Run, "run-repeated"))

    assert results == [True]
    assert _entries(factory) == [("AGENT_CALL_FAILED", "SERVICE_UNAVAILABLE", "run-repeated", "t-1", "av-t-1")]
    with factory() as session:
        (total,) = CoverageGapRepository(session).totals(tenant_id="t-1")
        assert (total.code, total.count) == ("SERVICE_UNAVAILABLE", 1)
        assert CoverageGapRepository(session).totals(tenant_id="t-2") == []


@pytest.mark.parametrize("round_number", range(5))
def test_two_workers_closing_one_run_write_one_entry(database, round_number):
    url, factory = database
    seed_execution(factory.engine)
    run_id = f"run-{round_number}"
    _running(factory, run_id)
    factories, closed, errors = [SessionFactory(url), SessionFactory(url)], [], []
    start = threading.Barrier(2, timeout=30)

    def close(own):
        try:
            with own() as session:
                start.wait()
                closed.append(close_lost_runs(session, [EXECUTION], now=_now()))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=close, args=(own,)) for own in factories]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    for own in factories:
        own.dispose()

    assert errors == []
    assert sorted(closed) == [(), (run_id,)]
    assert _entries(factory) == [("AGENT_CALL_FAILED", "WORKER_LOST", run_id, "t-1", "av-t-1")]


def test_another_tenant_cannot_read_the_numbers(database):
    _url, factory = database
    seed_execution(factory.engine)
    seed_execution(factory.engine, tenant_id="t-2")
    _running(factory, "run-numbers")
    with factory() as session:
        assert close_lost_runs(session, [EXECUTION], now=_now()) == ("run-numbers",)
    with factory() as session:
        assert session.scalar(select(AgentCallAttempt.tenant_id)) == "t-1"
        own = call_numbers(session, EXECUTION, tenant_id="t-1")
        assert (own["av-t-1"].asked, own["av-t-1"].final_success) == (1, 0)
        assert call_numbers(session, EXECUTION, tenant_id="t-2") is None
        assert call_numbers(session, EXECUTION, unowned=True) is None
