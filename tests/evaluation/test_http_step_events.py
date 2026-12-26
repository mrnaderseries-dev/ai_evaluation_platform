"""The HTTP request tells the agent which run it works for, and the response may carry its steps."""

from __future__ import annotations

import re

import pytest

from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.plan_executor import AgentRunContext
from ai_eval_platform.observability import tracing
from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from tests.evaluation.test_http_invoker import CONTEXT, agent_server, invoker  # noqa: F401

RUN = AgentRunContext(run_id="r-1", started_event_id="r-1:started", producer_id="agent:agent-1")


def ask(url):
    return invoker(url).invoke(**CONTEXT, question="Q", run=RUN)


def test_the_request_names_the_run_and_keeps_the_existing_fields(agent_server):
    script, url = agent_server
    script.add(body={"content": "4"})
    answer = ask(url)
    assert answer.events is None and answer.reported_lists == frozenset()
    assert script.requests[0]["body"] == {
        "question": "Q",
        "context": CONTEXT,
        "run": {
            "run_id": "r-1",
            "started_event_id": "r-1:started",
            "producer_id": "agent:agent-1",
            "schema_version": "1.1",
        },
    }


def _traceparent(request):
    return {key.lower(): value for key, value in request["headers"].items()}.get("traceparent")


def test_traceparent_is_sent_only_inside_a_trace(agent_server, monkeypatch):
    script, url = agent_server
    script.add(body={"content": "4"})
    script.add(body={"content": "4"})
    ask(url)
    assert _traceparent(script.requests[0]) is None
    provider = pytest.importorskip("opentelemetry.sdk.trace").TracerProvider()
    monkeypatch.setattr(tracing.trace, "get_tracer", provider.get_tracer)
    with tracing.span("test") as span:
        ask(url)
    match = re.fullmatch(r"00-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}", _traceparent(script.requests[1]))
    assert match.group(1) == f"{span.get_span_context().trace_id:032x}"


def test_the_steps_are_handed_over_untouched(agent_server):
    script, url = agent_server
    entries = [{"event_id": "a", "timestamp": "x"}, "text"]
    script.add(body={"content": "4", "events": entries, "tool_calls": [], "model_calls": None})
    answer = ask(url)
    assert list(answer.events) == entries
    assert answer.reported_lists == frozenset({"tool_calls"})


def test_null_is_absent_and_empty_is_present(agent_server):
    script, url = agent_server
    script.add(body={"content": "4", "events": None})
    script.add(body={"content": "4", "events": []})
    assert ask(url).events is None
    assert ask(url).events == ()


@pytest.mark.parametrize("value", [{}, "x", 1, True])
def test_events_that_are_no_list_are_invalid_output(agent_server, value):
    script, url = agent_server
    script.add(body={"content": "4", "events": value})
    with pytest.raises(EvaluationExecutionError) as caught:
        ask(url)
    assert caught.value.stop_reason is StopReason.INVALID_OUTPUT
