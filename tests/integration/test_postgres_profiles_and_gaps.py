"""Phase 3C-1 on real PostgreSQL: migration 0025, races, the append-only ledger, a broken ledger."""

from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ai_eval_platform.migrations import MigrationRunner
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import (
    AgentProfileConflictError,
    AgentProfileRepository,
)
from ai_eval_platform.storage.coverage_gaps import (
    CoverageGapRepository,
    GapKind,
    GapOccurrence,
    RefusedEventLedger,
    record_with_run,
)
from ai_eval_platform.storage.models import (
    AgentProfileRecord,
    Event,
    EventObservation,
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
    gaps,
    seed,
    sha256,
    store,
)
from tests.integration.postgres_support import (
    DATABASE_URL,
    SessionFactory,
    apply_migrations,
    fresh_database,
    requires_postgres,
)

pytestmark = requires_postgres

WORKERS = 8


@pytest.fixture(scope="module")
def migrated_url():
    with fresh_database("ai_eval_3c1") as url:
        apply_migrations(url)
        yield url


@pytest.fixture()
def pg(migrated_url):
    source = make_url(migrated_url)
    name = f"{source.database}_{uuid.uuid4().hex[:8]}"
    admin = create_engine(DATABASE_URL, future=True, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE "{source.database}"')
    engine = create_engine(source.set(database=name), future=True, pool_size=WORKERS, max_overflow=2)
    try:
        seed(engine, "run-1", "run-2")
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


def _race(work):
    barrier = threading.Barrier(WORKERS)
    results, errors = [], []

    def attempt(index):
        barrier.wait()
        try:
            results.append(work(index))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=attempt, args=(index,)) for index in range(WORKERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    return results, errors


def test_the_chain_applies_from_empty_and_verifies():
    with fresh_database("ai_eval_3c1") as url:
        engine = create_engine(url, future=True)
        try:
            runner = MigrationRunner(engine, directory=DEFAULT_MIGRATIONS_DIR)
            applied = runner.upgrade().applied_versions
            assert (len(applied), applied[0], applied[-1]) == (29, "0000", "0028")
            assert runner.verify() == ()
            assert runner.upgrade().applied_versions == ()
        finally:
            engine.dispose()


OLDER_ROWS = (
    "INSERT INTO tenants (tenant_id, name, slug, status, created_at, updated_at) "
    "VALUES ('t-1', 't-1', 't-1', 'active', now(), now())",
    "INSERT INTO agents (agent_id, name, status, metadata, tenant_id, created_at, updated_at) "
    "VALUES ('agent-t-1', 'agent-t-1', 'active', '{}', 't-1', now(), now())",
    "INSERT INTO agent_versions (agent_version_id, agent_id, version, config, status, tenant_id, created_at, updated_at) "
    "VALUES ('av-t-1', 'agent-t-1', '1.0', '{}', 'draft', 't-1', now(), now())",
    "INSERT INTO runs (run_id, agent_id, agent_version_id, status, started_at, metadata, tenant_id, created_at, updated_at) "
    "VALUES ('run-1', 'agent-t-1', 'av-t-1', 'running', now(), '{}', 't-1', now(), now())",
)


def test_an_upgrade_from_0024_keeps_existing_events_as_they_were(tmp_path):
    older = tmp_path / "migrations"
    older.mkdir()
    for path in DEFAULT_MIGRATIONS_DIR.glob("*.sql"):
        if path.name[:4] <= "0024":
            shutil.copy(path, older / path.name)
    manifest = json.loads((DEFAULT_MIGRATIONS_DIR / "expectations.json").read_text(encoding="utf-8"))
    (older / "expectations.json").write_text(
        json.dumps({key: value for key, value in manifest.items() if key <= "0024"}), encoding="utf-8"
    )

    with fresh_database("ai_eval_3c1") as url:
        engine = create_engine(url, future=True)
        try:
            assert MigrationRunner(engine, directory=older).upgrade().applied_versions[-1] == "0024"
            with engine.begin() as connection:
                for statement in OLDER_ROWS:
                    connection.execute(text(statement))
            with engine.begin() as connection:
                for number, name in enumerate(("run_started", "run_started", "model_called"), 1):
                    connection.execute(
                        text(
                            "INSERT INTO events (event_id, schema_version, system_id, run_id, "
                            "sequence_number, event_type, occurred_at, payload, tenant_id) VALUES "
                            "(:id, '1.1', 's', 'run-1', :n, :name, now(), '{\"k\": 1}', 't-1')"
                        ),
                        {"id": f"old-{number}", "n": number, "name": name},
                    )
                snapshot = "SELECT to_jsonb(e) - 'registration' - 'derived_from' FROM events e ORDER BY event_id"
                before = connection.execute(text(snapshot)).scalars().all()

            runner = MigrationRunner(engine, directory=DEFAULT_MIGRATIONS_DIR)
            assert runner.upgrade().applied_versions == ("0025", "0026", "0027", "0028")
            assert runner.verify() == ()
            with engine.connect() as connection:
                assert connection.execute(text(snapshot)).scalars().all() == before
                assert connection.execute(
                    text("SELECT count(*) FROM events WHERE registration IS NOT NULL")
                ).scalar_one() == 0
            assert gaps(engine) == []

            store(engine, document("new", "demo.step", {"free": 1}))
            assert codes(engine, "EVENT_UNREGISTERED") == ["NAMESPACED_TYPE"]
        finally:
            engine.dispose()


def test_concurrent_duplicate_occurrences_are_stored_once(pg):
    def record(_index):
        with Session(pg) as session:
            inserted = CoverageGapRepository(session).record([
                GapOccurrence(
                    kind=GapKind.EVENT_REFUSED, code="INVALID_JSON", stage="validation",
                    source_key="a" * 64,
                )
            ])
            session.commit()
            return inserted

    results, errors = _race(record)
    assert errors == []
    assert sorted(results) == [0] * (WORKERS - 1) + [1]
    assert len(gaps(pg)) == 1


def test_concurrent_deliveries_of_one_refused_and_one_unregistered_event(pg):
    refused = encoded(document("bad", "nope"))
    unknown = encoded(document("u-1", "demo.step", {"free": 1}))

    def deliver(index):
        source, producer = FakeConsumer(), RecordingProducer()
        raw = refused if index % 2 else unknown
        return consumer_for(pg, source, producer).process(make_record(raw)).action.value

    results, errors = _race(deliver)
    assert errors == []
    assert sorted(results) == ["accept"] * 4 + ["dlq"] * 4
    assert [(row.kind, row.source_key) for row in gaps(pg)] == [
        ("EVENT_REFUSED", sha256(refused)),
        ("EVENT_UNREGISTERED", "u-1"),
    ]
    with Session(pg) as session:
        assert session.scalar(select(func.count()).select_from(Event)) == 1
        assert session.scalar(select(func.count()).select_from(EventObservation)) == 0


def test_a_broken_ledger_during_a_refusal_never_stops_the_dead_letter(pg):
    with pg.begin() as connection:
        connection.execute(text("ALTER TABLE coverage_gap_occurrences RENAME TO hidden_ledger"))
    source, producer = FakeConsumer(), RecordingProducer()
    consumer = consumer_for(pg, source, producer)
    assert consumer.process(make_record(b"{", offset=7)).committed
    assert len(producer.published) == 1
    assert source.committed_positions() == [("events", 0, 8)]

    assert consumer.process(make_record(encoded(document("u-1", "demo.step", {})))).action.value == "accept"
    with Session(pg) as session:
        assert session.get(Event, "u-1").registration == "UNREGISTERED"

    with pg.begin() as connection:
        connection.execute(text("ALTER TABLE hidden_ledger RENAME TO coverage_gap_occurrences"))
    assert gaps(pg) == []
    consumer.process(make_record(b"{", offset=7))
    assert codes(pg, "EVENT_REFUSED") == ["INVALID_JSON"]


def test_a_locked_ledger_never_blocks_an_event_or_a_dead_letter(pg):
    source, producer = FakeConsumer(), RecordingProducer()
    consumer = consumer_for(pg, source, producer)
    with pg.begin() as holder:
        holder.execute(text("LOCK TABLE coverage_gap_occurrences IN ACCESS EXCLUSIVE MODE"))
        begun = time.monotonic()
        assert consumer.process(make_record(b"{")).committed
        assert consumer.process(make_record(encoded(document("u-1", "demo.step", {})))).committed
        assert time.monotonic() - begun < 15
    assert len(producer.published) == 1
    with Session(pg) as session:
        assert session.get(Event, "u-1") is not None
    assert gaps(pg) == []


def test_a_gap_write_leaves_the_lock_timeout_of_the_transaction_as_it_was(pg):
    with Session(pg) as session:
        session.execute(text("SET LOCAL lock_timeout = '77s'"))
        record_with_run(
            session, session.get(Run, "run-1"),
            [GapOccurrence(kind=GapKind.RUN_INCOMPLETE, code="X", stage="t", source_key="k")],
        )
        assert session.scalar(text("SELECT current_setting('lock_timeout')")) == "77s"


@pytest.mark.parametrize("run_id", ["run-1\x00", "\ud800"])
def test_a_run_id_the_database_cannot_hold_does_not_lose_the_gap(pg, run_id):
    raw = encoded(document("e-1", "nope", run_id=run_id))
    consumer_for(pg, FakeConsumer(), RecordingProducer()).process(make_record(raw))
    (row,) = gaps(pg)
    assert (row.source_key, row.run_id) == (sha256(raw), None)


def test_an_unreachable_ledger_during_a_refusal_never_stops_the_dead_letter(pg):
    unreachable = SessionFactory("postgresql+psycopg://nobody@127.0.0.1:1/none?connect_timeout=2")
    source, producer = FakeConsumer(), RecordingProducer()
    try:
        outcome = consumer_for(pg, source, producer, ledger_scope=unreachable).process(make_record(b"{"))
    finally:
        unreachable.dispose()
    assert (outcome.action.value, outcome.committed, len(producer.published)) == ("dlq", True, 1)


@pytest.mark.parametrize("statement", ["UPDATE {} SET tenant_id = NULL", "DELETE FROM {}"])
def test_both_tables_refuse_changes(pg, statement):
    with Session(pg) as session:
        AgentProfileRepository(session).create(
            "av-t-1", AgentProfile(profile_version="1", visibility_level="V1")
        )
        session.commit()
    store(pg, document("u-1", "demo.step", {}))
    for table in ("agent_profiles", "coverage_gap_occurrences"):
        with pytest.raises(DBAPIError, match="is append-only"):
            with pg.begin() as connection:
                connection.execute(text(statement.format(table)))
    assert gaps(pg)[0].profile_version == "1"


def test_a_row_cannot_name_a_parent_of_another_tenant(pg):
    seed(pg, "run-9", tenant_id="t-2")
    with pytest.raises(DBAPIError):
        with Session(pg) as session:
            CoverageGapRepository(session).record([
                GapOccurrence(
                    kind=GapKind.RUN_INCOMPLETE, code="SEQUENCE_MISSING", stage="completeness",
                    source_key="run-9", run_id="run-9", tenant_id="t-1",
                )
            ])
    with pytest.raises(DBAPIError):
        with Session(pg) as session:
            session.add(AgentProfileRecord(
                agent_version_id="av-t-2", profile_version="1", content={}, content_hash="a" * 64,
                tenant_id="t-1", created_at=datetime.now(timezone.utc),
            ))
            session.flush()


def test_the_same_profile_from_many_writers_is_one_row_and_another_is_refused(pg):
    def create(index):
        level = "V1" if index % 2 else "V2"
        with Session(pg) as session:
            AgentProfileRepository(session).create(
                "av-t-1", AgentProfile(profile_version="1", visibility_level=level)
            )
            session.commit()
            return level

    results, errors = _race(create)
    assert len(results) == len(errors) == WORKERS // 2
    assert len(set(results)) == 1
    assert {type(error) for error in errors} == {AgentProfileConflictError}
    with Session(pg) as session:
        assert session.scalar(select(func.count()).select_from(AgentProfileRecord)) == 1


def test_two_concurrent_starts_make_the_run_contradictory(pg):
    def start(index):
        store(pg, document(
            f"s-{index}", "run_started", {}, producer_id=f"p-{index}", evidence_basis="OBSERVED",
        ))

    _results, errors = _race(start)
    assert errors == []
    with Session(pg) as session:
        assert session.get(Run, "run-1").completeness == "CONTRADICTORY"
    assert codes(pg, "RUN_CONTRADICTORY") == ["MULTIPLE_RUN_STARTED"]


def test_the_start_check_uses_its_partial_index(pg):
    with pg.begin() as connection:
        connection.execute(text(
            "INSERT INTO events (event_id, schema_version, system_id, run_id, sequence_number, "
            "event_type, occurred_at, payload) SELECT 'm-' || n, '1.1', 's', 'run-1', n, "
            "'model_called', now(), '{}' FROM generate_series(1, 5000) n"
        ))
        connection.execute(text("ANALYZE events"))
    statement = EventRepository.earlier_start_statement(Event(event_id="s-1", run_id="run-1"))
    with Session(pg) as session:
        compiled = statement.compile(pg, compile_kwargs={"literal_binds": True})
        plan = session.execute(text(f"EXPLAIN {compiled}")).scalars().all()
    assert any("ix_events_run_started" in line for line in plan), plan


def test_a_late_event_resolves_an_incomplete_run_without_touching_its_row(pg):
    store(
        pg,
        document("m-2", sequence_number=2),
        document(
            "end", "run_completed",
            {"stop_reason": "COMPLETED", "last_sequence": {AGENT: 2, WORKER: 1}},
            producer_id=WORKER, evidence_basis="OBSERVED", sequence_number=1,
        ),
    )
    (row,) = gaps(pg)
    store(pg, document("m-1", sequence_number=1))
    (kept,) = gaps(pg)
    assert (kept.gap_id, kept.occurred_at) == (row.gap_id, row.occurred_at)
    with Session(pg) as session:
        repository = CoverageGapRepository(session)
        (state,) = repository.run_states(tenant_id="t-1")
        assert (state.completeness, state.still_current) == ("COMPLETE", False)
        (total,) = repository.totals(tenant_id="t-1")
        assert (total.kind, total.count, total.example_run_id) == ("RUN_INCOMPLETE", 1, "run-1")


def test_the_ledger_class_never_raises_without_a_table():
    with fresh_database("ai_eval_3c1") as url:
        factory = SessionFactory(url)
        try:
            RefusedEventLedger(factory).record(b"{", code="INVALID_JSON", stage="validation")
        finally:
            factory.dispose()
