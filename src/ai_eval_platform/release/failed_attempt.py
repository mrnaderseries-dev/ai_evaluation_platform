from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ai_eval_platform.evaluation.question_repeats import (
    decide_failed_question,
    failed_question_of,
)
from ai_eval_platform.evaluation.refusals import refusal_code_of
from ai_eval_platform.evaluation.repeat_policy import RepeatReason
from ai_eval_platform.storage.repositories import JOB_STATUS_FAILED, JOB_STATUS_RETRY_PENDING

_current: ContextVar[FailedAttempt | None] = ContextVar("failed_attempt", default=None)

MAX_MESSAGE_LENGTH = 2000


@dataclass(frozen=True)
class NotRepeated:
    """Why a job is not repeated, as codes and fixed texts only."""

    code: str
    text: str | None = None
    first_failure: str | None = None

    def shown(self) -> str:
        parts = [f" Not repeated: {self.code}."]

        if self.text is not None:
            parts.append(self.text)
        if self.first_failure is not None:
            parts.append(f"First failure: {self.first_failure}.")
        return " ".join(parts)


class FailedAttempt:
    """One failed attempt of a job.

    Without a retry delay nobody waits in a queue for the job: it stays failed,
    and ``reconcile`` or the change trigger decides later whether it continues.
    """

    def __init__(self, execution_id: str, *, clock: Callable[[], datetime], retry_delay: timedelta | None) -> None:
        self.execution_id = execution_id
        self.committed = False
        self.status: str | None = None
        self.attempts = 0
        self.max_attempts = 1
        self.not_repeated: NotRepeated | None = None
        self._clock = clock
        self._retry_delay = retry_delay

    def count(self, session: Any, row: Any, error: BaseException) -> None:
        self.attempts = int(row.attempt_count or 0) + 1
        row.attempt_count = self.attempts
        row.error_type = type(error).__name__
        row.lease_owner = None
        row.lease_expires_at = None
        self.max_attempts = int(row.max_attempts or 1)

        self.not_repeated = self._why_not_repeated(session, error)
        reason = "" if self.not_repeated is None else self.not_repeated.shown()
        row.error_message = str(error)[: MAX_MESSAGE_LENGTH - len(reason)] + reason

        if self.not_repeated is None and self._retry_delay is not None:
            row.status = JOB_STATUS_RETRY_PENDING
            row.available_at = self._clock() + self._retry_delay
        else:
            row.status = JOB_STATUS_FAILED
            row.available_at = None
            row.completed_at = self._clock()

        self.status = row.status

    def _why_not_repeated(
        self, session: Any, error: BaseException
    ) -> NotRepeated | None:
        refusal = refusal_code_of(error)

        if refusal is not None:
            return NotRepeated(refusal.value)

        question = failed_question_of(error)
        first_failure = None

        if question is not None:
            found = decide_failed_question(session, question)
            first_failure = found.first_failure

            if not found.decision.repeat:
                return NotRepeated(
                    found.decision.reason.value, found.decision.message, first_failure
                )

        if self.attempts >= self.max_attempts:
            return NotRepeated(
                RepeatReason.LIMIT_REACHED.value, first_failure=first_failure
            )
        return None


@contextmanager
def counting_failed_attempt(attempt: FailedAttempt) -> Iterator[FailedAttempt]:
    token = _current.set(attempt)
    try:
        yield attempt
    finally:
        _current.reset(token)


def failed_attempt_of(execution_id: str) -> FailedAttempt | None:
    attempt = _current.get()
    return attempt if attempt is not None and attempt.execution_id == execution_id else None


__all__ = [
    "FailedAttempt",
    "NotRepeated",
    "counting_failed_attempt",
    "failed_attempt_of",
]
