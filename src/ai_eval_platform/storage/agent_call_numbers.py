from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import groupby, pairwise

from sqlalchemy import select
from sqlalchemy.orm import Session

from .agent_call_attempts import attempts_of_execution
from .models import AgentCallAttempt, Run

COMPLETED = "completed"


@dataclass(frozen=True)
class RepeatCount:
    cause: str
    after_failure: str | None
    count: int


@dataclass(frozen=True)
class CallNumbers:
    asked: int
    first_success: int
    final_success: int
    repeats: tuple[RepeatCount, ...]
    asked_again_after_an_answer: tuple[str, ...]
    not_finished: tuple[str, ...]


def call_numbers(
    session: Session,
    execution_id: str,
    *,
    tenant_id: str | None = None,
    unowned: bool = False,
) -> dict[str, CallNumbers] | None:
    rows = attempts_of_execution(
        session, execution_id, tenant_id=tenant_id, unowned=unowned
    )

    if not rows:
        return None

    completed = _completed_runs(session, rows)
    return {
        version_id: _numbers_of_version(list(of_version), completed)
        for version_id, of_version in groupby(rows, key=lambda row: row.agent_version_id)
    }


def _completed_runs(session: Session, rows: Sequence[AgentCallAttempt]) -> set[str]:
    execution_ids = {row.execution_id for row in rows}
    return set(
        session.scalars(
            select(Run.run_id)
            .join(AgentCallAttempt, AgentCallAttempt.run_id == Run.run_id)
            .where(
                AgentCallAttempt.execution_id.in_(execution_ids),
                Run.status == COMPLETED,
            )
        )
    )


def _numbers_of_version(
    rows: Sequence[AgentCallAttempt], completed: set[str]
) -> CallNumbers:
    cases = {
        case_id: list(of_case)
        for case_id, of_case in groupby(rows, key=lambda row: row.case_id)
    }
    finished = [
        attempts
        for attempts in cases.values()
        if all(row.ended_at is not None for row in attempts)
    ]
    return CallNumbers(
        asked=len(cases),
        first_success=sum(_succeeded(attempts[0], completed) for attempts in finished),
        final_success=sum(_succeeded(attempts[-1], completed) for attempts in finished),
        repeats=_repeats(cases.values()),
        asked_again_after_an_answer=tuple(
            case_id
            for case_id, attempts in cases.items()
            if any(_succeeded(row, completed) for row in attempts[:-1])
        ),
        not_finished=tuple(
            case_id
            for case_id, attempts in cases.items()
            if any(row.ended_at is None for row in attempts)
        ),
    )


def _succeeded(row: AgentCallAttempt, completed: set[str]) -> bool:
    return (
        row.ended_at is not None
        and row.failure_code is None
        and row.run_id in completed
    )


def _repeats(cases: Iterable[Sequence[AgentCallAttempt]]) -> tuple[RepeatCount, ...]:
    counted = Counter(
        (repeat.cause, before.failure_code)
        for attempts in cases
        for before, repeat in pairwise(attempts)
    )
    return tuple(
        RepeatCount(cause, code, count)
        for (cause, code), count in sorted(
            counted.items(), key=lambda item: (item[0][0], item[0][1] or "")
        )
    )


__all__ = ["CallNumbers", "RepeatCount", "call_numbers"]
