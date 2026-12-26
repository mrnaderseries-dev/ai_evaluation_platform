"""Gaps of stored events, run completeness causes and the totals query."""

from __future__ import annotations

import itertools
import logging
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event as sa_event, text
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.storage.completeness import compute_completeness
from ai_eval_platform.storage.coverage_gaps import (
    CoverageGapRepository,
    GapKind,
    GapOccurrence,
)
from ai_eval_platform.storage.models import Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.gap_support import (
    AGENT,
    WORKER,
    codes,
    document,
    encoded,
    gap_engine,
    gaps,
    seed,
    store,
)

T0 = datetime(2026, 12, 26, tzinfo=timezone.utc)


def started(event_id, producer=WORKER, number=1, **payload):
    return document(
        event_id, "run_started", payload, producer_id=producer, evidence_basis="OBSERVED",
        sequence_number=number,
    )


def ended(event_id, last, number, event_type="run_completed"):
    reason = "COMPLETED" if event_type == "run_completed" else "AGENT_ERROR"
    return document(
        event_id, event_type, {"stop_reason": reason, "last_sequence": last},
        producer_id=WORKER, evidence_basis="OBSERVED", sequence_number=number,
    )


def completeness(engine, run_id="run-1"):
    with Session(engine) as session:
        return session.get(Run, run_id).completeness


def test_declared_unknown_fields_become_one_gap_each(gap_engine):
    store(
        gap_engine,
        started("s-1", unknown_fields=["prompt_version", "code_hash"]),
        document(
            "c-1",
            "context_assembled",
            {
                "context_id": "c",
                "query_text": "private question",
                "resources": [
                    {"resource_id": "a", "resource_type": None, "unknown_fields": ["resource_type"]},
                    {"resource_id": "b", "resource_type": None, "unknown_fields": ["resource_type"]},
                ],
                "resource_count": 2,
                "token_count": None,
                "unknown_fields": ["token_count"],
            },
        ),
    )
    rows = gaps(gap_engine)
    assert {row.kind for row in rows} == {"FIELD_MISSING"}
    assert [(row.code, row.source_key) for row in rows] == [
        ("context_assembled.resources.resource_type", "c-1"),
        ("context_assembled.token_count", "c-1"),
        ("run_started.code_hash", "s-1"),
        ("run_started.prompt_version", "s-1"),
    ]


def test_a_legacy_unknown_field_name_outside_the_schema_is_not_copied(gap_engine):
    store(
        gap_engine,
        document(
            "c-1",
            "context_assembled",
            {"context_id": "c", "resources": [], "resource_count": 0,
             "unknown_fields": ["token_count", "private-name"]},
            schema_version="1.0", producer_id=None, evidence_basis=None,
        ),
    )
    assert codes(gap_engine, "FIELD_MISSING") == ["context_assembled.token_count"]


def test_two_run_started_events_are_contradictory_before_and_after_the_final(gap_engine):
    store(gap_engine, started("s-1"))
    assert completeness(gap_engine) is None
    store(gap_engine, started("s-2", producer=AGENT))
    assert completeness(gap_engine) == "CONTRADICTORY"
    store(gap_engine, ended("end", {WORKER: 2, AGENT: 1}, 2))
    assert completeness(gap_engine) == "CONTRADICTORY"
    assert codes(gap_engine, "RUN_CONTRADICTORY") == ["MULTIPLE_RUN_STARTED"]


def test_a_second_run_started_after_the_final_is_contradictory(gap_engine):
    store(gap_engine, started("s-1"), ended("end", {WORKER: 2, AGENT: 1}, 2))
    store(gap_engine, started("s-2", producer=AGENT))
    assert completeness(gap_engine) == "CONTRADICTORY"
    assert codes(gap_engine, "RUN_CONTRADICTORY") == ["MULTIPLE_RUN_STARTED"]


def test_the_same_run_started_twice_is_one_start(gap_engine):
    store(gap_engine, started("s-1"), started("s-1"), ended("end", {WORKER: 2}, 2))
    assert completeness(gap_engine) == "COMPLETE"
    assert gaps(gap_engine) == []


def test_starts_in_different_runs_do_not_meet(gap_engine):
    store(gap_engine, started("s-1"), {**started("s-2"), "run_id": "run-2"})
    assert completeness(gap_engine) is None
    assert completeness(gap_engine, "run-2") is None


def test_every_cause_of_a_contradiction_is_named(gap_engine):
    store(
        gap_engine,
        document("m-1", sequence_number=1),
        document("m-2", sequence_number=1),
        started("s-1"),
        started("s-2", number=2),
        document("t-1", "tool_completed",
                 {"tool_id": "t", "tool_name": "t", "call_id": "lost", "success": True,
                  "result": "r", "error_code": None, "latency_ms": 1, "tool_version": "1",
                  "unknown_fields": ["error_code"]},
                 sequence_number=9),
        ended("end", {WORKER: 3, AGENT: 1}, 3),
    )
    assert codes(gap_engine, "RUN_CONTRADICTORY") == [
        "MULTIPLE_RUN_STARTED",
        "NUMBER_ABOVE_LAST",
        "SEQUENCE_REUSED",
        "TOOL_COMPLETED_WITHOUT_CALL",
    ]
    store(gap_engine, ended("end-2", {WORKER: 4}, 4, "run_failed"))
    assert "MULTIPLE_FINAL_EVENTS" in codes(gap_engine, "RUN_CONTRADICTORY")


def test_an_incomplete_run_is_recorded_once_and_a_late_event_resolves_it(gap_engine):
    store(
        gap_engine,
        started("s-1"),
        document("m-2", sequence_number=2),
        ended("end", {WORKER: 2, AGENT: 3}, 2),
        document("m-3", sequence_number=3),
    )
    assert completeness(gap_engine) == "INCOMPLETE"
    (row,) = gaps(gap_engine)
    assert (row.kind, row.code, row.source_key) == ("RUN_INCOMPLETE", "SEQUENCE_MISSING", "run-1")

    with Session(gap_engine) as session:
        (state,) = CoverageGapRepository(session).run_states(tenant_id="t-1")
        assert (state.run_id, state.completeness, state.still_current) == (
            "run-1", "INCOMPLETE", True,
        )

    store(gap_engine, document("m-1", sequence_number=1))
    assert completeness(gap_engine) == "COMPLETE"
    (kept,) = gaps(gap_engine)
    assert kept.gap_id == row.gap_id and kept.occurred_at == row.occurred_at
    with Session(gap_engine) as session:
        (state,) = CoverageGapRepository(session).run_states(tenant_id="t-1")
        assert (state.completeness, state.still_current) == ("COMPLETE", False)
        assert CoverageGapRepository(session).run_states(tenant_id="t-2") == []


def test_a_producer_that_never_arrived_is_named(gap_engine):
    store(gap_engine, started("s-1"), ended("end", {WORKER: 2, AGENT: 4}, 2))
    assert codes(gap_engine, "RUN_INCOMPLETE") == ["PRODUCER_MISSING"]


def test_a_ledger_failure_keeps_the_event_and_its_completeness(gap_engine, monkeypatch, caplog):
    def broken(self, occurrences):
        self.session.execute(text("SELECT private FROM nowhere"))

    monkeypatch.setattr(CoverageGapRepository, "record", broken)
    with caplog.at_level(logging.WARNING):
        store(gap_engine, started("s-1", unknown_fields=["code_hash"]), started("s-2", number=2))

    with Session(gap_engine) as session:
        assert session.get(Event, "s-1") is not None
        assert session.get(Event, "s-2") is not None
    assert completeness(gap_engine) == "CONTRADICTORY"
    assert gaps(gap_engine) == []
    failures = [r for r in caplog.records if r.message == "coverage gap could not be recorded"]
    assert {r.fields["error_type"] for r in failures} == {"OperationalError"}
    assert "nowhere" not in caplog.text


def test_a_gap_is_rolled_back_with_its_event(gap_engine):
    event = EventValidator().validate(encoded(started("s-1", unknown_fields=["code_hash"]))).event
    with Session(gap_engine) as session:
        EventRepository(session).insert_from_envelope(event)
        session.rollback()
    with Session(gap_engine) as session:
        assert session.get(Event, "s-1") is None
    assert gaps(gap_engine) == []


def _occurrence(kind, code, key, *, run_id=None, tenant_id="t-1"):
    return GapOccurrence(
        kind=kind, code=code, stage="test", source_key=key, run_id=run_id, tenant_id=tenant_id
    )


def test_the_totals_are_counted_from_rows_most_frequent_first(gap_engine):
    seed(gap_engine, "run-9", tenant_id="t-2")
    ticks = iter(range(10))
    with Session(gap_engine) as session:
        repository = CoverageGapRepository(
            session, clock=lambda: T0 + timedelta(minutes=next(ticks))
        )
        assert repository.record([_occurrence(GapKind.FIELD_MISSING, "a.x", "e-1", run_id="run-2")]) == 1
        assert repository.record([_occurrence(GapKind.EVENT_REFUSED, "INVALID_JSON", "h-1")]) == 1
        assert repository.record([_occurrence(GapKind.FIELD_MISSING, "a.x", "e-2", run_id="run-1")]) == 1
        assert repository.record([_occurrence(GapKind.FIELD_MISSING, "a.x", "e-2", run_id="run-1")]) == 0
        assert repository.record([_occurrence(GapKind.FIELD_MISSING, "a.x", "e-3", run_id="run-9", tenant_id="t-2")]) == 1
        assert repository.record([]) == 0
        session.commit()

        first, second = repository.totals(tenant_id="t-1")
        assert (first.kind, first.code, first.count, first.example_run_id) == (
            "FIELD_MISSING", "a.x", 2, "run-1",
        )
        assert first.last_seen - first.first_seen == timedelta(minutes=2)
        assert (second.kind, second.count, second.example_run_id) == ("EVENT_REFUSED", 1, None)
        assert [row.count for row in repository.totals()] == [3, 1]
        assert repository.totals(unowned=True) == []


@pytest.mark.parametrize("name", ["has space", "", "x" * 129, "line\nbreak"])
def test_a_code_that_is_not_a_stable_name_is_refused(gap_engine, name):
    with pytest.raises(ValueError) as refused:
        _occurrence(GapKind.EVENT_REFUSED, name, "k")
    assert "has space" not in str(refused.value)


def test_rows_read_before_the_final_stay_constant_with_starts_and_gaps(gap_engine):
    loads: list[int] = []
    counter = {"rows": 0}

    def on_load(target, _context):
        counter["rows"] += 1

    sa_event.listen(Event, "load", on_load)
    try:
        for number in range(1, 121):
            before = counter["rows"]
            kind = "demo.step" if number % 2 else "model_called"
            store(gap_engine, document(f"e-{number}", kind, sequence_number=number))
            loads.append(counter["rows"] - before)
        before = counter["rows"]
        store(gap_engine, started("s-1"), started("s-2", number=2))
        starts = counter["rows"] - before
        after = []
        for number in range(121, 141):
            before = counter["rows"]
            store(gap_engine, document(f"e-{number}", sequence_number=number))
            after.append(counter["rows"] - before)
    finally:
        sa_event.remove(Event, "load", on_load)

    assert max(loads) <= 2 and loads[2:4] == loads[-2:]
    assert starts <= 4
    assert max(after) <= 2


def test_stored_completeness_equals_the_full_computation_in_every_order(gap_engine):
    items = [
        started("s-1"),
        started("s-2", producer=AGENT),
        document("u-1", "demo.step", sequence_number=2),
        ended("end", {WORKER: 2, AGENT: 2}, 2),
    ]
    for index, order in enumerate(itertools.permutations(items)):
        run_id = f"order-{index}"
        seed(gap_engine, run_id)
        for item in order:
            store(gap_engine, {**item, "run_id": run_id, "event_id": f"{run_id}/{item['event_id']}"})
            with Session(gap_engine) as session:
                rows = session.query(Event).filter(Event.run_id == run_id).all()
                computed = compute_completeness(rows)
                assert session.get(Run, run_id).completeness == (computed and computed.value)
        assert completeness(gap_engine, run_id) == "CONTRADICTORY"
