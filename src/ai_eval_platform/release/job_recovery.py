"""Recover the job of a lost worker, and decide whether a failed job may continue.

The worker and ``reconcile`` both use ``try_to_recover_lost_job``. It runs in a
savepoint of its caller's transaction: the lost runs are closed, the attempt is
counted once and the job is handed over or ended, or nothing happens at all.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select, update

from ai_eval_platform.evaluation.question_repeats import (
    FailedQuestion,
    StoredDecision,
    decide_failed_question,
    decide_lost_run,
)
from ai_eval_platform.evaluation.repeat_policy import RepeatReason
from ai_eval_platform.evaluation.run_lifecycle import (
    EXECUTION_METADATA_KEY,
    RUN_STATUS_COMPLETED,
    close_lost_runs,
)
from ai_eval_platform.observability.logging import log_event
from ai_eval_platform.storage.agent_call_attempts import (
    WORKER_LOST,
    newest_attempt_of_execution,
)
from ai_eval_platform.storage.models import (
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    Run,
)
from ai_eval_platform.storage.repositories import (
    JOB_STATUS_FAILED,
    JOB_STATUS_RUNNING,
    PersistedPlanExecutionRepository,
)

from .failed_attempt import NotRepeated

logger = logging.getLogger(__name__)

LOST_WORKER_ERROR = "WorkerLost"


@dataclass(frozen=True)
class Recovery:
    """``lease_token`` is set only when the job was handed to the caller.

    ``error_type`` is set only when the recovery failed and changed nothing.
    """

    execution_id: str
    lease_token: int | None = None
    not_repeated: NotRepeated | None = None
    closed_runs: tuple[str, ...] = ()
    error_type: str | None = None

    @property
    def handed_over(self) -> bool:
        return self.lease_token is not None

    @property
    def ended(self) -> bool:
        return self.not_repeated is not None


def try_to_recover_lost_job(session: Any, *, execution_id: str, **claim: Any) -> Recovery:
    """Recover one job in its own savepoint, so its error stays its own.

    The error text can hold stored values, so only the type is logged.
    """
    try:
        with session.begin_nested():
            return recover_lost_job(session, execution_id=execution_id, **claim)
    except Exception as error:
        error_type = type(error).__name__
        log_event(
            logger,
            logging.ERROR,
            "the job of a lost worker could not be recovered",
            execution_id=execution_id,
            error_type=error_type,
        )
        return Recovery(execution_id, error_type=error_type)


def recover_lost_job(
    session: Any,
    *,
    execution_id: str,
    observed_token: int,
    owner: str,
    now: datetime,
    lease_expires_at: datetime,
) -> Recovery:
    """Count a lost worker once. A job that changed meanwhile is left alone."""
    row = PersistedPlanExecutionRepository(session).get_for_update(execution_id)

    if row is None or not _take_and_count(
        session, execution_id, observed_token, owner, now, lease_expires_at
    ):
        return Recovery(execution_id)

    session.refresh(row)
    closed = close_lost_runs(session, [execution_id], now=now)
    refusal = _why_not_after_a_loss(session, row, closed)

    if refusal is None:
        return Recovery(execution_id, int(row.lease_token), closed_runs=closed)

    _end_job(session, row, refusal, now)
    return Recovery(execution_id, not_repeated=refusal, closed_runs=closed)


def why_not_continued(session: Any, row: Any) -> NotRepeated | None:
    """Why a failed job may not be continued, or ``None`` when it may."""
    question = _last_failed_question(session, row)
    found = None if question is None else decide_failed_question(session, question)
    return _refusal(row, found, None)


def _take_and_count(
    session: Any,
    execution_id: str,
    observed_token: int,
    owner: str,
    now: datetime,
    lease_expires_at: datetime,
) -> bool:
    job = PersistedPlanExecution
    taken = session.execute(
        update(job)
        .where(
            job.execution_id == execution_id,
            job.status == JOB_STATUS_RUNNING,
            job.lease_token == observed_token,
            or_(job.lease_expires_at.is_(None), job.lease_expires_at <= now),
        )
        .values(
            lease_owner=owner,
            lease_token=observed_token + 1,
            lease_expires_at=lease_expires_at,
            attempt_count=job.attempt_count + 1,
        )
        .execution_options(synchronize_session=False)
    )
    return taken.rowcount == 1


def _why_not_after_a_loss(
    session: Any, row: Any, closed_runs: tuple[str, ...]
) -> NotRepeated | None:
    found = None

    for run_id in closed_runs:
        found = decide_lost_run(session, run_id)

        if not found.decision.repeat:
            break

    return _refusal(row, found, WORKER_LOST)


def _refusal(
    row: Any, found: StoredDecision | None, cause: str | None
) -> NotRepeated | None:
    first_failure = cause if found is None else found.first_failure or cause

    if found is not None and not found.decision.repeat:
        return NotRepeated(
            found.decision.reason.value, found.decision.message, first_failure
        )
    if int(row.attempt_count or 0) >= int(row.max_attempts or 1):
        return NotRepeated(
            RepeatReason.LIMIT_REACHED.value, first_failure=first_failure
        )
    return None


def _end_job(session: Any, row: Any, refusal: NotRepeated, now: datetime) -> None:
    row.status = JOB_STATUS_FAILED
    row.completed_at = now
    row.available_at = None
    row.lease_owner = None
    row.lease_expires_at = None
    row.error_type = LOST_WORKER_ERROR
    row.error_message = (
        f"The worker of execution '{row.execution_id}' was lost." + refusal.shown()
    )
    plan = session.get(PersistedEvaluationPlan, row.plan_id)

    if plan is not None:
        plan.status = JOB_STATUS_FAILED

    session.flush()


def _last_failed_question(session: Any, row: Any) -> FailedQuestion | None:
    """The run asked last by this job, unless it was answered.

    A job asks one case after the other and stops at the first failure, so only
    its newest run can be the failed one. A run from before attempts were stored
    is found by its metadata.
    """
    attempt = newest_attempt_of_execution(session, row.execution_id)
    run = (
        _newest_run(session, row)
        if attempt is None
        else session.get(Run, attempt.run_id)
    )

    if run is None or run.status == RUN_STATUS_COMPLETED:
        return None
    return FailedQuestion(str(run.run_id))


def _newest_run(session: Any, row: Any) -> Run | None:
    plan = session.get(PersistedEvaluationPlan, row.plan_id)
    return session.scalar(
        select(Run)
        .where(
            Run.agent_id == (None if plan is None else plan.agent_id),
            Run.metadata_json[EXECUTION_METADATA_KEY].as_string()
            == str(row.execution_id),
        )
        .order_by(Run.started_at.desc(), Run.run_id.desc())
        .limit(1)
    )


def lease_is_lapsed(expires_at: datetime | None, now: datetime) -> bool:
    """A missing expiry is a job from before leases, which nobody holds."""
    if expires_at is None:
        return True
    return _as_utc(expires_at) <= _as_utc(now)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


__all__ = [
    "LOST_WORKER_ERROR",
    "Recovery",
    "lease_is_lapsed",
    "recover_lost_job",
    "try_to_recover_lost_job",
    "why_not_continued",
]
