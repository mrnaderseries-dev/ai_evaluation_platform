"""Every failed agent call carries one code, against a real local socket server."""

from __future__ import annotations

import http.client
import json
import logging
import socket
import ssl
import struct
import sys
import threading
import urllib.error
from contextlib import contextmanager

import pytest

from ai_eval_platform.evaluation.agent_failure import AgentFailure, AgentFailureCode, classify_agent_failure
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.observability.logging import redact_fields
from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from tests.evaluation.repeat_support import RuleListener
from tests.evaluation.test_http_invoker import CONTEXT, invoker
from tests.evaluation.test_run_lifecycle import (  # noqa: F401
    _ordered,
    _runs,
    engine,
    make_executor,
    plan,
    seeded,
    session_factory,
)

Code = AgentFailureCode
QUESTION = "Where is parcel QX-771 for the customer?"
TOKEN = "tok-3f9a77c1"
ANSWER = "ZEBRA-REPLY"
RESET, SILENT = object(), object()


def _request(connection) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        data += connection.recv(65536)
    head, body = data.split(b"\r\n\r\n", 1)
    length = next(
        int(line.split(b":")[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length")
    )
    while len(body) < length:
        body += connection.recv(65536)
    return body


@contextmanager
def serving(*answers):
    listener = socket.create_server(("127.0.0.1", 0))
    seen: list[bytes] = []
    stopped = threading.Event()

    def run() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                seen.append(_request(connection))
                answer = answers[min(len(seen), len(answers)) - 1]
                answer = answer(seen[-1]) if callable(answer) else answer
                if answer is SILENT:
                    stopped.wait(5)
                elif isinstance(answer, tuple):
                    connection.sendall(answer[0])
                    stopped.wait(5)
                elif answer is RESET:
                    linger = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)
                    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
                else:
                    connection.sendall(answer)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}/", seen
    finally:
        stopped.set()
        listener.close()
        thread.join(5)


def answer(status: int, body: bytes = b"", *, missing: int = 0, headers: bytes = b"") -> bytes:
    return b"HTTP/1.1 %d X\r\nContent-Length: %d\r\nConnection: close\r\n%s\r\n%s" % (
        status, len(body) + missing, headers, body,
    )


def failure_of(url, harmless=True, **settings) -> tuple[Exception, AgentFailure]:
    with pytest.raises(Exception) as raised:
        invoker(url, token=TOKEN, **settings).invoke(**CONTEXT, question=QUESTION, repeats=RuleListener(harmless))
    return raised.value, raised.value.agent_failure


def test_the_list_of_codes_is_closed():
    assert {code.value for code in Code} == {
        "CONNECTION_FAILED", "CONNECTION_LOST", "AUTH_REJECTED", "ENDPOINT_NOT_FOUND", "RATE_LIMITED",
        "SERVICE_UNAVAILABLE", "SERVER_ERROR", "REQUEST_REJECTED", "PLATFORM_TIMEOUT", "INVALID_RESPONSE", "UNKNOWN",
    }
    assert set(AgentFailure.__dataclass_fields__) == {"code", "http_status", "attempts"}


@pytest.mark.parametrize(
    ("status", "code", "attempts"),
    [
        (401, Code.AUTH_REJECTED, 1), (403, Code.AUTH_REJECTED, 1), (407, Code.AUTH_REJECTED, 1),
        (404, Code.ENDPOINT_NOT_FOUND, 1), (410, Code.ENDPOINT_NOT_FOUND, 1),
        (429, Code.RATE_LIMITED, 2),
        (502, Code.SERVICE_UNAVAILABLE, 2), (503, Code.SERVICE_UNAVAILABLE, 2), (504, Code.SERVICE_UNAVAILABLE, 1),
        (500, Code.SERVER_ERROR, 2), (501, Code.SERVER_ERROR, 1),
        (400, Code.REQUEST_REJECTED, 1), (408, Code.REQUEST_REJECTED, 1), (422, Code.REQUEST_REJECTED, 1),
        (307, Code.UNKNOWN, 1),
    ],
)
def test_an_http_status_gives_its_code_and_at_most_one_repeat(status, code, attempts):
    with serving(answer(status, b"no")) as (url, seen):
        error, failure = failure_of(url)
    assert failure == AgentFailure(code, status, attempts)
    assert len(seen) == attempts
    assert type(error) is EvaluationExecutionError and error.stop_reason is StopReason.AGENT_ERROR


@pytest.mark.parametrize(
    ("reply", "code", "status", "error_type", "attempts"),
    [
        (b"", Code.CONNECTION_LOST, None, "RemoteDisconnected", 2),
        (RESET, Code.CONNECTION_LOST, None, "ConnectionResetError", 2),
        (answer(200, b'{"con', missing=95), Code.CONNECTION_LOST, 200, "IncompleteRead", 2),
        (answer(503, b"busy", missing=95), Code.SERVICE_UNAVAILABLE, 503, "IncompleteRead", 2),
        (answer(401, b"no", missing=95), Code.AUTH_REJECTED, 401, "IncompleteRead", 1),
        (b"hello there\r\n\r\n", Code.INVALID_RESPONSE, None, "BadStatusLine", 1),
    ],
)
def test_a_broken_connection_has_a_code_and_the_error_stays_the_same(reply, code, status, error_type, attempts):
    with serving(reply) as (url, seen):
        error, failure = failure_of(url)
    assert failure == AgentFailure(code, status, attempts)
    assert type(error).__name__ == error_type and not hasattr(error, "stop_reason")
    assert len(seen) == attempts


@pytest.mark.parametrize("reply", [answer(429), answer(500), answer(503), b"", RESET, answer(200, b'{"con', missing=95)])
def test_without_a_yes_of_the_listener_there_is_one_request(reply):
    with serving(reply) as (url, seen):
        failure_of(url, harmless=False)
        assert len(seen) == 1
        with pytest.raises(Exception):
            invoker(url).invoke(**CONTEXT, question=QUESTION)
    assert len(seen) == 2


@pytest.mark.parametrize(("setting", "requests"), [(1, 1), (2, 2), (3, 2), (9, 2)])
def test_the_setting_only_lowers_the_requests_of_a_call(setting, requests):
    with serving(answer(503)) as (url, seen):
        failure_of(url, max_attempts=setting)
    assert len(seen) == requests


def test_the_status_of_an_earlier_attempt_is_not_kept():
    with serving(answer(503), b"") as (url, seen):
        _error, failure = failure_of(url)
    assert failure == AgentFailure(Code.CONNECTION_LOST, None, 2)
    assert len(seen) == 2


def test_an_agent_that_accepts_no_connection():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/"
    error, failure = failure_of(url)
    assert failure == AgentFailure(Code.CONNECTION_FAILED, None, 2)
    assert error.stop_reason is StopReason.AGENT_ERROR


@pytest.mark.parametrize(("reply", "status"), [(SILENT, None), ((answer(200, b'{"con', missing=95),), 200)])
def test_a_silent_agent_is_a_platform_timeout(reply, status):
    with serving(reply) as (url, seen):
        error, failure = failure_of(url, timeout=0.3)
    assert failure == AgentFailure(Code.PLATFORM_TIMEOUT, status, 1)
    assert error.stop_reason is StopReason.TIMEOUT and len(seen) == 1


@pytest.mark.parametrize(
    "body", [b"", b"<html>", b"[1]", b'{"citations": "x"}', b'{"tool_calls": [{}]}', b'{"stop_reason": "TIMEOUT"}'],
)
def test_an_answer_that_cannot_be_used_is_an_invalid_response(body):
    with serving(answer(200, body)) as (url, _seen):
        error, failure = failure_of(url)
    assert failure == AgentFailure(Code.INVALID_RESPONSE, 200, 1)
    assert error.stop_reason is StopReason.INVALID_OUTPUT


def test_an_unexpected_error_is_unknown_and_reaches_the_caller():
    class Unexpected(Exception):
        pass

    unexpected = Unexpected("planted")

    def broken_sleep(_seconds):
        raise unexpected

    with socket.create_server(("127.0.0.1", 0)) as listener:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/"
    error, failure = failure_of(url, sleep=broken_sleep)
    assert error is unexpected
    assert failure == AgentFailure(Code.UNKNOWN, None, 1)


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (urllib.error.URLError(socket.gaierror(11001, "x")), None, Code.CONNECTION_FAILED),
        (urllib.error.URLError(ssl.SSLCertVerificationError(1, "x")), None, Code.CONNECTION_FAILED),
        (urllib.error.URLError(TimeoutError()), None, Code.PLATFORM_TIMEOUT),
        (urllib.error.URLError(BrokenPipeError()), None, Code.CONNECTION_LOST),
        (urllib.error.URLError(ConnectionAbortedError()), None, Code.CONNECTION_LOST),
        (urllib.error.URLError("no host given"), None, Code.UNKNOWN),
        (TimeoutError(), 200, Code.PLATFORM_TIMEOUT),
        (http.client.IncompleteRead(b""), 200, Code.CONNECTION_LOST),
        (http.client.LineTooLong("header line"), None, Code.INVALID_RESPONSE),
        (http.client.InvalidURL("x"), None, Code.UNKNOWN),
        (ValueError("x"), None, Code.UNKNOWN),
        (RecursionError(), 200, Code.UNKNOWN),
    ],
)
def test_the_function_classifies_without_a_connection(error, status, code):
    assert classify_agent_failure(error, http_status=status) is code


def test_the_code_is_logged_without_token_question_or_answer(caplog):
    body = f"{ANSWER} {QUESTION} {TOKEN}".encode()
    with caplog.at_level(logging.DEBUG), serving(answer(500, body)) as (url, _seen):
        failure_of(url)
    (record,) = [item for item in caplog.records if hasattr(item, "fields")]
    assert redact_fields(record.fields) == {
        "code": "SERVER_ERROR", "status": 500, "attempt": 2, "max_attempts": 2,
        "error_type": "EvaluationExecutionError", "component": "http_invoker",
    }
    written = json.dumps([[item.getMessage(), str(item.__dict__)] for item in caplog.records])
    assert not any(secret in written for secret in (ANSWER, QUESTION, TOKEN))


def test_a_good_answer_logs_no_failure(caplog):
    with caplog.at_level(logging.DEBUG), serving(answer(200, b'{"content": "4"}')) as (url, _seen):
        assert invoker(url).invoke(**CONTEXT, question=QUESTION).content == "4"
    assert [item for item in caplog.records if hasattr(item, "fields")] == []


@pytest.mark.parametrize(
    ("reply", "error_type", "expected"),
    [
        (b"", "RemoteDisconnected", AgentFailure(Code.CONNECTION_LOST, None, 1)),
        (answer(401), "EvaluationExecutionError", AgentFailure(Code.AUTH_REJECTED, 401, 1)),
    ],
)
def test_the_stored_run_stays_as_it_was(session_factory, plan, reply, error_type, expected):  # noqa: F811
    with serving(reply) as (url, _seen), pytest.raises(Exception) as raised:
        make_executor(plan, invoker(url)).execute(plan=plan, execution_id="exec-1", session_factory=session_factory)
    assert raised.value.agent_failure == expected
    (run,) = _runs(session_factory)
    assert (run.status, run.error_type, run.error_message) == ("failed", error_type, None)
    assert _ordered(session_factory, run.run_id).events[-1].payload == {
        "stop_reason": "AGENT_ERROR", "error_type": error_type, "last_sequence": {"worker": 2},
    }


def test_the_code_survives_when_the_question_is_removed_from_the_error(session_factory, plan):  # noqa: F811
    asked = []

    def echo(request):
        asked.append(json.loads(request)["question"])
        return answer(400, b"cannot read: " + asked[-1].encode())

    with serving(echo) as (url, _seen), pytest.raises(EvaluationExecutionError) as raised:
        make_executor(plan, invoker(url)).execute(plan=plan, execution_id="exec-1", session_factory=session_factory)
    assert asked[-1] not in str(raised.value)
    assert raised.value.agent_failure == AgentFailure(Code.REQUEST_REJECTED, 400, 1)
