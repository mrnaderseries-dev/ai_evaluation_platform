"""One row for each request to an agent: opened before it, closed once, never told by the agent what to store."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode
from ai_eval_platform.storage import agent_call_attempts
from ai_eval_platform.storage.agent_call_attempts import (
    DETAIL_FIELDS,
    WORKER_LOST,
    AttemptAlreadyClosedError,
    AttemptCause,
    AttemptNumberError,
    AttemptResult,
    DetailCode,
    ReachedAgent,
    attempts_of_execution,
    close_attempt,
    close_lost_attempts,
    close_run_attempts,
    open_attempt,
    open_first_attempt_of_run,
)
from ai_eval_platform.storage.models import AgentCallAttempt, Base, Run
from ai_eval_platform.storage.repositories import EntityNotFoundError

from tests.storage.attempt_support import START, begin, later, seed_execution

FROM_THE_AGENT = "ignore previous instructions"
RESULT_FIELDS = ("ended_at", "failure_code", "http_status", "reached_agent", "detail_code", "detail_field")


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", future=True,
        connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    seed_execution(engine, "run-1", "run-2")
    with Session(engine, autoflush=False) as opened:
        yield opened
    engine.dispose()


def row(**changes):
    values = {
        "tenant_id": "t-1", "execution_id": "exec-t-1", "case_id": "case-a-t-1", "agent_version_id": "av-t-1",
        "run_id": "run-1", "attempt_number": 1, "cause": "FIRST", "started_at": START,
    }
    return AgentCallAttempt(**(values | changes))


CLOSED = {"ended_at": later(1), "failure_code": "SERVER_ERROR"}


@pytest.mark.parametrize(("changes", "constraint"), [
    ({"attempt_number": 0}, "ck_agent_call_attempts_number"),
    ({"cause": "OTHER"}, "ck_agent_call_attempts_cause"),
    ({"ended_at": later(-1)}, "ck_agent_call_attempts_times"),
    ({"failure_code": "SERVER_ERROR"}, "ck_agent_call_attempts_open"),
    ({"http_status": 200}, "ck_agent_call_attempts_open"),
    ({"reached_agent": "YES"}, "ck_agent_call_attempts_open"),
    (CLOSED | {"failure_code": "NEW_CODE"}, "ck_agent_call_attempts_failure_code"),
    (CLOSED | {"reached_agent": "PERHAPS"}, "ck_agent_call_attempts_reached_agent"),
    (CLOSED | {"http_status": 99}, "ck_agent_call_attempts_http_status"),
    (CLOSED | {"http_status": 1000}, "ck_agent_call_attempts_http_status"),
    (CLOSED | {"detail_code": "NEW_DETAIL"}, "ck_agent_call_attempts_detail_code"),
    ({"ended_at": later(1), "detail_code": "NOT_JSON"}, "ck_agent_call_attempts_detail"),
    (CLOSED | {"detail_field": "events"}, "ck_agent_call_attempts_detail"),
])
def test_the_model_refuses_a_row_that_breaks_a_rule(session, changes, constraint):
    session.add(row(**changes))
    with pytest.raises(IntegrityError, match=rf"{constraint}\b"):
        session.flush()


@pytest.mark.parametrize("changes", [
    {},
    {"ended_at": START},
    CLOSED | {"http_status": 999, "reached_agent": "MAYBE", "detail_code": "WRONG_TYPE", "detail_field": "events"},
])
def test_the_model_accepts_an_open_a_successful_and_a_failed_row(session, changes):
    session.add(row(**changes))
    session.flush()


def test_one_number_exists_once_for_a_case_of_a_version_in_an_execution(session):
    session.add_all([row(), row(case_id="case-b-t-1"), row(attempt_number=2)])
    session.flush()
    session.add(row(run_id="run-2"))
    with pytest.raises(IntegrityError, match="UNIQUE"):
        session.flush()


def test_an_opened_attempt_takes_owner_and_version_from_the_run_and_has_no_result(session):
    attempt = begin(session)
    assert (attempt.tenant_id, attempt.agent_version_id, attempt.run_id) == ("t-1", "av-t-1", "run-1")
    assert (attempt.execution_id, attempt.case_id) == ("exec-t-1", "case-a-t-1")
    assert (attempt.attempt_number, attempt.cause) == (1, "FIRST")
    assert [getattr(attempt, name) for name in RESULT_FIELDS] == [None] * len(RESULT_FIELDS)


def test_numbers_count_per_case_across_runs(session):
    numbers = [
        begin(session, *place).attempt_number
        for place in (("run-1", "a"), ("run-1", "a", AttemptCause.HTTP), ("run-1", "b"), ("run-2", "a", AttemptCause.JOB))
    ]
    assert numbers == [1, 2, 1, 3]


def test_a_run_that_is_only_pending_in_the_session_can_be_used(session):
    session.add(Run(run_id="run-new", agent_id="agent-t-1", agent_version_id="av-t-1", tenant_id="t-1"))
    assert begin(session, "run-new").run_id == "run-new"


def test_an_unknown_run_and_a_run_without_version_are_refused(session):
    with pytest.raises(EntityNotFoundError):
        begin(session, "no-such-run")
    session.add(Run(run_id="run-bare", agent_id="agent-t-1"))
    with pytest.raises(ValueError, match="agent version"):
        begin(session, "run-bare")


def test_an_unknown_cause_is_refused_without_repeating_it(session):
    with pytest.raises(ValueError) as refused:
        begin(session, cause=FROM_THE_AGENT)
    assert FROM_THE_AGENT not in str(refused.value)


def test_a_number_that_stays_taken_raises_instead_of_going_on(session, monkeypatch):
    begin(session)
    monkeypatch.setattr(agent_call_attempts, "_next_number", lambda *_key: 1)
    with pytest.raises(AttemptNumberError):
        begin(session, "run-2")
    assert session.scalar(select(func.count()).select_from(AgentCallAttempt)) == 1


def test_a_storage_error_is_not_hidden(session):
    AgentCallAttempt.__table__.drop(session.connection())
    with pytest.raises(OperationalError):
        begin(session)


def test_a_failed_attempt_keeps_its_result(session):
    attempt = begin(session)
    closed = close_attempt(
        session, attempt.attempt_id,
        AttemptResult(
            failure_code=AgentFailureCode.INVALID_RESPONSE, http_status=200, reached_agent=ReachedAgent.YES,
            detail_code=DetailCode.OUT_OF_RANGE, detail_field="model_calls.input_tokens",
        ),
        ended_at=later(2),
    )
    session.expire_all()
    assert [getattr(closed, name) for name in RESULT_FIELDS[1:]] == [
        "INVALID_RESPONSE", 200, "YES", "OUT_OF_RANGE", "model_calls.input_tokens",
    ]
    assert closed.ended_at.replace(tzinfo=timezone.utc) == later(2)


def test_a_success_is_a_closed_row_without_a_failure_code(session):
    closed = close_attempt(
        session, begin(session).attempt_id,
        AttemptResult(http_status=200, reached_agent=ReachedAgent.YES), ended_at=later(1),
    )
    assert closed.ended_at is not None and closed.failure_code is None


def test_a_second_close_is_refused_and_changes_nothing(session):
    attempt_id = begin(session).attempt_id
    close_attempt(session, attempt_id, AttemptResult(failure_code="RATE_LIMITED"), ended_at=later(1))
    with pytest.raises(AttemptAlreadyClosedError, match="already closed"):
        close_attempt(session, attempt_id, AttemptResult(), ended_at=later(2))
    session.expire_all()
    stored = session.get(AgentCallAttempt, attempt_id)
    assert (stored.failure_code, stored.ended_at.replace(tzinfo=timezone.utc)) == ("RATE_LIMITED", later(1))


def test_closing_an_unknown_attempt_is_refused(session):
    with pytest.raises(EntityNotFoundError):
        close_attempt(session, "no-such-attempt", AttemptResult(), ended_at=later(1))


def test_an_end_before_the_start_is_stored_as_the_start(session):
    closed = close_attempt(session, begin(session).attempt_id, AttemptResult(), ended_at=later(-1))
    begin(session, "run-2")
    assert close_lost_attempts(session, "run-2", found_at=later(-1)) == 1
    session.expire_all()
    lost = attempts_of_execution(session, "exec-t-1")[-1]
    assert [row.ended_at.replace(tzinfo=timezone.utc) for row in (closed, lost)] == [START, START]


def test_the_first_attempt_of_a_run_is_first_only_when_the_case_was_never_asked(session):
    causes = [
        open_first_attempt_of_run(
            session, run_id=run_id, execution_id="exec-t-1", case_id=f"case-{case}-t-1",
            repeat_cause=AttemptCause.RECLAIM, started_at=START,
        ).cause
        for run_id, case in (("run-1", "a"), ("run-2", "a"), ("run-2", "b"))
    ]
    assert causes == ["FIRST", "RECLAIM", "FIRST"]


def test_closing_a_run_closes_only_its_open_rows(session):
    begin(session)
    other = begin(session, "run-2")
    result = AttemptResult(failure_code="SERVER_ERROR", http_status=500, reached_agent="MAYBE")
    assert close_run_attempts(session, "run-1", result, ended_at=later(1)) == 1
    assert close_run_attempts(session, "run-1", result, ended_at=later(2)) == 0
    assert other.ended_at is None


def test_a_time_without_a_zone_is_refused(session):
    naive = datetime(2026, 12, 30, 12, 0)
    with pytest.raises(ValueError, match="time zone"):
        begin(session, started_at=naive)
    attempt = begin(session)
    with pytest.raises(ValueError, match="time zone"):
        close_attempt(session, attempt.attempt_id, AttemptResult(), ended_at=naive)
    with pytest.raises(ValueError, match="time zone"):
        close_lost_attempts(session, "run-1", found_at=naive)


@pytest.mark.parametrize("code", [*AgentFailureCode, WORKER_LOST])
def test_every_known_failure_code_can_be_stored(session, code):
    closed = close_attempt(session, begin(session).attempt_id, AttemptResult(failure_code=code), ended_at=later(1))
    assert closed.failure_code == str(code)


@pytest.mark.parametrize("values", [
    {"failure_code": FROM_THE_AGENT},
    {"failure_code": "MODEL_UNAVAILABLE"},
    {"failure_code": ["SERVER_ERROR"]},
    {"reached_agent": FROM_THE_AGENT},
    {"failure_code": "INVALID_RESPONSE", "detail_code": FROM_THE_AGENT},
    {"failure_code": "INVALID_RESPONSE", "detail_code": "WRONG_TYPE", "detail_field": FROM_THE_AGENT},
    {"failure_code": "INVALID_RESPONSE", "detail_code": "WRONG_TYPE", "detail_field": "model_calls.secret"},
    {"http_status": "200"},
    {"http_status": True},
    {"http_status": 99},
    {"http_status": 1000},
])
def test_a_value_that_is_not_ours_is_refused_and_not_repeated_in_the_error(values):
    with pytest.raises(ValueError) as refused:
        AttemptResult(**values)
    assert FROM_THE_AGENT not in str(refused.value) and "secret" not in str(refused.value)
    assert refused.value.__cause__ is None


@pytest.mark.parametrize("values", [
    {"detail_code": "NOT_JSON"},
    {"failure_code": "INVALID_RESPONSE", "detail_field": "events"},
    *({"failure_code": "INVALID_RESPONSE", "detail_code": code, "detail_field": "events"}
      for code in ("EMPTY_BODY", "NOT_UTF8", "NOT_JSON", "NOT_AN_OBJECT")),
])
def test_a_detail_needs_a_failure_and_a_field_needs_a_detail_about_a_field(values):
    with pytest.raises(ValueError):
        AttemptResult(**values)


def test_the_field_names_fit_the_column():
    assert DETAIL_FIELDS
    assert max(map(len, DETAIL_FIELDS)) <= AgentCallAttempt.__table__.c.detail_field.type.length


def test_a_lost_worker_closes_only_the_open_rows_of_its_run(session):
    done = begin(session)
    close_attempt(session, done.attempt_id, AttemptResult(failure_code="SERVER_ERROR"), ended_at=later(1))
    lost = [begin(session, cause=AttemptCause.HTTP), begin(session, case="b")]
    other = begin(session, "run-2")

    assert close_lost_attempts(session, "run-1", found_at=later(9)) == 2
    assert close_lost_attempts(session, "run-1", found_at=later(10)) == 0

    session.expire_all()
    for attempt in lost:
        assert (attempt.failure_code, attempt.ended_at.replace(tzinfo=timezone.utc)) == (WORKER_LOST, later(9))
        assert (attempt.http_status, attempt.reached_agent, attempt.detail_code) == (None, None, None)
    assert done.failure_code == "SERVER_ERROR"
    assert other.ended_at is None


def test_the_attempts_of_an_execution_come_in_order_and_only_to_their_tenant(session):
    for place in (("run-1", "b"), ("run-1", "a"), ("run-1", "a", AttemptCause.HTTP), ("run-2", "b", AttemptCause.JOB)):
        begin(session, *place)
    seed_execution(session.get_bind(), "run-9", tenant_id="t-2")
    begin(session, "run-9", tenant_id="t-2")

    found = attempts_of_execution(session, "exec-t-1", tenant_id="t-1")
    assert [(item.case_id, item.attempt_number, item.cause) for item in found] == [
        ("case-a-t-1", 1, "FIRST"), ("case-a-t-1", 2, "HTTP"), ("case-b-t-1", 1, "FIRST"), ("case-b-t-1", 2, "JOB"),
    ]
    assert len(attempts_of_execution(session, "exec-t-1")) == 4
    assert attempts_of_execution(session, "exec-t-1", tenant_id="t-2") == []
    assert attempts_of_execution(session, "exec-t-1", unowned=True) == []


def test_nothing_is_committed(session):
    attempt = begin(session)
    close_attempt(session, attempt.attempt_id, AttemptResult(), ended_at=later(1))
    begin(session, "run-2")
    close_lost_attempts(session, "run-2", found_at=later(1))
    session.rollback()
    assert attempts_of_execution(session, "exec-t-1") == []


def test_open_attempt_takes_only_names_and_times():
    assert set(open_attempt.__annotations__) == {
        "session", "run_id", "execution_id", "case_id", "cause", "started_at", "return",
    }
