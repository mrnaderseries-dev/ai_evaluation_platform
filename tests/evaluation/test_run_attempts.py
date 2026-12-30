"""Every request to an agent has one row, opened before it is sent and closed when its run ends."""

from __future__ import annotations

import json
import logging
import socket
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from ai_eval_platform.evaluation.run_lifecycle import close_lost_runs
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.models import AgentCallAttempt, Run

from tests.evaluation.repeat_support import declare
from tests.evaluation.test_agent_failure_codes import SILENT, answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.evaluation.test_run_lifecycle import (  # noqa: F401
    START,
    AnswerInvoker,
    RaisingInvoker,
    RecordingInvoker,
    make_executor,
    plan,
    seeded,
    session_factory,
)
from tests.release.conftest import engine  # noqa: F401

GOOD = answer(200, b'{"content": "4"}')
SECRET = "ZEBRA-STORAGE-TEXT"
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def body(**document):
    return answer(200, json.dumps(document).encode())


def rows(session_factory):
    with session_factory() as session:
        return list(
            session.scalars(
                select(AgentCallAttempt).join(Run, Run.run_id == AgentCallAttempt.run_id)
                .order_by(Run.started_at, Run.run_id, AgentCallAttempt.attempt_number)
            )
        )


def shape(items):
    return [(item.cause, item.failure_code, item.http_status, item.reached_agent) for item in items]


def runs(session_factory):
    with session_factory() as session:
        return list(session.scalars(select(Run)))


def no_ended_run_has_an_open_row(session_factory):
    ended = {run.run_id for run in runs(session_factory) if run.status != "running"}
    found = rows(session_factory)
    assert ended and ended <= {row.run_id for row in found}
    assert [row for row in found if row.run_id in ended and row.ended_at is None] == []
    return found


def ask(session_factory, plan, agent, clock=lambda: NOW, execution_id="exec-1"):
    executor = make_executor(plan, agent, clock)
    try:
        executor.execute(plan=plan, execution_id=execution_id, session_factory=session_factory)
    except BaseException as error:
        return error
    return None


@pytest.fixture()
def harmless(session_factory, seeded):
    declare(session_factory)


def asked(session_factory, plan, *answers, **settings):
    with serving(*answers) as (url, seen):
        error = ask(session_factory, plan, invoker(url, **settings))
    found = no_ended_run_has_an_open_row(session_factory)
    assert len(found) == len(seen)
    return error, found


def test_an_answer_at_once_is_one_closed_first_row(session_factory, plan):
    error, found = asked(session_factory, plan, GOOD)
    assert error is None
    assert shape(found) == [("FIRST", None, 200, "YES")] * 4
    assert {row.attempt_number for row in found} == {1}


def test_two_failures_and_an_answer_are_three_rows(session_factory, plan, harmless):
    with serving(answer(503), answer(503), GOOD) as (url, seen):
        assert ask(session_factory, plan, invoker(url)) is not None
        assert ask(session_factory, plan, invoker(url)) is None
    found = no_ended_run_has_an_open_row(session_factory)
    failed = next(row for row in found if row.failure_code)
    first = sorted(
        (row for row in found if (row.agent_version_id, row.case_id) == (failed.agent_version_id, failed.case_id)),
        key=lambda row: row.attempt_number,
    )
    assert len(seen) == len(found) == 6
    assert shape(first) == [
        ("FIRST", "SERVICE_UNAVAILABLE", 503, "MAYBE"),
        ("HTTP", "SERVICE_UNAVAILABLE", 503, "MAYBE"),
        ("JOB", None, 200, "YES"),
    ]
    assert [row.attempt_number for row in first] == [1, 2, 3]


def test_the_row_is_stored_and_open_before_each_request_arrives(session_factory, plan, harmless):
    states = []

    def look(reply):
        def answered(_request):
            states.append([row.ended_at is None for row in rows(session_factory)])
            return reply
        return answered

    asked(session_factory, plan, look(answer(503)), look(answer(401)))
    assert states == [[True], [False, True]]


@pytest.mark.parametrize(("reply", "expected"), [
    (answer(401), ("FIRST", "AUTH_REJECTED", 401, "MAYBE")),
    (b"", ("FIRST", "CONNECTION_LOST", None, "MAYBE")),
    (answer(200, b'{"con', missing=95), ("FIRST", "CONNECTION_LOST", 200, "MAYBE")),
    (answer(200, b"<html>"), ("FIRST", "INVALID_RESPONSE", 200, "MAYBE")),
    (answer(200, b"[1]"), ("FIRST", "INVALID_RESPONSE", 200, "MAYBE")),
    (body(citations="x"), ("FIRST", "INVALID_RESPONSE", 200, "YES")),
    (body(content="4", events=[{}]), ("FIRST", "INVALID_RESPONSE", 200, "YES")),
    (body(content="4", events=[], claimed_stop_code="NO_SUCH_CODE"), ("FIRST", "INVALID_RESPONSE", 200, "YES")),
    (body(content="", claimed_stop_code="MODEL_UNAVAILABLE", stop_reason="STEP_LIMIT"),
     ("FIRST", "INVALID_RESPONSE", 200, "YES")),
    (body(content="", stop_reason="STEP_LIMIT"), ("FIRST", None, 200, "YES")),
    (body(content="", events=[], stop_reason="STEP_LIMIT"), ("FIRST", None, 200, "YES")),
    (body(content="", events=[{}], stop_reason="STEP_LIMIT"), ("FIRST", None, 200, "YES")),
    (body(content="", claimed_stop_code="MODEL_UNAVAILABLE"), ("FIRST", None, 200, "YES")),
    (body(content="", events=[], claimed_stop_code="TOOL_UNAVAILABLE"), ("FIRST", None, 200, "YES")),
])
def test_a_run_that_ends_after_one_request_closes_its_row(session_factory, plan, reply, expected):
    error, found = asked(session_factory, plan, reply)
    assert error is not None
    assert shape(found) == [expected]


@pytest.mark.parametrize(("reply", "status"), [(SILENT, None), ((answer(200, b'{"con', missing=95),), 200)])
def test_a_timeout_while_waiting_may_have_reached_the_agent(session_factory, plan, reply, status):
    error, found = asked(session_factory, plan, reply, timeout=0.3)
    assert error.stop_reason is StopReason.TIMEOUT
    assert shape(found) == [("FIRST", "PLATFORM_TIMEOUT", status, "MAYBE")]


def test_a_timeout_while_connecting_did_not_reach_the_agent(session_factory, plan):
    with socket.create_server(("127.0.0.1", 0)) as listener:
        url = f"https://127.0.0.1:{listener.getsockname()[1]}/"
        error = ask(session_factory, plan, invoker(url, timeout=0.3))
    assert error.stop_reason is StopReason.TIMEOUT
    assert shape(no_ended_run_has_an_open_row(session_factory)) == [
        ("FIRST", "PLATFORM_TIMEOUT", None, "NO"), ("HTTP", "PLATFORM_TIMEOUT", None, "NO")
    ]


def test_a_refused_connection_has_one_row_for_each_try(session_factory, plan):
    with socket.create_server(("127.0.0.1", 0)) as listener:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/"
    ask(session_factory, plan, invoker(url, timeout=5))
    assert shape(no_ended_run_has_an_open_row(session_factory)) == [
        ("FIRST", "CONNECTION_FAILED", None, "NO"),
        ("HTTP", "CONNECTION_FAILED", None, "NO"),
    ]


def _refuse_inserts(session_factory, table, condition):
    with session_factory() as session:
        session.execute(text(
            f"CREATE TRIGGER refuse BEFORE INSERT ON {table} WHEN {condition} "
            f"BEGIN SELECT RAISE(ABORT, '{SECRET}'); END"
        ))


def test_a_repeat_that_cannot_be_stored_is_not_sent(session_factory, plan, harmless, caplog):
    _refuse_inserts(session_factory, "agent_call_attempts", "NEW.cause = 'HTTP'")
    with caplog.at_level(logging.DEBUG):
        error, found = asked(session_factory, plan, answer(503, b"busy"), GOOD)
    assert shape(found) == [("FIRST", "SERVICE_UNAVAILABLE", 503, "MAYBE")]
    assert error.stop_reason is StopReason.AGENT_ERROR and "HTTP 503" in str(error)
    assert (error.agent_failure.code, error.agent_failure.http_status) == ("SERVICE_UNAVAILABLE", 503)
    assert "repeat of an agent call could not be stored" in caplog.text
    written = json.dumps([[item.getMessage(), str(item.__dict__)] for item in caplog.records])
    assert SECRET not in written and "What is" not in written


def test_a_refused_connection_whose_repeat_cannot_be_stored_ends_as_unreachable(session_factory, plan):
    _refuse_inserts(session_factory, "agent_call_attempts", "NEW.cause = 'HTTP'")
    with socket.create_server(("127.0.0.1", 0)) as listener:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/"
    error = ask(session_factory, plan, invoker(url, timeout=5))
    assert "unreachable after 1 attempt" in str(error)
    assert error.agent_failure.code == "CONNECTION_FAILED"
    assert shape(no_ended_run_has_an_open_row(session_factory)) == [("FIRST", "CONNECTION_FAILED", None, "NO")]


@pytest.mark.parametrize("moment", ["before the answer", "during the pause"])
def test_nothing_is_sent_after_another_worker_closed_the_run(session_factory, plan, moment):
    def take_over(*_):
        with session_factory() as session:
            assert len(close_lost_runs(session, ["exec-1"], now=NOW)) == 1
        return answer(503)

    during_the_pause = moment == "during the pause"
    error, found = asked(
        session_factory, plan, answer(503) if during_the_pause else take_over, GOOD,
        sleep=take_over if during_the_pause else lambda _seconds: None,
    )
    assert "closed by another worker" in str(error)
    assert shape(found) == [("FIRST", "WORKER_LOST", None, None)]


def test_an_error_during_the_pause_keeps_the_failure_that_was_seen(session_factory, plan):
    def interrupted(_seconds):
        raise KeyboardInterrupt

    error, found = asked(session_factory, plan, answer(503), sleep=interrupted)
    assert isinstance(error, KeyboardInterrupt)
    assert shape(found) == [("FIRST", "SERVICE_UNAVAILABLE", 503, "MAYBE")]


def test_a_repeated_job_marks_only_the_case_that_is_asked_again(session_factory, plan):
    with serving(GOOD, answer(401), GOOD) as (url, seen):
        for _job in range(2):
            ask(session_factory, plan, invoker(url))
    found = no_ended_run_has_an_open_row(session_factory)
    assert len(found) == len(seen) == 5
    by_case = {}
    for row in sorted(found, key=lambda item: item.attempt_number):
        by_case.setdefault((row.agent_version_id, row.case_id), []).append(row.cause)
    assert sorted(by_case.values()) == [["FIRST"], ["FIRST"], ["FIRST"], ["FIRST", "JOB"]]


class BackwardClock:
    def __init__(self):
        self.now = START + timedelta(hours=1)

    def __call__(self):
        self.now -= timedelta(seconds=1)
        return self.now


@pytest.mark.parametrize("reply", [GOOD, answer(401), body(content="", stop_reason="STEP_LIMIT")])
def test_a_clock_that_steps_back_gives_an_end_equal_to_the_start(session_factory, plan, harmless, reply):
    with serving(answer(503), reply) as (url, seen):
        ask(session_factory, plan, invoker(url), clock=BackwardClock())
    found = no_ended_run_has_an_open_row(session_factory)
    assert len(found) == len(seen)
    assert all(row.ended_at == row.started_at for row in found)


def test_a_lost_worker_is_closed_when_the_clock_stepped_back(session_factory, plan):
    def take_over(_request):
        with session_factory() as session:
            assert len(close_lost_runs(session, ["exec-1"], now=NOW - timedelta(hours=1))) == 1
        return GOOD

    error, (row,) = asked(session_factory, plan, take_over)
    assert "closed by another worker" in str(error)
    assert (row.failure_code, row.ended_at) == ("WORKER_LOST", row.started_at)


@pytest.mark.parametrize(("error", "code"), [
    (RuntimeError("x"), "UNKNOWN"),
    (TimeoutError("x"), "PLATFORM_TIMEOUT"),
    (KeyboardInterrupt(), "UNKNOWN"),
])
def test_an_invoker_that_knows_nothing_of_attempts_still_gets_a_closed_row(session_factory, plan, error, code):
    assert ask(session_factory, plan, RaisingInvoker(error)) is error
    assert shape(no_ended_run_has_an_open_row(session_factory)) == [("FIRST", code, None, "MAYBE")]


def test_an_old_invoker_that_answers_reached_the_agent(session_factory, plan):
    assert ask(session_factory, plan, RecordingInvoker()) is None
    assert shape(no_ended_run_has_an_open_row(session_factory)) == [("FIRST", None, None, "YES")] * 4


def test_an_answer_that_could_not_be_stored_is_lost_by_the_platform(session_factory, plan):
    _refuse_inserts(session_factory, "events", "NEW.event_type = 'answer_generated'")
    error, found = asked(session_factory, plan, GOOD)
    assert error is not None
    assert shape(found) == [("FIRST", "WORKER_LOST", 200, "YES")]


def _counting(session_factory, on_entry=lambda: None):
    used = []

    @contextmanager
    def counted():
        used.append(1)
        on_entry()
        with session_factory() as session:
            yield session

    return counted, used


def test_only_a_repeat_needs_a_transaction_of_its_own(session_factory, plan, harmless):
    counts = []
    for execution_id, replies in (("exec-1", (GOOD,)), ("exec-2", (answer(503), GOOD))):
        counted, used = _counting(session_factory)
        with serving(*replies) as (url, _seen):
            assert ask(counted, plan, invoker(url), execution_id=execution_id) is None
        counts.append(len(used))
    assert counts[1] - counts[0] == 1


def test_storing_a_repeat_is_not_part_of_the_latency(session_factory, plan, harmless):
    now = [0.0]

    def slow_storage():
        now[0] += 5.0

    def pause(seconds):
        now[0] += seconds

    counted, _used = _counting(session_factory, slow_storage)
    with serving(answer(503), GOOD) as (url, _seen):
        assert ask(counted, plan, invoker(url, sleep=pause, clock=lambda: now[0])) is None
    assert sorted(run.duration_ms for run in runs(session_factory)) == [0, 0, 0, 500]


def test_a_clock_without_a_time_zone_still_works(session_factory, plan, harmless):
    with serving(answer(503), GOOD) as (url, seen):
        assert ask(session_factory, plan, invoker(url), clock=lambda: NOW.replace(tzinfo=None)) is None
    assert len(no_ended_run_has_an_open_row(session_factory)) == len(seen) == 5
