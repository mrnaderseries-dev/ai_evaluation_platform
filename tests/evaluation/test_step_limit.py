"""The steps of a run against the step limit of the profile, and which failures are never repeated."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_eval_platform.evaluation.agent_stop import never_repeated
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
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


@pytest.mark.parametrize("reason", list(StopReason))
def test_of_all_stop_reasons_only_the_step_limit_is_never_repeated(reason):
    error = EvaluationExecutionError("x", stop_reason=reason)
    assert never_repeated(error) is never_repeated(wrapped(error)) is (reason is StopReason.STEP_LIMIT)


def test_a_claimed_code_is_never_repeated_and_a_plain_error_is():
    error = EvaluationExecutionError("x", stop_reason=StopReason.AGENT_ERROR)
    error.claimed_stop_code = ClaimedStopCode.CONTEXT_LIMIT
    assert never_repeated(wrapped(error)) is True
    assert never_repeated(RuntimeError("x")) is never_repeated(None) is False
