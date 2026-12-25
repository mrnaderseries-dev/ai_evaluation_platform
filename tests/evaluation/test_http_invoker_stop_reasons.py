from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from tests.evaluation.test_http_invoker import agent_server, ask, invoker


def _failure(target) -> EvaluationExecutionError:
    with pytest.raises(EvaluationExecutionError) as raised:
        ask(target)
    return raised.value


def test_a_timeout_is_stopped_as_timeout(agent_server):
    script, url = agent_server
    script.add(body={"content": "4"}, delay=0.6)

    error = _failure(invoker(url, timeout=0.05, max_attempts=3))

    assert error.stop_reason is StopReason.TIMEOUT


@pytest.mark.parametrize("status", [400, 500])
def test_an_http_failure_is_stopped_as_agent_error(agent_server, status):
    script, url = agent_server
    script.add(status=status, body={"error": "x"})

    error = _failure(invoker(url, max_attempts=1))

    assert error.stop_reason is StopReason.AGENT_ERROR


def test_an_unreachable_agent_is_stopped_as_agent_error():
    error = _failure(invoker("http://127.0.0.1:1/evaluate", max_attempts=1))

    assert error.stop_reason is StopReason.AGENT_ERROR


@pytest.mark.parametrize(
    "kwargs",
    [
        {"raw": b"<html>not json</html>"},
        {"body": ["not", "an", "object"]},
        {"body": {"content": "4", "tool_calls": "search"}},
        {"body": {"content": "4", "tool_calls": [{"arguments": {}}]}},
        {"body": {"content": "4", "citations": [1]}},
        {"body": {"content": "4", "tool_calls": [{"name": "s", "success": "yes"}]}},
        {"body": {"content": "4", "tool_calls": [{"name": "s", "error_code": 7}]}},
    ],
)
def test_an_unusable_answer_is_stopped_as_invalid_output(agent_server, kwargs):
    script, url = agent_server
    script.add(**kwargs)

    error = _failure(invoker(url))

    assert error.stop_reason is StopReason.INVALID_OUTPUT


def test_reported_tool_success_and_error_code_are_read(agent_server):
    script, url = agent_server
    script.add(
        body={
            "content": "4",
            "tool_calls": [
                {"name": "search", "success": True},
                {"name": "fetch", "success": False, "error_code": "E_HTTP"},
                {"name": "calc"},
            ],
        }
    )

    calls = ask(invoker(url)).tool_calls

    assert [(call.success, call.error_code) for call in calls] == [
        (True, None),
        (False, "E_HTTP"),
        (None, None),
    ]


def test_an_error_without_a_reason_keeps_no_stop_reason():
    assert EvaluationExecutionError("plain").stop_reason is None
    assert type(EvaluationExecutionError("x", stop_reason="TIMEOUT")) is (
        EvaluationExecutionError
    )
    assert (
        EvaluationExecutionError("x", stop_reason="TIMEOUT").stop_reason
        is StopReason.TIMEOUT
    )
