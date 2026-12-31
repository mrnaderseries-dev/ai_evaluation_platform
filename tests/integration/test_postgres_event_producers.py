"""Phase 3A storage on real PostgreSQL: migration 0024, allocation, kept conflicts.

The allocation tests run real consumers in threads, each with its own session
and connection. ``max()+1`` without the run lock is shown to give two events
one number; with the lock every number is distinct.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.delivery_classifier import DeliveryAction
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR, MigrationRunner
from ai_eval_platform.storage.models import Agent, AgentVersion, Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion import test_ingestion_db as db_support
from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record
from tests.integration.postgres_support import (
    apply_migrations,
    fresh_database,
    requires_postgres,
)

pytestmark = requires_postgres

AGENT = "agent:agent-1"


def _seed(engine) -> None:
    with Session(engine) as session:
        session.add(Agent(agent_id="agent-1", name="agent-1"))
        session.flush()
        session.add(
            AgentVersion(agent_version_id="av-1", agent_id="agent-1", version="1")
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


@pytest.fixture()
def engine():
    with fresh_database("ai_eval_p3a") as url:
        apply_migrations(url)
        eng = create_engine(url, future=True, pool_size=12, max_overflow=4)
        _seed(eng)
        try:
            yield eng
        finally:
            eng.dispose()


def _event(event_id: str, **overrides) -> dict:
    event = {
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


def _deliver(engine, event: dict, producer: RecordingProducer | None = None):
    sut = db_support.build_db_consumer(
        engine, FakeConsumer(), producer or RecordingProducer()
    )
    return sut.process(make_record(json.dumps(event).encode("utf-8")))


def _numbers(engine) -> dict[str, int]:
    with Session(engine) as session:
        return {
            row.event_id: row.sequence_number
            for row in session.query(Event).all()
        }


def _completeness(engine):
    with Session(engine) as session:
        return session.get(Run, "run-1").completeness


def _concurrently(work, count: int) -> list[BaseException]:
    errors: list[BaseException] = []

    def guarded(index: int) -> None:
        try:
            work(index)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=guarded, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert not any(thread.is_alive() for thread in threads)
    return errors


def test_max_plus_one_without_the_run_lock_gives_two_events_one_number(
    engine, monkeypatch
):
    barrier = threading.Barrier(2, timeout=30)
    original = EventRepository.next_sequence_number

    def allocate_then_wait(repository, run_id, producer_id=None):
        value = original(repository, run_id, producer_id)
        barrier.wait()
        return value

    monkeypatch.setattr(EventRepository, "lock_run", lambda self, run_id: None)
    monkeypatch.setattr(EventRepository, "next_sequence_number", allocate_then_wait)

    errors = _concurrently(lambda i: _deliver(engine, _event(f"evt-{i}")), 2)

    assert errors == []
    assert sorted(_numbers(engine).values()) == [1, 1]


def test_the_run_lock_gives_every_concurrent_allocation_its_own_number(
    engine, monkeypatch
):
    original = EventRepository.next_sequence_number

    def slow_allocation(repository, run_id, producer_id=None):
        value = original(repository, run_id, producer_id)
        time.sleep(0.02)
        return value

    monkeypatch.setattr(EventRepository, "next_sequence_number", slow_allocation)
    outcomes: list = []

    def work(index: int) -> None:
        for step in range(5):
            outcomes.append(_deliver(engine, _event(f"evt-{index}-{step}")))

    errors = _concurrently(work, 8)

    assert errors == []
    assert {outcome.action for outcome in outcomes} == {DeliveryAction.ACCEPT}
    assert sorted(_numbers(engine).values()) == list(range(1, 41))
    assert _completeness(engine) is None


def test_two_producers_allocate_independently_under_concurrency(engine):
    def work(index: int) -> None:
        producer = AGENT if index % 2 == 0 else "worker"
        basis = "CLAIMED" if producer == AGENT else "OBSERVED"
        for step in range(4):
            _deliver(
                engine,
                _event(
                    f"evt-{index}-{step}",
                    producer_id=producer,
                    evidence_basis=basis,
                ),
            )

    assert _concurrently(work, 6) == []

    with Session(engine) as session:
        rows = session.query(Event).all()
    by_producer: dict[str, list[int]] = {}
    for row in rows:
        by_producer.setdefault(row.producer_id, []).append(row.sequence_number)

    assert sorted(by_producer[AGENT]) == list(range(1, 13))
    assert sorted(by_producer["worker"]) == list(range(1, 13))


def test_a_contradiction_written_by_two_concurrent_sessions_is_marked(
    engine, monkeypatch
):
    barrier = threading.Barrier(2, timeout=30)
    original = EventRepository.lock_run

    def meet_then_lock(repository, run_id):
        barrier.wait()
        return original(repository, run_id)

    monkeypatch.setattr(EventRepository, "lock_run", meet_then_lock)

    errors = _concurrently(
        lambda i: _deliver(engine, _event(f"evt-{i}", sequence_number=3)), 2
    )

    assert errors == []
    assert sorted(_numbers(engine)) == ["evt-0", "evt-1"]
    assert _completeness(engine) == "CONTRADICTORY"


def test_the_same_event_id_with_different_content_is_dead_lettered(engine):
    producer = RecordingProducer()
    first = _deliver(engine, _event("evt-1", sequence_number=1), producer)
    second = _deliver(
        engine,
        _event("evt-1", sequence_number=1, payload={"model_id": "other"}),
        producer,
    )

    assert first.action is DeliveryAction.ACCEPT
    assert second.action is DeliveryAction.DLQ
    (record,) = [json.loads(item["value"]) for item in producer.published]
    assert record["failure"]["code"] == "EVENT_ID_CONFLICT"


def _chain_until(directory: Path, version: str) -> None:
    for path in DEFAULT_MIGRATIONS_DIR.glob("*.sql"):
        if path.name[:4] <= version:
            shutil.copy2(path, directory / path.name)
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "expectations.json", directory / "expectations.json"
    )


def test_migrating_from_0023_keeps_existing_events_as_legacy_and_verifies():
    with fresh_database("ai_eval_p3a_up") as url:
        eng = create_engine(url, future=True)
        chain = Path(tempfile.mkdtemp(prefix="p3a_chain_"))
        try:
            _chain_until(chain, "0023")
            first = MigrationRunner(eng, directory=chain).upgrade()
            assert first.applied_versions[-1] == "0023"

            with eng.begin() as connection:
                connection.execute(text(
                    "INSERT INTO agents (agent_id, name, status, metadata) "
                    "VALUES ('agent-1', 'agent-1', 'active', '{}')"
                ))
                connection.execute(text(
                    "INSERT INTO runs (run_id, agent_id, status, started_at, metadata) "
                    "VALUES ('run-1', 'agent-1', 'completed', now(), '{}')"
                ))
                for event_id, number in (("old-1", 1), ("old-2", 2)):
                    connection.execute(
                        text(
                            "INSERT INTO events (event_id, schema_version, system_id, run_id, "
                            "sequence_number, event_type, occurred_at, payload) VALUES "
                            "(:event_id, '1.0', 'gaia-agent', 'run-1', :number, 'model_called', now(), '{}')"
                        ),
                        {"event_id": event_id, "number": number},
                    )

            with pytest.raises(IntegrityError):
                with eng.begin() as connection:
                    connection.execute(text(
                        "INSERT INTO events (event_id, schema_version, system_id, run_id, "
                        "sequence_number, event_type, occurred_at, payload) VALUES "
                        "('old-dup', '1.0', 'gaia-agent', 'run-1', 2, 'model_called', now(), '{}')"
                    ))

            runner = MigrationRunner(eng, directory=DEFAULT_MIGRATIONS_DIR)
            second = runner.upgrade()
            assert list(second.applied_versions) == ["0024", "0025", "0026", "0027", "0028"]
            assert runner.verify() == ()

            with eng.connect() as connection:
                rows = connection.execute(text(
                    "SELECT event_id, producer_id, evidence_basis, trace_id, session_id "
                    "FROM events ORDER BY event_id"
                )).all()
                completeness = connection.execute(text(
                    "SELECT completeness FROM runs WHERE run_id = 'run-1'"
                )).scalar_one()
                constraints = set(connection.execute(text(
                    "SELECT conname FROM pg_constraint WHERE conrelid = 'events'::regclass"
                )).scalars())
                run_constraints = set(connection.execute(text(
                    "SELECT conname FROM pg_constraint WHERE conrelid = 'runs'::regclass"
                )).scalars())
                indexes = set(connection.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE tablename = 'events'"
                )).scalars())

            assert rows == [
                ("old-1", None, None, None, None),
                ("old-2", None, None, None, None),
            ]
            assert completeness is None
            assert "uq_event_run_sequence" not in constraints
            assert "uq_event_run_sequence" not in indexes
            assert "ix_events_run_producer_sequence" in indexes
            assert "ck_events_evidence_basis" in constraints
            assert "ck_runs_completeness" in run_constraints

            with Session(eng) as session:
                legacy = EventRepository(session).list_for_run("run-1")
                assert [row.event_id for row in legacy] == ["old-1", "old-2"]

            producer = RecordingProducer()
            outcome = db_support.build_db_consumer(
                eng, FakeConsumer(), producer
            ).process(
                make_record(
                    json.dumps(
                        {
                            "event_id": "new-dup",
                            "schema_version": "1.0",
                            "system_id": "gaia-agent",
                            "system_version": "1",
                            "run_id": "run-1",
                            "event_type": "model_called",
                            "timestamp": "2026-10-04T00:00:00+00:00",
                            "sequence_number": 2,
                            "payload": {"model_id": "m"},
                        }
                    ).encode("utf-8")
                )
            )
            assert outcome.action is DeliveryAction.ACCEPT
            assert producer.published == []

            with eng.connect() as connection:
                assert connection.execute(text(
                    "SELECT count(*) FROM events WHERE sequence_number = 2"
                )).scalar_one() == 2
                assert connection.execute(text(
                    "SELECT completeness FROM runs WHERE run_id = 'run-1'"
                )).scalar_one() == "CONTRADICTORY"

            with eng.begin() as connection:
                with pytest.raises(IntegrityError):
                    connection.execute(text(
                        "UPDATE events SET evidence_basis = 'GUESSED' WHERE event_id = 'old-1'"
                    ))
        finally:
            eng.dispose()
            shutil.rmtree(chain, ignore_errors=True)
