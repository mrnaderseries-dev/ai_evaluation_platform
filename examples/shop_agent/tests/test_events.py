from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest
from smolagents.monitoring import TokenUsage

from conftest import answer, call, script
from shop_agent.models import AgentModel, scripted_model_factory

QUESTION = "test question"


def ask(serve, factory, run_id="run-1"):
    with serve(factory) as client:
        return client.ask(QUESTION, run_id)


def of_type(response, event_type):
    return [e for e in response["events"] if e["event_type"] == event_type]


def wrap(factory, change):
    def build():
        source = factory()
        generate = source.model.generate

        def generate_changed(messages, **kwargs):
            message = generate(messages, **kwargs)
            change(message)
            return message

        source.model.generate = generate_changed
        return source

    return build


def test_ids_numbers_and_parents(serve):
    response = ask(
        serve,
        script(
            QUESTION,
            [
                call("find_order", order_id="ORD-1001"),
                call("find_order", order_id="ORD-1001"),
            ],
            [call("cancel_order", order_id="ORD-1001")],
            answer(),
        ),
    )
    events = response["events"]
    by_id = {event["event_id"]: event for event in events}

    assert [e["sequence_number"] for e in events] == list(range(1, 10))
    assert [e["event_id"] for e in events] == [f"run-1:{n}" for n in range(1, 10)]
    assert events[0]["parent_event_id"] == "run-1:started"

    called = {e["payload"]["call_id"]: e for e in of_type(response, "tool_called")}
    completed = of_type(response, "tool_completed")
    assert len(called) == len(completed) == 3

    for event in completed:
        start = called[event["payload"]["call_id"]]
        assert event["parent_event_id"] == start["parent_event_id"]
        assert by_id[event["parent_event_id"]]["event_type"] == "model_output"
        assert start["sequence_number"] < event["sequence_number"]
        assert start["derived_from"] == [start["parent_event_id"]]
        assert event["derived_from"] == [start["event_id"]]

    for event in of_type(response, "model_output"):
        assert "derived_from" not in event


def test_a_reused_model_call_id_never_loses_a_call(serve):
    def reuse(message):
        for tool_call in message.tool_calls:
            tool_call.id = "same"

    response = ask(
        serve,
        wrap(
            script(
                QUESTION,
                [
                    call("find_order", order_id="ORD-1001"),
                    call("find_order", order_id="ORD-1002"),
                ],
                answer(),
            ),
            reuse,
        ),
    )

    assert [
        e["payload"]["arguments"]["order_id"]
        for e in of_type(response, "tool_called")
    ] == ["ORD-1001", "ORD-1002"]
    assert len({e["payload"]["call_id"] for e in of_type(response, "tool_called")}) == 2


def test_times_are_taken_while_the_steps_happen(serve):
    before = datetime.now(timezone.utc)
    response = ask(
        serve,
        wrap(
            script(QUESTION, [call("find_order", order_id="ORD-1001")], answer()),
            lambda message: time.sleep(0.2),
        ),
    )
    after = datetime.now(timezone.utc)
    times = [datetime.fromisoformat(e["timestamp"]) for e in response["events"]]

    assert [e["event_type"] for e in response["events"]] == [
        "model_output",
        "tool_called",
        "tool_completed",
        "model_output",
    ]
    assert times == sorted(times)
    assert before <= times[0] and times[-1] <= after
    assert (times[0] - before).total_seconds() >= 0.18
    assert (times[3] - times[2]).total_seconds() >= 0.18

    for event in of_type(response, "model_output"):
        assert event["payload"]["latency_ms"] >= 180


@pytest.mark.parametrize(
    ("request_call", "code"),
    [
        (call("refund_order", order_id="ORD-1007"), "ORDER_ALREADY_REFUNDED"),
        (call("refund_order", order_id="ORD-1011"), "PAYMENT_PROVIDER_UNAVAILABLE"),
        (call("find_order", order_id="ORD-9999"), "ORDER_NOT_FOUND"),
        (call("find_order", order_id=7), "INVALID_ARGUMENTS"),
        (call("find_order"), "INVALID_ARGUMENTS"),
        (call("delete_order", order_id="ORD-1001"), "UNKNOWN_TOOL"),
    ],
)
def test_a_tool_error_is_visible(serve, request_call, code):
    response = ask(serve, script(QUESTION, [request_call], answer()))
    (event,) = of_type(response, "tool_completed")
    (called,) = of_type(response, "tool_called")

    assert event["parent_event_id"] == called["parent_event_id"] == "run-1:1"
    assert event["derived_from"] == [called["event_id"]]
    assert event["payload"]["call_id"] == called["payload"]["call_id"]
    assert event["payload"]["success"] is False
    assert event["payload"]["error_code"] == code
    assert event["payload"]["error_message"]
    assert "result" not in event["payload"]


def test_a_failed_call_beside_a_good_one_keeps_both_outcomes(serve):
    response = ask(
        serve,
        script(
            QUESTION,
            [
                call("find_order", order_id="ORD-9999"),
                call("find_order", order_id="ORD-1001"),
            ],
            answer(),
        ),
    )

    assert [
        e["payload"]["success"] for e in of_type(response, "tool_completed")
    ] == [False, True]


def test_a_final_answer_beside_another_call_is_reported_as_an_error(serve):
    response = ask(
        serve,
        script(
            QUESTION,
            [call("find_order", order_id="ORD-1001"), *answer("early")],
            answer("late"),
        ),
    )

    assert response["content"] == "late"
    assert len(of_type(response, "error")) == 1


def test_unknown_token_counts_are_left_out(serve):
    response = ask(serve, script(QUESTION, answer()))
    payload = response["events"][0]["payload"]
    assert "input_tokens" not in payload
    assert "output_tokens" not in payload


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (TokenUsage(40, 12), {"input_tokens": 40, "output_tokens": 12}),
        (TokenUsage(40, 0), {"input_tokens": 40}),
        (TokenUsage(0, 0), {}),
    ],
)
def test_only_known_token_counts_are_sent(serve, usage, expected):
    def set_usage(message):
        message.token_usage = usage

    response = ask(serve, wrap(script(QUESTION, answer()), set_usage))
    payload = response["events"][0]["payload"]
    assert {k: v for k, v in payload.items() if k.endswith("_tokens")} == expected


def test_unknown_model_details_are_left_out(serve):
    def build():
        source = script(QUESTION, answer())()
        return AgentModel(source.model, source.model_id, None, None)

    payload = ask(serve, build)["events"][0]["payload"]
    assert payload["model_id"] == "scripted-shop-model"
    assert "model_version" not in payload
    assert "provider" not in payload


def test_the_step_limit_is_reported(serve):
    turns = [[call("find_order", order_id="ORD-1001")] for _ in range(8)]
    base = scripted_model_factory({QUESTION: [*turns, []]})

    def final_text(message):
        if not message.tool_calls:
            message.content = "I ran out of steps."

    response = ask(serve, wrap(base, final_text))
    assert response["stop_reason"] == "STEP_LIMIT"
    assert response["content"] == "I ran out of steps."
    assert len(of_type(response, "model_output")) == 9
