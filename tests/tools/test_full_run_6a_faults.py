"""The planted faults of phase 6A, each against a small local HTTP server."""

from __future__ import annotations

import http.client
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ai_eval_platform.evaluation.engines.http_invoker import HttpAgentInvoker
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from tests.evaluation.repeat_support import RuleListener
from tools.full_run.faults import (
    FaultProxy,
    claimed_stop_without_support,
    connection_closes_mid_answer,
    not_json_body,
    server_error_once,
    step_limit_then_answer,
    unauthorized_for,
    unknown_claimed_stop_code,
)

EVENTS = [
    {"event_id": "e1", "event_type": "model_output", "sequence_number": 1, "payload": {"n": 1}},
    {
        "event_id": "e2",
        "event_type": "error",
        "sequence_number": 2,
        "payload": {"component": "model", "error_type": "UNAVAILABLE", "n": 2},
    },
]
ANSWER = {"content": "the right answer", "events": EVENTS}


@pytest.fixture()
def agent():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return None

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps(ANSWER).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/invoke"
    server.shutdown()
    server.server_close()


def _call(url, question):
    request = urllib.request.Request(
        url,
        data=json.dumps({"question": question}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _invoker(url):
    return HttpAgentInvoker(
        url=url,
        sleep=lambda _seconds: None,
        max_attempts=3,
    )


def _invoke(invoker, question="q"):
    return invoker.invoke(
        agent_id="agent",
        agent_version_id="version",
        agent_version="1",
        question=question,
        repeats=RuleListener(),
    )


def test_a_401_answers_every_call_for_the_chosen_question(agent):
    with FaultProxy(agent, unauthorized_for("q")) as proxy:
        assert [_call(proxy.url, "q")[0] for _ in range(2)] == [401, 401]
        assert _call(proxy.url, "other")[0] == 200
        assert proxy.requests_for("q") == 2
        assert proxy.requests == 3


def test_a_401_is_an_agent_error_without_a_retry(agent):
    with FaultProxy(agent, unauthorized_for("q")) as proxy, pytest.raises(EvaluationExecutionError) as raised:
        _invoke(_invoker(proxy.url))
    assert raised.value.stop_reason is StopReason.AGENT_ERROR
    assert raised.value.agent_failure.code.value == "AUTH_REJECTED"
    assert raised.value.agent_failure.http_status == 401
    assert raised.value.agent_failure.attempts == 1
    assert proxy.requests_for("q") == 1


def test_a_500_answers_once_then_the_normal_answer(agent):
    with FaultProxy(agent, server_error_once("q")) as proxy:
        assert _call(proxy.url, "q")[0] == 500
        assert _call(proxy.url, "q")[0] == 200
        status, body = _call(proxy.url, "q")
        assert status == 200 and json.loads(body)["content"] == "the right answer"
        assert _call(proxy.url, "other")[0] == 200
        assert proxy.requests_for("q") == 3


def test_a_500_once_is_repaired_by_a_safe_repeat(agent):
    with FaultProxy(agent, server_error_once("q")) as proxy:
        answer = _invoke(_invoker(proxy.url))
    assert answer.content == "the right answer"
    assert proxy.requests_for("q") == 2


def test_the_connection_closes_in_the_middle_of_the_answer(agent):
    with FaultProxy(agent, connection_closes_mid_answer("q")) as proxy:
        request = urllib.request.Request(
            proxy.url,
            data=json.dumps({"question": "q"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(http.client.IncompleteRead):
            with urllib.request.urlopen(request, timeout=30) as response:
                response.read()
        assert _call(proxy.url, "other")[0] == 200
        assert proxy.requests_for("q") == 1


def test_a_mid_answer_close_is_lost_again_after_one_repeat(agent):
    with FaultProxy(agent, connection_closes_mid_answer("q")) as proxy:
        with pytest.raises(http.client.IncompleteRead) as raised:
            _invoke(_invoker(proxy.url))
    assert raised.value.agent_failure.code.value == "CONNECTION_LOST"
    assert raised.value.agent_failure.attempts == 2
    assert proxy.requests_for("q") == 2


def test_the_body_is_not_json(agent):
    with FaultProxy(agent, not_json_body("q")) as proxy:
        status, body = _call(proxy.url, "q")
        assert status == 200
        with pytest.raises(json.JSONDecodeError):
            json.loads(body)
        assert json.loads(_call(proxy.url, "other")[1]) == ANSWER
        assert proxy.requests_for("q") == 1


def test_a_body_that_is_not_json_is_invalid_output_without_a_retry(agent):
    with FaultProxy(agent, not_json_body("q")) as proxy, pytest.raises(EvaluationExecutionError) as raised:
        _invoke(_invoker(proxy.url))
    assert raised.value.stop_reason is StopReason.INVALID_OUTPUT
    assert raised.value.agent_failure.code.value == "INVALID_RESPONSE"
    assert raised.value.agent_failure.attempts == 1
    assert proxy.requests_for("q") == 1


def test_a_step_limit_comes_first_and_the_right_answer_if_asked_again(agent):
    with FaultProxy(agent, step_limit_then_answer("q")) as proxy:
        first = json.loads(_call(proxy.url, "q")[1])
        assert first["stop_reason"] == "STEP_LIMIT"
        second = json.loads(_call(proxy.url, "q")[1])
        assert "stop_reason" not in second
        assert second["content"] == "the right answer"
        assert json.loads(_call(proxy.url, "other")[1]) == ANSWER
        assert proxy.requests_for("q") == 2


def test_a_step_limit_answer_is_reported_then_the_next_answer_is_whole(agent):
    invoker = _invoker
    with FaultProxy(agent, step_limit_then_answer("q")) as proxy:
        first = _invoke(invoker(proxy.url))
        second = _invoke(invoker(proxy.url))
    assert first.stop_reason is StopReason.STEP_LIMIT
    assert second.stop_reason is None
    assert second.content == "the right answer"
    assert proxy.requests_for("q") == 2


def test_the_claimed_model_unavailable_has_no_support_in_the_events(agent):
    with FaultProxy(agent, claimed_stop_without_support("q")) as proxy:
        document = json.loads(_call(proxy.url, "q")[1])
        assert document["claimed_stop_code"] == "MODEL_UNAVAILABLE"
        assert "stop_reason" not in document
        assert [event["event_type"] for event in document["events"]] == ["model_output"]
        other = json.loads(_call(proxy.url, "other")[1])
        assert "claimed_stop_code" not in other
        assert [event["event_type"] for event in other["events"]] == ["model_output", "error"]
        assert proxy.requests_for("q") == 1


def test_the_claimed_code_and_its_unsupported_events_reach_the_invoker(agent):
    with FaultProxy(agent, claimed_stop_without_support("q")) as proxy:
        answer = _invoke(_invoker(proxy.url))
    assert answer.claimed_stop_code == "MODEL_UNAVAILABLE"
    assert answer.stop_reason is None
    assert [event["event_type"] for event in answer.events] == ["model_output"]


def test_an_unknown_claimed_stop_code_is_put_in_the_answer(agent):
    with FaultProxy(agent, unknown_claimed_stop_code("q")) as proxy:
        document = json.loads(_call(proxy.url, "q")[1])
        assert document["claimed_stop_code"] == "OUT_OF_COFFEE"
        assert "stop_reason" not in document
        assert json.loads(_call(proxy.url, "other")[1]) == ANSWER
        assert proxy.requests_for("q") == 1
