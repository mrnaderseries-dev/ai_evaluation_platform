"""What the agent claims about its own stop is stored as a claim and judged only when the run is read."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ai_eval_platform.evaluation.agent_stop import AgentStop, Responsibility, agent_stop
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.ingestion.event_validator import EventValidator, ValidationSuccess
from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from tests.evaluation.step_support import AGENT, called, completed, events, gap_rows, healthy, model, runs, step
from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.evaluation.test_run_lifecycle import (  # noqa: F401
    engine,
    make_executor,
    plan,
    seeded,
    session_factory,
)

UNKNOWN, OUTSIDE = Responsibility.UNKNOWN, Responsibility.OUTSIDE_AGENT_CLAIMED
CODES = ("CONTEXT_LIMIT", "INVALID_STEPS", "MODEL_UNAVAILABLE", "TOOL_UNAVAILABLE")


def reply(body, build=None):
    def respond(raw):
        document = dict(body)
        if build is not None:
            run = json.loads(raw)["run"]
            document["events"] = build(SimpleNamespace(**run))
        return answer(200, json.dumps(document).encode())

    return respond


def execute(plan, session_factory, url):
    return make_executor(plan, invoker(url)).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )


def failed_run(plan, session_factory, body, build=None):
    with serving(reply(body, build)) as (url, seen):
        with pytest.raises(EvaluationExecutionError) as caught:
            execute(plan, session_factory, url)
    assert len(seen) == 1
    (run,) = runs(session_factory)
    return caught.value, run, events(session_factory, run.run_id)


def refused_gaps(session_factory):
    return [row for row in gap_rows(session_factory) if row[0] == "EVENT_REFUSED"]


@pytest.mark.parametrize("code", CODES)
def test_a_claimed_code_fails_the_run_and_keeps_its_steps(session_factory, plan, code):
    error, run, stored = failed_run(plan, session_factory, {"claimed_stop_code": code, "content": "4"}, healthy)

    assert error.stop_reason is StopReason.AGENT_ERROR
    assert (run.status, run.final_answer, run.completeness) == ("failed", None, "COMPLETE")
    assert [row.producer_id for row in stored if not row.event_type.startswith("run_")] == [AGENT] * 6
    assert stored[-1].payload == {
        "stop_reason": "AGENT_ERROR",
        "claimed_stop_code": code,
        "error_type": "EvaluationExecutionError",
        "last_sequence": {"worker": 2, AGENT: 6},
    }
    assert refused_gaps(session_factory) == []


def test_a_claimed_code_without_events_is_stored_too(session_factory, plan):
    _error, run, stored = failed_run(plan, session_factory, {"claimed_stop_code": "CONTEXT_LIMIT"})

    assert [row.event_type for row in stored] == ["run_started", "run_failed"]
    assert stored[-1].payload["claimed_stop_code"] == "CONTEXT_LIMIT"
    assert agent_stop(stored) == AgentStop("CONTEXT_LIMIT", None, UNKNOWN)


def test_a_refused_step_leaves_the_code_and_one_gap(session_factory, plan):
    _error, _run, stored = failed_run(
        plan, session_factory, {"claimed_stop_code": "INVALID_STEPS"},
        lambda run: [*healthy(run), called("bad", 7, "x", parent_event_id="nowhere")],
    )

    assert [row.event_type for row in stored] == ["run_started", "run_failed"]
    assert stored[-1].payload["claimed_stop_code"] == "INVALID_STEPS"
    assert refused_gaps(session_factory) == [("EVENT_REFUSED", "PARENT_NOT_FOUND", "agent_output")]


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("OUT_OF_COFFEE", "OUT_OF_COFFEE"),
        ("EMPTY_ANSWER", "EMPTY_ANSWER"),
        ("STEP_LIMIT", "STEP_LIMIT"),
        ("context_limit", "context_limit"),
        ("A" * 128, "A" * 128),
        ("A" * 129, "UNKNOWN_CLAIMED_STOP_CODE"),
        ("the key is QX-771", "UNKNOWN_CLAIMED_STOP_CODE"),
        ("CONTEXT_LIMIT\n", "UNKNOWN_CLAIMED_STOP_CODE"),
        ("", "UNKNOWN_CLAIMED_STOP_CODE"),
        (7, "UNKNOWN_CLAIMED_STOP_CODE"),
        (False, "UNKNOWN_CLAIMED_STOP_CODE"),
        (["CONTEXT_LIMIT"], "UNKNOWN_CLAIMED_STOP_CODE"),
        ({"code": "CONTEXT_LIMIT"}, "UNKNOWN_CLAIMED_STOP_CODE"),
    ],
)
def test_an_unknown_code_is_invalid_output_with_one_gap(session_factory, plan, value, code):
    error, run, stored = failed_run(plan, session_factory, {"content": "4", "claimed_stop_code": value}, healthy)

    assert error.stop_reason is StopReason.INVALID_OUTPUT
    assert [row.event_type for row in stored] == ["run_started", "run_failed"]
    assert stored[-1].payload["stop_reason"] == "INVALID_OUTPUT"
    assert "claimed_stop_code" not in stored[-1].payload
    assert refused_gaps(session_factory) == [("EVENT_REFUSED", code, "agent_output")]
    assert "QX-771" not in str(error) + json.dumps(stored[-1].payload)
    assert run.status == "failed"


@pytest.mark.parametrize("reason", ["STEP_LIMIT", "AGENT_REFUSED"])
def test_both_fields_together_are_invalid_output(session_factory, plan, reason):
    error, _run, stored = failed_run(
        plan, session_factory, {"content": "4", "claimed_stop_code": "CONTEXT_LIMIT", "stop_reason": reason}, healthy
    )
    assert error.stop_reason is StopReason.INVALID_OUTPUT
    assert stored[-1].payload["stop_reason"] == "INVALID_OUTPUT"
    assert refused_gaps(session_factory) == []


def test_step_limit_stores_what_it_stored_before(session_factory, plan):
    _error, _run, stored = failed_run(plan, session_factory, {"stop_reason": "STEP_LIMIT"}, healthy)
    assert stored[-1].payload == {
        "stop_reason": "STEP_LIMIT",
        "error_type": "EvaluationExecutionError",
        "last_sequence": {"worker": 2, AGENT: 6},
    }
    assert agent_stop(stored) is None


@pytest.mark.parametrize(
    ("body", "found"),
    [
        ({"content": ""}, True), ({"content": " \n"}, True), ({"content": None}, True), ({}, True),
        ({"content": "", "claimed_stop_code": None}, True), ({"content": "4"}, False),
        ({"content": "", "stop_reason": "AGENT_REFUSED"}, False),
    ],
)
def test_an_empty_answer_is_worked_out_when_the_run_is_read(session_factory, plan, body, found):
    with serving(reply(body)) as (url, _seen):
        execute(plan, session_factory, url)

    for run in runs(session_factory):
        stored = events(session_factory, run.run_id)
        assert run.status == "completed"
        assert "claimed_stop_code" not in json.dumps([row.payload for row in stored])
        assert "EMPTY_ANSWER" not in json.dumps([row.payload for row in stored])
        assert agent_stop(stored) == (AgentStop("EMPTY_ANSWER", None, UNKNOWN) if found else None)
    assert refused_gaps(session_factory) == []


def asked(number, name="m-1"):
    return step(f"q{number}", "model_called", number, {"model_id": name})


def broken(number, error_type="UNAVAILABLE", component="model"):
    return step(f"e{number}", "error", number,
                {"error_id": f"e{number}", "error_type": error_type, "message": "x", "component": component})


def tool_failed(number, code="UNAVAILABLE", success=False, call="1", tool="search"):
    item = completed(f"f{number}", number, call, tool=tool)
    item["payload"].update(success=success, error_code=code)
    return item


MODEL_CASES = {
    "supported": ([asked(1), broken(2)], True),
    "timeout": ([asked(1), broken(2, "TIMEOUT")], True),
    "rate limited after an earlier answer": ([asked(1), model("m", 2), asked(3), broken(4, "RATE_LIMITED")], True),
    "sent in another order": ([broken(2), asked(1)], True),
    "no evidence": ([], False),
    "a later answer": ([asked(1), broken(2), asked(3), model("m", 4)], False),
    "no call before the error": ([broken(1), asked(2)], False),
    "another component": ([asked(1), broken(2, component="smolagents")], False),
    "another error": ([asked(1), broken(2, "ValueError")], False),
    "only a tool failed": ([called("c", 1, "1"), tool_failed(2)], False),
}
TOOL_CASES = {
    "supported": ([called("c", 1, "1"), tool_failed(2)], True),
    "another tool worked later": (
        [called("c", 1, "1"), tool_failed(2), called("c3", 3, "2", tool="wiki"), completed("d", 4, "2", tool="wiki")],
        True,
    ),
    "no evidence": ([], False),
    "the tool worked later": ([called("c", 1, "1"), tool_failed(2), called("c3", 3, "2"), completed("d", 4, "2")], False),
    "the tool answered": ([called("c", 1, "1"), tool_failed(2, "NOT_FOUND")], False),
    "no call before the failure": ([tool_failed(1), called("c", 2, "1")], False),
    "another call": ([called("c", 1, "9"), tool_failed(2)], False),
    "only the model failed": ([asked(1), broken(2)], False),
}


@pytest.mark.parametrize(
    ("code", "steps", "supported"),
    [("MODEL_UNAVAILABLE", *case) for case in MODEL_CASES.values()]
    + [("TOOL_UNAVAILABLE", *case) for case in TOOL_CASES.values()],
    ids=[f"model: {name}" for name in MODEL_CASES] + [f"tool: {name}" for name in TOOL_CASES],
)
def test_support_is_worked_out_from_the_stored_steps(session_factory, plan, code, steps, supported):
    _error, _run, stored = failed_run(plan, session_factory, {"claimed_stop_code": code}, lambda run: steps)

    assert len(stored) == len(steps) + 2
    expected = AgentStop(code, supported, OUTSIDE if supported else UNKNOWN)
    assert agent_stop(stored) == agent_stop(reversed(stored)) == expected


def test_steps_with_one_number_give_no_support():
    def row(item, producer=AGENT):
        return SimpleNamespace(**{"parent_event_id": None, **item}, producer_id=producer)

    final = row({"event_id": "z", "event_type": "run_failed", "sequence_number": 2,
                 "payload": {"stop_reason": "AGENT_ERROR", "claimed_stop_code": "MODEL_UNAVAILABLE"}}, "worker")
    assert agent_stop([row(asked(1)), row(broken(2)), final]).supported is True
    assert agent_stop([row(asked(1)), row(broken(1)), final]).supported is False
    assert agent_stop([]) is None


@pytest.mark.parametrize(
    ("event_type", "payload", "accepted"),
    [
        ("run_failed", {"stop_reason": "AGENT_ERROR"}, True),
        *[("run_failed", {"stop_reason": "AGENT_ERROR", "claimed_stop_code": code}, True) for code in CODES],
        ("run_failed", {"stop_reason": "AGENT_ERROR", "claimed_stop_code": "EMPTY_ANSWER"}, False),
        ("run_failed", {"stop_reason": "STEP_LIMIT", "claimed_stop_code": "CONTEXT_LIMIT"}, False),
        ("run_completed", {"stop_reason": "COMPLETED", "claimed_stop_code": "CONTEXT_LIMIT"}, False),
    ],
)
def test_the_stored_event_accepts_the_code_only_with_agent_error(event_type, payload, accepted):
    result = EventValidator().validate(json.dumps({
        "event_id": "e-1", "schema_version": "1.1", "system_id": "s", "system_version": "1", "run_id": "r-1",
        "event_type": event_type, "timestamp": "2026-03-01T09:00:00+00:00", "payload": payload,
        "sequence_number": 2, "producer_id": "worker", "evidence_basis": "OBSERVED",
    }))
    assert isinstance(result, ValidationSuccess) is accepted
