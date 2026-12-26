"""Contract 10.4: nothing is cut silently, and the count is a stored number."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import event as sa_event, select
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.event_identity import EventIdentityConflictError
from ai_eval_platform.storage.event_limits import (
    EVENT_LIMIT_CODE,
    PAYLOAD_LIMIT_CODE,
    EventLimitExceededError,
    payload_size,
)
from ai_eval_platform.storage.models import Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.gap_support import AGENT, WORKER, codes, document, encoded, gap_engine, store

SECRET = "never-in-the-error"


def limit(engine, version="1", **limits):
    with Session(engine) as session:
        AgentProfileRepository(session).create(
            "av-t-1", AgentProfile(profile_version=version, visibility_level="V1", limits=limits)
        )
        session.commit()


def refused(engine, item):
    with pytest.raises(EventLimitExceededError) as caught:
        store(engine, item)
    with Session(engine) as session:
        EventRepository(session).mark_limit_refusal(caught.value.run_id)
        session.commit()
    return caught.value


def run_row(engine, run_id="run-1"):
    with Session(engine) as session:
        return session.execute(
            select(Run.event_count, Run.events_refused_by_limit, Run.completeness).where(Run.run_id == run_id)
        ).one()


def ids(engine):
    with Session(engine) as session:
        return set(session.scalars(select(Event.event_id)))


def started(**overrides):
    return document("start", "run_started", {}, producer_id=WORKER, sequence_number=1, **overrides)


def final(last, **overrides):
    return document(
        "final", "run_completed", {"stop_reason": "COMPLETED", "last_sequence": last},
        producer_id=WORKER, sequence_number=2, **overrides,
    )


def test_the_event_after_the_last_allowed_one_is_refused_with_its_own_code(gap_engine):
    limit(gap_engine, max_events=2)
    store(gap_engine, started(), document("a", sequence_number=1), document("b", "demo.x", {}, sequence_number=2))
    error = refused(gap_engine, document("c", sequence_number=3, payload={"model_id": SECRET}))

    assert (error.code, error.run_id) == (EVENT_LIMIT_CODE, "run-1")
    assert SECRET not in str(error) and "'c'" not in str(error)
    assert ids(gap_engine) == {"start", "a", "b"}
    assert run_row(gap_engine)[:2] == (2, True)


def test_the_payload_is_measured_exactly_as_the_producer_sent_it(gap_engine):
    payload = {"model_id": "mé"}
    size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert payload_size(payload) == size
    limit(gap_engine, max_payload_bytes=size)
    store(gap_engine, document("fits", payload=payload))
    error = refused(gap_engine, document("big", payload={"model_id": "mé!"}))
    assert error.code == PAYLOAD_LIMIT_CODE
    assert ids(gap_engine) == {"fits"}
    unregistered = refused(gap_engine, document("u", "demo.x", {"model_id": "mé!"}))
    assert unregistered.code == PAYLOAD_LIMIT_CODE


def test_a_payload_with_a_lone_surrogate_is_measured_not_a_crash():
    assert payload_size({"k": "\ud800"}) > 0


def test_worker_lifecycle_events_are_never_refused_and_do_not_count(gap_engine):
    limit(gap_engine, max_events=1, max_payload_bytes=1)
    store(gap_engine, started())
    assert run_row(gap_engine) == (0, False, None)
    refused(gap_engine, document("a"))
    store(gap_engine, final({WORKER: 2}))
    assert ids(gap_engine) == {"start", "final"}


@pytest.mark.parametrize("item", [
    document("x", "run_started", {}, producer_id=AGENT),
    document("x", producer_id=WORKER),
])
def test_only_the_worker_and_only_its_lifecycle_types_are_exempt(gap_engine, item):
    limit(gap_engine, max_payload_bytes=1)
    refused(gap_engine, item)


@pytest.mark.parametrize("refusal_first", [True, False])
def test_a_run_that_lost_an_event_to_a_limit_is_incomplete_whatever_came_first(gap_engine, refusal_first):
    limit(gap_engine, max_events=1)
    store(gap_engine, started(), document("a", sequence_number=1))
    last = final({WORKER: 2, AGENT: 1})
    lost = document("b", sequence_number=2)
    if refusal_first:
        refused(gap_engine, lost)
        assert run_row(gap_engine).completeness is None
        store(gap_engine, last)
    else:
        store(gap_engine, last)
        assert run_row(gap_engine).completeness == "COMPLETE"
        refused(gap_engine, lost)
    assert run_row(gap_engine).completeness == "INCOMPLETE"
    assert codes(gap_engine, "RUN_INCOMPLETE") == ["EVENTS_REFUSED_BY_LIMIT"]


def test_a_refusal_beats_unknown_and_never_hides_a_contradiction(gap_engine):
    limit(gap_engine, max_events=1)
    store(gap_engine, started(), document("a", sequence_number=1))
    refused(gap_engine, document("b", sequence_number=2))
    store(gap_engine, final({WORKER: 2}))
    assert run_row(gap_engine).completeness == "INCOMPLETE"
    store(gap_engine, document("again", "run_failed", {"stop_reason": "TIMEOUT"}, producer_id=WORKER, sequence_number=3))
    assert run_row(gap_engine).completeness == "CONTRADICTORY"


def test_a_redelivery_at_the_limit_is_still_a_redelivery(gap_engine):
    store(gap_engine, document("a", payload={"model_id": "long enough"}))
    limit(gap_engine, max_events=1, max_payload_bytes=2)
    store(gap_engine, document("a", payload={"model_id": "long enough"}))
    with pytest.raises(EventIdentityConflictError):
        store(gap_engine, document("a", payload={"model_id": "other"}))
    assert run_row(gap_engine)[:2] == (1, False)


def test_events_stored_before_the_profile_are_counted(gap_engine):
    store(gap_engine, *(document(f"e{n}") for n in range(3)))
    limit(gap_engine, max_events=4)
    store(gap_engine, document("e3"))
    assert refused(gap_engine, document("e4")).code == EVENT_LIMIT_CODE


def test_every_way_to_store_an_event_is_counted_once(gap_engine):
    def row(event_id, number):
        return Event(event_id=event_id, system_id="s", run_id="run-1", sequence_number=number,
                     event_type="model_called", payload={})

    with Session(gap_engine) as session:
        repository = EventRepository(session)
        repository.create(row("a", 1))
        repository.create_many([row("b", 2), row("c", 3)])
        repository.insert_ignore_duplicates([row("c", 3), row("d", 4)])
        session.commit()
    store(gap_engine, document("e"), document("e"))
    assert run_row(gap_engine).event_count == 5


@pytest.mark.parametrize("profile", [None, {}, {"max_steps": 1}])
def test_a_run_without_a_profile_or_a_limit_behaves_as_before(gap_engine, profile):
    if profile is not None:
        limit(gap_engine, **profile)
    store(gap_engine, *(document(f"e{n}", payload={"model_id": "m" * 5000}) for n in range(20)))
    assert run_row(gap_engine) == (20, False, None)


def test_the_newest_profile_decides(gap_engine):
    limit(gap_engine, "1", max_events=1)
    store(gap_engine, document("a"))
    limit(gap_engine, "2", max_events=2)
    store(gap_engine, document("b"))
    refused(gap_engine, document("c"))


def test_the_statements_per_insert_do_not_grow_with_the_run(gap_engine):
    limit(gap_engine, max_events=500, max_payload_bytes=10_000)
    counts = []
    for number in range(1, 61):
        seen = []
        listener = lambda *args: seen.append(args[2])
        sa_event.listen(gap_engine, "before_cursor_execute", listener)
        store(gap_engine, document(f"e{number}", sequence_number=number))
        sa_event.remove(gap_engine, "before_cursor_execute", listener)
        counts.append(len(seen))
        assert not any("count(" in statement.lower() for statement in seen)
    assert len(set(counts)) == 1


def test_a_refusal_rolls_back_only_its_own_event(gap_engine):
    limit(gap_engine, max_events=1)
    with Session(gap_engine) as session:
        repository = EventRepository(session)
        repository.insert_from_envelope(EventValidator().validate(encoded(document("a"))).event)
        with pytest.raises(EventLimitExceededError):
            repository.insert_from_envelope(EventValidator().validate(encoded(document("b"))).event)
        session.commit()
    assert ids(gap_engine) == {"a"}
