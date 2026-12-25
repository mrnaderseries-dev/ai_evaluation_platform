"""Sequence conflicts on ingestion are never silently accepted.

Two different ``event_id`` values that share one ``(run_id, sequence_number)``
violate ``uq_event_run_sequence``. Every ``IntegrityError`` here comes from a
real insert into in-memory SQLite through the real ``EventRepository``; the
consumer, the router, the handlers and the retry dispatcher are the real ones.

Interim contract, until the stage plan keeps both events:

1. same ``event_id`` again: ACCEPT, stored once;
2. different ``event_id``, producer-supplied ``sequence_number`` already used:
   DLQ with code ``EVENT_SEQUENCE_CONFLICT``;
3. different ``event_id``, no ``sequence_number`` (the platform allocated
   ``max()+1`` and lost a race): RETRY, and the retry gets a new number;
4. any other integrity violation: DLQ.

Every event ends stored, scheduled for retry, or dead-lettered.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.delivery_classifier import (
    DeliveryAction,
    DeliveryClassifier,
)
from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationSuccess,
)
from ai_eval_platform.ingestion.kafka_record import KafkaRecord
from ai_eval_platform.ingestion.retry_consumer import RetryConsumerLoop
from ai_eval_platform.ingestion.retry_dispatcher import (
    DispatchAction,
    RetryDispatcher,
)
from ai_eval_platform.storage.models import Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion import test_ingestion_db as db_support
from tests.ingestion.conftest import (
    FakeConsumer,
    RecordingProducer,
    make_record,
    valid_event_bytes,
)

engine = db_support.engine
seeded = db_support.seeded

MAIN_TOPIC = "events"
RETRY_TOPIC = "events.retry"
DLQ_TOPIC = "events.dlq"
SEQUENCE_CONFLICT_CODE = "EVENT_SEQUENCE_CONFLICT"


def _envelope(**overrides):
    result = EventValidator().validate(valid_event_bytes(**overrides))
    assert isinstance(result, ValidationSuccess), result
    return result.event


def _store(engine, **overrides) -> None:
    with Session(engine) as session:
        EventRepository(session).insert_from_envelope(_envelope(**overrides))
        session.commit()


def _sequence_conflict(engine) -> IntegrityError:
    _store(engine, event_id="evt-a", sequence_number=7)

    with Session(engine) as session:
        with pytest.raises(IntegrityError) as raised:
            EventRepository(session).insert_from_envelope(
                _envelope(event_id="evt-b", sequence_number=7)
            )
        session.rollback()

    return raised.value


def _primary_key_conflict(engine) -> IntegrityError:
    _store(engine, event_id="evt-pk", sequence_number=1)

    with Session(engine) as session:
        original = session.get(Event, "evt-pk")
        session.expunge(original)
        clone = Event(
            event_id="evt-pk",
            schema_version=original.schema_version,
            system_id=original.system_id,
            run_id=original.run_id,
            sequence_number=2,
            event_type=original.event_type,
            occurred_at=original.occurred_at,
            payload=original.payload,
        )
        session.add(clone)
        with pytest.raises(IntegrityError) as raised:
            session.flush()
        session.rollback()

    return raised.value


def _other_violation(engine) -> IntegrityError:
    with Session(engine) as session:
        session.add(
            Run(
                run_id="run-1",
                agent_id="agent-1",
                agent_version_id="av-1",
                status="running",
            )
        )
        with pytest.raises(IntegrityError) as raised:
            session.flush()
        session.rollback()

    return raised.value


def _event_ids(published, topic: str) -> list[str]:
    found: list[str] = []

    for item in published:
        if item["topic"] != topic:
            continue

        body = json.loads(item["value"])

        if topic == RETRY_TOPIC:
            original = base64.b64decode(body["original_value_base64"])
        elif topic == DLQ_TOPIC and body["event"] is not None:
            found.append(body["event"]["event_id"])
            continue
        elif topic == DLQ_TOPIC:
            original = base64.b64decode(body["raw"]["raw_payload_base64"])
        else:
            original = item["value"]

        found.append(json.loads(original)["event_id"])

    return found


def _stored(engine, event_id: str) -> Event | None:
    with Session(engine) as session:
        return session.get(Event, event_id)


def _fates(engine, producer: RecordingProducer, event_id: str) -> set[str]:
    fates = set()

    if _stored(engine, event_id) is not None:
        fates.add("stored")

    if event_id in _event_ids(producer.published, RETRY_TOPIC):
        fates.add("retry")

    if event_id in _event_ids(producer.published, DLQ_TOPIC):
        fates.add("dlq")

    return fates


def _dlq_failures(producer: RecordingProducer) -> list[dict]:
    return [
        json.loads(item["value"])["failure"]
        for item in producer.published
        if item["topic"] == DLQ_TOPIC
    ]


class StaleAllocation:
    def __init__(self, monkeypatch, stale_value: int) -> None:
        self.calls = 0
        original = EventRepository.next_sequence_number
        tracker = self

        def allocate(repository, run_id):
            tracker.calls += 1

            if tracker.calls == 1:
                return stale_value

            return original(repository, run_id)

        monkeypatch.setattr(EventRepository, "next_sequence_number", allocate)


def _forward_retries(producer: RecordingProducer) -> list[KafkaRecord]:
    retry_records = [
        KafkaRecord(
            topic=RETRY_TOPIC,
            partition=0,
            offset=index,
            value=item["value"],
            key=item["key"].decode("utf-8") if item["key"] else None,
            timestamp_ms=1_700_000_000_000,
            headers=item["headers"],
        )
        for index, item in enumerate(producer.published)
        if item["topic"] == RETRY_TOPIC
    ]
    forwarding = RecordingProducer()
    dispatcher = RetryDispatcher(
        producer=forwarding,
        main_topic=MAIN_TOPIC,
        dlq_topic=DLQ_TOPIC,
        max_attempts=3,
        clock=lambda: datetime.now(timezone.utc) + timedelta(days=1),
    )
    loop = RetryConsumerLoop(source=_NoSource(), dispatcher=dispatcher)

    for record in retry_records:
        assert loop.handle(record).action is DispatchAction.FORWARDED

    return [
        KafkaRecord(
            topic=MAIN_TOPIC,
            partition=0,
            offset=100 + index,
            value=item["value"],
            key=item["key"].decode("utf-8") if item["key"] else None,
            timestamp_ms=1_700_000_000_000,
            headers=item["headers"],
        )
        for index, item in enumerate(forwarding.published)
        if item["topic"] == MAIN_TOPIC
    ]


class _NoSource:
    def poll(self, timeout_s):
        return []

    def commit(self, positions):
        return None

    def seek(self, topic, partition, offset):
        return None

    def pause(self, topic, partition):
        return None

    def resume(self, topic, partition):
        return None

    def close(self):
        return None


def test_the_old_predicate_matched_every_sequence_conflict(engine, seeded):
    error = _sequence_conflict(engine)
    text = str(error).lower()

    assert "event_id" in text
    assert "unique constraint" in text
    assert "event_id" not in str(error.orig).lower()


def test_classifier_same_event_id_is_accepted(engine, seeded):
    decision = DeliveryClassifier().classify(_primary_key_conflict(engine))

    assert decision.action is DeliveryAction.ACCEPT


def test_classifier_supplied_sequence_conflict_goes_to_the_dlq(engine, seeded):
    error = _sequence_conflict(engine)
    envelope = _envelope(event_id="evt-b", sequence_number=7)

    decision = DeliveryClassifier().classify(error, event=envelope)

    assert decision.action is DeliveryAction.DLQ
    assert "sequence conflict" in decision.reason.lower()
    assert decision.code == SEQUENCE_CONFLICT_CODE


def test_classifier_sequence_conflict_without_context_goes_to_the_dlq(
    engine, seeded
):
    decision = DeliveryClassifier().classify(_sequence_conflict(engine))

    assert decision.action is DeliveryAction.DLQ
    assert decision.code == SEQUENCE_CONFLICT_CODE


def test_classifier_allocated_sequence_conflict_is_retried(engine, seeded):
    error = _sequence_conflict(engine)
    envelope = _envelope(event_id="evt-b")
    assert envelope.sequence_number is None

    decision = DeliveryClassifier().classify(error, event=envelope)

    assert decision.action is DeliveryAction.RETRY
    assert "sequence" in decision.reason.lower()


def test_classifier_other_integrity_violation_goes_to_the_dlq(engine, seeded):
    error = _other_violation(engine)
    assert "event_id" not in str(error.orig).lower()

    decision = DeliveryClassifier().classify(error, event=_envelope())

    assert decision.action is DeliveryAction.DLQ
    assert decision.reason == "Permanent constraint violation."
    assert decision.code is None


def test_consumer_redelivered_event_id_is_accepted_and_stored_once(engine, seeded):
    producer = RecordingProducer()
    record = make_record(valid_event_bytes(event_id="evt-1", sequence_number=3))

    first = db_support.build_db_consumer(engine, FakeConsumer(), producer).process(record)
    again = db_support.build_db_consumer(engine, FakeConsumer(), producer).process(record)

    assert first.action is DeliveryAction.ACCEPT
    assert again.action is DeliveryAction.ACCEPT
    assert again.committed is True
    assert db_support.count_events(engine) == 1
    assert producer.published == []
    assert _fates(engine, producer, "evt-1") == {"stored"}


def test_consumer_supplied_sequence_conflict_is_dead_lettered(engine, seeded):
    producer = RecordingProducer()
    consumer = FakeConsumer()
    sut = db_support.build_db_consumer(engine, consumer, producer)

    sut.process(make_record(valid_event_bytes(event_id="evt-1", sequence_number=5)))
    outcome = sut.process(
        make_record(valid_event_bytes(event_id="evt-2", sequence_number=5), offset=1)
    )

    assert outcome.action is DeliveryAction.DLQ
    assert outcome.committed is True
    (failure,) = _dlq_failures(producer)
    assert failure["code"] == SEQUENCE_CONFLICT_CODE
    assert failure["stage"] == "persistence"
    assert _fates(engine, producer, "evt-1") == {"stored"}
    assert _fates(engine, producer, "evt-2") == {"dlq"}


def test_consumer_allocated_sequence_conflict_is_retried_with_a_new_number(
    engine, seeded, monkeypatch
):
    producer = RecordingProducer()
    sut = db_support.build_db_consumer(engine, FakeConsumer(), producer)

    assert sut.process(make_record(valid_event_bytes(event_id="evt-1"))).action is (
        DeliveryAction.ACCEPT
    )
    assert _stored(engine, "evt-1").sequence_number == 1

    StaleAllocation(monkeypatch, stale_value=1)
    outcome = sut.process(make_record(valid_event_bytes(event_id="evt-2"), offset=1))

    assert outcome.action is DeliveryAction.RETRY
    assert outcome.committed is True
    assert _fates(engine, producer, "evt-2") == {"retry"}

    (forwarded,) = _forward_retries(producer)
    after_retry = db_support.build_db_consumer(
        engine, FakeConsumer(), RecordingProducer()
    ).process(forwarded)

    assert after_retry.action is DeliveryAction.ACCEPT
    assert _stored(engine, "evt-2").sequence_number == 2
    assert _stored(engine, "evt-1").sequence_number == 1


def test_consumer_other_integrity_violation_is_dead_lettered(engine, seeded):
    producer = RecordingProducer()
    consumer = FakeConsumer()
    sut = db_support.build_db_consumer(engine, consumer, producer)

    def duplicate_run(session):
        class Router:
            def route(self, event):
                session.add(
                    Run(
                        run_id=event.run_id,
                        agent_id="agent-1",
                        agent_version_id="av-1",
                        status="running",
                    )
                )
                session.flush()

        return Router()

    sut._handler_factory = duplicate_run
    outcome = sut.process(make_record(valid_event_bytes(event_id="evt-9")))

    assert outcome.action is DeliveryAction.DLQ
    (failure,) = _dlq_failures(producer)
    assert failure["code"] == "INTEGRITYERROR"
    assert _fates(engine, producer, "evt-9") == {"dlq"}


def test_retry_consumer_supplied_conflict_on_a_retried_record_is_dead_lettered(
    engine, seeded
):
    _store(engine, event_id="evt-1", sequence_number=4)
    producer = RecordingProducer()
    sut = db_support.build_db_consumer(engine, FakeConsumer(), producer)
    record = make_record(
        valid_event_bytes(event_id="evt-2", sequence_number=4),
        headers={"attempt": "1"},
    )

    outcome = sut.process(record)

    assert outcome.action is DeliveryAction.DLQ
    assert _dlq_failures(producer)[0]["code"] == SEQUENCE_CONFLICT_CODE
    assert _fates(engine, producer, "evt-2") == {"dlq"}


def test_retry_consumer_second_lost_race_is_retried_again(
    engine, seeded, monkeypatch
):
    _store(engine, event_id="evt-1")
    _store(engine, event_id="evt-2")
    producer = RecordingProducer()
    sut = db_support.build_db_consumer(engine, FakeConsumer(), producer)

    StaleAllocation(monkeypatch, stale_value=2)
    first = sut.process(make_record(valid_event_bytes(event_id="evt-3"), offset=2))
    assert first.action is DeliveryAction.RETRY

    (forwarded,) = _forward_retries(producer)
    assert forwarded.headers["attempt"] == "1"

    monkeypatch.undo()
    StaleAllocation(monkeypatch, stale_value=1)
    retried_producer = RecordingProducer()
    second = db_support.build_db_consumer(
        engine, FakeConsumer(), retried_producer
    ).process(forwarded)

    assert second.action is DeliveryAction.RETRY
    assert second.attempt == 2
    assert _fates(engine, retried_producer, "evt-3") == {"retry"}

    (forwarded_again,) = _forward_retries(retried_producer)
    third = db_support.build_db_consumer(
        engine, FakeConsumer(), RecordingProducer()
    ).process(forwarded_again)

    assert third.action is DeliveryAction.ACCEPT
    assert _stored(engine, "evt-3").sequence_number == 3


@pytest.mark.parametrize(
    "case",
    ["same_event_id", "supplied_conflict", "allocated_conflict", "other_violation"],
)
def test_no_event_is_ever_lost(engine, seeded, monkeypatch, case):
    producer = RecordingProducer()
    sut = db_support.build_db_consumer(engine, FakeConsumer(), producer)
    sut.process(make_record(valid_event_bytes(event_id="evt-1", sequence_number=1)))

    if case == "same_event_id":
        record = make_record(valid_event_bytes(event_id="evt-1", sequence_number=1))
        target = "evt-1"
    elif case == "supplied_conflict":
        record = make_record(valid_event_bytes(event_id="evt-2", sequence_number=1))
        target = "evt-2"
    elif case == "allocated_conflict":
        StaleAllocation(monkeypatch, stale_value=1)
        record = make_record(valid_event_bytes(event_id="evt-2"))
        target = "evt-2"
    else:
        def duplicate_run(session):
            class Router:
                def route(self, event):
                    session.add(
                        Run(
                            run_id=event.run_id,
                            agent_id="agent-1",
                            agent_version_id="av-1",
                            status="running",
                        )
                    )
                    session.flush()

            return Router()

        sut._handler_factory = duplicate_run
        record = make_record(valid_event_bytes(event_id="evt-2"))
        target = "evt-2"

    sut.process(record)

    assert len(_fates(engine, producer, target)) == 1, _fates(engine, producer, target)
