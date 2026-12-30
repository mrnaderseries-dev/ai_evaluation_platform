from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from typing import Any

from ai_eval_platform.evaluation.agent_stop import never_repeated
from ai_eval_platform.storage.repositories import JOB_STATUS_FAILED, JOB_STATUS_RETRY_PENDING

_current: ContextVar[FailedAttempt | None] = ContextVar("failed_attempt", default=None)


class FailedAttempt:
    def __init__(self, execution_id: str, *, clock: Callable[[], datetime], retry_delay: timedelta) -> None:
        self.execution_id = execution_id
        self.committed = False
        self.status: str | None = None
        self.attempts = 0
        self.max_attempts = 1
        self._clock = clock
        self._retry_delay = retry_delay

    def count(self, row: Any, error: BaseException) -> None:
        self.attempts = int(row.attempt_count or 0) + 1
        row.attempt_count = self.attempts
        row.error_type = type(error).__name__
        row.error_message = str(error)[:2000]
        row.lease_owner = None
        row.lease_expires_at = None
        self.max_attempts = int(row.max_attempts or 1)

        if self.attempts < self.max_attempts and not never_repeated(error):
            row.status = JOB_STATUS_RETRY_PENDING
            row.available_at = self._clock() + self._retry_delay
        else:
            row.status = JOB_STATUS_FAILED
            row.available_at = None
            row.completed_at = self._clock()

        self.status = row.status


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
    "counting_failed_attempt",
    "failed_attempt_of",
]
