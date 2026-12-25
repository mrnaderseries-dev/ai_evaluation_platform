"""Run completeness kept on every insert, without reading every event of the run.

Every scenario inserts a small run through ``EventRepository.insert_from_envelope``
in every delivery order, one session per insert as the consumer does, and
compares the stored ``runs.completeness`` after each insert with
``compute_completeness`` over all rows of the run. The scenarios hold
duplicates under one producer and number, legacy events, two finals, a
tool completion before its call, and events that arrive after the final.

The cost tests count the Event rows the ORM materialises from the database
while events are inserted. Before the final event each insert reads a
constant number of rows; the full recompute on the final reads the run once.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.ingestion.event_validator import EventValidator, ValidationSuccess
from ai_eval_platform.storage.completeness import compute_completeness
from ai_eval_platform.storage.models import Agent, AgentVersion, Base, Event, Run
from ai_eval_platform.storage.repositories import EventRepository

AGENT = "agent:agent-1"
WORKER = "worker"


def document(event_id: str, run_id: str, **overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "event_id": f"{run_id}/{event_id}",
        "schema_version": "1.1",
        "system_id": "gaia-agent",
        "system_version": "1.0.0",
        "run_id": run_id,
        "event_type": "model_called",
        "timestamp": "2026-10-04T00:00:00+00:00",
        "producer_id": AGENT,
        "evidence_basis": "CLAIMED",
        "payload": {"model_id": "m"},
    }
    item.update(overrides)
    return item


def legacy(event_id: str, run_id: str, **overrides: Any) -> dict[str, Any]:
    item = document(event_id, run_id, schema_version="1.0", **overrides)
    del item["producer_id"]
    del item["evidence_basis"]
    return item


def final(
    event_id: str,
    run_id: str,
    last_sequence: dict[str, int],
    *,
    event_type: str = "run_completed",
    sequence_number: int,
) -> dict[str, Any]:
    if event_type == "run_completed":
        payload: dict[str, Any] = {"stop_reason": "COMPLETED"}
    else:
        payload = {"stop_reason": "AGENT_ERROR", "error_type": "RuntimeError"}
    payload["last_sequence"] = last_sequence
    return document(
        event_id,
        run_id,
        event_type=event_type,
        producer_id=WORKER,
        evidence_basis="OBSERVED",
        sequence_number=sequence_number,
        payload=payload,
    )


def tool_called(event_id: str, run_id: str, call_id: str, number: int):
    return legacy(
        event_id,
        run_id,
        event_type="tool_called",
        sequence_number=number,
        payload={"tool_id": "t", "tool_name": "t", "call_id": call_id},
    )


def tool_completed(event_id: str, run_id: str, call_id: str, number: int):
    return legacy(
        event_id,
        run_id,
        event_type="tool_completed",
        sequence_number=number,
        payload={
            "tool_id": "t",
            "tool_name": "t",
            "call_id": call_id,
            "success": True,
        },
    )


def duplicates_and_legacy(run_id: str) -> list[dict[str, Any]]:
    return [
        document("a2", run_id, sequence_number=2),
        document("a2x", run_id, sequence_number=2),
        legacy("l1", run_id, sequence_number=1),
        legacy("l1x", run_id, sequence_number=1),
        final(
            "fin",
            run_id,
            {AGENT: 2, WORKER: 1, "legacy": 1},
            sequence_number=1,
        ),
    ]


def orphan_completion_and_two_finals(run_id: str) -> list[dict[str, Any]]:
    return [
        tool_completed("tc", run_id, "c1", 2),
        tool_called("tk", run_id, "c1", 1),
        document("a3", run_id, sequence_number=3, producer_id="agent:b"),
        final("fin", run_id, {"legacy": 2, "agent:b": 3, WORKER: 1}, sequence_number=1),
        final(
            "fail",
            run_id,
            {"legacy": 2, "agent:b": 3, WORKER: 2},
            event_type="run_failed",
            sequence_number=2,
        ),
    ]


def late_events_after_the_final(run_id: str) -> list[dict[str, Any]]:
    return [
        document("w1", run_id, sequence_number=1, producer_id=WORKER, evidence_basis="OBSERVED"),
        document("a1", run_id, sequence_number=1),
        document("a2", run_id, sequence_number=2),
        document("a3", run_id, sequence_number=3),
        final("fin", run_id, {WORKER: 2, AGENT: 3}, sequence_number=2),
    ]


def orphan_completion_resolved_after_the_final(run_id: str) -> list[dict[str, Any]]:
    return [
        tool_completed("tc", run_id, "c1", 2),
        tool_called("tk", run_id, "c1", 1),
        legacy("l3", run_id, sequence_number=3),
        final("fin", run_id, {"legacy": 3, WORKER: 1, AGENT: 1}, sequence_number=1),
        document("a1", run_id, sequence_number=1),
    ]


SCENARIOS = {
    "duplicates_and_legacy": duplicates_and_legacy,
    "orphan_completion_and_two_finals": orphan_completion_and_two_finals,
    "late_events_after_the_final": late_events_after_the_final,
    "orphan_completion_resolved_after_the_final": orphan_completion_resolved_after_the_final,
}


def envelope(item: dict[str, Any]) -> Any:
    result = EventValidator().validate(json.dumps(item))
    assert isinstance(result, ValidationSuccess), result
    return result.event


def seed(engine, run_ids) -> None:
    with Session(engine) as session:
        session.add(Agent(agent_id="agent-1", name="agent-1"))
        session.add(
            AgentVersion(agent_version_id="av-1", agent_id="agent-1", version="1")
        )
        for run_id in run_ids:
            session.add(
                Run(
                    run_id=run_id,
                    agent_id="agent-1",
                    agent_version_id="av-1",
                    status="running",
                )
            )
        session.commit()


def insert(engine, item: dict[str, Any]) -> int:
    with Session(engine) as session:
        inserted = EventRepository(session).insert_from_envelope(envelope(item))
        session.commit()
        return inserted


def stored_and_computed(engine, run_id: str):
    with Session(engine) as session:
        stored = session.get(Run, run_id).completeness
        rows = list(session.scalars(select(Event).where(Event.run_id == run_id)))
        computed = compute_completeness(rows)
        return stored, computed.value if computed is not None else None


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()


def scenarios_agree_in_every_order(engine, build) -> set[Any]:
    count = len(build("probe"))
    orders = list(itertools.permutations(range(count)))
    run_ids = [f"run-{index}" for index in range(len(orders))]
    seed(engine, run_ids)
    finals_seen: set[Any] = set()

    for run_id, order in zip(run_ids, orders):
        items = build(run_id)
        for position in order:
            insert(engine, items[position])
            stored, computed = stored_and_computed(engine, run_id)
            assert stored == computed, (run_id, order, position)
        insert(engine, items[order[0]])
        stored, computed = stored_and_computed(engine, run_id)
        assert stored == computed, (run_id, order, "redelivery")
        finals_seen.add(stored)

    return finals_seen


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_stored_completeness_equals_compute_completeness_in_every_order(
    engine, name
):
    outcomes = scenarios_agree_in_every_order(engine, SCENARIOS[name])

    assert outcomes


def test_each_scenario_ends_with_its_completeness(engine):
    seed(engine, ["one", "two", "three", "four"])
    expected = {
        "one": (duplicates_and_legacy, "CONTRADICTORY"),
        "two": (orphan_completion_and_two_finals, "CONTRADICTORY"),
        "three": (late_events_after_the_final, "COMPLETE"),
        "four": (orphan_completion_resolved_after_the_final, "COMPLETE"),
    }

    for run_id, (build, value) in expected.items():
        for item in build(run_id):
            insert(engine, item)
        assert stored_and_computed(engine, run_id) == (value, value)


@pytest.mark.parametrize(
    "items,expected",
    [
        (
            lambda r: [
                document("a1", r, sequence_number=1),
                final("fin", r, {AGENT: 1, WORKER: 1}, sequence_number=1),
            ],
            "COMPLETE",
        ),
        (
            lambda r: [
                document("a2", r, sequence_number=2),
                final("fin", r, {AGENT: 2, WORKER: 1}, sequence_number=1),
            ],
            "INCOMPLETE",
        ),
        (
            lambda r: [
                document("a1", r, sequence_number=1),
                document("b1", r, sequence_number=1, producer_id="agent:b"),
                final("fin", r, {AGENT: 1, WORKER: 1}, sequence_number=1),
            ],
            "UNKNOWN",
        ),
        (
            lambda r: [
                tool_completed("tc", r, "c1", 2),
                final("fin", r, {"legacy": 2, WORKER: 1}, sequence_number=1),
                tool_called("tk", r, "c1", 1),
            ],
            "COMPLETE",
        ),
    ],
)
def test_every_value_is_reached_in_every_order(engine, items, expected):
    count = len(items("probe"))
    orders = list(itertools.permutations(range(count)))
    run_ids = [f"run-{index}" for index in range(len(orders))]
    seed(engine, run_ids)

    for run_id, order in zip(run_ids, orders):
        built = items(run_id)
        for position in order:
            insert(engine, built[position])
            stored, computed = stored_and_computed(engine, run_id)
            assert stored == computed, (run_id, order, position)
        assert stored == expected


class EventRowsRead:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self, target, context) -> None:
        self.count += 1


@pytest.fixture()
def rows_read():
    counter = EventRowsRead()
    event.listen(Event, "load", counter)
    try:
        yield counter
    finally:
        event.remove(Event, "load", counter)


def rows_read_per_insert(
    engine, rows_read, count: int, *, start: int = 1
) -> list[int]:
    reads: list[int] = []

    for number in range(start, start + count):
        before = rows_read.count
        insert(engine, document(f"a{number}", "run-1", sequence_number=number))
        reads.append(rows_read.count - before)

    return reads


@pytest.mark.parametrize("count", [200, 800])
def test_rows_read_before_the_final_grow_linearly(engine, rows_read, count):
    seed(engine, ["run-1"])

    reads = rows_read_per_insert(engine, rows_read, count)

    assert max(reads) == min(reads)
    assert sum(reads) == count * reads[0]
    assert reads[0] <= 2


def test_rows_read_by_800_inserts_are_four_times_those_of_200(engine, rows_read):
    seed(engine, ["run-1"])

    first = sum(rows_read_per_insert(engine, rows_read, 200))
    second = sum(rows_read_per_insert(engine, rows_read, 600, start=201))

    assert second == 3 * first


def test_a_duplicate_before_the_final_reads_only_its_own_number(engine, rows_read):
    seed(engine, ["run-1"])
    rows_read_per_insert(engine, rows_read, 300)

    before = rows_read.count
    insert(engine, document("dup", "run-1", sequence_number=150))

    assert rows_read.count - before <= 2
    assert stored_and_computed(engine, "run-1") == ("CONTRADICTORY", "CONTRADICTORY")


def test_the_final_event_recomputes_over_the_whole_run(engine, rows_read):
    seed(engine, ["run-1"])
    rows_read_per_insert(engine, rows_read, 300)

    before = rows_read.count
    insert(engine, final("fin", "run-1", {AGENT: 300, WORKER: 1}, sequence_number=1))

    assert rows_read.count - before >= 301
    assert stored_and_computed(engine, "run-1") == ("COMPLETE", "COMPLETE")
