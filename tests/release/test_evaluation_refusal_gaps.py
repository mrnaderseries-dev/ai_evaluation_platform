"""Refused evaluations are recorded with a stable code; the refusal itself is unchanged."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor, default_evaluators
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.plan_executor import AgentAnswer
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService, TriggerNotReady
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.release.service import ReleaseEvaluationService, ReleaseExecutionError
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    CoverageGapOccurrence,
    Event,
    PersistedPlanExecution,
    Run,
)

from tests.release.conftest import AGENT_ID, CANDIDATE_VERSION, build_plan
from tests.release.semantics4_support import evaluators as all_evaluators
from tests.release.test_case_outcome_metric_admission import _with_claim_support


class NeverInvoked:
    def invoke(self, **_kwargs):
        raise AssertionError("a refused evaluation must not call the agent")


def _gaps(session_factory, kind="EVALUATION_REFUSED"):
    with session_factory() as session:
        rows = list(session.scalars(select(CoverageGapOccurrence)))
        session.expunge_all()
    return [row for row in rows if row.kind == kind]


def _trigger(session_factory, **options):
    return ApiTriggerService(
        session_factory=session_factory, invoker=NeverInvoked(),
        evaluators=options.pop("evaluators", default_evaluators()), **options,
    )


def test_a_trigger_refusal_is_recorded_and_still_raised(session_factory, seeded):
    trigger = _trigger(session_factory)
    for _ in range(2):
        with pytest.raises(TriggerNotReady) as refused:
            trigger.plan_for(CANDIDATE_VERSION)
        assert "agent_type" in str(refused.value)
    first, second = _gaps(session_factory)
    assert {first.code, second.code} == {"AGENT_TYPE_MISSING"}
    assert first.stage == "trigger"
    assert first.agent_version_id == CANDIDATE_VERSION
    assert first.source_key != second.source_key


def test_an_unknown_version_is_recorded_without_the_requested_name(session_factory, seeded):
    with pytest.raises(TriggerNotReady):
        _trigger(session_factory).plan_for("invented-by-the-caller")
    (row,) = _gaps(session_factory)
    assert (row.code, row.agent_version_id) == ("AGENT_VERSION_NOT_FOUND", None)


def test_every_trigger_refusal_has_its_own_code(session_factory, seeded):
    trigger = _trigger(session_factory)
    plan = build_plan()
    with pytest.raises(TriggerNotReady):
        trigger.begin(plan.model_copy(update={"status": "needs_review"}))
    with pytest.raises(TriggerNotReady):
        trigger.begin(_with_claim_support(plan))
    with session_factory() as session:
        session.get(Agent, AGENT_ID).metadata_json = {"agent_type": "agentic_rag"}
        session.get(AgentVersion, CANDIDATE_VERSION).parent_version_id = CANDIDATE_VERSION
    with pytest.raises(TriggerNotReady):
        trigger.plan_for(CANDIDATE_VERSION)
    assert sorted(row.code for row in _gaps(session_factory)) == [
        "METRIC_NEEDS_CASE_OUTCOMES",
        "NO_CHANGE_DETECTED",
        "PLAN_NOT_READY",
    ]


def test_a_ledger_failure_leaves_the_trigger_refusal_unchanged(session_factory, seeded):
    trigger = _trigger(session_factory)
    healthy = trigger._session_factory
    calls = {"count": 0}

    @contextmanager
    def second_scope_fails():
        calls["count"] += 1
        if calls["count"] > 1:
            raise RuntimeError("ledger down")
        with healthy() as session:
            yield session

    trigger._session_factory = second_scope_fails
    with pytest.raises(TriggerNotReady):
        trigger.plan_for(CANDIDATE_VERSION)
    assert calls["count"] == 2
    assert _gaps(session_factory) == []


def test_an_execution_refused_before_the_agent_is_recorded_once_per_execution(session_factory, seeded):
    trigger = _trigger(session_factory)
    start = trigger.begin(build_plan())
    for _ in range(2):
        with pytest.raises(ReleaseExecutionError):
            trigger.execute(start.execution_id)
    (row,) = _gaps(session_factory)
    assert (row.code, row.stage, row.source_key) == (
        "METRIC_NOT_AVAILABLE", "execution", start.execution_id,
    )
    assert row.agent_version_id == CANDIDATE_VERSION
    with session_factory() as session:
        assert session.get(PersistedPlanExecution, start.execution_id).status == "failed"


def test_a_direct_release_refusal_is_recorded(session_factory, seeded):
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=NeverInvoked(), evaluators=default_evaluators()),
        rules=PolicyRules(),
    )
    with pytest.raises(ReleaseExecutionError):
        service.run(_with_claim_support(build_plan()), idempotency_key="k")
    (row,) = _gaps(session_factory)
    assert row.code == "METRIC_NEEDS_CASE_OUTCOMES"


def test_an_agent_failure_is_not_an_evaluation_refusal(session_factory, seeded):
    class Failing:
        def invoke(self, **_kwargs):
            raise EvaluationExecutionError("agent down")

    trigger = ApiTriggerService(
        session_factory=session_factory, invoker=Failing(), evaluators=all_evaluators()
    )
    start = trigger.begin(build_plan())
    with pytest.raises(ReleaseExecutionError):
        trigger.execute(start.execution_id)
    assert _gaps(session_factory) == []


def test_agent_steps_that_break_the_contract_are_refused_events(session_factory, seeded):
    class BadSteps:
        def invoke(self, **_kwargs):
            return AgentAnswer(
                content="4", latency_ms=1, model_name="m", model_version="1",
                model_provider="p", input_tokens=-5, output_tokens=1,
            )

    trigger = ApiTriggerService(
        session_factory=session_factory, invoker=BadSteps(), evaluators=all_evaluators()
    )
    start = trigger.begin(build_plan())
    with pytest.raises(ReleaseExecutionError):
        trigger.execute(start.execution_id)

    (row,) = _gaps(session_factory, "EVENT_REFUSED")
    assert (row.code, row.stage) == ("SCHEMA_VALIDATION_ERROR", "agent_output")
    assert len(row.source_key) == 64
    with session_factory() as session:
        run = session.get(Run, row.run_id)
        assert run.error_type == "EvaluationExecutionError"
        assert (run.status, row.agent_version_id) == ("failed", run.agent_version_id)
        final = session.scalar(
            select(Event).where(Event.run_id == run.run_id, Event.event_type == "run_failed")
        )
        assert final.payload["stop_reason"] == "INVALID_OUTPUT"
        assert final.payload["error_type"] == "EvaluationExecutionError"
