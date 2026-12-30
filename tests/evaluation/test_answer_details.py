"""A refused answer says in our own words what was wrong and where, and never repeats what the agent sent."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from ai_eval_platform.evaluation import plan_executor, storable_answer
from ai_eval_platform.evaluation import agent_failure
from ai_eval_platform.evaluation.engines import http_invoker
from ai_eval_platform.evaluation.plan_executor import AgentAnswer
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.agent_call_attempts import DETAIL_FIELDS, DetailCode

from tests.evaluation.test_agent_failure_codes import answer
from tests.evaluation.test_run_attempts import (  # noqa: F401
    AnswerInvoker,
    ask,
    asked,
    engine,
    no_ended_run_has_an_open_row,
    plan,
    seeded,
    session_factory,
)

def model_call(**values):
    return {"model_calls": [{"model": "m", **values}]}


def tool_call(**values):
    return {"tool_calls": [{"name": "t", **values}]}


WHOLE_ANSWERS = [
    (b"", "EMPTY_BODY"),
    (b" \r\n", "EMPTY_BODY"),
    (b'{"content": "\xff"}', "NOT_UTF8"),
    (b"<html>", "NOT_JSON"),
    (b"[1]", "NOT_AN_OBJECT"),
    (b"null", "NOT_AN_OBJECT"),
    (b"[" * 200_000, "OUT_OF_RANGE"),
]
FIELDS = [
    ({"content": "a\ud800b"}, "OUT_OF_RANGE", "content"),
    ({"citations": "x"}, "WRONG_TYPE", "citations"),
    ({"citations": [7]}, "WRONG_TYPE", "citations"),
    ({"citations": [" "]}, "EMPTY_VALUE", "citations"),
    ({"context_resources": {}}, "WRONG_TYPE", "context_resources"),
    ({"context_resources": [""]}, "EMPTY_VALUE", "context_resources"),
    ({"context_contents": [7]}, "WRONG_TYPE", "context_contents"),
    ({"events": {}}, "WRONG_TYPE", "events"),
    ({"model_calls": {}}, "WRONG_TYPE", "model_calls"),
    ({"model_calls": [7]}, "WRONG_TYPE", "model_calls"),
    ({"model_calls": [{}]}, "MISSING_FIELD", "model_calls.model"),
    (model_call(model=7), "WRONG_TYPE", "model_calls.model"),
    (model_call(model=" "), "EMPTY_VALUE", "model_calls.model"),
    (model_call(version=7), "WRONG_TYPE", "model_calls.version"),
    (model_call(version=""), "EMPTY_VALUE", "model_calls.version"),
    (model_call(provider=7), "WRONG_TYPE", "model_calls.provider"),
    (model_call(provider=""), "EMPTY_VALUE", "model_calls.provider"),
    (model_call(input_tokens=True), "WRONG_TYPE", "model_calls.input_tokens"),
    (model_call(input_tokens=-1), "OUT_OF_RANGE", "model_calls.input_tokens"),
    (model_call(output_tokens="9"), "WRONG_TYPE", "model_calls.output_tokens"),
    (model_call(output_tokens=-1), "OUT_OF_RANGE", "model_calls.output_tokens"),
    (model_call(latency_ms="9"), "WRONG_TYPE", "model_calls.latency_ms"),
    (model_call(latency_ms=-0.5), "OUT_OF_RANGE", "model_calls.latency_ms"),
    (model_call(latency_ms=float("nan")), "OUT_OF_RANGE", "model_calls.latency_ms"),
    (model_call(latency_ms=float("inf")), "OUT_OF_RANGE", "model_calls.latency_ms"),
    ({"stop_reason": 7}, "WRONG_TYPE", "stop_reason"),
    ({"stop_reason": "TIMEOUT"}, "UNKNOWN_VALUE", "stop_reason"),
    ({"claimed_stop_code": 7}, "WRONG_TYPE", "claimed_stop_code"),
    ({"claimed_stop_code": "NO_SUCH_CODE"}, "UNKNOWN_VALUE", "claimed_stop_code"),
    ({"tool_calls": {}}, "WRONG_TYPE", "tool_calls"),
    ({"tool_calls": [7]}, "WRONG_TYPE", "tool_calls"),
    ({"tool_calls": [{}]}, "MISSING_FIELD", "tool_calls.name"),
    ({"tool_calls": [{"function": {"name": 7}}]}, "WRONG_TYPE", "tool_calls.name"),
    ({"tool_calls": [{"name": " "}]}, "EMPTY_VALUE", "tool_calls.name"),
    (tool_call(success="yes"), "WRONG_TYPE", "tool_calls.success"),
    (tool_call(error_code=7), "WRONG_TYPE", "tool_calls.error_code"),
    (tool_call(error_code=""), "EMPTY_VALUE", "tool_calls.error_code"),
]
AFTER_THE_READING = [
    ({"content": "4", "events": [{}]}, "STEP_REFUSED"),
    ({"stop_reason": "STEP_LIMIT", "claimed_stop_code": "MODEL_UNAVAILABLE"}, "CONFLICTING_FIELDS"),
]
CASES = [
    *((body, code, None) for body, code in WHOLE_ANSWERS),
    *((json.dumps(document).encode(), code, field) for document, code, field in FIELDS),
    *((json.dumps(document).encode(), code, None) for document, code in AFTER_THE_READING),
]


@pytest.mark.parametrize(("body", "code", "field"), CASES, ids=[f"{at}-{case[1]}-{case[2]}" for at, case in enumerate(CASES)])
def test_a_refused_answer_closes_its_row_with_the_detail(session_factory, plan, body, code, field):
    error, (row,) = asked(session_factory, plan, answer(200, body))
    assert error.stop_reason is StopReason.INVALID_OUTPUT
    assert (row.failure_code, row.detail_code, row.detail_field) == ("INVALID_RESPONSE", code, field)


def test_every_name_of_a_detail_is_used_by_a_real_answer():
    assert {code for _body, code, _field in CASES} == {code.value for code in DetailCode}
    assert {field for _body, _code, field in CASES} - {None} == DETAIL_FIELDS


@pytest.mark.parametrize("reply", [
    answer(503), answer(401, b"no"), answer(200, json.dumps({"stop_reason": "STEP_LIMIT"}).encode()),
    answer(200, b'{"claimed_stop_code": "MODEL_UNAVAILABLE"}'), answer(200, b'{"content": 7}'),
])
def test_what_is_not_a_refused_answer_has_no_detail(session_factory, plan, reply):
    _error, found = asked(session_factory, plan, reply)
    assert {(row.detail_code, row.detail_field) for row in found} == {(None, None)}


def test_an_unusable_stop_reason_of_another_invoker_has_a_detail(session_factory, plan):
    ask(session_factory, plan, AnswerInvoker(AgentAnswer(content="4", stop_reason=StopReason.TIMEOUT)))
    (row,) = no_ended_run_has_an_open_row(session_factory)
    assert (row.failure_code, row.detail_code, row.detail_field) == ("INVALID_RESPONSE", "UNKNOWN_VALUE", "stop_reason")


@pytest.mark.parametrize("module", [http_invoker, plan_executor, storable_answer])
def test_a_new_refusal_cannot_be_written_without_a_detail(module):
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    named = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "INVALID_OUTPUT"]
    assert named == [], "refuse an answer only with refused_answer(message, detail_code)"
    with pytest.raises(TypeError):
        agent_failure.refused_answer("no detail")
