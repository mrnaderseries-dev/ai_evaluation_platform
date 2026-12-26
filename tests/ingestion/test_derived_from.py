"""derived_from on the envelope: accepted, stored, compared, and without any effect."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.event_validator import EventValidator, ValidationFailure, ValidationSuccess
from ai_eval_platform.schemas.events.common import AIEvent
from ai_eval_platform.storage.event_dependencies import DependencyLink, event_dependencies
from ai_eval_platform.storage.event_identity import EventIdentityConflictError
from ai_eval_platform.storage.models import Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record
from tests.ingestion.gap_support import AGENT, WORKER, consumer_for, document, encoded, gap_engine, gaps, store

SECRET = "id-never-printed"


def stored(engine, event_id):
    with Session(engine) as session:
        return session.get(Event, event_id).derived_from


@pytest.mark.parametrize("name", ["model_called", "demo.step"])
@pytest.mark.parametrize("value", [[], ["a"], [f"e{n}" for n in range(50)]])
def test_core_and_unregistered_events_carry_it_from_schema_1_1(gap_engine, name, value):
    store(gap_engine, document("x", name, None if name == "model_called" else {}, derived_from=value))
    assert stored(gap_engine, "x") == value


@pytest.mark.parametrize("name", ["model_called", "demo.step"])
@pytest.mark.parametrize("value", [
    [f"e{n}" for n in range(51)], [SECRET, SECRET], ["x" + SECRET], ["a", ""], [7], [None], SECRET, {"a": SECRET}, 5,
])
def test_a_broken_list_is_refused_and_no_id_is_printed(name, value):
    event_id = "x" + SECRET
    result = EventValidator().validate(encoded(document(event_id, name, derived_from=value)))
    assert isinstance(result, ValidationFailure)
    assert SECRET not in result.message
    with pytest.raises(ValidationError) as caught:
        AIEvent.model_validate(document(event_id, derived_from=value))
    assert SECRET not in str(caught.value)


def test_schema_1_0_does_not_carry_it_but_null_means_not_reported():
    old = dict(schema_version="1.0", producer_id=None, evidence_basis=None)
    assert isinstance(EventValidator().validate(encoded(document("x", derived_from=["a"], **old))), ValidationFailure)
    assert isinstance(EventValidator().validate(encoded(document("x", derived_from=[], **old))), ValidationFailure)
    explicit = {**document("x", **old), "derived_from": None}
    assert isinstance(EventValidator().validate(encoded(explicit)), ValidationSuccess)


def test_absent_and_null_are_not_reported_and_an_empty_list_is_used_nothing(gap_engine):
    store(gap_engine, document("absent"), {**document("null"), "derived_from": None}, document("none", derived_from=[]))
    with Session(gap_engine) as session:
        assert dict(session.execute(text("SELECT event_id, derived_from IS NULL FROM events")).all()) == {
            "absent": 1, "null": 1, "none": 0,
        }
        result = event_dependencies(session.scalars(select(Event)).all())
    assert (result.not_reported, result.used_nothing) == (("absent", "null"), ("none",))


@pytest.mark.parametrize(("first", "second"), [
    (None, []), ([], None), ([], ["a"]), (["a"], ["a", "b"]), (["a"], None),
])
def test_it_is_part_of_the_identity(gap_engine, first, second):
    store(gap_engine, document("x", derived_from=first))
    store(gap_engine, document("x", derived_from=first))
    with pytest.raises(EventIdentityConflictError) as caught:
        store(gap_engine, document("x", derived_from=second))
    assert caught.value.fields == ("derived_from",)


def test_a_source_that_comes_later_or_never_delays_nothing(gap_engine):
    source, producer = FakeConsumer(), RecordingProducer()
    consumer = consumer_for(gap_engine, source, producer)
    raw = encoded(document("answer", derived_from=["tool", "gone"]))
    assert consumer.process(make_record(raw)).action.value == "accept"
    store(gap_engine, document("tool"))
    assert producer.published == [] and gaps(gap_engine) == []
    with Session(gap_engine) as session:
        result = event_dependencies(EventRepository(session).list_for_run("run-1"))
    assert result.links == (DependencyLink("answer", "tool"),)
    assert result.not_found == (DependencyLink("answer", "gone"),)


def test_it_moves_neither_the_order_nor_the_completeness(gap_engine):
    def run(run_id, derived):
        items = [
            document(f"{run_id}-{n}", sequence_number=n, run_id=run_id,
                     derived_from=[f"{run_id}-{n + 1}"] if derived else None)
            for n in (1, 2, 3)
        ]
        store(gap_engine, *items, document(
            f"{run_id}-end", "run_completed", {"stop_reason": "COMPLETED", "last_sequence": {AGENT: 3, WORKER: 1}},
            producer_id=WORKER, sequence_number=1, run_id=run_id,
            derived_from=["nowhere"] if derived else None,
        ))
        with Session(gap_engine) as session:
            order = [event.event_id[len(run_id):] for event in EventRepository(session).list_for_run(run_id)]
            return order, session.get(Run, run_id).completeness

    assert run("run-1", False) == run("run-2", True)
    assert gaps(gap_engine) == []
