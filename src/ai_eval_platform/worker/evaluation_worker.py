"""Claim persisted evaluation jobs and execute them, outside the API process.

Why this module exists
----------------------
Before it, the trigger route ran the evaluation in a FastAPI background task:
the 202 was durable only while that process lived, and no other process could
discover the work. The API now persists a ``pending`` ``plan_executions`` row
and returns; this worker is the only executor.

Claiming
--------
``PersistedPlanExecutionRepository.claim_jobs`` takes queued rows with
``FOR UPDATE SKIP LOCKED`` on PostgreSQL and records the worker identity and a
lease in the same transaction. A queued row keeps its ``pending`` /
``retry_pending`` status, so ``ReleaseEvaluationService.resume_execution`` ---
which refuses a *live* ``running`` attempt but accepts a queued one --- can
start it. A ``running`` row whose lease lapsed is reclaimed the same way.

Crash semantics
---------------
A crash before starting leaves a queued row with a lease that lapses; another
worker claims it then. A crash during execution leaves ``running`` with a
lapsed lease; the same claim path recovers it: it closes the lost runs, counts
the lost attempt once and hands the job over, or ends it as ``failed`` when the
limits or the repeat rule forbid another attempt. ``resume_execution`` then
reuses completed evaluation runs rather than evaluating them again. A worker whose
lease was taken over cannot record work or acknowledge anything, because every
transition is conditional on the owner.

Retries
-------
A failed attempt is counted and rescheduled with a delay while
``attempt_count < max_attempts``; at the bound the row is ``failed`` and stays
visible. The release service counts the attempt in the transaction that ends
it, so a worker that dies afterwards leaves no uncounted ``failed`` row; the
worker counts only a failure that the service did not record. Retry is
at-least-once: a crash after the broker-style side effects
but before the attempt is recorded can repeat work, which the release service
makes safe by reusing completed runs and refusing to resume an execution that
already produced an evidence bundle.

A failed question to the agent is repeated only when ``decide_repeat`` in
``evaluation/repeat_policy`` allows it for the stored request. A refusal with a
``RefusalCode`` ends the job at once. Any other failure, such as a lost database
connection, is repeated within the bound. The job row shows the code of the
reason behind the first error text.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from ai_eval_platform.evaluation.repeat_cause import repeating_because
from ai_eval_platform.observability.logging import correlation_scope, log_event
from ai_eval_platform.observability.metrics import (
    record_job_claimed,
    record_job_failure,
    record_job_outcome,
    record_job_retry,
    record_lease_expiration,
    record_lease_lost,
    record_lease_reclaim,
)
from ai_eval_platform.observability.tracing import span
from ai_eval_platform.release.domain import LiveLeaseRefusal
from ai_eval_platform.release.failed_attempt import FailedAttempt, counting_failed_attempt
from ai_eval_platform.release.job_recovery import (
    LOST_WORKER_ERROR,
    Recovery,
    try_to_recover_lost_job,
)
from ai_eval_platform.storage.agent_call_attempts import AttemptCause
from ai_eval_platform.storage.models import utc_now
from ai_eval_platform.storage.repositories import (
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_PENDING,
    JOB_STATUS_RETRY_PENDING,
    JOB_STATUS_RUNNING,
    PersistedPlanExecutionRepository,
)

logger = logging.getLogger(__name__)

DEFAULT_LEASE_SECONDS = 120.0
DEFAULT_RETRY_DELAY_SECONDS = 5.0
DEFAULT_BATCH_SIZE = 1
DEFAULT_IDLE_SECONDS = 1.0


@dataclass(frozen=True)
class WorkerReport:
    """What one ``run_once`` pass did."""

    claimed: tuple[str, ...]
    completed: int
    retried: int
    failed: int
    skipped: int

    @property
    def worked(self) -> bool:
        return bool(self.claimed)


class EvaluationWorker:
    """One worker identity, claiming and executing durable evaluation jobs."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        service: Any,
        owner: str | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        lease_renew_seconds: float | None = None,
        retry_delay_seconds: float = DEFAULT_RETRY_DELAY_SECONDS,
        idle_seconds: float = DEFAULT_IDLE_SECONDS,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")

        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")

        if lease_renew_seconds is None:
            lease_renew_seconds = lease_seconds / 3.0

        if lease_renew_seconds <= 0:
            raise ValueError("lease_renew_seconds must be positive")

        if lease_renew_seconds >= lease_seconds:
            raise ValueError(
                "lease_renew_seconds must be less than lease_seconds"
            )

        if retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds must not be negative")

        if idle_seconds <= 0:
            raise ValueError("idle_seconds must be positive")

        try:
            renew_lease = service.renew_lease
        except AttributeError as exc:
            raise TypeError(
                "EvaluationWorker requires a service with a callable "
                "renew_lease(execution_id); lease renewal is mandatory."
            ) from exc

        if not callable(renew_lease):
            raise TypeError(
                "EvaluationWorker requires a service with a callable "
                "renew_lease(execution_id); lease renewal is mandatory."
            )

        self._session_factory = session_factory
        self._service = service
        self._renew_lease = renew_lease
        resolved_owner = str(owner or "").strip()
        if not resolved_owner:
            service_owner = getattr(service, "lease_owner", None)
            if isinstance(service_owner, str) and service_owner.strip():
                resolved_owner = service_owner.strip()
        self._owner = resolved_owner or (
            f"evaluation-worker:{uuid.uuid4().hex[:12]}"
        )
        self._batch_size = batch_size
        self._lease_seconds = lease_seconds
        self._lease_renew_seconds = lease_renew_seconds
        self._retry_delay_seconds = retry_delay_seconds
        self._idle_seconds = idle_seconds
        self._clock = clock
        self._stop = threading.Event()
        self._claim_tokens: dict[str, int] = {}
        self._claim_traceparents: dict[str, str | None] = {}
        self._claim_causes: dict[str, AttemptCause] = {}
        self._ended_by_claim = 0

    @property
    def owner(self) -> str:
        return self._owner

    @property
    def service(self) -> Any:
        return self._service

    @property
    def lease_seconds(self) -> float:
        return self._lease_seconds

    @property
    def lease_renew_seconds(self) -> float:
        return self._lease_renew_seconds

    def claim(self, limit: int | None = None) -> tuple[str, ...]:
        """Claim due jobs for this worker, oldest first.

        A job of a lost worker is recovered in the same transaction. One that
        may not be repeated is ended there and is not returned. One whose
        recovery fails stays unchanged, and the next job takes its place.
        """
        now = self._clock()
        recoveries: list[Recovery] = []

        with self._session_factory() as session:

            def recover_lost(execution_id: str, token: int) -> int | None:
                found = try_to_recover_lost_job(
                    session,
                    execution_id=execution_id,
                    observed_token=token,
                    owner=self._owner,
                    now=now,
                    lease_expires_at=now + timedelta(seconds=self._lease_seconds),
                )
                recoveries.append(found)
                return found.lease_token

            repository = PersistedPlanExecutionRepository(session)
            ids = repository.claim_jobs(
                owner=self._owner,
                lease_seconds=self._lease_seconds,
                limit=limit or self._batch_size,
                now=now,
                recover_lost=recover_lost,
            )
            tokens = dict(repository.last_claim_tokens)
            traceparents = dict(repository.last_claim_traceparents)
            reclaimed_ids = repository.last_claim_reclaimed_ids

        ended = [item for item in recoveries if item.ended]
        reclaimed = len(reclaimed_ids) + len(ended)
        closed = [run_id for item in recoveries for run_id in item.closed_runs]
        self._ended_by_claim = len(ended)

        self._claim_tokens.update(tokens)
        self._claim_causes.update(dict.fromkeys(ids, AttemptCause.JOB))
        self._claim_causes.update(dict.fromkeys(reclaimed_ids, AttemptCause.RECLAIM))
        self._claim_traceparents.update(traceparents)
        record_job_claimed(len(ids))

        if reclaimed:
            record_lease_reclaim("worker", reclaimed)
            record_lease_expiration("worker", reclaimed)
            log_event(
                logger,
                logging.INFO,
                "reclaimed evaluation jobs with a lapsed lease",
                pending=reclaimed,
                component="worker",
            )

        if closed:
            log_event(
                logger,
                logging.WARNING,
                "closed runs of a lost worker",
                pending=len(closed),
                component="worker",
            )

        for item in ended:
            self._report_ended(item)

        if ids:
            log_event(
                logger,
                logging.INFO,
                "claimed evaluation jobs",
                pending=len(ids),
                component="worker",
                owner=self._owner,
            )

        return tuple(ids)

    @staticmethod
    def _report_ended(recovery: Recovery) -> None:
        record_job_failure(LOST_WORKER_ERROR)
        log_event(
            logger,
            logging.ERROR,
            "evaluation job of a lost worker failed permanently",
            execution_id=recovery.execution_id,
            outcome=JOB_STATUS_FAILED,
            code=recovery.not_repeated.code,
            component="worker",
        )

    def run_once(self, limit: int | None = None) -> WorkerReport:
        """Claim one batch and attempt every claimed job once."""
        claimed = self.claim(limit=limit)
        completed = 0
        retried = 0
        failed = self._ended_by_claim
        skipped = 0

        for execution_id in claimed:
            outcome = self._attempt(execution_id)

            if outcome == JOB_STATUS_COMPLETED:
                completed += 1
            elif outcome == JOB_STATUS_RETRY_PENDING:
                retried += 1
            elif outcome == JOB_STATUS_FAILED:
                failed += 1
            else:
                skipped += 1

        return WorkerReport(
            claimed=claimed,
            completed=completed,
            retried=retried,
            failed=failed,
            skipped=skipped,
        )

    def run_forever(self, *, max_passes: int | None = None) -> int:
        """Poll until ``stop()`` (or ``max_passes`` passes), returning passes run.

        The job in flight is finished before the loop exits. A shutdown
        therefore never abandons a claimed job mid-flight, and a job that was
        never claimed stays ``pending`` in the database.
        """
        passes = 0

        while not self._stop.is_set():
            report = self.run_once()
            passes += 1

            if max_passes is not None and passes >= max_passes:
                break

            if not report.worked:
                self._stop.wait(self._idle_seconds)

        return passes

    def stop(self) -> None:
        self._stop.set()

    def release_claim(self, execution_id: str) -> bool:
        """Return a job this worker claimed but did not start to the queue."""
        self._claim_traceparents.pop(execution_id, None)
        self._claim_causes.pop(execution_id, None)
        expected = self._claim_tokens.get(execution_id)

        with self._session_factory() as session:
            repository = PersistedPlanExecutionRepository(session)
            row = repository.get_for_update(execution_id)

            if (
                row is None
                or row.lease_owner != self._owner
                or row.status not in (JOB_STATUS_PENDING, JOB_STATUS_RETRY_PENDING)
                or (
                    expected is not None
                    and int(row.lease_token or 0) != expected
                )
            ):
                return False

            row.lease_owner = None
            row.lease_expires_at = None

        self._claim_tokens.pop(execution_id, None)
        return True

    # -- one attempt ----------------------------------------------------

    def _attempt(self, execution_id: str) -> str:
        started = time.perf_counter()
        traceparent = self._claim_traceparents.pop(execution_id, None)
        headers = {"traceparent": traceparent} if traceparent else None

        with correlation_scope(f"job-{execution_id}"), span(
            "evaluation.job",
            attributes={"execution_id": execution_id, "component": "worker"},
            headers=headers,
        ):
            try:
                outcome = self._attempt_job(execution_id)
            finally:
                self._claim_tokens.pop(execution_id, None)
            record_job_outcome(outcome, time.perf_counter() - started)

            if outcome == JOB_STATUS_COMPLETED:
                log_event(
                    logger,
                    logging.INFO,
                    "evaluation job completed",
                    execution_id=execution_id,
                    outcome=outcome,
                    component="worker",
                )

        return outcome

    def _attempt_job(self, execution_id: str) -> str:
        heartbeat = _LeaseRenewal(
            self._renew_lease,
            execution_id,
            self._lease_renew_seconds,
        )
        failure: Exception | None = None
        attempt = FailedAttempt(
            execution_id,
            clock=self._clock,
            retry_delay=timedelta(seconds=self._retry_delay_seconds),
        )

        cause = self._claim_causes.pop(execution_id, AttemptCause.JOB)
        heartbeat.start()

        try:
            with counting_failed_attempt(attempt), repeating_because(execution_id, cause):
                self._service.execute(execution_id)
        except Exception as exc:  # one failed job must not end the worker
            failure = exc
        finally:
            heartbeat.stop()

        if failure is not None and attempt.committed:
            return self._report_failure(failure, attempt)

        if heartbeat.failed:
            record_lease_lost("worker")
            logger.warning(
                "Lease renewal failed for execution %s; %s will record no "
                "completion or failure.",
                execution_id,
                self._owner,
            )
            return "skipped"

        if failure is not None:
            if _is_live_lease_refusal(failure):
                record_lease_lost("worker")
                logger.info(
                    "Skipping execution %s: its live lease belongs to another "
                    "worker.",
                    execution_id,
                )
                return "skipped"

            return self._record_failure(execution_id, failure, attempt)

        self._record_completed(execution_id)
        return JOB_STATUS_COMPLETED

    def _record_completed(self, execution_id: str) -> None:
        """Clear this worker's queue claim after the service completed the job."""
        expected = self._claim_tokens.get(execution_id)

        with self._session_factory() as session:
            repository = PersistedPlanExecutionRepository(session)
            row = repository.get_for_update(execution_id)

            if row is None:
                return

            if (
                expected is not None
                and int(row.lease_token or 0) != expected
            ):
                return

            if row.status == JOB_STATUS_RUNNING and row.lease_owner in (
                None,
                self._owner,
            ):
                row.lease_owner = None
                row.lease_expires_at = None

    def _record_failure(
        self, execution_id: str, error: BaseException, attempt: FailedAttempt
    ) -> str:
        expected = self._claim_tokens.get(execution_id)

        with self._session_factory() as session:
            repository = PersistedPlanExecutionRepository(session)
            row = repository.get_for_update(execution_id)

            if row is None:
                return "skipped"

            if expected is not None and int(row.lease_token or 0) != expected:
                record_lease_lost("worker")
                logger.warning(
                    "Execution %s has fencing token %s; %s holds token %s and "
                    "cannot record its failure.",
                    execution_id,
                    row.lease_token,
                    self._owner,
                    expected,
                )
                return "skipped"

            if row.lease_owner not in (None, self._owner):
                record_lease_lost("worker")
                logger.warning(
                    "Execution %s is leased to %s; %s cannot record its "
                    "failure.",
                    execution_id,
                    row.lease_owner,
                    self._owner,
                )
                return "skipped"

            if row.status == JOB_STATUS_COMPLETED:
                return JOB_STATUS_COMPLETED

            attempt.count(session, row, error)

        return self._report_failure(error, attempt)

    def _report_failure(self, error: BaseException, attempt: FailedAttempt) -> str:
        if attempt.status == JOB_STATUS_RETRY_PENDING:
            record_job_retry()
            logger.warning(
                "Execution %s failed on attempt %s/%s; retrying in %.1fs: %s",
                attempt.execution_id,
                attempt.attempts,
                attempt.max_attempts,
                self._retry_delay_seconds,
                type(error).__name__,
            )
            return JOB_STATUS_RETRY_PENDING

        record_job_failure(type(error).__name__)
        code = None if attempt.not_repeated is None else attempt.not_repeated.code
        log_event(
            logger,
            logging.ERROR,
            "evaluation job failed permanently",
            execution_id=attempt.execution_id,
            outcome=JOB_STATUS_FAILED,
            code=code,
            error_type=type(error).__name__,
            component="worker",
        )
        logger.error(
            "Execution %s failed permanently after %s/%s attempts: %s (%s)",
            attempt.execution_id,
            attempt.attempts,
            attempt.max_attempts,
            type(error).__name__,
            code,
        )
        return JOB_STATUS_FAILED


def _is_live_lease_refusal(error: BaseException) -> bool:
    """Whether ``resume_execution`` refused because another lease is live."""
    return isinstance(error, LiveLeaseRefusal)


class _LeaseRenewal:
    """Renew one execution claim on a fixed interval while an attempt runs."""

    def __init__(
        self,
        renew: Callable[[str], datetime],
        execution_id: str,
        interval_seconds: float,
    ) -> None:
        self._renew = renew
        self._execution_id = execution_id
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._failed = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def failed(self) -> bool:
        return self._failed.is_set()

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run,
            name=f"lease-renewal-{self._execution_id}",
            daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._renew(self._execution_id)
            except Exception as exc:  # noqa: BLE001 - a heartbeat must not kill the worker
                self._failed.set()
                log_event(
                    logger,
                    logging.WARNING,
                    "lease renewal failed",
                    execution_id=self._execution_id,
                    error_type=type(exc).__name__,
                    component="worker",
                )
                return

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)


def _expired(expires_at: datetime, now: datetime) -> bool:
    reference = expires_at if expires_at.tzinfo is not None else expires_at.replace(
        tzinfo=now.tzinfo
    )
    return reference <= now


def _count_reclaimed(session: Any, execution_ids: tuple[str, ...], now: datetime) -> int:
    """Running rows whose lease had lapsed when this worker claimed them."""
    if not execution_ids:
        return 0

    try:
        from sqlalchemy import select

        from ai_eval_platform.storage.models import PersistedPlanExecution

        leases = session.scalars(
            select(PersistedPlanExecution.lease_expires_at).where(
                PersistedPlanExecution.execution_id.in_(execution_ids),
                PersistedPlanExecution.status == JOB_STATUS_RUNNING,
            )
        ).all()
    except Exception as exc:
        log_event(
            logger,
            logging.WARNING,
            "reclaimed lease count unavailable",
            error_type=type(exc).__name__,
            component="worker",
        )
        return 0

    return sum(
        1
        for expires_at in leases
        if expires_at is not None and _expired(expires_at, now)
    )


__all__ = [
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_IDLE_SECONDS",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_RETRY_DELAY_SECONDS",
    "EvaluationWorker",
    "WorkerReport",
]
