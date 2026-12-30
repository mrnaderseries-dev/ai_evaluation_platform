"""An answer nested too deep, or with a number too long, is refused the same way on every computer."""

from __future__ import annotations

import json
import sys

import pytest

from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from tests.evaluation.test_agent_failure_codes import answer
from tests.evaluation.test_run_attempts import asked, engine, plan, seeded, session_factory  # noqa: F401

DEPTH = 200
DIGITS = 4300


def lists(depth):
    return "[" * depth + "]" * depth


def objects(depth):
    return '{"a":' * depth + "1" + "}" * depth


def holding(value):
    return '{"content": "4", "other": %s}' % value


def in_arguments(value):
    return json.dumps({"content": "4", "tool_calls": [{"name": "t", "arguments": '{"a": %s}' % value}]})


@pytest.fixture(params=["as installed", "other limits"])
def limits(request):
    before = sys.getrecursionlimit(), sys.get_int_max_str_digits()
    if request.param == "other limits":
        sys.setrecursionlimit(5000)
        sys.set_int_max_str_digits(0)
    yield
    sys.setrecursionlimit(before[0])
    sys.set_int_max_str_digits(before[1])


@pytest.mark.parametrize("body", [
    lists(200_000), "[" * 200_000, holding(lists(200_000)), holding(objects(200_000)), holding(lists(DEPTH)),
    holding("1" * 5000), holding("-" + "1" * (DIGITS + 1)),
], ids=["lists", "open", "inside", "objects", "one level", "digits", "one digit"])
def test_an_answer_that_cannot_be_read_is_refused_without_a_field(session_factory, plan, limits, body):
    error, (row,) = asked(session_factory, plan, answer(200, body.encode()))
    assert error.stop_reason is StopReason.INVALID_OUTPUT
    assert (row.failure_code, row.detail_code, row.detail_field) == ("INVALID_RESPONSE", "OUT_OF_RANGE", None)
    assert "[[[" not in str(error) and "111" not in str(error)


@pytest.mark.parametrize("value", [lists(200_000), objects(DEPTH), "1" * 5000], ids=["lists", "objects", "digits"])
def test_arguments_sent_as_text_have_the_same_limits(session_factory, plan, limits, value):
    error, (row,) = asked(session_factory, plan, answer(200, in_arguments(value).encode()))
    assert error.stop_reason is StopReason.INVALID_OUTPUT
    assert (row.failure_code, row.detail_code, row.detail_field) == ("INVALID_RESPONSE", "OUT_OF_RANGE", "tool_calls")


@pytest.mark.parametrize("body", [
    holding(lists(DEPTH - 1)), holding(objects(DEPTH - 1)), holding("-" + "1" * DIGITS),
    holding(json.dumps("[" * 500 + '\\"{' * 500)), holding("[" + ",".join(["[]"] * 500) + "]"),
    in_arguments(lists(DEPTH - 1)), in_arguments("not json"),
], ids=["lists", "objects", "digits", "text", "wide", "arguments", "broken arguments"])
def test_what_stays_inside_the_limits_is_read(session_factory, plan, body):
    error, _found = asked(session_factory, plan, answer(200, body.encode()))
    assert error is None


def test_a_page_that_is_not_json_is_still_called_so(session_factory, plan):
    _error, (row,) = asked(session_factory, plan, answer(200, b'<html> "open [[ {'))
    assert (row.detail_code, row.detail_field) == ("NOT_JSON", None)
