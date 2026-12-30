from __future__ import annotations

from itertools import product
from typing import NamedTuple

import pytest

from ai_eval_platform.evaluation.agent_failure import (
    AgentFailureCode,
    ReachedAgent,
    classify_agent_failure,
)
from ai_eval_platform.evaluation.repeat_policy import (
    MAX_REQUESTS_PER_QUESTION,
    NOT_PROVEN_HARMLESS_TEXT,
    RepeatReason,
    _status_failure_code,
    decide_repeat,
    is_repeating_harmless,
)
from ai_eval_platform.schemas.agent_profile import (
    AgentProfile,
    Capabilities,
    CapabilityState,
    ToolEffect,
    ToolProfile,
    VisibilityLevel,
    WriteHandling,
)
from ai_eval_platform.schemas.events.lifecycle_events import ClaimedStopCode, StopReason

REPEAT_REASONS = frozenset(
    {RepeatReason.NOT_REACHED, RepeatReason.HARMLESS_PASSING_FAILURE}
)
NON_REPEAT_REASONS = frozenset(
    {
        RepeatReason.NOT_PROVEN_HARMLESS,
        RepeatReason.NEVER_REPEATED,
        RepeatReason.LIMIT_REACHED,
    }
)
REACHED_STATES = (ReachedAgent.NO, ReachedAgent.MAYBE, ReachedAgent.YES, None)
LESS_CERTAIN_REQUEST_DID_NOT_REACH = (
    ReachedAgent.NO,
    ReachedAgent.MAYBE,
    None,
    ReachedAgent.YES,
)


class _Expectation(NamedTuple):
    failure_code: AgentFailureCode | None
    http_status: int | None
    stop_reason: StopReason | None
    claimed_stop_code: ClaimedStopCode | None
    reached_agent: ReachedAgent | None
    harmless: bool
    reason: RepeatReason
    requests_sent: int


def _e(
    failure_code: AgentFailureCode | None = None,
    *,
    http_status: int | None = None,
    stop_reason: StopReason | None = None,
    reached_agent: ReachedAgent | None = ReachedAgent.MAYBE,
    harmless: bool = False,
    reason: RepeatReason,
    requests_sent: int = 0,
) -> _Expectation:
    return _Expectation(
        failure_code,
        http_status,
        stop_reason,
        None,
        reached_agent,
        harmless,
        reason,
        requests_sent,
    )


def _decide(expectation: _Expectation):
    return decide_repeat(
        failure_code=expectation.failure_code,
        http_status=expectation.http_status,
        stop_reason=expectation.stop_reason,
        claimed_stop_code=expectation.claimed_stop_code,
        reached_agent=expectation.reached_agent,
        harmless=expectation.harmless,
        requests_sent=expectation.requests_sent,
    )


def _profile(
    *,
    tools: tuple[ToolProfile, ...] = (),
    tools_capability: CapabilityState = CapabilityState.UNKNOWN,
    write_handling: WriteHandling | None = None,
) -> AgentProfile:
    return AgentProfile(
        profile_version="1",
        visibility_level=VisibilityLevel.V0,
        capabilities=Capabilities(tools=tools_capability),
        tools=tools,
        write_handling=write_handling,
    )


def _tool(name: str, effect: ToolEffect) -> ToolProfile:
    return ToolProfile(name=name, effect=effect)


def _code_for_status(status: int) -> AgentFailureCode:
    if status == 429:
        return AgentFailureCode.RATE_LIMITED
    if 400 <= status < 500:
        if status in (401, 403, 407):
            return AgentFailureCode.AUTH_REJECTED
        if status in (404, 410):
            return AgentFailureCode.ENDPOINT_NOT_FOUND
        return AgentFailureCode.REQUEST_REJECTED
    if status in (502, 503, 504):
        return AgentFailureCode.SERVICE_UNAVAILABLE
    return AgentFailureCode.SERVER_ERROR


def _status_expectations():
    never = RepeatReason.NEVER_REPEATED
    not_reached = RepeatReason.NOT_REACHED
    harmless = RepeatReason.HARMLESS_PASSING_FAILURE
    rows = []
    for status in range(400, 429):
        rows.append((status, never, never))
    rows.append((429, not_reached, harmless))
    for status in range(430, 500):
        rows.append((status, never, never))
    rows.append((500, not_reached, harmless))
    rows.append((501, never, never))
    rows.append((502, not_reached, harmless))
    rows.append((503, not_reached, harmless))
    for status in range(504, 600):
        rows.append((status, never, never))
    return tuple(rows)


DECISION_TABLE = (
    _e(None, http_status=200, reached_agent=ReachedAgent.YES, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(None, reached_agent=ReachedAgent.YES, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.CONNECTION_FAILED, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(AgentFailureCode.CONNECTION_FAILED, harmless=False, reason=RepeatReason.NOT_PROVEN_HARMLESS),
    _e(AgentFailureCode.CONNECTION_FAILED, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.CONNECTION_FAILED, reached_agent=ReachedAgent.YES, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.CONNECTION_LOST, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(AgentFailureCode.CONNECTION_LOST, reached_agent=ReachedAgent.MAYBE, harmless=False, reason=RepeatReason.NOT_PROVEN_HARMLESS),
    _e(AgentFailureCode.CONNECTION_LOST, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.CONNECTION_LOST, reached_agent=None, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.CONNECTION_LOST, http_status=200, reached_agent=ReachedAgent.MAYBE, harmless=False, reason=RepeatReason.NOT_PROVEN_HARMLESS),
    _e(AgentFailureCode.CONNECTION_LOST, http_status=200, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.CONNECTION_LOST, http_status=200, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.LIMIT_REACHED, requests_sent=MAX_REQUESTS_PER_QUESTION),
    _e(AgentFailureCode.AUTH_REJECTED, http_status=401, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.AUTH_REJECTED, http_status=401, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.ENDPOINT_NOT_FOUND, http_status=404, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.RATE_LIMITED, http_status=429, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(AgentFailureCode.RATE_LIMITED, http_status=429, harmless=False, reason=RepeatReason.NOT_PROVEN_HARMLESS),
    _e(AgentFailureCode.RATE_LIMITED, http_status=429, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.SERVICE_UNAVAILABLE, http_status=502, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.SERVICE_UNAVAILABLE, http_status=503, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(AgentFailureCode.SERVICE_UNAVAILABLE, http_status=503, reached_agent=ReachedAgent.MAYBE, harmless=False, reason=RepeatReason.NOT_PROVEN_HARMLESS),
    _e(AgentFailureCode.SERVICE_UNAVAILABLE, http_status=503, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.SERVICE_UNAVAILABLE, http_status=504, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.SERVER_ERROR, http_status=500, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(AgentFailureCode.SERVER_ERROR, http_status=500, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(AgentFailureCode.SERVER_ERROR, http_status=501, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.SERVER_ERROR, http_status=599, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.REQUEST_REJECTED, http_status=400, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.PLATFORM_TIMEOUT, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(AgentFailureCode.PLATFORM_TIMEOUT, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.PLATFORM_TIMEOUT, http_status=200, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.PLATFORM_TIMEOUT, stop_reason=StopReason.TIMEOUT, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.INVALID_RESPONSE, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.INVALID_RESPONSE, http_status=200, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.INVALID_RESPONSE, http_status=200, reached_agent=ReachedAgent.YES, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(AgentFailureCode.UNKNOWN, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(AgentFailureCode.UNKNOWN, reached_agent=ReachedAgent.MAYBE, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(stop_reason=StopReason.COMPLETED, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(stop_reason=StopReason.AGENT_REFUSED, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(stop_reason=StopReason.STEP_LIMIT, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(stop_reason=StopReason.INVALID_OUTPUT, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(stop_reason=StopReason.CANCELLED, reached_agent=ReachedAgent.NO, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(stop_reason=StopReason.TIMEOUT, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(stop_reason=StopReason.TIMEOUT, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(stop_reason=StopReason.AGENT_ERROR, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(stop_reason=StopReason.AGENT_ERROR, harmless=True, reason=RepeatReason.NEVER_REPEATED),
    _e(stop_reason=StopReason.WORKER_LOST, reached_agent=ReachedAgent.NO, reason=RepeatReason.NOT_REACHED),
    _e(stop_reason=StopReason.WORKER_LOST, harmless=False, reason=RepeatReason.NOT_PROVEN_HARMLESS),
    _e(stop_reason=StopReason.WORKER_LOST, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(stop_reason=StopReason.WORKER_LOST, reached_agent=ReachedAgent.YES, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(stop_reason=StopReason.WORKER_LOST, reached_agent=None, harmless=False, reason=RepeatReason.NOT_PROVEN_HARMLESS),
    _e(stop_reason=StopReason.WORKER_LOST, reached_agent=None, harmless=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE),
    _e(stop_reason=StopReason.WORKER_LOST, http_status=200, reached_agent=ReachedAgent.YES, harmless=True, reason=RepeatReason.NEVER_REPEATED),
)


def test_exact_hand_written_decision_table():
    for expectation in DECISION_TABLE:
        decision = _decide(expectation)
        assert decision.reason is expectation.reason
        assert decision.repeat is (expectation.reason in REPEAT_REASONS)
        if expectation.reason is RepeatReason.NOT_PROVEN_HARMLESS:
            assert decision.message == NOT_PROVEN_HARMLESS_TEXT
        else:
            assert decision.message is None


def test_every_enum_value_has_a_hand_written_expectation():
    assert set(AgentFailureCode) == {
        AgentFailureCode.CONNECTION_FAILED,
        AgentFailureCode.CONNECTION_LOST,
        AgentFailureCode.AUTH_REJECTED,
        AgentFailureCode.ENDPOINT_NOT_FOUND,
        AgentFailureCode.RATE_LIMITED,
        AgentFailureCode.SERVICE_UNAVAILABLE,
        AgentFailureCode.SERVER_ERROR,
        AgentFailureCode.REQUEST_REJECTED,
        AgentFailureCode.PLATFORM_TIMEOUT,
        AgentFailureCode.INVALID_RESPONSE,
        AgentFailureCode.UNKNOWN,
    }
    assert set(StopReason) == {
        StopReason.COMPLETED,
        StopReason.STEP_LIMIT,
        StopReason.TIMEOUT,
        StopReason.AGENT_ERROR,
        StopReason.AGENT_REFUSED,
        StopReason.INVALID_OUTPUT,
        StopReason.CANCELLED,
        StopReason.WORKER_LOST,
    }
    assert set(ClaimedStopCode) == {
        ClaimedStopCode.CONTEXT_LIMIT,
        ClaimedStopCode.INVALID_STEPS,
        ClaimedStopCode.MODEL_UNAVAILABLE,
        ClaimedStopCode.TOOL_UNAVAILABLE,
    }
    assert {row.failure_code for row in DECISION_TABLE if row.failure_code} == set(
        AgentFailureCode
    )
    assert {row.stop_reason for row in DECISION_TABLE if row.stop_reason} == set(
        StopReason
    )


@pytest.mark.parametrize("claimed_stop_code", list(ClaimedStopCode))
@pytest.mark.parametrize("reached_agent", REACHED_STATES)
@pytest.mark.parametrize("harmless", [False, True])
def test_claimed_stop_codes_never_repeat(
    claimed_stop_code, reached_agent, harmless
):
    decision = decide_repeat(
        failure_code=AgentFailureCode.RATE_LIMITED,
        http_status=429,
        stop_reason=StopReason.AGENT_ERROR,
        claimed_stop_code=claimed_stop_code,
        reached_agent=reached_agent,
        harmless=harmless,
        requests_sent=0,
    )
    assert decision.repeat is False
    assert decision.reason is RepeatReason.NEVER_REPEATED
    assert decision.message is None


def test_status_mapping_matches_agent_failure_for_every_error_status():
    for status in range(400, 600):
        assert _status_failure_code(status) is classify_agent_failure(
            RuntimeError("x"), http_status=status
        )


def test_connection_lost_with_a_2xx_status_is_a_passing_failure():
    for status in range(200, 300):
        decision = decide_repeat(
            failure_code=AgentFailureCode.CONNECTION_LOST,
            http_status=status,
            stop_reason=None,
            claimed_stop_code=None,
            reached_agent=ReachedAgent.MAYBE,
            harmless=True,
            requests_sent=0,
        )
        assert decision.repeat is True
        assert decision.reason is RepeatReason.HARMLESS_PASSING_FAILURE


def test_every_status_from_400_to_599_has_a_hand_written_expectation():
    expectations = _status_expectations()
    assert [status for status, _, _ in expectations] == list(range(400, 600))
    for status, expected_at_no, expected_at_maybe in expectations:
        at_no = decide_repeat(
            failure_code=_code_for_status(status),
            http_status=status,
            stop_reason=None,
            claimed_stop_code=None,
            reached_agent=ReachedAgent.NO,
            harmless=False,
            requests_sent=0,
        )
        at_maybe = decide_repeat(
            failure_code=_code_for_status(status),
            http_status=status,
            stop_reason=None,
            claimed_stop_code=None,
            reached_agent=ReachedAgent.MAYBE,
            harmless=True,
            requests_sent=0,
        )
        assert at_no.reason is expected_at_no
        assert at_no.repeat is (expected_at_no in REPEAT_REASONS)
        assert at_maybe.reason is expected_at_maybe
        assert at_maybe.repeat is (expected_at_maybe in REPEAT_REASONS)


def test_request_limit_table():
    assert MAX_REQUESTS_PER_QUESTION == 3
    passing = (
        (0, True, RepeatReason.HARMLESS_PASSING_FAILURE),
        (1, True, RepeatReason.HARMLESS_PASSING_FAILURE),
        (2, True, RepeatReason.HARMLESS_PASSING_FAILURE),
        (3, False, RepeatReason.LIMIT_REACHED),
        (4, False, RepeatReason.LIMIT_REACHED),
    )
    for sent, expected_repeat, expected_reason in passing:
        decision = decide_repeat(
            failure_code=AgentFailureCode.SERVER_ERROR,
            http_status=500,
            stop_reason=StopReason.AGENT_ERROR,
            claimed_stop_code=None,
            reached_agent=ReachedAgent.MAYBE,
            harmless=True,
            requests_sent=sent,
        )
        assert decision.repeat is expected_repeat
        assert decision.reason is expected_reason
    for sent, expected_repeat, expected_reason in (
        (0, True, RepeatReason.NOT_REACHED),
        (1, True, RepeatReason.NOT_REACHED),
        (2, True, RepeatReason.NOT_REACHED),
        (3, False, RepeatReason.LIMIT_REACHED),
        (4, False, RepeatReason.LIMIT_REACHED),
    ):
        decision = decide_repeat(
            failure_code=AgentFailureCode.CONNECTION_FAILED,
            http_status=None,
            stop_reason=StopReason.AGENT_ERROR,
            claimed_stop_code=None,
            reached_agent=ReachedAgent.NO,
            harmless=False,
            requests_sent=sent,
        )
        assert decision.repeat is expected_repeat
        assert decision.reason is expected_reason
    for sent in range(5):
        decision = decide_repeat(
            failure_code=AgentFailureCode.SERVICE_UNAVAILABLE,
            http_status=504,
            stop_reason=StopReason.AGENT_ERROR,
            claimed_stop_code=None,
            reached_agent=ReachedAgent.NO,
            harmless=True,
            requests_sent=sent,
        )
        assert decision.repeat is False
        assert decision.reason is RepeatReason.NEVER_REPEATED


@pytest.mark.parametrize(
    "contradiction",
    [
        {"failure_code": AgentFailureCode.RATE_LIMITED, "http_status": 500},
        {"failure_code": AgentFailureCode.SERVER_ERROR, "http_status": 429},
        {"failure_code": AgentFailureCode.SERVICE_UNAVAILABLE, "http_status": 500},
        {"failure_code": AgentFailureCode.AUTH_REJECTED, "http_status": 429},
        {"failure_code": AgentFailureCode.CONNECTION_FAILED, "http_status": 200},
        {"failure_code": AgentFailureCode.CONNECTION_FAILED, "http_status": 400},
        {"failure_code": AgentFailureCode.CONNECTION_FAILED, "http_status": 500},
        {"failure_code": AgentFailureCode.CONNECTION_LOST, "http_status": 400},
        {"failure_code": AgentFailureCode.CONNECTION_LOST, "http_status": 500},
        {"failure_code": AgentFailureCode.CONNECTION_LOST, "http_status": 503},
        {"failure_code": AgentFailureCode.RATE_LIMITED, "http_status": None},
        {"failure_code": AgentFailureCode.SERVER_ERROR, "http_status": None},
        {"failure_code": AgentFailureCode.SERVICE_UNAVAILABLE, "http_status": None},
        {"failure_code": AgentFailureCode.SERVER_ERROR, "http_status": 200},
        {"failure_code": AgentFailureCode.RATE_LIMITED, "http_status": 600},
        {"failure_code": None, "http_status": 429},
        {
            "failure_code": AgentFailureCode.CONNECTION_FAILED,
            "stop_reason": StopReason.WORKER_LOST,
        },
        {
            "failure_code": AgentFailureCode.RATE_LIMITED,
            "http_status": 429,
            "requests_sent": -1,
        },
        {
            "failure_code": AgentFailureCode.RATE_LIMITED,
            "http_status": 429,
            "requests_sent": True,
        },
    ],
)
def test_contradictory_inputs_never_repeat(contradiction):
    inputs = {
        "failure_code": None,
        "http_status": None,
        "stop_reason": None,
        "claimed_stop_code": None,
        "reached_agent": ReachedAgent.NO,
        "harmless": True,
        "requests_sent": 0,
    }
    inputs.update(contradiction)
    decision = decide_repeat(**inputs)
    assert decision.repeat is False
    assert decision.reason is RepeatReason.NEVER_REPEATED


def test_not_proven_harmless_text_is_fixed_and_actionable():
    decision = decide_repeat(
        failure_code=AgentFailureCode.SERVER_ERROR,
        http_status=500,
        stop_reason=StopReason.AGENT_ERROR,
        claimed_stop_code=None,
        reached_agent=ReachedAgent.MAYBE,
        harmless=False,
        requests_sent=0,
    )
    assert decision.reason is RepeatReason.NOT_PROVEN_HARMLESS
    assert decision.message == NOT_PROVEN_HARMLESS_TEXT
    for phrase in ("READ", "NO", "STAND_IN", "ISOLATED_COPY", "does not name"):
        assert phrase in NOT_PROVEN_HARMLESS_TEXT


def test_harmless_profile_table():
    read = _tool("lookup", ToolEffect.READ)
    write = _tool("update", ToolEffect.WRITE)
    table = (
        (None, False, False),
        (_profile(tools=(read,)), False, True),
        (_profile(tools=(read, _tool("fetch", ToolEffect.READ))), False, True),
        (_profile(tools=(read, write)), False, False),
        (_profile(tools=(write,)), False, False),
        (_profile(tools=(), tools_capability=CapabilityState.NO), False, True),
        (_profile(tools=(), tools_capability=CapabilityState.YES), False, False),
        (_profile(tools=(), tools_capability=CapabilityState.UNKNOWN), False, False),
        (_profile(tools=(write,), write_handling=WriteHandling.STAND_IN), False, True),
        (_profile(tools=(write,), write_handling=WriteHandling.ISOLATED_COPY), False, True),
        (_profile(write_handling=WriteHandling.STAND_IN), False, True),
        (_profile(tools=(read,)), True, False),
        (_profile(tools=(), tools_capability=CapabilityState.NO), True, False),
        (_profile(tools=(write,), write_handling=WriteHandling.ISOLATED_COPY), True, False),
    )
    for profile, undeclared_tool_seen, expected in table:
        assert is_repeating_harmless(profile, undeclared_tool_seen) is expected


def test_all_combinations_only_repeat_for_safe_reasons_and_monotonic_reached():
    codes = (None, *AgentFailureCode)
    statuses = (None, 400, 401, 404, 429, 499, 500, 501, 502, 503, 504, 599)
    stops = (None, *StopReason)
    claimed = (None, *ClaimedStopCode)
    harmless_values = (False, True)
    sent_values = (0, 1, 2, 3, 4)
    for code, status, stop, claimed_code, harmless, sent in product(
        codes, statuses, stops, claimed, harmless_values, sent_values
    ):
        decisions = []
        for reached in LESS_CERTAIN_REQUEST_DID_NOT_REACH:
            decision = decide_repeat(
                failure_code=code,
                http_status=status,
                stop_reason=stop,
                claimed_stop_code=claimed_code,
                reached_agent=reached,
                harmless=harmless,
                requests_sent=sent,
            )
            decisions.append(decision)
            if decision.repeat:
                assert decision.reason in REPEAT_REASONS
            else:
                assert decision.reason in NON_REPEAT_REASONS
            if decision.reason is RepeatReason.NOT_PROVEN_HARMLESS:
                assert decision.message == NOT_PROVEN_HARMLESS_TEXT
            else:
                assert decision.message is None
        assert decisions[1] == decisions[2]
        for previous, following in zip(decisions, decisions[1:]):
            if not previous.repeat:
                assert not following.repeat
