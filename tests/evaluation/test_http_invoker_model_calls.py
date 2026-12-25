"""``HttpAgentInvoker`` reads the reported model calls and stop reason (3B items 3, 4)."""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.plan_executor import AgentModelCall
from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from tests.evaluation.test_http_invoker import agent_server, ask, invoker


def _answer(agent_server, body):
    script, url = agent_server
    script.add(body=body)
    return ask(invoker(url))


def _invalid(agent_server, body) -> EvaluationExecutionError:
    script, url = agent_server
    script.add(body=body)
    with pytest.raises(EvaluationExecutionError) as raised:
        ask(invoker(url))
    return raised.value


def test_model_calls_are_read_in_the_reported_order(agent_server):
    answer = _answer(
        agent_server,
        {
            "content": "4",
            "model_calls": [
                {
                    "model": "m-a",
                    "version": "2026-01",
                    "provider": "p",
                    "input_tokens": 10,
                    "output_tokens": 3,
                    "latency_ms": 12.5,
                },
                {"model": "m-b"},
            ],
        },
    )

    assert answer.model_calls == (
        AgentModelCall(
            model="m-a",
            version="2026-01",
            provider="p",
            input_tokens=10,
            output_tokens=3,
            latency_ms=12.5,
        ),
        AgentModelCall(model="m-b"),
    )


def test_no_model_calls_leave_the_answering_model_unreported(agent_server):
    answer = _answer(agent_server, {"content": "4"})

    assert answer.model_calls == ()
    assert answer.model_name is None
    assert answer.stop_reason is None


def test_the_requested_model_is_never_copied_into_the_answer(agent_server):
    answer = _answer(agent_server, {"content": "4", "model": "m-a"})

    assert answer.model_calls == ()
    assert answer.model_name is None


def test_null_model_calls_mean_none_reported(agent_server):
    assert _answer(agent_server, {"content": "4", "model_calls": None}).model_calls == ()


@pytest.mark.parametrize(
    "model_calls",
    [
        "m-a",
        {"model": "m-a"},
        ["m-a"],
        [{}],
        [{"model": ""}],
        [{"model": 7}],
        [{"model": "m", "version": 1}],
        [{"model": "m", "version": ""}],
        [{"model": "m", "provider": ["p"]}],
        [{"model": "m", "input_tokens": "10"}],
        [{"model": "m", "input_tokens": -1}],
        [{"model": "m", "input_tokens": 1.5}],
        [{"model": "m", "output_tokens": True}],
        [{"model": "m", "latency_ms": "fast"}],
        [{"model": "m", "latency_ms": -2}],
        [{"model": "m", "latency_ms": False}],
    ],
)
def test_wrong_model_call_types_are_invalid_output(agent_server, model_calls):
    error = _invalid(agent_server, {"content": "4", "model_calls": model_calls})

    assert error.stop_reason is StopReason.INVALID_OUTPUT


@pytest.mark.parametrize(
    "reason, expected",
    [("AGENT_REFUSED", StopReason.AGENT_REFUSED), ("STEP_LIMIT", StopReason.STEP_LIMIT)],
)
def test_a_reported_stop_reason_is_read(agent_server, reason, expected):
    answer = _answer(agent_server, {"content": None, "stop_reason": reason})

    assert answer.stop_reason is expected


def test_a_refusal_without_text_is_still_an_answer(agent_server):
    answer = _answer(agent_server, {"stop_reason": "AGENT_REFUSED"})

    assert answer.content is None
    assert answer.stop_reason is StopReason.AGENT_REFUSED


@pytest.mark.parametrize(
    "reason", ["COMPLETED", "TIMEOUT", "WORKER_LOST", "refused", "", 3, ["STEP_LIMIT"]]
)
def test_any_other_stop_reason_is_invalid_output(agent_server, reason):
    error = _invalid(agent_server, {"content": "4", "stop_reason": reason})

    assert error.stop_reason is StopReason.INVALID_OUTPUT
