"""Redelivery identity and incremental completeness on real PostgreSQL.

Rows read are PostgreSQL's own counters for the ``events`` table,
``seq_tup_read + idx_tup_fetch`` from ``pg_stat_user_tables``. The engine has
one connection, so every insert runs in the backend that flushes and reads
the counters.

The cost tests first give ``events`` what a live table has: 5,000 events of
50 other runs, then ``ANALYZE`` as autovacuum would. On a near-empty table the
planner's choice is not about the code: never analyzed, PostgreSQL 17 was
observed to plan the duplicate check on ``ix_events_run_time`` once the run
passed 200 to 300 rows, and analyzed at 50 rows it chose sequential scans.
With the background it uses ``ix_events_run_producer_sequence``, which is
asserted on the plan itself.
"""

from __future__ import annotations

import itertools
import json

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.delivery_classifier import DeliveryAction
from ai_eval_platform.storage.models import Event
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion import test_ingestion_db as db_support
from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record
from tests.integration.postgres_support import (
    apply_migrations,
    fresh_database,
    requires_postgres,
)
from tests.storage.test_incremental_completeness import (
    AGENT,
    WORKER,
    document,
    final,
    insert,
    legacy,
    orphan_completion_resolved_after_the_final,
    seed,
    stored_and_computed,
)

pytestmark = requires_postgres


@pytest.fixture()
def engine():
    with fresh_database("ai_eval_p3a_cost") as url:
        apply_migrations(url)
        eng = create_engine(url, future=True, pool_size=1, max_overflow=0)
        try:
            yield eng
        finally:
            eng.dispose()


def rows_read(engine) -> int:
    with engine.connect() as connection:
        connection.execute(text("SELECT pg_stat_force_next_flush()"))
        connection.commit()
        connection.execute(text("SET stats_fetch_consistency = none"))
        value = connection.execute(
            text(
                "SELECT coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) "
                "FROM pg_stat_user_tables WHERE relname = 'events'"
            )
        ).scalar_one()
        connection.commit()
        return int(value)


def reads_per_insert(engine, count: int, *, start: int = 1) -> list[int]:
    reads: list[int] = []

    for number in range(start, start + count):
        before = rows_read(engine)
        insert(engine, document(f"a{number}", "run-1", sequence_number=number))
        reads.append(rows_read(engine) - before)

    return reads


def analyze(engine) -> None:
    with engine.connect() as connection:
        connection.execute(text("ANALYZE events"))
        connection.commit()


def warm_up(engine) -> None:
    seed(engine, ["run-1", *[f"bg-{index}" for index in range(50)]])
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO events (event_id, schema_version, system_id, run_id, "
                "sequence_number, event_type, occurred_at, payload, producer_id, "
                "evidence_basis) SELECT r.run_id || '/' || n, '1.1', 'gaia-agent', "
                "r.run_id, n, 'model_called', now(), '{}', 'agent:agent-1', 'CLAIMED' "
                "FROM runs r CROSS JOIN generate_series(1, 100) n "
                "WHERE r.run_id LIKE 'bg-%'"
            )
        )
    analyze(engine)


def test_rows_read_before_the_final_grow_linearly_on_postgres(engine):
    warm_up(engine)

    first = reads_per_insert(engine, 200)
    second = reads_per_insert(engine, 600, start=201)
    reads = first + second

    assert max(reads) <= 8
    assert sum(reads) <= 8 * 800
    assert max(second) <= max(first)
    assert sum(second) <= 4 * sum(first) + 8


def test_the_duplicate_check_is_planned_on_the_producer_index(engine):
    warm_up(engine)
    reads_per_insert(engine, 800)
    probe = Event(
        event_id="run-1/probe",
        run_id="run-1",
        producer_id=AGENT,
        sequence_number=400,
    )
    legacy_probe = Event(
        event_id="run-1/legacy-probe",
        run_id="run-1",
        producer_id=None,
        sequence_number=400,
    )

    with engine.connect() as connection:
        for item in (probe, legacy_probe):
            compiled = EventRepository.number_reused_statement(item).compile(engine)
            plan = connection.exec_driver_sql(
                "EXPLAIN " + str(compiled), compiled.params
            ).scalars().all()
            assert any("ix_events_run_producer_sequence" in line for line in plan), plan


def test_the_final_event_reads_the_whole_run_once_on_postgres(engine):
    warm_up(engine)
    reads_per_insert(engine, 300)

    before = rows_read(engine)
    insert(engine, final("fin", "run-1", {AGENT: 300, WORKER: 1}, sequence_number=1))

    assert rows_read(engine) - before >= 300
    assert stored_and_computed(engine, "run-1") == ("COMPLETE", "COMPLETE")


def test_a_duplicate_before_the_final_is_found_through_the_index(engine):
    warm_up(engine)
    reads_per_insert(engine, 300)

    before = rows_read(engine)
    insert(engine, document("dup", "run-1", sequence_number=150))

    assert rows_read(engine) - before <= 8
    assert stored_and_computed(engine, "run-1") == ("CONTRADICTORY", "CONTRADICTORY")


def test_stored_completeness_equals_compute_completeness_in_every_order_on_postgres(
    engine,
):
    build = orphan_completion_resolved_after_the_final
    orders = list(itertools.permutations(range(len(build("probe")))))
    run_ids = [f"run-{index}" for index in range(len(orders))]
    seed(engine, run_ids)

    for run_id, order in zip(run_ids, orders):
        items = build(run_id)
        for position in order:
            insert(engine, items[position])
            stored, computed = stored_and_computed(engine, run_id)
            assert stored == computed, (run_id, order, position)
        assert stored == "COMPLETE"


def _deliver(engine, *items):
    producer = RecordingProducer()
    outcomes = [
        db_support.build_db_consumer(engine, FakeConsumer(), producer).process(
            make_record(json.dumps(item).encode("utf-8"), offset=offset)
        )
        for offset, item in enumerate(items)
    ]
    codes = [
        json.loads(entry["value"])["failure"]["code"] for entry in producer.published
    ]
    return outcomes, codes


def _count(engine) -> int:
    with Session(engine) as session:
        return session.query(Event).count()


def test_an_event_without_a_timestamp_redelivered_is_stored_once_on_postgres(engine):
    seed(engine, ["run-1"])
    item = document("e", "run-1")
    del item["timestamp"]

    outcomes, codes = _deliver(engine, item, dict(item))

    assert [outcome.action for outcome in outcomes] == [DeliveryAction.ACCEPT] * 2
    assert codes == []
    assert _count(engine) == 1

    changed = dict(item, timestamp="2026-10-04T00:00:09+00:00")
    outcomes, codes = _deliver(engine, changed)
    assert outcomes[0].action is DeliveryAction.DLQ
    assert codes == ["EVENT_ID_CONFLICT"]


def test_a_row_stored_before_3a_accepts_its_redelivery_on_postgres(engine):
    seed(engine, ["run-1"])
    item = legacy(
        "tc",
        "run-1",
        event_type="tool_completed",
        sequence_number=1,
        payload={"tool_id": "t", "tool_name": "t", "call_id": "c1", "success": True},
    )
    _deliver(engine, item)
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE events SET payload = (payload::jsonb - 'unknown_fields')::json "
                "WHERE event_id = 'run-1/tc'"
            )
        )

    outcomes, codes = _deliver(engine, dict(item))
    assert outcomes[0].action is DeliveryAction.ACCEPT
    assert codes == []
    assert _count(engine) == 1

    changed = dict(item, payload=dict(item["payload"], success=False))
    outcomes, codes = _deliver(engine, changed)
    assert outcomes[0].action is DeliveryAction.DLQ
    assert codes == ["EVENT_ID_CONFLICT"]
