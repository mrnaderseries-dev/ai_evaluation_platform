"""The lease a job is executed under, known to the code that opens a run."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from ai_eval_platform.storage.models import PersistedPlanExecution

from .errors import EvaluationExecutionError

RUNNING = "running"


@dataclass(frozen=True)
class HeldLease:
    execution_id: str
    owner: str
    token: int


_current: ContextVar[HeldLease | None] = ContextVar("held_lease", default=None)


@contextmanager
def holding_lease(execution_id: str, owner: str, token: int) -> Iterator[None]:
    changed = _current.set(HeldLease(execution_id, owner, int(token)))
    try:
        yield
    finally:
        _current.reset(changed)


def held_lease_of(execution_id: str) -> HeldLease | None:
    held = _current.get()
    return held if held is not None and held.execution_id == execution_id else None


def refuse_without_lease(session: Any, execution_id: str) -> None:
    """Raise when this worker no longer holds the lease of its job.

    Call it as the last step of the transaction that opens a run. The share lock
    makes a recovery wait until that run is stored, or shows its new token here.
    A caller without a lease is not checked.
    """
    held = held_lease_of(execution_id)

    if held is None:
        return

    session.flush()
    found = session.execute(
        select(
            PersistedPlanExecution.status,
            PersistedPlanExecution.lease_owner,
            PersistedPlanExecution.lease_token,
        )
        .where(PersistedPlanExecution.execution_id == execution_id)
        .with_for_update(read=True, key_share=True)
    ).one_or_none()

    if found is None or tuple(found) != (RUNNING, held.owner, held.token):
        raise EvaluationExecutionError(
            f"The lease on execution '{execution_id}' is held by another worker; "
            "no further case is opened."
        )


__all__ = ["HeldLease", "held_lease_of", "holding_lease", "refuse_without_lease"]
