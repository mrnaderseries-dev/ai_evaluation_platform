from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select

from ai_eval_platform.observability.logging import log_event
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.agent_call_attempts import (
    WORKER_LOST,
    AttemptCause,
    AttemptResult,
    attempts_of_question,
    close_run_attempts,
    open_attempt,
    open_first_attempt_of_run,
)
from ai_eval_platform.storage.coverage_gaps import record_failed_call
from ai_eval_platform.storage.models import AgentCallAttempt, PersistedPlanExecution, Run

from .agent_failure import (
    AgentFailureCode,
    AnswerDetail,
    FailedRequest,
    ReachedAgent,
    answer_detail_of,
    classify_agent_failure,
)
from .agent_stop import claimed_stop_code_of
from .errors import EvaluationExecutionError
from .held_lease import held_lease_of, refuse_without_lease
from .question_repeats import (
    FailedQuestion,
    HarmlessOnce,
    decide_question,
    decide_request,
    mark_failed_question,
)
from .repeat_cause import repeat_cause_of
from .repeat_policy import RepeatDecision
from .run_lifecycle import RUN_STATUS_RUNNING, aware, locked_run, run_closed_elsewhere

logger = logging.getLogger(__name__)

_CODES_AFTER_AN_ANSWER = {
    StopReason.INVALID_OUTPUT: AgentFailureCode.INVALID_RESPONSE.value,
    StopReason.WORKER_LOST: WORKER_LOST,
}


def _failed_result(
    failed: FailedRequest, detail: AnswerDetail | None = None
) -> AttemptResult:
    return AttemptResult(
        failure_code=failed.code,
        http_status=failed.http_status,
        reached_agent=failed.reached_agent,
        detail_code=None if detail is None else detail.code,
        detail_field=None if detail is None else detail.field,
    )


def _failed_request_of(error: BaseException) -> FailedRequest:
    failed = getattr(error, "failed_request", None)

    if isinstance(failed, FailedRequest):
        return failed
    return FailedRequest(classify_agent_failure(error), None, ReachedAgent.MAYBE)


def _hold_execution(session: Any, execution_id: str) -> None:
    session.execute(
        select(PersistedPlanExecution.execution_id)
        .where(PersistedPlanExecution.execution_id == execution_id)
        .with_for_update(read=True, key_share=True)
    ).all()


class RunAttempts:
    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        clock: Callable[[], datetime],
        execution_id: str,
        case_id: str,
        run_id: str,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._execution_id = execution_id
        self._case_id = case_id
        self._run_id = run_id
        self._failed: FailedRequest | None = None
        self._failed_at: datetime | None = None
        self._had_failure = False
        self._answered_at: datetime | None = None
        self._answer_status: int | None = None
        self._harmless = HarmlessOnce()

    @property
    def question(self) -> FailedQuestion:
        return FailedQuestion(self._run_id, self._harmless.known)

    def open_first(self, session: Any, *, started_at: datetime) -> None:
        if held_lease_of(self._execution_id) is not None:
            self._refuse_unsafe_repeat(session)

        open_first_attempt_of_run(
            session,
            run_id=self._run_id,
            execution_id=self._execution_id,
            case_id=self._case_id,
            repeat_cause=repeat_cause_of(self._execution_id),
            started_at=aware(started_at),
        )
        refuse_without_lease(session, self._execution_id)

    def request_failed(self, failed: FailedRequest) -> bool:
        """Remember the failure. False when no profile could allow a repeat."""
        self._failed = failed
        self._had_failure = True
        self._failed_at = self._clock()
        return decide_request(failed, harmless=True, requests_sent=1).repeat

    def may_repeat(self) -> bool:
        try:
            with self._session_factory() as session:
                decision = self._store_repeat(session)
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "repeat of an agent call could not be stored",
                run_id=self._run_id,
                error_type=type(exc).__name__,
                component="evaluation",
            )
            return False

        if decision is None:
            raise run_closed_elsewhere(self._run_id)
        if not decision.repeat:
            return False

        self._failed = None
        return True

    def answered(self, *, at: datetime, http_status: int | None) -> None:
        self._answered_at = at
        self._answer_status = http_status

    def close_completed(self, session: Any) -> None:
        self._close(session, self._answered_result(), self._answered_at)

    def close_failed(
        self,
        session: Any,
        error: BaseException,
        stop_reason: StopReason,
        *,
        ended_at: datetime,
    ) -> None:
        if self._failed is not None:
            self._close(
                session,
                _failed_result(self._failed, answer_detail_of(error)),
                self._failed_at,
            )
        else:
            self._close(
                session, self._result_of(error, stop_reason), self._answered_at or ended_at
            )

    def report_failure(self, session: Any, run: Run) -> None:
        if self._had_failure:
            record_failed_call(session, run)

    def _requests(self, session: Any) -> list[AgentCallAttempt]:
        run = session.get(Run, self._run_id)
        return attempts_of_question(
            session, self._execution_id, str(run.agent_version_id), self._case_id
        )

    def _refuse_unsafe_repeat(self, session: Any) -> None:
        requests = self._requests(session)

        if not requests:
            return

        last = requests[-1]
        found = decide_question(session, last, requests)
        self._harmless.known = found.harmless

        if not found.decision.repeat:
            error = EvaluationExecutionError(
                f"Case '{self._case_id}' is not asked again."
            )
            mark_failed_question(error, FailedQuestion(last.run_id, found.harmless))
            raise error

    def _decide(self, session: Any, run: Run, failed: FailedRequest) -> RepeatDecision:
        sent = len(self._requests(session))
        return self._harmless.decide(
            session,
            str(run.agent_version_id),
            lambda harmless: decide_request(
                failed, harmless=harmless, requests_sent=sent
            ),
        )

    def _store_repeat(self, session: Any) -> RepeatDecision | None:
        _hold_execution(session, self._execution_id)
        run = locked_run(session, self._run_id)

        if run is None or run.status != RUN_STATUS_RUNNING:
            return None

        decision = self._decide(session, run, self._failed)

        if not decision.repeat:
            return decision

        self._close(session, _failed_result(self._failed), self._failed_at)
        open_attempt(
            session,
            run_id=self._run_id,
            execution_id=self._execution_id,
            case_id=self._case_id,
            cause=AttemptCause.HTTP,
            started_at=aware(self._clock()),
        )
        return decision

    def _result_of(self, error: BaseException, stop_reason: StopReason) -> AttemptResult:
        if stop_reason is StopReason.STEP_LIMIT or claimed_stop_code_of(error) is not None:
            return self._answered_result()
        if self._answered_at is not None:
            return self._answered_result(
                _CODES_AFTER_AN_ANSWER.get(stop_reason, AgentFailureCode.UNKNOWN.value),
                answer_detail_of(error),
            )
        return _failed_result(_failed_request_of(error), answer_detail_of(error))

    def _answered_result(
        self, failure_code: str | None = None, detail: AnswerDetail | None = None
    ) -> AttemptResult:
        return AttemptResult(
            failure_code=failure_code,
            http_status=self._answer_status,
            reached_agent=ReachedAgent.YES,
            detail_code=None if detail is None else detail.code,
            detail_field=None if detail is None else detail.field,
        )

    def _close(self, session: Any, result: AttemptResult, ended_at: datetime) -> None:
        self._had_failure = self._had_failure or result.failure_code is not None
        close_run_attempts(session, self._run_id, result, ended_at=aware(ended_at))


__all__ = ["RunAttempts"]
