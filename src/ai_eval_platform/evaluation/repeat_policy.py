from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode, ReachedAgent
from ai_eval_platform.schemas.agent_profile import (
    AgentProfile,
    CapabilityState,
    ToolEffect,
    WriteHandling,
)
from ai_eval_platform.schemas.events.lifecycle_events import (
    ClaimedStopCode,
    StopReason,
)

MAX_REQUESTS_PER_QUESTION = 3

NOT_PROVEN_HARMLESS_TEXT = (
    "Declare a profile for this version with at least one tool and every tool "
    "marked READ, or no tools and capabilities.tools NO, or write_handling "
    "STAND_IN or ISOLATED_COPY, and do not use any tool the profile does not name."
)


class RepeatReason(StrEnum):
    NOT_REACHED = "NOT_REACHED"
    HARMLESS_PASSING_FAILURE = "HARMLESS_PASSING_FAILURE"
    NOT_PROVEN_HARMLESS = "NOT_PROVEN_HARMLESS"
    NEVER_REPEATED = "NEVER_REPEATED"
    LIMIT_REACHED = "LIMIT_REACHED"


@dataclass(frozen=True)
class RepeatDecision:
    repeat: bool
    reason: RepeatReason
    message: str | None = None


_NEVER_REPEATED_STOPS = frozenset(
    {
        StopReason.COMPLETED,
        StopReason.AGENT_REFUSED,
        StopReason.STEP_LIMIT,
        StopReason.INVALID_OUTPUT,
        StopReason.CANCELLED,
    }
)
_NEVER_REPEATED_FAILURES = frozenset(
    {
        AgentFailureCode.AUTH_REJECTED,
        AgentFailureCode.ENDPOINT_NOT_FOUND,
        AgentFailureCode.REQUEST_REJECTED,
        AgentFailureCode.INVALID_RESPONSE,
    }
)
_PASSING_STATUSES = frozenset({429, 500, 502, 503})
_STATUS_CODES = frozenset(
    {
        AgentFailureCode.RATE_LIMITED,
        AgentFailureCode.SERVER_ERROR,
        AgentFailureCode.SERVICE_UNAVAILABLE,
    }
)
_CONNECTION_CODES = frozenset(
    {AgentFailureCode.CONNECTION_FAILED, AgentFailureCode.CONNECTION_LOST}
)


def _status_failure_code(status: int) -> AgentFailureCode | None:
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
    if 500 <= status < 600:
        return AgentFailureCode.SERVER_ERROR
    return None


def _is_connection_lost_2xx(
    failure_code: AgentFailureCode | None, http_status: int | None
) -> bool:
    return (
        failure_code is AgentFailureCode.CONNECTION_LOST
        and http_status is not None
        and 200 <= http_status < 300
    )


def _is_never_repeated(
    failure_code: AgentFailureCode | None,
    http_status: int | None,
    stop_reason: StopReason | None,
    claimed_stop_code: ClaimedStopCode | None,
) -> bool:
    if claimed_stop_code is not None:
        return True
    if stop_reason in _NEVER_REPEATED_STOPS:
        return True
    if failure_code in _NEVER_REPEATED_FAILURES:
        return True
    return (
        http_status is not None
        and http_status not in _PASSING_STATUSES
        and not _is_connection_lost_2xx(failure_code, http_status)
    )


def _contradicts_itself(
    failure_code: AgentFailureCode | None,
    http_status: int | None,
    stop_reason: StopReason | None,
    claimed_stop_code: ClaimedStopCode | None,
    harmless: bool,
    requests_sent: int,
) -> bool:
    if (
        not isinstance(requests_sent, int)
        or isinstance(requests_sent, bool)
        or requests_sent < 0
    ):
        return True
    if not isinstance(harmless, bool):
        return True
    if failure_code is not None and not isinstance(failure_code, AgentFailureCode):
        return True
    if stop_reason is not None and not isinstance(stop_reason, StopReason):
        return True
    if claimed_stop_code is not None and not isinstance(
        claimed_stop_code, ClaimedStopCode
    ):
        return True
    if failure_code in _STATUS_CODES and http_status is None:
        return True
    if (
        failure_code is AgentFailureCode.CONNECTION_FAILED
        and http_status is not None
    ):
        return True
    if failure_code is AgentFailureCode.CONNECTION_LOST and http_status is not None:
        if (
            not isinstance(http_status, int)
            or isinstance(http_status, bool)
            or not 200 <= http_status <= 299
        ):
            return True
    elif http_status is not None:
        if (
            not isinstance(http_status, int)
            or isinstance(http_status, bool)
            or not 400 <= http_status <= 599
        ):
            return True
        if failure_code is None:
            return True
        if _status_failure_code(http_status) is not failure_code:
            return True
    if failure_code in _CONNECTION_CODES and stop_reason not in (
        None,
        StopReason.AGENT_ERROR,
    ):
        return True
    if failure_code in _STATUS_CODES and stop_reason not in (
        None,
        StopReason.AGENT_ERROR,
    ):
        return True
    if stop_reason is StopReason.WORKER_LOST and (
        failure_code is not None or http_status is not None
    ):
        return True
    return False


def _passing_failure(
    failure_code: AgentFailureCode | None,
    http_status: int | None,
    stop_reason: StopReason | None,
) -> bool:
    if stop_reason is StopReason.WORKER_LOST:
        return failure_code is None and http_status is None
    if stop_reason not in (None, StopReason.AGENT_ERROR):
        return False
    if failure_code is AgentFailureCode.CONNECTION_FAILED:
        return http_status is None
    if failure_code is AgentFailureCode.CONNECTION_LOST:
        return http_status is None or _is_connection_lost_2xx(failure_code, http_status)
    if http_status not in _PASSING_STATUSES:
        return False
    return _status_failure_code(http_status) is failure_code


def _no(reason: RepeatReason, message: str | None = None) -> RepeatDecision:
    return RepeatDecision(repeat=False, reason=reason, message=message)


def decide_repeat(
    *,
    failure_code: AgentFailureCode | None,
    http_status: int | None,
    stop_reason: StopReason | None,
    claimed_stop_code: ClaimedStopCode | None,
    reached_agent: ReachedAgent | None,
    harmless: bool,
    requests_sent: int,
) -> RepeatDecision:
    if _contradicts_itself(
        failure_code,
        http_status,
        stop_reason,
        claimed_stop_code,
        harmless,
        requests_sent,
    ):
        return _no(RepeatReason.NEVER_REPEATED)
    if _is_never_repeated(
        failure_code, http_status, stop_reason, claimed_stop_code
    ):
        return _no(RepeatReason.NEVER_REPEATED)
    if requests_sent >= MAX_REQUESTS_PER_QUESTION:
        return _no(RepeatReason.LIMIT_REACHED)
    if reached_agent is ReachedAgent.NO:
        return RepeatDecision(repeat=True, reason=RepeatReason.NOT_REACHED)
    if _passing_failure(failure_code, http_status, stop_reason):
        if harmless:
            return RepeatDecision(
                repeat=True, reason=RepeatReason.HARMLESS_PASSING_FAILURE
            )
        return _no(
            RepeatReason.NOT_PROVEN_HARMLESS,
            NOT_PROVEN_HARMLESS_TEXT,
        )
    return _no(RepeatReason.NEVER_REPEATED)


def is_repeating_harmless(
    profile: AgentProfile | None,
    undeclared_tool_seen: bool,
) -> bool:
    if profile is None or undeclared_tool_seen is not False:
        return False
    if profile.write_handling in (
        WriteHandling.STAND_IN,
        WriteHandling.ISOLATED_COPY,
    ):
        return True
    if not profile.tools:
        return profile.capabilities.tools is CapabilityState.NO
    return all(tool.effect is ToolEffect.READ for tool in profile.tools)


__all__ = [
    "MAX_REQUESTS_PER_QUESTION",
    "NOT_PROVEN_HARMLESS_TEXT",
    "RepeatDecision",
    "RepeatReason",
    "decide_repeat",
    "is_repeating_harmless",
]
