"""A run with more than 1,000 events is read completely, with one query."""

from __future__ import annotations

import pytest
from sqlalchemy import event as sqlalchemy_event

from ai_eval_platform.monitoring_integration import load_run_monitoring_context
from ai_eval_platform.storage import event_order
from ai_eval_platform.storage.models import Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.evaluation.test_run_lifecycle import engine, seeded, session_factory  # noqa: F401
from tests.release.conftest import CANDIDATE_VERSION

CALLS = 600
TOTAL = 2 * CALLS + 2


def _event(number, event_type, payload, **extra):
    return Event(
        event_id=f"e-{number:05d}",
        schema_version="1.0",
        system_id="s",
        run_id="run-1",
        sequence_number=number,
        event_type=event_type,
        payload=payload,
        **extra,
    )


@pytest.fixture()
def long_run(session_factory, seeded):  # noqa: F811
    with session_factory() as session:
        session.add(
            Run(
                run_id="run-1",
                agent_id="agent-1",
                agent_version_id=CANDIDATE_VERSION,
                status="completed",
            )
        )
        session.flush()
        rows = [_event(1, "abstention", {"confidence": 0.9})]
        for call in range(CALLS):
            shared = {"tool_name": "search", "call_id": f"c-{call}"}
            rows.append(_event(2 * call + 2, "tool_called", shared))
            rows.append(
                _event(2 * call + 3, "tool_completed", {**shared, "latency_ms": call, "success": True})
            )
        rows.append(_event(TOTAL, "abstention", {"confidence": 0.1}))
        rows.append(_event(TOTAL + 1, "demo.step", {}, registration="UNREGISTERED"))
        session.add_all(rows)
    return session_factory


def test_the_monitoring_context_of_a_long_run_is_complete(long_run):
    with long_run() as session:
        context = load_run_monitoring_context("run-1", session)

    assert [call.call_id for call in context.tool_calls] == [f"c-{n}" for n in range(CALLS)]
    assert [call.latency_ms for call in context.tool_calls] == list(range(CALLS))
    assert all(call.success for call in context.tool_calls)
    assert [item.value for item in context.confidence_measurements] == [0.9, 0.1]


def test_all_events_are_read_and_ordered_once(long_run, monkeypatch):
    ordered = []
    original = event_order.order_events

    def counting(rows, **options):
        result = original(rows, **options)
        ordered.append(len(result.events))
        return result

    monkeypatch.setattr(event_order, "order_events", counting)

    with long_run() as session:
        statements = []

        def record(_connection, _cursor, statement, *_rest):
            statements.append(statement)

        bind = session.get_bind()
        sqlalchemy_event.listen(bind, "before_cursor_execute", record)
        try:
            rows = EventRepository(session).list_all_for_run("run-1", registered_only=True)
        finally:
            sqlalchemy_event.remove(bind, "before_cursor_execute", record)

    assert [row.sequence_number for row in rows] == list(range(1, TOTAL + 1))
    assert ordered == [TOTAL]
    assert len(statements) == 1


def test_unregistered_events_are_included_only_when_asked_for(long_run):
    with long_run() as session:
        repository = EventRepository(session)
        assert len(repository.list_all_for_run("run-1")) == TOTAL + 1
        assert len(repository.list_all_for_run("run-1", registered_only=True)) == TOTAL
        assert len(repository.list_for_run("run-1")) == 1000
