from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum, StrEnum
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode, DetailCode
from ai_eval_platform.evaluation.investigation import (
    MAX_REQUESTS,
    NOT_INVESTIGATED_REASONS,
    ORDER,
    ControlKind,
    Experiment,
    ExperimentResult,
    FailingVersion,
    InvestigationReason,
    Knowledge,
    RequestOutcome,
    SeenFailure,
    Verdict,
    decide_verdict,
    is_usable_failure,
    worth_investigating,
)
from ai_eval_platform.evaluation.run_lifecycle import (
    EXECUTION_METADATA_KEY,
    RUN_STATUS_FAILED,
)
from ai_eval_platform.schemas.events.lifecycle_events import (
    FAILED_STOP_REASONS,
    ClaimedStopCode,
    StopReason,
)

from .models import (
    CaseInvestigation,
    EvaluationCase,
    InvestigationRequest,
    PersistedPlanExecution,
    Run,
    new_id,
)
from .repositories import (
    EntityNotFoundError,
    RepositoryError,
    _dialect_insert,
    _tenant_scope,
)

MAX_REQUESTS_PER_CASE = sum(MAX_REQUESTS.values())
MAX_REQUESTS_PER_JOB = 30


class InvestigationState(StrEnum):
    WAITING = "WAITING"
    RUNNING = "RUNNING"
    FINISHED = "FINISHED"
    NOT_INVESTIGATED = "NOT_INVESTIGATED"


ENDED_STATES = frozenset(
    {InvestigationState.FINISHED.value, InvestigationState.NOT_INVESTIGATED.value}
)


class InvestigationClosedError(RepositoryError):
    pass


class InvestigationLeaseLostError(RepositoryError):
    pass


class InvestigationRequestError(RepositoryError):
    pass


class InvestigationLimitError(RepositoryError):
    def __init__(self, reason: InvestigationReason) -> None:
        super().__init__(f"No further request is allowed: {reason.value}.")
        self.reason = reason


@dataclass(frozen=True)
class ControlCase:
    kind: ControlKind
    case_id: str | None
    cases_asked: int
    cases_answered: int


@dataclass(frozen=True)
class InvestigationLease:
    investigation_id: str
    owner: str
    token: int


def _in_utc(moment: datetime) -> datetime:
    if moment.utcoffset() is None:
        raise ValueError("the time of an investigation needs a time zone")
    return moment.astimezone(timezone.utc)


def _stored_time(moment: datetime) -> datetime:
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def _known(value: Any, kind: type[Enum], label: str) -> str:
    if not isinstance(value, kind):
        raise ValueError(f"the {label} is not one of the platform's own names")
    return str(value.value)


def _optional(value: Any, kind: type[Enum], label: str) -> str | None:
    return None if value is None else _known(value, kind, label)


def _codes(failure: SeenFailure) -> dict[str, Any]:
    if not isinstance(failure, SeenFailure) or not isinstance(failure.steps_agree, bool):
        raise ValueError("a failure is stored as codes only")

    codes = {
        "failure_code": _optional(failure.failure_code, AgentFailureCode, "failure code"),
        "stop_reason": _optional(failure.stop_reason, StopReason, "stop reason"),
        "claimed_stop_code": _optional(
            failure.claimed_stop_code, ClaimedStopCode, "claimed stop code"
        ),
        "detail_code": _optional(failure.detail_code, DetailCode, "detail code"),
        "steps_agree": failure.steps_agree,
    }

    if failure.stop_reason is not None and failure.stop_reason not in FAILED_STOP_REASONS:
        raise ValueError("this stop reason does not belong to a failure")
    return codes


def _failure_of(row: CaseInvestigation | InvestigationRequest) -> SeenFailure:
    def read(value: str | None, kind: type[Enum]) -> Any:
        return None if value is None else kind(value)

    return SeenFailure(
        failure_code=read(row.failure_code, AgentFailureCode),
        stop_reason=read(row.stop_reason, StopReason),
        claimed_stop_code=read(row.claimed_stop_code, ClaimedStopCode),
        detail_code=read(row.detail_code, DetailCode),
        steps_agree=row.steps_agree,
    )


def _failed_run(session: Session, run_id: str, execution_id: str) -> Run:
    run = session.get(Run, run_id)

    if run is None:
        raise EntityNotFoundError("The run of this investigation is not stored.")
    if run.status != RUN_STATUS_FAILED or run.agent_version_id is None:
        raise ValueError("only a failed run with an agent version is investigated")
    if (run.metadata_json or {}).get(EXECUTION_METADATA_KEY) not in (None, execution_id):
        raise ValueError("the run belongs to another job")
    return run


def _first_state(original: SeenFailure, created_at: datetime) -> dict[str, Any]:
    worth = worth_investigating(original)

    if worth.investigate:
        return {"state": InvestigationState.WAITING.value}
    return {
        "state": InvestigationState.NOT_INVESTIGATED.value,
        "not_investigated_reason": worth.reason.value,
        "ended_at": created_at,
    }


def create_investigation(
    session: Session,
    *,
    run_id: str,
    execution_id: str,
    case_id: str,
    failing_version: FailingVersion,
    other_version_id: str | None,
    control: ControlCase,
    original: SeenFailure,
    created_at: datetime,
) -> CaseInvestigation:
    created = _in_utc(created_at)
    values = {
        "failing_version": _known(failing_version, FailingVersion, "failing version"),
        "control_kind": _known(control.kind, ControlKind, "kind of control case"),
        **_codes(original),
        **_first_state(original, created),
    }
    session.flush()
    run = _failed_run(session, run_id, execution_id)
    case = session.get(EvaluationCase, case_id)

    if case is None:
        raise EntityNotFoundError("The case of this investigation is not stored.")

    session.execute(
        _dialect_insert(session)(CaseInvestigation)
        .values(
            investigation_id=new_id(),
            tenant_id=run.tenant_id,
            execution_id=execution_id,
            run_id=run_id,
            case_id=case_id,
            dataset_version_id=case.dataset_version_id,
            failing_version_id=run.agent_version_id,
            other_version_id=other_version_id,
            control_case_id=control.case_id,
            cases_asked=control.cases_asked,
            cases_answered=control.cases_answered,
            created_at=created,
            lease_token=0,
            **values,
        )
        .on_conflict_do_nothing(index_elements=["run_id"])
    )
    return session.scalars(
        select(CaseInvestigation).where(CaseInvestigation.run_id == run_id)
    ).one()


def _claimable(now: datetime) -> Any:
    lapsed = and_(
        CaseInvestigation.state == InvestigationState.RUNNING.value,
        CaseInvestigation.lease_expires_at <= now,
    )
    return (
        select(CaseInvestigation)
        .where(or_(CaseInvestigation.state == InvestigationState.WAITING.value, lapsed))
        .order_by(CaseInvestigation.created_at, CaseInvestigation.investigation_id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )


def _lease_end(start: datetime, lease_seconds: float) -> datetime:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    return start + timedelta(seconds=lease_seconds)


def claim_investigation(
    session: Session, *, owner: str, lease_seconds: float, now: datetime
) -> InvestigationLease | None:
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError("a claim needs an owner")

    claimed_at = _in_utc(now)
    expires_at = _lease_end(claimed_at, lease_seconds)
    session.flush()
    row = session.scalars(_claimable(claimed_at)).one_or_none()

    if row is None:
        return None

    _close_lost_request(session, row.investigation_id, claimed_at)
    row.state = InvestigationState.RUNNING.value
    row.lease_owner = owner.strip()
    row.lease_expires_at = expires_at
    row.lease_token += 1
    row.started_at = row.started_at or claimed_at
    session.flush()
    return InvestigationLease(row.investigation_id, row.lease_owner, row.lease_token)


def _open_request_of(
    session: Session, investigation_id: str
) -> InvestigationRequest | None:
    return session.scalars(
        select(InvestigationRequest)
        .where(
            InvestigationRequest.investigation_id == investigation_id,
            InvestigationRequest.ended_at.is_(None),
        )
        .execution_options(populate_existing=True)
    ).one_or_none()


def _close_lost_request(
    session: Session, investigation_id: str, found_at: datetime
) -> None:
    request = _open_request_of(session, investigation_id)

    if request is not None:
        _store_result(request, RequestOutcome.NO_RESULT, None, found_at)
        session.flush()


def _store_result(
    request: InvestigationRequest,
    outcome: RequestOutcome,
    failure: SeenFailure | None,
    ended_at: datetime,
) -> None:
    if failure is not None:
        for name, value in _codes(failure).items():
            setattr(request, name, value)
    request.outcome = outcome.value
    request.ended_at = max(_stored_time(request.started_at), ended_at)


def _job_lock(execution_id: str) -> Any:
    return (
        select(PersistedPlanExecution.execution_id)
        .where(PersistedPlanExecution.execution_id == execution_id)
        .with_for_update(key_share=True)
    )


def _investigation(session: Session, investigation_id: str) -> CaseInvestigation:
    row = session.get(CaseInvestigation, investigation_id)

    if row is None:
        raise EntityNotFoundError("This investigation is not stored.")
    return row


def _held(session: Session, lease: InvestigationLease) -> CaseInvestigation:
    row = session.scalars(
        select(CaseInvestigation)
        .where(CaseInvestigation.investigation_id == lease.investigation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()

    if row is None:
        raise EntityNotFoundError("This investigation is not stored.")
    if row.state in ENDED_STATES:
        raise InvestigationClosedError(
            "This investigation has ended; it never changes again."
        )
    if (row.lease_owner, row.lease_token) != (lease.owner, lease.token):
        raise InvestigationLeaseLostError("Another worker holds this investigation.")
    return row


def renew_lease(
    session: Session,
    lease: InvestigationLease,
    *,
    lease_seconds: float,
    now: datetime,
) -> datetime:
    renewed_until = _lease_end(_in_utc(now), lease_seconds)
    session.flush()
    row = _held(session, lease)
    row.lease_expires_at = max(_stored_time(row.lease_expires_at), renewed_until)
    session.flush()
    return row.lease_expires_at


def _count_sent(session: Session, *chosen: Any) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(InvestigationRequest)
            .join(
                CaseInvestigation,
                CaseInvestigation.investigation_id
                == InvestigationRequest.investigation_id,
            )
            .where(*chosen)
        )
        or 0
    )


def _left(session: Session, row: CaseInvestigation) -> tuple[int, int]:
    job = CaseInvestigation.execution_id == row.execution_id
    case = CaseInvestigation.case_id == row.case_id
    return (
        MAX_REQUESTS_PER_CASE - _count_sent(session, job, case),
        MAX_REQUESTS_PER_JOB - _count_sent(session, job),
    )


def _check_limits(session: Session, row: CaseInvestigation) -> None:
    of_case, of_job = _left(session, row)

    if of_job <= 0:
        raise InvestigationLimitError(InvestigationReason.JOB_LIMIT_REACHED)
    if of_case <= 0:
        raise InvestigationLimitError(InvestigationReason.CASE_LIMIT_REACHED)


def requests_left(session: Session, investigation_id: str) -> int:
    session.flush()
    return max(0, min(_left(session, _investigation(session, investigation_id))))


def _case_and_version(
    row: CaseInvestigation, experiment: Experiment
) -> tuple[str, str]:
    places = {
        Experiment.CONTROL_CASE: (row.control_case_id, row.failing_version_id),
        Experiment.SAME_CASE: (row.case_id, row.failing_version_id),
        Experiment.OTHER_VERSION: (row.case_id, row.other_version_id),
    }
    case_id, version_id = places[experiment]

    if case_id is None or version_id is None:
        raise InvestigationRequestError(
            "This investigation has no case or version for the experiment."
        )
    return case_id, version_id


def _next_number(session: Session, row: CaseInvestigation, experiment: Experiment) -> int:
    if _open_request_of(session, row.investigation_id) is not None:
        raise InvestigationRequestError("The request before this one is still open.")

    number = 1 + _count_sent(
        session,
        InvestigationRequest.investigation_id == row.investigation_id,
        InvestigationRequest.experiment == experiment.value,
    )

    if number > MAX_REQUESTS[experiment]:
        raise InvestigationRequestError("This experiment has sent all its requests.")
    return number


def open_request(
    session: Session,
    lease: InvestigationLease,
    experiment: Experiment,
    *,
    started_at: datetime,
) -> InvestigationRequest:
    name = _known(experiment, Experiment, "experiment")
    started = _in_utc(started_at)
    session.flush()
    session.execute(
        _job_lock(_investigation(session, lease.investigation_id).execution_id)
    ).all()
    row = _held(session, lease)

    if _stored_time(row.lease_expires_at) <= started:
        raise InvestigationLeaseLostError("The lease of this investigation has lapsed.")

    _check_limits(session, row)
    case_id, version_id = _case_and_version(row, experiment)
    request = InvestigationRequest(
        request_id=new_id(),
        tenant_id=row.tenant_id,
        investigation_id=row.investigation_id,
        experiment=name,
        request_number=_next_number(session, row, experiment),
        case_id=case_id,
        agent_version_id=version_id,
        started_at=started,
    )
    session.add(request)
    session.flush()
    return request


def _check_result(outcome: RequestOutcome, failure: SeenFailure | None) -> None:
    _known(outcome, RequestOutcome, "outcome")

    if outcome is RequestOutcome.FAILED:
        if failure is None or not is_usable_failure(failure):
            raise ValueError("a failed request needs codes that fit together")
    elif failure is not None:
        raise ValueError("only a failed request has failure codes")


def close_request(
    session: Session,
    lease: InvestigationLease,
    request_id: str,
    outcome: RequestOutcome,
    *,
    ended_at: datetime,
    failure: SeenFailure | None = None,
) -> InvestigationRequest:
    _check_result(outcome, failure)
    ended = _in_utc(ended_at)
    session.flush()
    row = _held(session, lease)
    request = session.scalars(
        select(InvestigationRequest)
        .where(
            InvestigationRequest.request_id == request_id,
            InvestigationRequest.investigation_id == row.investigation_id,
        )
        .execution_options(populate_existing=True)
    ).one_or_none()

    if request is None:
        raise EntityNotFoundError("This request is not stored for the investigation.")
    if request.ended_at is not None:
        raise InvestigationClosedError(
            "This request is already closed; its result never changes."
        )

    _store_result(request, outcome, failure, ended)
    session.flush()
    return request


def _requests(session: Session, investigation_id: str) -> list[InvestigationRequest]:
    rows = session.scalars(
        select(InvestigationRequest)
        .where(InvestigationRequest.investigation_id == investigation_id)
        .execution_options(populate_existing=True)
    )
    return sorted(
        rows, key=lambda row: (ORDER.index(Experiment(row.experiment)), row.request_number)
    )


def _result_of(request: InvestigationRequest) -> ExperimentResult:
    outcome = RequestOutcome(request.outcome or RequestOutcome.NO_RESULT.value)
    return ExperimentResult(
        Experiment(request.experiment),
        outcome,
        _failure_of(request) if outcome is RequestOutcome.FAILED else None,
    )


def read_knowledge(session: Session, investigation_id: str) -> Knowledge:
    session.flush()
    row = _investigation(session, investigation_id)
    return Knowledge(
        original=_failure_of(row),
        failing_version=FailingVersion(row.failing_version),
        control_kind=ControlKind(row.control_kind),
        results=tuple(map(_result_of, _requests(session, investigation_id))),
    )


def _held_without_open_request(
    session: Session, lease: InvestigationLease
) -> CaseInvestigation:
    session.flush()
    row = _held(session, lease)

    if _open_request_of(session, row.investigation_id) is not None:
        raise InvestigationRequestError("A request of this investigation is still open.")
    return row


def _end(
    session: Session,
    row: CaseInvestigation,
    state: InvestigationState,
    ended_at: datetime,
) -> None:
    row.state = state.value
    row.lease_owner = None
    row.lease_expires_at = None
    row.ended_at = max(_stored_time(row.started_at), ended_at)
    session.flush()


def finish_with_verdict(
    session: Session, lease: InvestigationLease, *, ended_at: datetime
) -> Verdict:
    ended = _in_utc(ended_at)
    row = _held_without_open_request(session, lease)
    verdict = decide_verdict(read_knowledge(session, row.investigation_id))
    row.verdict_code = verdict.code.value
    row.origin = verdict.origin.value
    _end(session, row, InvestigationState.FINISHED, ended)
    return verdict


def finish_not_investigated(
    session: Session,
    lease: InvestigationLease,
    reason: InvestigationReason,
    *,
    ended_at: datetime,
) -> None:
    known = _known(reason, InvestigationReason, "reason")

    if reason not in NOT_INVESTIGATED_REASONS:
        raise ValueError("this reason does not speak against an investigation")

    ended = _in_utc(ended_at)
    row = _held_without_open_request(session, lease)
    row.not_investigated_reason = known
    _end(session, row, InvestigationState.NOT_INVESTIGATED, ended)


def investigations_of_execution(
    session: Session, execution_id: str, *, tenant_id: str | None
) -> list[CaseInvestigation]:
    session.flush()
    statement = _tenant_scope(
        select(CaseInvestigation).where(CaseInvestigation.execution_id == execution_id),
        CaseInvestigation,
        tenant_id,
        tenant_id is None,
    ).order_by(CaseInvestigation.created_at, CaseInvestigation.investigation_id)
    return list(session.scalars(statement))


__all__ = [
    "MAX_REQUESTS_PER_CASE",
    "MAX_REQUESTS_PER_JOB",
    "ControlCase",
    "InvestigationClosedError",
    "InvestigationLease",
    "InvestigationLeaseLostError",
    "InvestigationLimitError",
    "InvestigationRequestError",
    "InvestigationState",
    "claim_investigation",
    "close_request",
    "create_investigation",
    "finish_not_investigated",
    "finish_with_verdict",
    "investigations_of_execution",
    "open_request",
    "read_knowledge",
    "renew_lease",
    "requests_left",
]
