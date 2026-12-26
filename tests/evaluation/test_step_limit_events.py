"""A run that ends with STEP_LIMIT keeps the steps the agent reported, and still counts as failed."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, select

from ai_eval_platform.evaluation import plan_executor
from ai_eval_platform.evaluation.engines.http_invoker import HttpAgentInvoker
from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.plan_executor import AgentToolCall
from ai_eval_platform.evaluation.run_lifecycle import close_lost_runs
from ai_eval_platform.monitoring.behavior import ReportStatus, Visibility, evaluate_run
from ai_eval_platform.monitoring.behavior.from_events import from_events
from ai_eval_platform.monitoring_integration import RunNotCompletedError, load_run_monitoring_context
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import EvaluationResult, EvaluationRun, Event, Run

from tests.evaluation import test_step_events_end_to_end as end_to_end
from tests.evaluation.step_support import (
    AGENT,
    StepAgent,
    called,
    completed,
    events,
    execute,
    gap_rows,
    healthy,
    model,
    runs,
)
from tests.evaluation.test_run_lifecycle import engine, make_executor, plan, seeded, session_factory  # noqa: F401

LIMIT = {"content": "partial", "stop_reason": StopReason.STEP_LIMIT}
CLOSED = ["run_started", "run_failed"]


def limited(plan, session_factory, build=healthy, name="exec-1", **answer):
    with pytest.raises(EvaluationExecutionError) as caught:
        execute(plan, session_factory, StepAgent(build, **{**LIMIT, **answer}), name)
    assert caught.value.stop_reason is StopReason.STEP_LIMIT
    return caught.value


def refused_gaps(session_factory):
    return [row for row in gap_rows(session_factory) if row[0] == "EVENT_REFUSED"]


def names(session_factory, run):
    return [row.event_type for row in events(session_factory, run.run_id)]


def test_the_steps_are_kept_and_the_run_is_failed(session_factory, plan):
    error = limited(plan, session_factory)
    (run,) = runs(session_factory)
    stored = events(session_factory, run.run_id)

    assert [row.producer_id for row in stored if row.event_type not in CLOSED] == [AGENT] * 6
    assert "answer_generated" not in names(session_factory, run)
    assert (run.status, run.final_answer, run.error_type) == ("failed", None, "EvaluationExecutionError")
    assert run.completeness == "COMPLETE"
    (final,) = [row for row in stored if row.event_type == "run_failed"]
    assert final.payload["stop_reason"] == "STEP_LIMIT"
    assert final.payload["last_sequence"] == {"worker": 2, AGENT: 6}
    assert (final.producer_id, final.evidence_basis) == ("worker", "OBSERVED")
    assert refused_gaps(session_factory) == []
    assert not hasattr(error, "refused_event")


def test_the_error_and_the_missing_result_are_those_of_a_run_without_steps(session_factory, plan):
    with_steps = limited(plan, session_factory, name="exec-1")
    without = limited(plan, session_factory, build=lambda run: [], name="exec-2")

    assert (type(with_steps), str(with_steps)) == (type(without), str(without))
    first, second = sorted(runs(session_factory), key=lambda run: run.event_count, reverse=True)
    assert (first.event_count, second.event_count) == (6, 0)
    assert (first.status, first.error_type, first.final_answer) == (
        second.status, second.error_type, second.final_answer
    )
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(EvaluationResult)) == 0
        assert {row.status for row in session.scalars(select(EvaluationRun))} == {"failed"}
        with pytest.raises(RunNotCompletedError):
            load_run_monitoring_context(first.run_id, session)


def test_steps_and_failure_become_visible_together(session_factory, plan):
    states, statuses = [], []

    @contextmanager
    def watched():
        with session_factory() as session:
            yield session
        with session_factory() as session:
            for run in session.scalars(select(Run)):
                steps = session.scalar(
                    select(func.count()).select_from(Event).where(
                        Event.run_id == run.run_id, Event.producer_id == AGENT
                    )
                )
                states.append((run.status, steps, run.final_answer))

    def record(_target, value, _old, _initiator):
        statuses.append(value)

    sqlalchemy_event.listen(Run.status, "set", record)
    try:
        limited(plan, watched)
    finally:
        sqlalchemy_event.remove(Run.status, "set", record)

    assert set(states) == {("running", 0, None), ("failed", 6, None)}
    assert "completed" not in statuses


@pytest.mark.parametrize(
    ("build", "code"),
    [
        (lambda run: [*healthy(run), called("bad", 7, "x", parent_event_id="nowhere")], "PARENT_NOT_FOUND"),
        (lambda run: [*healthy(run), {**model("bad", 7), "event_type": "run_completed"}], "EVENT_TYPE_NOT_ALLOWED"),
        (lambda run: [*healthy(run), {**model("bad", 7), "payload": {"model_id": 1}}], "SCHEMA_VALIDATION_ERROR"),
    ],
)
def test_a_bad_step_leaves_step_limit_and_one_gap(session_factory, plan, build, code):
    error = limited(plan, session_factory, build)
    (run,) = runs(session_factory)

    assert names(session_factory, run) == CLOSED
    assert events(session_factory, run.run_id)[-1].payload["stop_reason"] == "STEP_LIMIT"
    assert (run.status, run.final_answer) == ("failed", None)
    assert gap_rows(session_factory).count(("EVENT_REFUSED", code, "agent_output")) == 1
    assert len(refused_gaps(session_factory)) == 1
    assert "contract" not in str(error)


def test_a_profile_limit_keeps_step_limit_and_marks_the_run(session_factory, plan):
    with session_factory() as session:
        for version in (plan.to_agent_version_id, plan.from_agent_version_id):
            AgentProfileRepository(session).create(
                version,
                AgentProfile(profile_version="1", visibility_level="V3", limits={"max_events": 3}),
            )

    limited(plan, session_factory)
    (run,) = runs(session_factory)

    assert names(session_factory, run) == CLOSED
    assert run.events_refused_by_limit is True
    assert run.completeness == "INCOMPLETE"
    assert refused_gaps(session_factory) == [("EVENT_REFUSED", "EVENT_LIMIT_EXCEEDED", "agent_output")]


def test_time_and_total_gaps_are_kept_with_the_steps(session_factory, plan):
    def build(run):
        first, *rest = healthy(run)
        return [{**first, "timestamp": "2001-01-01T00:00:00+00:00"}, *rest]

    limited(plan, session_factory, build, tool_calls=(AgentToolCall(name="search", arguments={}),))

    rows = gap_rows(session_factory)
    assert ("FIELD_MISSING", "timestamp.BEFORE_REQUEST", "agent_output") in rows
    assert ("TOTALS_MISMATCH", "TOOL_CALLS_DIFFER", "agent_output") in rows


def _crash_after_the_steps(monkeypatch, error):
    original, seen = plan_executor.fail_open_run, []

    def crash(session, run_id, **options):
        seen.append(
            session.scalar(
                select(func.count()).select_from(Event).where(
                    Event.run_id == run_id, Event.producer_id == AGENT
                )
            )
        )
        if len(seen) == 1:
            raise error
        return original(session, run_id, **options)

    monkeypatch.setattr(plan_executor, "fail_open_run", crash)
    return seen


def test_a_crash_between_the_steps_and_the_failure_stores_neither(session_factory, plan, monkeypatch):
    seen = _crash_after_the_steps(monkeypatch, SystemExit("killed"))

    with pytest.raises(SystemExit):
        execute(plan, session_factory, StepAgent(**LIMIT))

    assert seen == [6]
    (run,) = runs(session_factory)
    assert (run.status, run.final_answer) == ("running", None)
    assert names(session_factory, run) == ["run_started"]

    with session_factory() as session:
        assert close_lost_runs(session, ["exec-1"], now=datetime.now(timezone.utc)) == (run.run_id,)
    (run,) = runs(session_factory)
    assert names(session_factory, run) == CLOSED
    assert events(session_factory, run.run_id)[-1].payload["stop_reason"] == "WORKER_LOST"


def test_a_storage_error_never_leaves_the_run_open(session_factory, plan, monkeypatch, caplog):
    seen = _crash_after_the_steps(monkeypatch, RuntimeError("database"))

    limited(plan, session_factory)

    assert seen == [6, 0]
    (run,) = runs(session_factory)
    assert (run.status, names(session_factory, run)) == ("failed", CLOSED)
    assert events(session_factory, run.run_id)[-1].payload["stop_reason"] == "STEP_LIMIT"
    assert "reported steps could not be kept" in caplog.text


def _fixed(run):
    return [model("fixed-1", 1), called("fixed-2", 2, "1"), completed("fixed-3", 3, "1")]


@pytest.mark.parametrize("second", ["limit", "answer"])
def test_a_retry_with_the_same_event_ids_is_refused(session_factory, plan, second):
    limited(plan, session_factory, _fixed, "exec-1")
    (first,) = runs(session_factory)

    if second == "limit":
        limited(plan, session_factory, _fixed, "exec-2")
        reason = "STEP_LIMIT"
    else:
        with pytest.raises(EvaluationExecutionError) as caught:
            execute(plan, session_factory, StepAgent(_fixed), "exec-2")
        assert caught.value.stop_reason is StopReason.INVALID_OUTPUT
        reason = "INVALID_OUTPUT"

    (retry,) = [run for run in runs(session_factory) if run.run_id != first.run_id]
    assert names(session_factory, retry) == CLOSED
    assert events(session_factory, retry.run_id)[-1].payload["stop_reason"] == reason
    assert refused_gaps(session_factory) == [("EVENT_REFUSED", "EVENT_ID_REUSED", "agent_output")]
    assert len(events(session_factory, first.run_id, AGENT)) == 3


def test_a_retry_with_ids_built_from_the_run_succeeds(session_factory, plan):
    limited(plan, session_factory)
    (first,) = runs(session_factory)
    execute(plan, session_factory, StepAgent(), "exec-1")

    others = [run for run in runs(session_factory) if run.run_id != first.run_id]
    assert others and {run.status for run in others} == {"completed"}
    assert len(events(session_factory, first.run_id, AGENT)) == 6
    assert refused_gaps(session_factory) == []


def test_a_step_limit_without_an_events_list_is_closed_as_before(session_factory, plan):
    class Lists(StepAgent):
        def invoke(self, **options):
            answer = super().invoke(**options)
            return plan_executor.AgentAnswer(
                content=answer.content, latency_ms=9, stop_reason=answer.stop_reason,
                tool_calls=(AgentToolCall(name="search", arguments={}),),
            )

    with pytest.raises(EvaluationExecutionError):
        execute(plan, session_factory, Lists(**LIMIT))
    (run,) = runs(session_factory)
    assert names(session_factory, run) == CLOSED
    assert events(session_factory, run.run_id)[-1].payload["last_sequence"] == {"worker": 2}


def test_a_loop_that_reaches_the_step_limit_is_found(session_factory, plan, monkeypatch):
    original = end_to_end.reply

    def reply(body, calls):
        return {**original(body, calls), "content": "", "stop_reason": "STEP_LIMIT"}

    monkeypatch.setattr(end_to_end, "reply", reply)

    with end_to_end.agent(end_to_end.LOOP) as (url, requests):
        executor = make_executor(
            plan, HttpAgentInvoker(url=url), clock=lambda: datetime.now(timezone.utc)
        )
        with pytest.raises(EvaluationExecutionError) as caught:
            executor.execute(plan=plan, execution_id="exec-1", session_factory=session_factory)

    assert caught.value.stop_reason is StopReason.STEP_LIMIT
    assert len(requests) == 1
    (run,) = runs(session_factory)
    stored = events(session_factory, run.run_id)
    assert (run.status, run.completeness) == ("failed", "COMPLETE")

    mapped = from_events(stored, profile=end_to_end.profile(), visibility=Visibility.V3)
    assert mapped.run_input.stop_reason.value == "STEP_LIMIT"
    assert mapped.run_input.final_answer.event_id is None
    reports = evaluate_run(mapped.run_input).by_rule_id()
    assert {name for name, report in reports.items() if report.status is ReportStatus.SIGNAL} == {"behavior.loop"}
    assert timedelta(0) <= run.completed_at - run.started_at
