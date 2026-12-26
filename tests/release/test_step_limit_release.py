"""Keeping the steps of a STEP_LIMIT run changes nothing about the release."""

from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.models import (
    EvaluationResult,
    EvaluationRun,
    Event,
    PersistedEvidenceBundle,
    PersistedPlanExecution,
    Run,
)

from tests.release.conftest import CANDIDATE_VERSION
from tests.release.semantics4_support import NOW, evaluators, release, seed
from tests.release.test_refusal_release import REFUSED_QUESTION, SEMANTICS, ReportingInvoker


class LimitedInvoker(ReportingInvoker):
    def __init__(self, *, keep):
        super().__init__(calls=3)
        self.keep = keep

    def invoke(self, *, agent_version_id, question, **options):
        answer = super().invoke(agent_version_id=agent_version_id, question=question, **options)
        if question != REFUSED_QUESTION or agent_version_id != CANDIDATE_VERSION:
            return answer
        return dataclasses.replace(
            answer,
            stop_reason=StopReason.STEP_LIMIT,
            events=answer.events if self.keep else None,
        )


def _attempt(session_factory, rules, plan_builder, keep):
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=LimitedInvoker(keep=keep), evaluators=evaluators()),
        rules=rules(),
        clock=lambda: NOW,
    )
    with pytest.raises(Exception) as caught:
        release(service, plan_builder(), f"limit-{keep}")
    with session_factory() as session:
        execution = session.scalar(
            select(PersistedPlanExecution).order_by(PersistedPlanExecution.created_at.desc()).limit(1)
        )
        failed = select(Run.run_id).where(Run.status == "failed")
        outcome = (
            type(caught.value),
            str(caught.value).replace(execution.execution_id, "ID"),
            execution.status,
            (execution.error_message or "").replace(execution.execution_id, "ID"),
            session.scalar(select(func.count()).select_from(PersistedEvidenceBundle)),
            session.scalar(
                select(func.count()).select_from(EvaluationResult).where(EvaluationResult.run_id.in_(failed))
            ),
            sorted(session.scalars(select(EvaluationRun.status).distinct())),
        )
        steps = session.scalar(
            select(func.count()).select_from(Event).where(
                Event.run_id.in_(failed), Event.producer_id.like("agent:%")
            )
        )
    return outcome, steps


@pytest.mark.parametrize(
    ("rules", "plan_builder", "version"), SEMANTICS, ids=[item[2] for item in SEMANTICS]
)
def test_the_release_ends_the_same_with_and_without_kept_steps(
    session_factory, rules, plan_builder, version
):
    seed(session_factory)
    without, no_steps = _attempt(session_factory, rules, plan_builder, keep=False)
    kept, steps = _attempt(session_factory, rules, plan_builder, keep=True)

    assert no_steps == 0
    assert steps == 8
    assert kept == without
    assert kept[2] == "failed"
    assert kept[4:6] == (0, 0)
