"""Sequence conflicts on real PostgreSQL: constraint name, classification, race.

Migration 0024 retired ``uq_event_run_sequence``. The classifier tests restore
that unique index on a freshly migrated database, so their ``IntegrityError``
objects still come from real inserts and prove how a pre-0024 database is
classified. The consumer tests run on the 0024 schema: a reused number keeps
both events and marks the run ``CONTRADICTORY``. The race runs two real
consumers in two threads, each with its own session, released together just
before the run lock; the lock gives them distinct numbers.
"""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.delivery_classifier import (
    EVENT_SEQUENCE_CONSTRAINT,
    SEQUENCE_CONFLICT_CODE,
    DeliveryAction,
    DeliveryClassifier,
    violated_constraint,
)
from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationSuccess,
)
from ai_eval_platform.storage.models import Agent, AgentVersion, Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion import test_ingestion_db as db_support
from tests.ingestion import test_sequence_conflict as sqlite_cases
from tests.ingestion.conftest import (
    FakeConsumer,
    RecordingProducer,
    make_record,
    valid_event_bytes,
)
from tests.integration.postgres_support import (
    apply_migrations,
    fresh_database,
    requires_postgres,
)

pytestmark = requires_postgres


@pytest.fixture()
def engine():
    with fresh_database("ai_eval_seq") as url:
        apply_migrations(url)
        eng = create_engine(url, future=True, pool_size=5)
        with Session(eng) as session:
            session.add(Agent(agent_id="agent-1", name="agent-1"))
            session.flush()
            session.add(
                AgentVersion(
                    agent_version_id="av-1", agent_id="agent-1", version="1.0.0"
                )
            )
            session.flush()
            session.add(
                Run(
                    run_id="run-1",
                    agent_id="agent-1",
                    agent_version_id="av-1",
                    status="running",
                )
            )
            session.commit()
        try:
            yield eng
        finally:
            eng.dispose()


def _envelope(**overrides):
    result = EventValidator().validate(valid_event_bytes(**overrides))
    assert isinstance(result, ValidationSuccess), result
    return result.event


def _store(engine, **overrides) -> None:
    with Session(engine) as session:
        EventRepository(session).insert_from_envelope(_envelope(**overrides))
        session.commit()


def _restore_retired_constraint(engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(
            f"CREATE UNIQUE INDEX {EVENT_SEQUENCE_CONSTRAINT} "
            "ON events (run_id, sequence_number)"
        )


def _completeness(engine):
    with Session(engine) as session:
        return session.get(Run, "run-1").completeness


def _sequence_conflict(engine) -> IntegrityError:
    _restore_retired_constraint(engine)
    _store(engine, event_id="evt-a", sequence_number=7)

    with Session(engine) as session:
        with pytest.raises(IntegrityError) as raised:
            EventRepository(session).insert_from_envelope(
                _envelope(event_id="evt-b", sequence_number=7)
            )
        session.rollback()

    return raised.value


def test_the_driver_names_the_constraint_and_the_old_predicate_matched(engine):
    error = _sequence_conflict(engine)
    text = str(error).lower()

    assert error.orig.diag.constraint_name == EVENT_SEQUENCE_CONSTRAINT
    assert violated_constraint(error) == EVENT_SEQUENCE_CONSTRAINT
    assert "event_id" in text
    assert "unique constraint" in text or "duplicate" in text


def test_a_supplied_sequence_conflict_is_classified_dlq(engine):
    error = _sequence_conflict(engine)

    decision = DeliveryClassifier().classify(
        error, event=_envelope(event_id="evt-b", sequence_number=7)
    )

    assert decision.action is DeliveryAction.DLQ
    assert decision.code == SEQUENCE_CONFLICT_CODE


def test_an_allocated_sequence_conflict_is_classified_retry(engine):
    error = _sequence_conflict(engine)

    decision = DeliveryClassifier().classify(error, event=_envelope(event_id="evt-b"))

    assert decision.action is DeliveryAction.RETRY


def test_another_constraint_is_classified_dlq(engine):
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

    assert raised.value.orig.diag.constraint_name == "runs_pkey"
    decision = DeliveryClassifier().classify(raised.value, event=_envelope())
    assert decision.action is DeliveryAction.DLQ
    assert decision.code is None


def test_the_consumer_stores_a_redelivered_event_once(engine):
    producer = RecordingProducer()
    record = make_record(valid_event_bytes(event_id="evt-1", sequence_number=3))

    for _ in range(2):
        outcome = db_support.build_db_consumer(engine, FakeConsumer(), producer).process(
            record
        )
        assert outcome.action is DeliveryAction.ACCEPT

    with Session(engine) as session:
        assert session.query(Event).count() == 1
    assert producer.published == []


def test_the_consumer_keeps_both_events_of_a_supplied_sequence_conflict(engine):
    producer = RecordingProducer()
    sut = db_support.build_db_consumer(engine, FakeConsumer(), producer)

    sut.process(make_record(valid_event_bytes(event_id="evt-1", sequence_number=5)))
    outcome = sut.process(
        make_record(valid_event_bytes(event_id="evt-2", sequence_number=5), offset=1)
    )

    assert outcome.action is DeliveryAction.ACCEPT
    assert sqlite_cases._dlq_failures(producer) == []
    assert sqlite_cases._fates(engine, producer, "evt-1") == {"stored"}
    assert sqlite_cases._fates(engine, producer, "evt-2") == {"stored"}
    assert _completeness(engine) == "CONTRADICTORY"


def test_two_concurrent_sessions_are_both_stored_with_distinct_numbers(
    engine, monkeypatch
):
    barrier = threading.Barrier(2, timeout=30)
    original = EventRepository.lock_run

    def wait_then_lock(repository, run_id):
        barrier.wait()
        return original(repository, run_id)

    monkeypatch.setattr(EventRepository, "lock_run", wait_then_lock)

    producers = {"evt-x": RecordingProducer(), "evt-y": RecordingProducer()}
    outcomes: dict[str, object] = {}
    errors: list[BaseException] = []

    def deliver(event_id: str, offset: int) -> None:
        try:
            sut = db_support.build_db_consumer(
                engine, FakeConsumer(), producers[event_id]
            )
            outcomes[event_id] = sut.process(
                make_record(valid_event_bytes(event_id=event_id), offset=offset)
            )
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=deliver, args=("evt-x", 0)),
        threading.Thread(target=deliver, args=("evt-y", 1)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    actions = sorted(outcome.action.value for outcome in outcomes.values())
    assert actions == ["accept", "accept"]

    for event_id, producer in producers.items():
        assert sqlite_cases._fates(engine, producer, event_id) == {"stored"}

    with Session(engine) as session:
        numbers = sorted(
            session.get(Event, event_id).sequence_number for event_id in producers
        )
    assert numbers == [1, 2]
    assert _completeness(engine) is None

