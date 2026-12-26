"""A stored event says what happened; it no longer creates a base signal."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai_eval_platform.monitoring.observations.projector import project_event
from ai_eval_platform.monitoring.persistence import signal_to_record
from ai_eval_platform.monitoring_integration import (
    persist_signal_evidence,
    persisted_signal_from_record,
)
from ai_eval_platform.storage.models import (
    Event,
    EventObservation,
    PersistedEvidenceRecord,
    PersistedSignal,
)
from ai_eval_platform.storage.repositories import EventRepository, PersistedSignalRepository

from tests.ingestion.gap_support import document, gap_engine, store


def _count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def _event(event_id, number):
    return Event(
        event_id=event_id, schema_version="1.0", system_id="s", run_id="run-1",
        sequence_number=number, event_type="model_called", payload={"model_id": "m"},
    )


def test_every_way_to_store_an_event_keeps_the_observation_and_creates_no_signal(gap_engine):
    store(gap_engine, document("a"), document("b"))
    with Session(gap_engine) as session:
        repository = EventRepository(session)
        repository.create(_event("c", 11))
        repository.create_many([_event("d", 12), _event("e", 13)])
        repository.insert_ignore_duplicates([_event("f", 14)])
        session.commit()

        assert _count(session, Event) == _count(session, EventObservation) == 6
        assert _count(session, PersistedSignal) == 0
        assert set(session.scalars(select(PersistedEvidenceRecord.source))) == {"event"}


def test_an_existing_base_signal_stays_readable_after_a_redelivery(gap_engine):
    store(gap_engine, document("a"))
    with Session(gap_engine) as session:
        event = session.get(Event, "a")
        _observation, signal = project_event(event, agent_id="agent-t-1")
        row = persisted_signal_from_record(signal_to_record(signal))
        PersistedSignalRepository(session).insert_ignore_duplicates([row])
        persist_signal_evidence(session, [row])
        session.commit()

    store(gap_engine, document("a"), document("b"))
    with Session(gap_engine) as session:
        (stored,) = PersistedSignalRepository(session).list_for_run("run-1")
        assert (stored.origin, stored.source_event_id) == ("base_observation", "a")
        assert _count(session, PersistedSignal) == 1
        assert _count(session, EventObservation) == 2
        window = PersistedSignalRepository(session).list_for_window(
            "agent-t-1", datetime(2020, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1, tzinfo=timezone.utc)
        )
        assert [item.signal_id for item in window] == [stored.signal_id]
