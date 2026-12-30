"""The steps of a run against the step limit of the profile, and which failures are never repeated."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.question_repeats import FailedQuestion, failed_question_of, mark_failed_question
from ai_eval_platform.evaluation.repeat_policy import decide_repeat
from ai_eval_platform.evaluation.step_limit import StepCheck, StepState, check_steps
from ai_eval_platform.schemas.events.lifecycle_events import ClaimedStopCode, StopReason


def events(outputs, *others):
    return [SimpleNamespace(event_type=name, payload={}) for name in (*["model_output"] * outputs, *others)]


@pytest.mark.parametrize(("outputs", "limit", "expected"), [
    (7, 8, StepCheck(7, 8, StepState.WITHIN)),
    (8, 8, StepCheck(8, 8, StepState.WITHIN)),
    (9, 8, StepCheck(9, 8, StepState.OVER)),
    (3, None, StepCheck(3, None, StepState.NO_LIMIT)),
    (0, 8, StepCheck(None, 8, StepState.UNKNOWN)),
    (0, None, StepCheck(None, None, StepState.UNKNOWN)),
])
def test_one_step_is_one_model_output(outputs, limit, expected):
    assert check_steps(events(outputs, "run_started", "tool_called", "tool_completed"), limit) == expected


def test_a_run_without_any_event_is_unknown():
    assert check_steps([], 8) == StepCheck(None, 8, StepState.UNKNOWN)


def test_events_may_be_mappings_and_are_read_once():
    stream = ({"event_type": "model_output", "payload": {}} for _ in range(2))
    assert check_steps(stream, 1) == StepCheck(2, 1, StepState.OVER)


def wrapped(inner):
    try:
        raise RuntimeError("wrapped") from inner
    except RuntimeError as error:
        return error


def _repeated(**known):
    unknown = dict.fromkeys(("failure_code", "http_status", "stop_reason", "claimed_stop_code", "reached_agent"))
    return decide_repeat(**{**unknown, **known}, harmless=True, requests_sent=1).repeat


@pytest.mark.parametrize("reason", list(StopReason))
def test_of_all_stop_reasons_alone_only_a_lost_worker_may_be_repeated(reason):
    assert _repeated(stop_reason=reason) is (reason is StopReason.WORKER_LOST)


@pytest.mark.parametrize("code", list(ClaimedStopCode))
def test_a_claimed_code_is_never_repeated(code):
    assert _repeated(stop_reason=StopReason.AGENT_ERROR, claimed_stop_code=code) is False


def test_a_failed_question_is_found_behind_another_error_and_a_plain_error_has_none():
    error, question = EvaluationExecutionError("x"), FailedQuestion("run-1")
    mark_failed_question(error, question)
    assert failed_question_of(error) is failed_question_of(wrapped(error)) is question
    assert failed_question_of(RuntimeError("x")) is failed_question_of(None) is None
