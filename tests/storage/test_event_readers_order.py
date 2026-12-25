"""Readers order events by section 3 of the event contract, not by number alone.

Run ``run-1`` holds two producers. Inside a producer the order is by
``sequence_number``; across producers it is by ``parent_event_id``:

* ``agent``  ``a1`` (1), ``a2`` (2, parent ``w1``), ``a3`` (3)
* ``worker`` ``w1`` (1), ``w2`` (2, parent ``a3``)

Ordered by ``sequence_number`` alone this reads ``a1 w1 a2 w2 a3``: ``a2``
before its parent and ``w2`` before ``a3``. The contract order is
``a1 w1 a2 a3 w2``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.monitoring_integration import build_run_records, run_record_from_run
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Base,
    Event,
    ExecutionEvent,
    Run,
)
from ai_eval_platform.storage.repositories import (
    EventRepository,
    ExecutionEventRepository,
)

T0 = datetime(2026, 10, 4, tzinfo=timezone.utc)
CONTRACT_ORDER = ["a1", "w1", "a2", "a3", "w2"]
NUMBER_ONLY_ORDER = ["a1", "w1", "a2", "w2", "a3"]


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    with Session(eng) as session:
        session.add(Agent(agent_id="agent-1", name="agent-1"))
        session.add(
            AgentVersion(agent_version_id="av-1", agent_id="agent-1", version="1")
        )
        session.add(
            Run(
                run_id="run-1",
                agent_id="agent-1",
                agent_version_id="av-1",
                status="completed",
                input_text="q",
            )
        )
        session.commit()
    try:
        yield eng
    finally:
        eng.dispose()


def _event(event_id, producer, number, *, parent=None, event_type="model_called",
           payload=None, minutes=0, correlation=None):
    return Event(
        event_id=event_id,
        schema_version="1.1",
        system_id="gaia-agent",
        system_version="1",
        run_id="run-1",
        producer_id=producer,
        evidence_basis="OBSERVED" if producer == "worker" else "CLAIMED",
        sequence_number=number,
        parent_event_id=parent,
        correlation_id=correlation,
        event_type=event_type,
        occurred_at=T0 + timedelta(minutes=minutes),
        payload=payload or {"model_id": "m"},
    )


def _store(engine, events):
    with Session(engine) as session:
        for event in events:
            session.add(event)
            session.flush()
        session.commit()


def _two_producers(**payloads):
    return [
        _event("a1", "agent", 1, payload=payloads.get("a1"), minutes=5),
        _event("w1", "worker", 1, payload=payloads.get("w1"), minutes=4),
        _event("a2", "agent", 2, parent="w1", payload=payloads.get("a2"), minutes=3),
        _event("a3", "agent", 3, payload=payloads.get("a3"), minutes=2),
        _event("w2", "worker", 2, parent="a3", payload=payloads.get("w2"), minutes=1),
    ]


def test_list_for_run_orders_inside_a_producer_by_number_and_across_by_parent(engine):
    _store(engine, _two_producers())

    with Session(engine) as session:
        ids = [row.event_id for row in EventRepository(session).list_for_run("run-1")]

    assert ids == CONTRACT_ORDER
    assert ids != NUMBER_ONLY_ORDER


def test_list_for_run_pages_through_the_same_order(engine):
    _store(engine, _two_producers())

    with Session(engine) as session:
        repository = EventRepository(session)
        pages = [
            [row.event_id for row in repository.list_for_run("run-1", limit=2, offset=offset)]
            for offset in (0, 2, 4)
        ]

    assert pages == [CONTRACT_ORDER[:2], CONTRACT_ORDER[2:4], CONTRACT_ORDER[4:]]


def test_insertion_order_does_not_change_the_read_order(engine):
    events = _two_producers()
    _store(engine, [events[1], events[3], events[0]])
    _store(engine, [events[4], events[2]])

    with Session(engine) as session:
        ids = [row.event_id for row in EventRepository(session).list_for_run("run-1")]

    assert ids == CONTRACT_ORDER


def test_list_by_correlation_and_children_use_the_same_order(engine):
    events = [
        _event("a1", "agent", 1, correlation="c"),
        _event("w1", "worker", 1, correlation="c"),
        _event("a2", "agent", 2, parent="w1", correlation="c"),
        _event("w2", "worker", 2, parent="a2", correlation="c"),
        _event("a3", "agent", 3, parent="w1"),
        _event("w3", "worker", 3, parent="w1"),
    ]
    _store(engine, events)

    with Session(engine) as session:
        repository = EventRepository(session)
        correlated = [row.event_id for row in repository.list_by_correlation("c")]
        children = [row.event_id for row in repository.list_children("w1")]

    assert correlated == ["a1", "w1", "a2", "w2"]
    assert children[0] == "a2"
    assert set(children) == {"a2", "a3", "w3"}
    assert children.index("a2") < children.index("a3")


def test_a_legacy_event_without_producer_is_read_as_the_legacy_producer(engine):
    _store(
        engine,
        [
            Event(
                event_id="l2",
                run_id="run-1",
                sequence_number=2,
                event_type="model_called",
                occurred_at=T0,
                payload={},
            ),
            Event(
                event_id="l1",
                run_id="run-1",
                sequence_number=1,
                event_type="model_called",
                occurred_at=T0 + timedelta(minutes=1),
                payload={},
            ),
        ],
    )

    with Session(engine) as session:
        rows = EventRepository(session).list_for_run("run-1")

    assert [row.event_id for row in rows] == ["l1", "l2"]
    assert {row.producer_id for row in rows} == {None}


def test_detail_readers_follow_the_event_order(engine):
    events = _two_producers()
    event_ids = [event.event_id for event in events]
    _store(engine, events)
    with Session(engine) as session:
        for event_id in reversed(event_ids):
            session.add(
                ExecutionEvent(
                    event_id=event_id,
                    execution_type="model_call",
                )
            )
        session.commit()

    with Session(engine) as session:
        ids = [
            row.event_id
            for row in ExecutionEventRepository(session).list_for_run("run-1")
        ]

    assert ids == CONTRACT_ORDER


def test_the_target_builder_reads_the_answer_that_comes_last_by_the_contract(engine):
    answers = {
        key: {"content": key}
        for key in ("a1", "w1", "a2", "a3", "w2")
    }
    events = [
        _event(event.event_id, event.producer_id, event.sequence_number,
               parent=event.parent_event_id, event_type="answer_generated",
               payload=answers[event.event_id])
        for event in _two_producers()
    ]
    _store(engine, events)

    with Session(engine) as session:
        run = session.get(Run, "run-1")
        stored = list(session.query(Event).all())
        target = EvaluationTargetBuilder().build(run, stored)

    assert target.context.output == "w2"


def test_the_target_builder_tool_order_follows_the_contract(engine):
    def called(event_id, producer, number, parent=None):
        return _event(
            event_id, producer, number, parent=parent,
            event_type="tool_called",
            payload={"call_id": event_id, "tool_name": event_id},
        )

    _store(
        engine,
        [
            called("a1", "agent", 1),
            called("w1", "worker", 1),
            called("a2", "agent", 2, parent="w1"),
            called("a3", "agent", 3),
            called("w2", "worker", 2, parent="a3"),
        ],
    )

    with Session(engine) as session:
        run = session.get(Run, "run-1")
        target = EvaluationTargetBuilder().build(run, list(session.query(Event).all()))

    assert [call.name for call in target.context.tool_calls] == CONTRACT_ORDER


def test_monitoring_run_records_follow_the_contract(engine):
    def called(event_id, producer, number, parent=None):
        return _event(
            event_id, producer, number, parent=parent,
            event_type="tool_called",
            payload={"call_id": event_id, "tool_name": event_id},
        )

    _store(
        engine,
        [
            called("a1", "agent", 1),
            called("w1", "worker", 1),
            called("a2", "agent", 2, parent="w1"),
            called("a3", "agent", 3),
            called("w2", "worker", 2, parent="a3"),
        ],
    )

    with Session(engine) as session:
        run = session.get(Run, "run-1")
        tool_calls, _ = build_run_records(
            run_record_from_run(run), list(session.query(Event).all())
        )

    assert [call.call_id for call in tool_calls] == CONTRACT_ORDER
