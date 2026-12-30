from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from ai_eval_platform.storage.agent_call_attempts import AttemptCause

_current: ContextVar[tuple[str, AttemptCause] | None] = ContextVar("repeat_cause", default=None)


@contextmanager
def repeating_because(execution_id: str, cause: AttemptCause) -> Iterator[None]:
    token = _current.set((execution_id, cause))
    try:
        yield
    finally:
        _current.reset(token)


def repeat_cause_of(execution_id: str) -> AttemptCause:
    current = _current.get()
    return current[1] if current is not None and current[0] == execution_id else AttemptCause.JOB


def is_repeated_job(execution_id: str) -> bool:
    return _current.get() == (execution_id, AttemptCause.JOB)


__all__ = ["is_repeated_job", "repeat_cause_of", "repeating_because"]
