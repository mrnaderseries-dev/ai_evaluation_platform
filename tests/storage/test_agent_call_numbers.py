"""How often each version was reached, counted from the attempt rows of one execution."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.storage.agent_call_attempts import AttemptResult, close_attempt
from ai_eval_platform.storage.agent_call_numbers import RepeatCount, call_numbers
from ai_eval_platform.storage.models import AgentVersion, Base, Run

from tests.storage.attempt_support import begin, later, seed_execution

FIRST, SECOND = "av-t-1", "av-second"
OPEN = object()


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", future=True,
        connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    seed_execution(engine, cases=("a", "b", "c"))
    with Session(engine, autoflush=False) as opened:
        opened.add(AgentVersion(agent_version_id=SECOND, agent_id="agent-t-1", version="2", tenant_id="t-1"))
        opened.flush()
        yield opened
    engine.dispose()


def run(session, case, status, *requests, version=FIRST):
    run_id = f"run-{len(session.query(Run).all())}"
    session.add(Run(run_id=run_id, agent_id="agent-t-1", agent_version_id=version, status=status, tenant_id="t-1"))
    for cause, code in requests:
        attempt = begin(session, run_id, case, cause)
        if code is not OPEN:
            close_attempt(session, attempt.attempt_id, AttemptResult(failure_code=code), ended_at=later(1))


def numbers(session, version=FIRST, **scope):
    return call_numbers(session, "exec-t-1", **scope)[version]


def test_a_clean_version_was_reached_at_once_even_when_the_answer_was_wrong(session):
    for case in "abc":
        run(session, case, "completed", ("FIRST", None))
    found = numbers(session)
    assert (found.asked, found.first_success, found.final_success) == (3, 3, 3)
    assert (found.repeats, found.asked_again_after_an_answer, found.not_finished) == ((), (), ())


def test_a_success_after_a_503_is_final_but_not_first(session):
    run(session, "a", "completed", ("FIRST", "SERVICE_UNAVAILABLE"), ("HTTP", "SERVICE_UNAVAILABLE"), ("HTTP", None))
    run(session, "b", "completed", ("FIRST", None))
    found = numbers(session)
    assert (found.asked, found.first_success, found.final_success) == (2, 1, 2)
    assert found.repeats == (RepeatCount("HTTP", "SERVICE_UNAVAILABLE", 2),)
    assert found.asked_again_after_an_answer == ()


def test_repeats_are_counted_by_cause_and_by_the_failure_before_them(session):
    run(session, "a", "failed", ("FIRST", "SERVICE_UNAVAILABLE"), ("HTTP", "SERVER_ERROR"))
    run(session, "a", "completed", ("JOB", None))
    run(session, "b", "failed", ("FIRST", "WORKER_LOST"))
    run(session, "b", "failed", ("RECLAIM", "SERVER_ERROR"))
    run(session, "b", "completed", ("JOB", None))
    found = numbers(session)
    assert (found.asked, found.first_success, found.final_success) == (2, 0, 2)
    assert found.repeats == (
        RepeatCount("HTTP", "SERVICE_UNAVAILABLE", 1),
        RepeatCount("JOB", "SERVER_ERROR", 2),
        RepeatCount("RECLAIM", "WORKER_LOST", 1),
    )


def test_an_answered_case_that_is_asked_again_is_listed(session):
    run(session, "a", "completed", ("FIRST", None))
    run(session, "a", "failed", ("JOB", "SERVER_ERROR"))
    run(session, "b", "completed", ("FIRST", None))
    found = numbers(session)
    assert (found.asked, found.first_success, found.final_success) == (2, 2, 1)
    assert found.repeats == (RepeatCount("JOB", None, 1),)
    assert found.asked_again_after_an_answer == ("case-a-t-1",)


def test_a_step_limit_is_reached_but_is_no_success_and_no_answer(session):
    run(session, "a", "failed", ("FIRST", None))
    run(session, "a", "completed", ("PERSON", None))
    found = numbers(session)
    assert (found.asked, found.first_success, found.final_success) == (1, 0, 1)
    assert found.asked_again_after_an_answer == ()


def test_an_open_row_is_neither_success_nor_failure(session):
    run(session, "a", "completed", ("FIRST", None))
    run(session, "a", "running", ("JOB", OPEN))
    run(session, "b", "running", ("FIRST", OPEN))
    run(session, "c", "completed", ("FIRST", None))
    found = numbers(session)
    assert (found.asked, found.first_success, found.final_success) == (3, 1, 1)
    assert found.not_finished == ("case-a-t-1", "case-b-t-1")


def test_two_versions_are_never_mixed(session):
    run(session, "a", "completed", ("FIRST", "RATE_LIMITED"), ("HTTP", None))
    run(session, "a", "completed", ("FIRST", None), version=SECOND)
    run(session, "b", "completed", ("FIRST", None), version=SECOND)
    first, second = numbers(session), numbers(session, SECOND)
    assert (first.asked, first.first_success, first.final_success, len(first.repeats)) == (1, 0, 1, 1)
    assert (second.asked, second.first_success, second.final_success, second.repeats) == (2, 2, 2, ())


def test_an_execution_without_rows_is_not_recorded(session):
    session.add(Run(run_id="old", agent_id="agent-t-1", agent_version_id=FIRST, status="completed", tenant_id="t-1"))
    session.flush()
    assert call_numbers(session, "exec-t-1") is None


def test_another_tenant_and_the_unowned_scope_see_nothing(session):
    run(session, "a", "completed", ("FIRST", None))
    assert numbers(session, tenant_id="t-1").asked == 1
    assert call_numbers(session, "exec-t-1", tenant_id="t-2") is None
    assert call_numbers(session, "exec-t-1", unowned=True) is None
