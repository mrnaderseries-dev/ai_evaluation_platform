from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.agent_failure import (
    AgentFailureCode,
    DetailCode,
    ReachedAgent,
)
from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from .models import AgentCallAttempt, Run, new_id
from .repositories import (
    EntityNotFoundError,
    RepositoryError,
    _dialect_insert,
    _tenant_scope,
)

WORKER_LOST = StopReason.WORKER_LOST.value
FAILURE_CODES = frozenset({*(code.value for code in AgentFailureCode), WORKER_LOST})
LOWEST_HTTP_STATUS = 100
HIGHEST_HTTP_STATUS = 999
MAX_NUMBER_TRIES = 50
NUMBER_KEY = ("execution_id", "agent_version_id", "case_id", "attempt_number")


class AttemptCause(StrEnum):
    FIRST = "FIRST"
    HTTP = "HTTP"
    JOB = "JOB"
    RECLAIM = "RECLAIM"
    PERSON = "PERSON"


WHOLE_ANSWER_DETAILS = frozenset(
    {
        DetailCode.EMPTY_BODY.value,
        DetailCode.NOT_UTF8.value,
        DetailCode.NOT_JSON.value,
        DetailCode.NOT_AN_OBJECT.value,
    }
)
DETAIL_FIELDS = frozenset(
    {
        "citations",
        "claimed_stop_code",
        "content",
        "context_contents",
        "context_resources",
        "events",
        "model_calls",
        "model_calls.input_tokens",
        "model_calls.latency_ms",
        "model_calls.model",
        "model_calls.output_tokens",
        "model_calls.provider",
        "model_calls.version",
        "stop_reason",
        "tool_calls",
        "tool_calls.error_code",
        "tool_calls.name",
        "tool_calls.success",
    }
)


class AttemptAlreadyClosedError(RepositoryError):
    pass


class AttemptNumberError(RepositoryError):
    pass


def _known(value: Any, allowed: frozenset[str], label: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"the {label} is not one of the platform's own names")
    return str(value)


def _values(names: type[StrEnum]) -> frozenset[str]:
    return frozenset(item.value for item in names)


@dataclass(frozen=True)
class AttemptResult:
    failure_code: str | None = None
    http_status: int | None = None
    reached_agent: str | None = None
    detail_code: str | None = None
    detail_field: str | None = None

    def __post_init__(self) -> None:
        for name, allowed in (
            ("failure_code", FAILURE_CODES),
            ("reached_agent", _values(ReachedAgent)),
            ("detail_code", _values(DetailCode)),
            ("detail_field", DETAIL_FIELDS),
        ):
            value = getattr(self, name)

            if value is not None:
                known = _known(value, allowed, name.replace("_", " "))
                object.__setattr__(self, name, known)

        self._check_http_status()
        self._check_detail()

    def _check_http_status(self) -> None:
        status = self.http_status

        if status is not None and (
            type(status) is not int
            or not LOWEST_HTTP_STATUS <= status <= HIGHEST_HTTP_STATUS
        ):
            raise ValueError("the http status is not a three-digit whole number")

    def _check_detail(self) -> None:
        if self.detail_code is not None and self.failure_code is None:
            raise ValueError("a detail code needs a failure code")
        if self.detail_field is not None and (
            self.detail_code is None or self.detail_code in WHOLE_ANSWER_DETAILS
        ):
            raise ValueError("a detail field needs a detail code about a field")


def _in_utc(moment: datetime) -> datetime:
    if moment.utcoffset() is None:
        raise ValueError("the time of an attempt needs a time zone")
    return moment.astimezone(timezone.utc)


def _next_number(
    session: Session, execution_id: str, agent_version_id: str, case_id: str
) -> int:
    highest = session.scalar(
        select(func.max(AgentCallAttempt.attempt_number)).where(
            AgentCallAttempt.execution_id == execution_id,
            AgentCallAttempt.agent_version_id == agent_version_id,
            AgentCallAttempt.case_id == case_id,
        )
    )
    return (highest or 0) + 1


def _run_with_version(session: Session, run_id: str) -> Run:
    run = session.get(Run, run_id)

    if run is None:
        raise EntityNotFoundError("The run of this attempt is not stored.")
    if run.agent_version_id is None:
        raise ValueError("the run of an attempt needs an agent version")
    return run


def open_attempt(
    session: Session,
    *,
    run_id: str,
    execution_id: str,
    case_id: str,
    cause: AttemptCause,
    started_at: datetime,
) -> AgentCallAttempt:
    known_cause = _known(cause, _values(AttemptCause), "cause")
    return _open_next(
        session, run_id, execution_id, case_id, lambda _number: known_cause, started_at
    )


def open_first_attempt_of_run(
    session: Session,
    *,
    run_id: str,
    execution_id: str,
    case_id: str,
    repeat_cause: AttemptCause,
    started_at: datetime,
) -> AgentCallAttempt:
    known_cause = _known(repeat_cause, _values(AttemptCause), "cause")
    return _open_next(
        session,
        run_id,
        execution_id,
        case_id,
        lambda number: AttemptCause.FIRST.value if number == 1 else known_cause,
        started_at,
    )


def _open_next(
    session: Session,
    run_id: str,
    execution_id: str,
    case_id: str,
    cause_of: Callable[[int], str],
    started_at: datetime,
) -> AgentCallAttempt:
    started = _in_utc(started_at)
    session.flush()
    run = _run_with_version(session, run_id)
    key = (execution_id, str(run.agent_version_id), case_id)

    for _try in range(MAX_NUMBER_TRIES):
        number = _next_number(session, *key)
        attempt_id = session.scalar(
            _dialect_insert(session)(AgentCallAttempt)
            .values(
                attempt_id=new_id(),
                tenant_id=run.tenant_id,
                execution_id=execution_id,
                case_id=case_id,
                agent_version_id=run.agent_version_id,
                run_id=run.run_id,
                attempt_number=number,
                cause=cause_of(number),
                started_at=started,
            )
            .on_conflict_do_nothing(index_elements=NUMBER_KEY)
            .returning(AgentCallAttempt.attempt_id)
        )

        if attempt_id is not None:
            return session.scalars(
                select(AgentCallAttempt).where(
                    AgentCallAttempt.attempt_id == attempt_id
                )
            ).one()

    raise AttemptNumberError("No free attempt number was found for this case.")


def _close_open_rows(
    session: Session, chosen: Any, result: AttemptResult, ended_at: datetime
) -> int:
    ended = _in_utc(ended_at)
    session.flush()
    closed = session.execute(
        update(AgentCallAttempt)
        .where(chosen, AgentCallAttempt.ended_at.is_(None))
        .values(
            ended_at=case(
                (AgentCallAttempt.started_at > ended, AgentCallAttempt.started_at),
                else_=ended,
            ),
            failure_code=result.failure_code,
            http_status=result.http_status,
            reached_agent=result.reached_agent,
            detail_code=result.detail_code,
            detail_field=result.detail_field,
        )
    )
    return int(closed.rowcount)


def close_attempt(
    session: Session, attempt_id: str, result: AttemptResult, *, ended_at: datetime
) -> AgentCallAttempt:
    closed = _close_open_rows(
        session, AgentCallAttempt.attempt_id == attempt_id, result, ended_at
    )
    attempt = session.get(AgentCallAttempt, attempt_id)

    if attempt is None:
        raise EntityNotFoundError("This attempt is not stored.")
    if closed == 0:
        raise AttemptAlreadyClosedError(
            "This attempt is already closed; its result never changes."
        )
    return attempt


def close_run_attempts(
    session: Session, run_id: str, result: AttemptResult, *, ended_at: datetime
) -> int:
    return _close_open_rows(session, AgentCallAttempt.run_id == run_id, result, ended_at)


def close_lost_attempts(session: Session, run_id: str, *, found_at: datetime) -> int:
    return close_run_attempts(
        session, run_id, AttemptResult(failure_code=WORKER_LOST), ended_at=found_at
    )


def attempts_of_execution(
    session: Session,
    execution_id: str,
    *,
    tenant_id: str | None = None,
    unowned: bool = False,
) -> list[AgentCallAttempt]:
    session.flush()
    statement = _tenant_scope(
        select(AgentCallAttempt).where(AgentCallAttempt.execution_id == execution_id),
        AgentCallAttempt,
        tenant_id,
        unowned,
    ).order_by(
        AgentCallAttempt.agent_version_id,
        AgentCallAttempt.case_id,
        AgentCallAttempt.attempt_number,
    )
    return list(session.scalars(statement))


def attempts_of_question(
    session: Session, execution_id: str, agent_version_id: str, case_id: str
) -> list[AgentCallAttempt]:
    session.flush()
    return list(
        session.scalars(
            select(AgentCallAttempt)
            .where(
                AgentCallAttempt.execution_id == execution_id,
                AgentCallAttempt.agent_version_id == agent_version_id,
                AgentCallAttempt.case_id == case_id,
            )
            .order_by(AgentCallAttempt.attempt_number)
        )
    )


def newest_attempt_of_run(session: Session, run_id: str) -> AgentCallAttempt | None:
    session.flush()
    return session.scalar(
        select(AgentCallAttempt)
        .where(AgentCallAttempt.run_id == run_id)
        .order_by(AgentCallAttempt.attempt_number.desc())
        .limit(1)
    )


def newest_attempt_of_execution(
    session: Session, execution_id: str
) -> AgentCallAttempt | None:
    session.flush()
    return session.scalar(
        select(AgentCallAttempt)
        .where(AgentCallAttempt.execution_id == execution_id)
        .order_by(
            AgentCallAttempt.started_at.desc(), AgentCallAttempt.attempt_number.desc()
        )
        .limit(1)
    )


__all__ = [
    "AttemptAlreadyClosedError",
    "AttemptCause",
    "AttemptNumberError",
    "AttemptResult",
    "DETAIL_FIELDS",
    "DetailCode",
    "FAILURE_CODES",
    "ReachedAgent",
    "WORKER_LOST",
    "attempts_of_execution",
    "attempts_of_question",
    "close_attempt",
    "close_lost_attempts",
    "close_run_attempts",
    "newest_attempt_of_execution",
    "newest_attempt_of_run",
    "open_attempt",
    "open_first_attempt_of_run",
]
