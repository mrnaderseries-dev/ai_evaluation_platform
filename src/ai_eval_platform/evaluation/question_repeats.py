"""Ask the repeat rule about one stored question.

A question is one case of one version in one execution. The rule itself is
``repeat_policy.decide_repeat``. This module only reads what the rule needs.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, TypeVar

from pydantic import ValidationError

from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.agent_call_attempts import (
    WORKER_LOST,
    attempts_of_question,
    newest_attempt_of_run,
)
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.coverage_gaps import tool_outside_names_was_used
from ai_eval_platform.storage.models import AgentCallAttempt, Run

from .agent_failure import AgentFailureCode, FailedRequest, ReachedAgent
from .agent_stop import causes_of
from .repeat_policy import (
    RepeatDecision,
    RepeatReason,
    decide_repeat,
    is_repeating_harmless,
)

Name = TypeVar("Name", bound=StrEnum)

_NEVER = RepeatDecision(repeat=False, reason=RepeatReason.NEVER_REPEATED)


@dataclass(frozen=True)
class FailedQuestion:
    run_id: str
    harmless: bool | None = None


@dataclass(frozen=True)
class StoredDecision:
    decision: RepeatDecision
    first_failure: str | None = None
    harmless: bool | None = None


def mark_failed_question(error: BaseException, question: FailedQuestion) -> None:
    setattr(error, "failed_question", question)


def failed_question_of(error: BaseException | None) -> FailedQuestion | None:
    for cause in causes_of(error):
        question = getattr(cause, "failed_question", None)

        if isinstance(question, FailedQuestion):
            return question

    return None


class HarmlessOnce:
    """Whether a repeat is harmless, read at most once and only when it decides."""

    def __init__(self, known: bool | None = None) -> None:
        self.known = known

    def decide(
        self,
        session: Any,
        agent_version_id: str,
        ask: Callable[[bool], RepeatDecision],
    ) -> RepeatDecision:
        decision = ask(False)

        if decision.reason is not RepeatReason.NOT_PROVEN_HARMLESS:
            return decision
        if self.known is None:
            self.known = _is_harmless(session, agent_version_id)
        return ask(True) if self.known else decision


def _is_harmless(session: Any, agent_version_id: str) -> bool:
    try:
        stored = AgentProfileRepository(session).latest(agent_version_id)
    except ValidationError:
        return False

    if stored is None:
        return False

    names = [tool.name for tool in stored.profile.tools]
    return is_repeating_harmless(
        stored.profile, tool_outside_names_was_used(session, agent_version_id, names)
    )


def decide_request(
    failed: FailedRequest, *, harmless: bool, requests_sent: int
) -> RepeatDecision:
    return decide_repeat(
        failure_code=failed.code,
        http_status=failed.http_status,
        stop_reason=None,
        claimed_stop_code=None,
        reached_agent=failed.reached_agent,
        harmless=harmless,
        requests_sent=requests_sent,
    )


def _named(names: type[Name], value: str | None) -> Name | None:
    return None if value is None else names(value)


def _worker_was_lost(row: AgentCallAttempt) -> bool:
    return row.ended_at is None or row.failure_code == WORKER_LOST


def decide_stored_request(
    row: AgentCallAttempt, *, harmless: bool, requests_sent: int
) -> RepeatDecision:
    """The decision about a stored request. An unknown value is never repeated.

    An open row is a request whose result nobody stored, like one of a lost
    worker. A closed row without a failure is an answer.
    """
    try:
        reached_agent = _named(ReachedAgent, row.reached_agent)

        if _worker_was_lost(row):
            failure_code, http_status, stop_reason = None, None, StopReason.WORKER_LOST
        else:
            failure_code = _named(AgentFailureCode, row.failure_code)
            http_status = row.http_status
            stop_reason = StopReason.COMPLETED if failure_code is None else None
    except ValueError:
        return _NEVER

    return decide_repeat(
        failure_code=failure_code,
        http_status=http_status,
        stop_reason=stop_reason,
        claimed_stop_code=None,
        reached_agent=reached_agent,
        harmless=harmless,
        requests_sent=requests_sent,
    )


def decide_question(
    session: Any,
    row: AgentCallAttempt,
    requests: Sequence[AgentCallAttempt],
    harmless: bool | None = None,
) -> StoredDecision:
    once = HarmlessOnce(harmless)
    decision = once.decide(
        session,
        str(row.agent_version_id),
        lambda known: decide_stored_request(
            row, harmless=known, requests_sent=len(requests)
        ),
    )
    return StoredDecision(decision, _first_failure(requests), once.known)


def decide_failed_question(session: Any, question: FailedQuestion) -> StoredDecision:
    row = newest_attempt_of_run(session, question.run_id)

    if row is None:
        return StoredDecision(_NEVER)

    requests = attempts_of_question(
        session, row.execution_id, row.agent_version_id, row.case_id
    )
    return decide_question(session, row, requests, question.harmless)


def decide_lost_run(session: Any, run_id: str) -> StoredDecision:
    """The decision about a run that was open when its worker was lost.

    A run from before attempts were stored counts as one request that may have
    reached the agent.
    """
    if newest_attempt_of_run(session, run_id) is not None:
        return decide_failed_question(session, FailedQuestion(run_id))

    run = session.get(Run, run_id)
    once = HarmlessOnce()
    decision = once.decide(
        session, str(run.agent_version_id), _decide_unrecorded_request
    )
    return StoredDecision(decision, WORKER_LOST, once.known)


def _decide_unrecorded_request(harmless: bool) -> RepeatDecision:
    return decide_repeat(
        failure_code=None,
        http_status=None,
        stop_reason=StopReason.WORKER_LOST,
        claimed_stop_code=None,
        reached_agent=None,
        harmless=harmless,
        requests_sent=1,
    )


def _first_failure(requests: Sequence[AgentCallAttempt]) -> str | None:
    for row in requests:
        if row.failure_code is not None:
            status = "" if row.http_status is None else f", HTTP {row.http_status}"
            return f"{row.failure_code}{status}"

    return None


__all__ = [
    "FailedQuestion",
    "HarmlessOnce",
    "StoredDecision",
    "decide_failed_question",
    "decide_lost_run",
    "decide_question",
    "decide_request",
    "decide_stored_request",
    "failed_question_of",
    "mark_failed_question",
]
