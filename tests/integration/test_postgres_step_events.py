"""Step events on real PostgreSQL, where a parent is a foreign key and an id is unique across runs."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import create_engine

from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.migrations import MigrationRunner
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.models import PersistedEvaluationPlan, PersistedPlanExecution

from tests.evaluation.step_support import AGENT, StepAgent, events, execute, gap_rows, healthy, model, runs
from tests.evaluation.test_run_lifecycle import plan, seeded  # noqa: F401
from tests.integration.postgres_support import SessionFactory, fresh_database, requires_postgres

pytestmark = requires_postgres


@pytest.fixture()
def session_factory():
    with fresh_database("ai_eval_5a") as url:
        engine = create_engine(url, future=True)
        MigrationRunner(engine).upgrade()
        engine.dispose()
        factory = SessionFactory(url)
        try:
            yield factory
        finally:
            factory.dispose()


@pytest.fixture(autouse=True)
def stored_plan_executions(session_factory):
    with session_factory() as session:
        for index in range(3):
            plan_id = f"step-events-plan-{index}"
            session.add(
                PersistedEvaluationPlan(
                    plan_id=plan_id,
                    agent_id="agent-1",
                    agent_type="agentic_rag",
                    from_agent_version_id="base",
                    to_agent_version_id="candidate",
                    change_id=f"step-events-change-{index}",
                    strategy_name="agentic_rag",
                    strategy_version="1",
                    policy_version="policy-1",
                    content_hash="0" * 64,
                    plan_payload={},
                )
            )
            session.flush()
            session.add(
                PersistedPlanExecution(
                    execution_id=f"exec-{index}",
                    plan_id=plan_id,
                    status="running",
                    evaluation_run_ids=[],
                )
            )


def test_children_listed_before_their_parents_are_stored(session_factory, plan):
    execute(plan, session_factory, StepAgent(lambda run: list(reversed(healthy(run)))))
    for run in runs(session_factory):
        assert run.completeness == "COMPLETE"
        assert [row.sequence_number for row in events(session_factory, run.run_id, AGENT)] == [1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"parent_event_id": "nowhere"}, "PARENT_NOT_FOUND"),
        ({"event_id": "a\x00b"}, "INVALID_ENVELOPE"),
        ({"event_id": "x" * 65}, "INVALID_ENVELOPE"),
        ({"sequence_number": 2**31}, "INVALID_ENVELOPE"),
        ({"derived_from": ["a", "a"]}, "INVALID_ENVELOPE"),
        ({"payload": {"model_id": "m", "output_id": "o", "metadata": {"x": float("inf")}}}, "INVALID_JSON"),
    ],
)
def test_a_bad_event_after_good_ones_stores_nothing(session_factory, plan, changes, code):
    def build(run):
        items = healthy(run)
        items[-1] = {**model("last", 6), **changes}
        return items
    with pytest.raises(EvaluationExecutionError):
        execute(plan, session_factory, StepAgent(build))
    (run,) = runs(session_factory)
    assert [row.event_type for row in events(session_factory, run.run_id)] == ["run_started", "run_failed"]
    assert ("EVENT_REFUSED", code, "agent_output") in gap_rows(session_factory)


def test_two_runs_racing_for_one_event_id_store_it_once(session_factory, plan):
    barrier = threading.Barrier(2, timeout=30)

    def build(run):
        barrier.wait()
        return [model("shared", 1)]

    errors = []

    def work(name):
        try:
            execute(plan, session_factory, StepAgent(build), name)
        except EvaluationExecutionError as error:
            errors.append(error.stop_reason.value)
        except threading.BrokenBarrierError:
            pass
        finally:
            barrier.abort()

    threads = [threading.Thread(target=work, args=(f"exec-{index}",)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    owners = [run.run_id for run in runs(session_factory) if events(session_factory, run.run_id, AGENT)]
    assert len(owners) == 1
    assert errors == ["INVALID_OUTPUT"]
    assert ("EVENT_REFUSED", "EVENT_ID_REUSED", "agent_output") in gap_rows(session_factory)


def test_step_limit_keeps_the_steps_and_fails_the_run_in_one_transaction(session_factory, plan):
    agent = StepAgent(lambda run: list(reversed(healthy(run))), stop_reason=StopReason.STEP_LIMIT)
    with pytest.raises(EvaluationExecutionError) as caught:
        execute(plan, session_factory, agent)
    assert caught.value.stop_reason is StopReason.STEP_LIMIT
    (run,) = runs(session_factory)
    assert (run.status, run.completeness, run.final_answer) == ("failed", "COMPLETE", None)
    assert len(events(session_factory, run.run_id, AGENT)) == 6
    assert "answer_generated" not in [row.event_type for row in events(session_factory, run.run_id)]


def test_a_step_refused_by_the_database_rolls_back_and_leaves_one_gap(session_factory, plan):
    def build(run):
        return [*healthy(run), model("shared", 7)]

    for name in ("exec-1", "exec-2"):
        with pytest.raises(EvaluationExecutionError) as caught:
            execute(plan, session_factory, StepAgent(build, stop_reason=StopReason.STEP_LIMIT), name)
        assert caught.value.stop_reason is StopReason.STEP_LIMIT

    first, second = sorted(runs(session_factory), key=lambda run: run.event_count, reverse=True)
    assert (first.event_count, second.event_count) == (7, 0)
    stored = events(session_factory, second.run_id)
    assert [row.event_type for row in stored] == ["run_started", "run_failed"]
    assert stored[-1].payload["stop_reason"] == "STEP_LIMIT"
    refused = [row for row in gap_rows(session_factory) if row[0] == "EVENT_REFUSED"]
    assert refused == [("EVENT_REFUSED", "EVENT_ID_REUSED", "agent_output")]
