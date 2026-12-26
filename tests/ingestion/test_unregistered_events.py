"""A namespaced type the platform does not know is stored, marked and has no effect."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.event_router import MissingRouteError, build_event_router
from ai_eval_platform.ingestion.event_validator import (
    EVENT_MODELS,
    EventValidator,
    ValidationCode,
    ValidationFailure,
    ValidationSuccess,
)
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.unregistered_events import UnregisteredEvent
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import (
    Event,
    EventObservation,
    PersistedEvidenceRecord,
    PersistedSignal,
    Run,
)
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record
from tests.ingestion.gap_support import (
    AGENT,
    WORKER,
    codes,
    consumer_for,
    document,
    encoded,
    gap_engine,
    gaps,
    store,
)

NAME = "demo-agent.cache_hit"
SECRET = "never-in-the-ledger"


def unknown(event_id="u-1", event_type=NAME, **overrides):
    return document(event_id, event_type, {"free": SECRET}, **overrides)


def _count(engine, model):
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model))


def test_the_locked_types_and_payloads_are_unchanged():
    assert len(EventType) == 33
    assert set(EVENT_MODELS) == set(EventType)
    assert UnregisteredEvent not in EVENT_MODELS.values()


@pytest.mark.parametrize(
    "event_type", [NAME, "a.run_started", "agent_1.group.step", "a." + "n" * 148]
)
def test_a_namespaced_type_is_accepted_from_schema_1_1(event_type):
    for version in ("1.1", "1.2", "2.0"):
        result = EventValidator().validate(
            encoded(unknown(event_type=event_type, schema_version=version))
        )
        assert isinstance(result, ValidationSuccess)
        assert result.event.event_type == event_type
        assert result.event.payload == {"free": SECRET}


@pytest.mark.parametrize(
    "overrides",
    [
        {"event_type": "cache_hit"},
        {"event_type": ".cache_hit"},
        {"event_type": "demo-agent."},
        {"event_type": "demo agent.cache_hit"},
        {"event_type": "demo-agent.cache_hit\n"},
        {"event_type": "a." + "n" * 149},
        {"event_type": 7},
        {"schema_version": "1.0", "producer_id": None, "evidence_basis": None},
        {"producer_id": None},
        {"evidence_basis": None},
        {"extra_field": 1},
        {"payload": "text"},
    ],
)
def test_anything_else_is_refused_as_today(overrides):
    item = {**unknown(), **overrides}
    present = {key: value for key, value in item.items() if value is not None}
    result = EventValidator().validate(encoded(present))
    assert isinstance(result, ValidationFailure)
    assert result.code is ValidationCode.INVALID_ENVELOPE
    assert SECRET not in result.message


def test_an_unsupported_schema_version_is_still_reported_first():
    result = EventValidator(supported_schema_versions={"1.0"}).validate(encoded(unknown()))
    assert result.code is ValidationCode.UNSUPPORTED_SCHEMA_VERSION


def test_it_is_stored_and_marked_and_projects_nothing(gap_engine):
    source, producer = FakeConsumer(), RecordingProducer()
    outcome = consumer_for(gap_engine, source, producer).process(
        make_record(encoded(unknown(sequence_number=1)))
    )

    assert (outcome.action.value, outcome.committed) == ("accept", True)
    assert producer.published == []
    with Session(gap_engine) as session:
        row = session.get(Event, "u-1")
        assert (row.event_type, row.registration, row.tenant_id) == (NAME, "UNREGISTERED", "t-1")
    for model in (EventObservation, PersistedSignal, PersistedEvidenceRecord):
        assert _count(gap_engine, model) == 0


def test_a_core_event_is_not_marked_and_still_projects(gap_engine):
    store(gap_engine, document("m-1"))
    with Session(gap_engine) as session:
        assert session.get(Event, "m-1").registration is None
    assert _count(gap_engine, EventObservation) == 1
    assert _count(gap_engine, PersistedSignal) == 0
    assert _count(gap_engine, PersistedEvidenceRecord) >= 1


def test_the_gap_holds_no_producer_supplied_name_and_a_redelivery_adds_nothing(gap_engine):
    source, producer = FakeConsumer(), RecordingProducer()
    consumer = consumer_for(gap_engine, source, producer)
    for _ in range(2):
        assert consumer.process(make_record(encoded(unknown()))).action.value == "accept"

    (row,) = gaps(gap_engine)
    assert (row.kind, row.code, row.source_key) == (
        "EVENT_UNREGISTERED",
        "NAMESPACED_TYPE",
        "u-1",
    )
    assert (row.run_id, row.agent_version_id, row.tenant_id) == ("run-1", "av-t-1", "t-1")
    text = json.dumps([str(value) for value in vars(row).values()])
    assert "cache_hit" not in text and SECRET not in text
    assert _count(gap_engine, Event) == 1


def test_it_takes_part_in_identity(gap_engine):
    source, producer = FakeConsumer(), RecordingProducer()
    consumer = consumer_for(gap_engine, source, producer)
    consumer.process(make_record(encoded(unknown())))
    changed = document("u-1", NAME, {"free": "other"})

    assert consumer.process(make_record(encoded(changed))).action.value == "dlq"
    (sent,) = producer.payloads()
    assert sent["failure"]["code"] == "EVENT_ID_CONFLICT"
    assert sent["event"]["event_type"] == NAME


def test_it_takes_part_in_sequence_order_and_completeness(gap_engine):
    store(gap_engine, document("m-1"), unknown("u-2"), document("m-3"))
    with Session(gap_engine) as session:
        rows = EventRepository(session).list_for_run("run-1")
        assert [(row.event_id, row.sequence_number) for row in rows] == [
            ("m-1", 1),
            ("u-2", 2),
            ("m-3", 3),
        ]

    store(
        gap_engine,
        document(
            "end",
            "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {AGENT: 3, WORKER: 1}},
            producer_id=WORKER,
            evidence_basis="OBSERVED",
        ),
    )
    with Session(gap_engine) as session:
        assert session.get(Run, "run-1").completeness == "COMPLETE"

    store(gap_engine, unknown("u-3", sequence_number=2))
    with Session(gap_engine) as session:
        assert session.get(Run, "run-1").completeness == "CONTRADICTORY"


def test_a_type_registered_in_the_profile_is_stored_the_same_way(gap_engine):
    with Session(gap_engine) as session:
        AgentProfileRepository(session).create(
            "av-t-1",
            AgentProfile(
                profile_version="7",
                visibility_level="V2",
                registered_event_types=(NAME,),
            ),
        )
        session.commit()
    store(gap_engine, unknown())

    with Session(gap_engine) as session:
        assert session.get(Event, "u-1").registration == "UNREGISTERED"
    assert _count(gap_engine, EventObservation) == 0
    (row,) = gaps(gap_engine)
    assert (row.kind, row.profile_version) == ("EVENT_UNREGISTERED", "7")


def test_an_unknown_field_list_in_a_free_payload_is_not_read(gap_engine):
    store(gap_engine, document("u-9", NAME, {"unknown_fields": ["model_id"], "model_id": None}))
    assert codes(gap_engine, "FIELD_MISSING") == []


def test_a_router_without_the_handler_refuses_instead_of_dropping():
    class Refuse:
        def handle(self, event):
            raise AssertionError("a core handler must not receive it")

    router = build_event_router(Refuse(), Refuse(), Refuse(), Refuse(), Refuse())
    event = EventValidator().validate(encoded(unknown())).event
    with pytest.raises(MissingRouteError) as refused:
        router.route(event)
    assert NAME not in str(refused.value)
