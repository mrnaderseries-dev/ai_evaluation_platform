"""Producers, kept conflicts, identity conflicts and completeness on ingestion.

Every case goes through the real ``KafkaEventConsumer`` with the real router,
handlers and ``EventRepository`` on in-memory SQLite. The concurrency half of
the allocation rule needs real row locks and is in
``tests/integration/test_postgres_event_producers.py``.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.delivery_classifier import DeliveryAction
from ai_eval_platform.storage.models import Event, Run

from tests.ingestion import test_ingestion_db as db_support
from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record

engine = db_support.engine
seeded = db_support.seeded

DLQ_TOPIC = "events.dlq"
AGENT = "agent:agent-1"


def _event(event_id: str, **overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event_id": event_id,
        "schema_version": "1.1",
        "system_id": "gaia-agent",
        "system_version": "1.0.0",
        "run_id": "run-1",
        "event_type": "model_called",
        "timestamp": "2026-10-04T00:00:00+00:00",
        "producer_id": AGENT,
        "evidence_basis": "CLAIMED",
        "payload": {"model_id": "m"},
    }
    event.update(overrides)
    return event


def _legacy(event_id: str, **overrides: Any) -> dict[str, Any]:
    event = _event(event_id, schema_version="1.0", **overrides)
    del event["producer_id"]
    del event["evidence_basis"]
    return event


def _final(event_id: str, last_sequence: dict[str, int] | None, **overrides):
    payload: dict[str, Any] = {"stop_reason": "COMPLETED"}
    if last_sequence is not None:
        payload["last_sequence"] = last_sequence
    return _event(
        event_id,
        event_type="run_completed",
        producer_id="worker",
        evidence_basis="OBSERVED",
        payload=payload,
        **overrides,
    )


def _deliver(engine, *events: dict[str, Any], producer=None):
    producer = producer or RecordingProducer()
    outcomes = []

    for offset, event in enumerate(events):
        sut = db_support.build_db_consumer(engine, FakeConsumer(), producer)
        outcomes.append(
            sut.process(
                make_record(json.dumps(event).encode("utf-8"), offset=offset)
            )
        )

    return outcomes, producer


def _rows(engine) -> list[Event]:
    with Session(engine) as session:
        return list(session.scalars(select(Event).order_by(Event.event_id)))


def _completeness(engine, run_id: str = "run-1"):
    with Session(engine) as session:
        return session.get(Run, run_id).completeness


def _dlq_codes(producer: RecordingProducer) -> list[str]:
    return [
        json.loads(item["value"])["failure"]["code"]
        for item in producer.published
        if item["topic"] == DLQ_TOPIC
    ]


def test_producer_evidence_basis_trace_and_session_are_stored(engine, seeded):
    (outcome,), _ = _deliver(
        engine,
        _event(
            "evt-1",
            sequence_number=1,
            trace_id="0af7651916cd43dd8448eb211c80319c",
            session_id="conv-7",
        ),
    )

    assert outcome.action is DeliveryAction.ACCEPT
    (row,) = _rows(engine)
    assert row.producer_id == AGENT
    assert row.evidence_basis == "CLAIMED"
    assert row.trace_id == "0af7651916cd43dd8448eb211c80319c"
    assert row.session_id == "conv-7"
    assert row.schema_version == "1.1"


def test_a_legacy_event_is_stored_without_a_producer(engine, seeded):
    (outcome,), _ = _deliver(engine, _legacy("evt-1", sequence_number=1))

    assert outcome.action is DeliveryAction.ACCEPT
    (row,) = _rows(engine)
    assert row.producer_id is None
    assert row.evidence_basis is None


def test_one_producer_one_number_two_event_ids_keeps_both_and_contradicts(
    engine, seeded
):
    outcomes, producer = _deliver(
        engine,
        _event("evt-a", sequence_number=4),
        _event("evt-b", sequence_number=4),
    )

    assert [outcome.action for outcome in outcomes] == [DeliveryAction.ACCEPT] * 2
    assert [row.event_id for row in _rows(engine)] == ["evt-a", "evt-b"]
    assert _completeness(engine) == "CONTRADICTORY"
    assert _dlq_codes(producer) == []


def test_legacy_events_with_one_number_are_both_kept_and_contradict(engine, seeded):
    outcomes, producer = _deliver(
        engine,
        _legacy("evt-a", sequence_number=4),
        _legacy("evt-b", sequence_number=4),
    )

    assert [outcome.action for outcome in outcomes] == [DeliveryAction.ACCEPT] * 2
    assert len(_rows(engine)) == 2
    assert _completeness(engine) == "CONTRADICTORY"
    assert _dlq_codes(producer) == []


def test_two_producers_may_use_one_number_without_a_contradiction(engine, seeded):
    outcomes, _ = _deliver(
        engine,
        _event("evt-a", sequence_number=1),
        _event(
            "evt-b",
            sequence_number=1,
            producer_id="worker",
            evidence_basis="OBSERVED",
        ),
    )

    assert [outcome.action for outcome in outcomes] == [DeliveryAction.ACCEPT] * 2
    assert len(_rows(engine)) == 2
    assert _completeness(engine) != "CONTRADICTORY"


def test_the_same_event_id_with_different_content_is_dead_lettered(engine, seeded):
    outcomes, producer = _deliver(
        engine,
        _event("evt-1", sequence_number=1, payload={"model_id": "m"}),
        _event("evt-1", sequence_number=1, payload={"model_id": "other"}),
    )

    assert outcomes[0].action is DeliveryAction.ACCEPT
    assert outcomes[1].action is DeliveryAction.DLQ
    assert outcomes[1].committed is True
    assert _dlq_codes(producer) == ["EVENT_ID_CONFLICT"]
    (row,) = _rows(engine)
    assert row.payload["model_id"] == "m"


@pytest.mark.parametrize(
    "field,value",
    [
        ("event_type", "model_output"),
        ("timestamp", "2026-10-04T00:00:01+00:00"),
        ("producer_id", "agent:other"),
        ("sequence_number", 2),
    ],
)
def test_any_content_difference_under_one_event_id_is_a_conflict(
    engine, seeded, field, value
):
    original = _event(
        "evt-1",
        sequence_number=1,
        payload={"model_id": "m", "output_id": "o"},
    )
    changed = dict(original)
    changed[field] = value
    outcomes, producer = _deliver(engine, original, changed)

    assert outcomes[1].action is DeliveryAction.DLQ
    assert _dlq_codes(producer) == ["EVENT_ID_CONFLICT"]


def test_the_same_event_id_with_the_same_content_stays_accepted(engine, seeded):
    event = _event("evt-1", sequence_number=1)
    outcomes, producer = _deliver(engine, event, dict(event))

    assert [outcome.action for outcome in outcomes] == [DeliveryAction.ACCEPT] * 2
    assert len(_rows(engine)) == 1
    assert producer.published == []


def test_a_redelivered_event_with_an_allocated_number_stays_accepted(engine, seeded):
    event = _event("evt-1")
    outcomes, producer = _deliver(engine, event, dict(event))

    assert [outcome.action for outcome in outcomes] == [DeliveryAction.ACCEPT] * 2
    (row,) = _rows(engine)
    assert row.sequence_number == 1
    assert producer.published == []


def test_numbers_are_allocated_per_run_and_producer(engine, seeded):
    _deliver(
        engine,
        _event("a-1"),
        _event("w-1", producer_id="worker", evidence_basis="OBSERVED"),
        _event("a-2"),
        _legacy("l-1"),
        _event("w-2", producer_id="worker", evidence_basis="OBSERVED"),
        _legacy("l-2"),
    )

    numbers = {row.event_id: row.sequence_number for row in _rows(engine)}
    assert numbers == {"a-1": 1, "a-2": 2, "w-1": 1, "w-2": 2, "l-1": 1, "l-2": 2}
    assert _completeness(engine) is None


def test_allocation_continues_after_a_supplied_number(engine, seeded):
    _deliver(engine, _event("a-5", sequence_number=5), _event("a-next"))

    numbers = {row.event_id: row.sequence_number for row in _rows(engine)}
    assert numbers == {"a-5": 5, "a-next": 6}


def _complete_run() -> list[dict[str, Any]]:
    return [
        _event("a-1", sequence_number=1),
        _event("a-2", sequence_number=2),
        _event(
            "w-1",
            sequence_number=1,
            producer_id="worker",
            evidence_basis="OBSERVED",
            event_type="run_started",
            payload={},
        ),
        _final("w-2", {"worker": 2, AGENT: 2}, sequence_number=2),
    ]


def test_a_run_with_every_number_up_to_last_sequence_is_complete(engine, seeded):
    _deliver(engine, *_complete_run())

    assert _completeness(engine) == "COMPLETE"


def test_a_missing_number_makes_the_run_incomplete_until_it_arrives(engine, seeded):
    events = _complete_run()
    late = events.pop(1)
    _deliver(engine, *events)

    assert _completeness(engine) == "INCOMPLETE"

    _deliver(engine, late)
    assert _completeness(engine) == "COMPLETE"


def test_a_producer_without_last_sequence_leaves_the_run_unknown(engine, seeded):
    events = _complete_run()
    events[-1] = _final("w-2", {"worker": 2}, sequence_number=2)
    _deliver(engine, *events)

    assert _completeness(engine) == "UNKNOWN"


def test_no_last_sequence_at_all_leaves_the_run_unknown(engine, seeded):
    events = _complete_run()
    events[-1] = _final("w-2", None, sequence_number=2)
    _deliver(engine, *events)

    assert _completeness(engine) == "UNKNOWN"


def test_a_number_beyond_last_sequence_is_a_contradiction(engine, seeded):
    events = _complete_run()
    events.append(_event("a-3", sequence_number=3))
    _deliver(engine, *events)

    assert _completeness(engine) == "CONTRADICTORY"


def test_a_tool_completed_without_being_called_is_a_contradiction(engine, seeded):
    events = _complete_run()
    events[1] = _event(
        "a-2",
        sequence_number=2,
        event_type="tool_completed",
        payload={
            "tool_id": "search",
            "tool_name": "search",
            "call_id": "never-called",
            "success": True,
            "error_code": None,
            "latency_ms": 3.0,
        },
    )
    _deliver(engine, *events)

    assert _completeness(engine) == "CONTRADICTORY"


def test_contradiction_outranks_incomplete_and_unknown(engine, seeded):
    events = _complete_run()
    events.pop(1)
    events.append(_event("a-dup", sequence_number=1))
    events.append(_event("x-1", producer_id="agent:x", sequence_number=1))
    _deliver(engine, *events)

    assert _completeness(engine) == "CONTRADICTORY"


def test_incomplete_outranks_unknown(engine, seeded):
    events = _complete_run()
    events.pop(1)
    events.append(_event("x-1", producer_id="agent:x", sequence_number=1))
    _deliver(engine, *events)

    assert _completeness(engine) == "INCOMPLETE"


@pytest.mark.parametrize("order", list(itertools.permutations(range(4))))
def test_delivery_order_does_not_change_completeness(engine, seeded, order):
    events = _complete_run()
    _deliver(engine, *[events[index] for index in order])

    assert _completeness(engine) == "COMPLETE"


def _without_timestamp(event: dict[str, Any]) -> dict[str, Any]:
    event = dict(event)
    del event["timestamp"]
    return event


def test_an_event_without_a_timestamp_redelivered_is_stored_once(engine, seeded):
    event = _without_timestamp(_event("evt-1", sequence_number=1))
    outcomes, producer = _deliver(engine, event, dict(event))

    assert [outcome.action for outcome in outcomes] == [DeliveryAction.ACCEPT] * 2
    assert len(_rows(engine)) == 1
    assert producer.published == []


def test_an_event_without_a_number_or_a_timestamp_redelivered_is_stored_once(
    engine, seeded
):
    event = _without_timestamp(_event("evt-1"))
    outcomes, producer = _deliver(engine, event, dict(event))

    assert [outcome.action for outcome in outcomes] == [DeliveryAction.ACCEPT] * 2
    (row,) = _rows(engine)
    assert row.sequence_number == 1
    assert producer.published == []


def test_an_event_without_a_timestamp_and_a_changed_payload_still_conflicts(
    engine, seeded
):
    original = _without_timestamp(_event("evt-1", sequence_number=1))
    changed = dict(original, payload={"model_id": "other"})
    outcomes, producer = _deliver(engine, original, changed)

    assert outcomes[1].action is DeliveryAction.DLQ
    assert _dlq_codes(producer) == ["EVENT_ID_CONFLICT"]


def test_a_supplied_timestamp_added_on_redelivery_still_conflicts(engine, seeded):
    original = _without_timestamp(_event("evt-1", sequence_number=1))
    supplied = dict(original, timestamp="1999-01-01T00:00:00+00:00")
    outcomes, producer = _deliver(engine, original, supplied)

    assert outcomes[1].action is DeliveryAction.DLQ
    assert _dlq_codes(producer) == ["EVENT_ID_CONFLICT"]


def test_a_changed_supplied_timestamp_still_conflicts(engine, seeded):
    original = _event("evt-1", sequence_number=1)
    changed = dict(original, timestamp="2026-10-04T00:00:05+00:00")
    outcomes, producer = _deliver(engine, original, changed)

    assert outcomes[1].action is DeliveryAction.DLQ
    assert _dlq_codes(producer) == ["EVENT_ID_CONFLICT"]
    (row,) = _rows(engine)
    assert row.occurred_at.replace(tzinfo=None).isoformat() == "2026-10-04T00:00:00"


_PRE_3A_EVENTS = {
    "tool_completed": {
        "tool_id": "search",
        "tool_name": "search",
        "call_id": "call-1",
        "success": True,
        "latency_ms": 12.0,
    },
    "context_assembled": {"context_id": "ctx-1", "resource_count": 0},
}


def _store_as_before_3a(engine, event_id: str) -> None:
    with Session(engine) as session:
        row = session.get(Event, event_id)
        payload = dict(row.payload)
        assert payload.pop("unknown_fields") == []
        row.payload = payload
        session.commit()


@pytest.mark.parametrize("event_type", sorted(_PRE_3A_EVENTS))
def test_a_row_stored_before_3a_without_unknown_fields_accepts_its_redelivery(
    engine, seeded, event_type
):
    event = _legacy(
        "evt-1",
        sequence_number=1,
        event_type=event_type,
        payload=dict(_PRE_3A_EVENTS[event_type]),
    )
    (first,), _ = _deliver(engine, event)
    _store_as_before_3a(engine, "evt-1")
    (second,), producer = _deliver(engine, dict(event))

    assert first.action is DeliveryAction.ACCEPT
    assert second.action is DeliveryAction.ACCEPT
    (row,) = _rows(engine)
    assert "unknown_fields" not in row.payload
    assert producer.published == []


@pytest.mark.parametrize("event_type", sorted(_PRE_3A_EVENTS))
def test_a_row_stored_before_3a_still_conflicts_on_a_changed_payload_value(
    engine, seeded, event_type
):
    payload = dict(_PRE_3A_EVENTS[event_type])
    event = _legacy("evt-1", sequence_number=1, event_type=event_type, payload=payload)
    _deliver(engine, event)
    _store_as_before_3a(engine, "evt-1")
    changed_payload = dict(payload)
    changed_payload[next(iter(payload))] = "changed"
    (outcome,), producer = _deliver(engine, dict(event, payload=changed_payload))

    assert outcome.action is DeliveryAction.DLQ
    assert _dlq_codes(producer) == ["EVENT_ID_CONFLICT"]


def test_a_missing_key_is_not_equal_to_a_value_other_than_the_default(
    engine, seeded
):
    event = _legacy(
        "evt-1",
        sequence_number=1,
        event_type="tool_completed",
        payload=dict(_PRE_3A_EVENTS["tool_completed"]),
    )
    _deliver(engine, event)
    _store_as_before_3a(engine, "evt-1")
    payload = dict(_PRE_3A_EVENTS["tool_completed"], unknown_fields=["error_code"])
    (outcome,), producer = _deliver(engine, dict(event, payload=payload))

    assert outcome.action is DeliveryAction.DLQ
    assert _dlq_codes(producer) == ["EVENT_ID_CONFLICT"]


def test_a_stored_key_the_payload_model_does_not_declare_still_conflicts(
    engine, seeded
):
    event = _event("evt-1", sequence_number=1)
    _deliver(engine, event)
    with Session(engine) as session:
        row = session.get(Event, "evt-1")
        row.payload = dict(row.payload, undeclared="x")
        session.commit()
    (outcome,), producer = _deliver(engine, dict(event))

    assert outcome.action is DeliveryAction.DLQ
    assert _dlq_codes(producer) == ["EVENT_ID_CONFLICT"]
