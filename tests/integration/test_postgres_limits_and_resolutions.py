"""Phase 3C-2 on real PostgreSQL: migration 0026, an exact limit under concurrency, append-only resolutions."""

from __future__ import annotations

import json
import shutil
import uuid

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ai_eval_platform.migrations import MigrationRunner
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.storage.event_limits import EventLimitExceededError
from ai_eval_platform.storage.gap_resolutions import GapResolutionRepository, GapStatus, Resolution
from ai_eval_platform.storage.coverage_gaps import GapKind
from ai_eval_platform.storage.models import CoverageGapResolution, Event, PersistedSignal, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record
from tests.ingestion.gap_support import AGENT, WORKER, codes, consumer_for, document, encoded, gaps, seed, store
from tests.integration.postgres_support import DATABASE_URL, apply_migrations, fresh_database, requires_postgres
from tests.integration.test_postgres_completeness_cost import reads_per_insert, rows_read, warm_up
from tests.integration.test_postgres_profiles_and_gaps import WORKERS, _race
from tests.storage.test_event_limits import final, limit, refused, run_row, started

pytestmark = requires_postgres


@pytest.fixture(scope="module")
def migrated_url():
    with fresh_database("ai_eval_3c2") as url:
        apply_migrations(url)
        yield url


@pytest.fixture()
def pg_url(migrated_url):
    source = make_url(migrated_url)
    name = f"{source.database}_{uuid.uuid4().hex[:8]}"
    admin = create_engine(DATABASE_URL, future=True, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE "{source.database}"')
    try:
        yield source.set(database=name)
    finally:
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


@pytest.fixture()
def pg(pg_url):
    engine = create_engine(pg_url, future=True, pool_size=WORKERS, max_overflow=2)
    seed(engine, "run-1", "run-2")
    try:
        yield engine
    finally:
        engine.dispose()


def _older_chain(tmp_path, last):
    older = tmp_path / "migrations"
    older.mkdir()
    for path in DEFAULT_MIGRATIONS_DIR.glob("*.sql"):
        if path.name[:4] <= last:
            shutil.copy(path, older / path.name)
    manifest = json.loads((DEFAULT_MIGRATIONS_DIR / "expectations.json").read_text(encoding="utf-8"))
    (older / "expectations.json").write_text(
        json.dumps({key: value for key, value in manifest.items() if key <= last}), encoding="utf-8"
    )
    return older


def test_the_chain_applies_from_empty_and_verifies():
    with fresh_database("ai_eval_3c2") as url:
        engine = create_engine(url, future=True)
        try:
            runner = MigrationRunner(engine, directory=DEFAULT_MIGRATIONS_DIR)
            applied = runner.upgrade().applied_versions
            assert (len(applied), applied[-1]) == (29, "0028")
            assert runner.verify() == ()
            assert runner.upgrade().applied_versions == ()
        finally:
            engine.dispose()


SNAPSHOTS = {
    "events": "SELECT to_jsonb(t) - 'derived_from' FROM events t ORDER BY event_id",
    "runs": "SELECT to_jsonb(t) - 'event_count' - 'events_refused_by_limit' FROM runs t ORDER BY run_id",
    "signals": "SELECT to_jsonb(t) FROM persisted_signals t ORDER BY signal_id",
    "profiles": "SELECT to_jsonb(t) FROM agent_profiles t",
    "gaps": "SELECT to_jsonb(t) FROM coverage_gap_occurrences t",
}


def test_an_upgrade_from_0025_keeps_every_row_and_counts_the_events(tmp_path):
    with fresh_database("ai_eval_3c2") as url:
        engine = create_engine(url, future=True)
        try:
            MigrationRunner(engine, directory=_older_chain(tmp_path, "0025")).upgrade()
            with engine.begin() as connection:
                for statement in (
                    "INSERT INTO tenants (tenant_id, name, slug, status, created_at, updated_at) VALUES ('t-1','t-1','t-1','active',now(),now())",
                    "INSERT INTO agents (agent_id, name, status, metadata, tenant_id, created_at, updated_at) VALUES ('agent-t-1','a','active','{}','t-1',now(),now())",
                    "INSERT INTO agent_versions (agent_version_id, agent_id, version, config, status, tenant_id, created_at, updated_at) VALUES ('av-t-1','agent-t-1','1','{}','draft','t-1',now(),now())",
                    "INSERT INTO runs (run_id, agent_id, agent_version_id, status, started_at, metadata, tenant_id, created_at, updated_at) SELECT 'run-' || n,'agent-t-1','av-t-1','running',now(),'{}','t-1',now(),now() FROM generate_series(1,2) n",
                    "INSERT INTO agent_profiles VALUES ('p','t-1','av-t-1','1','{\"profile_version\": \"1\", \"visibility_level\": \"V0\", \"limits\": {}}', repeat('a',64), now())",
                    "INSERT INTO coverage_gap_occurrences VALUES ('g','t-1','EVENT_REFUSED','INVALID_JSON','validation','av-t-1',NULL,NULL,'run-1',now(),'k')",
                ):
                    connection.execute(text(statement))
                old = encoded(document("old-3"))
                for number, (name, producer) in enumerate(
                    (("run_started", WORKER), ("model_called", WORKER), ("model_called", AGENT), ("run_started", None)), 1
                ):
                    connection.execute(
                        text(
                            "INSERT INTO events (event_id, schema_version, system_id, system_version, run_id, sequence_number, "
                            "event_type, occurred_at, payload, producer_id, evidence_basis, tenant_id) VALUES (:id, '1.1', "
                            "'gaia-agent', '1', 'run-1', :n, :name, '2026-10-04T00:00:00+00:00', '{\"model_id\": \"m\"}', :p, 'CLAIMED', 't-1')"
                        ),
                        {"id": f"old-{number}", "n": number, "name": name, "p": producer},
                    )
                connection.execute(text(
                    "INSERT INTO persisted_signals (signal_id, agent_id, run_id, signal_type, scope, payload, payload_type, "
                    "detected_at, recorded_at, origin, tenant_id) VALUES ('s','agent-t-1','run-1','event_observation','run','{}',"
                    "'EventObservationPayload',now(),now(),'base_observation','t-1')"
                ))
                before = {key: connection.execute(text(sql)).scalars().all() for key, sql in SNAPSHOTS.items()}

            runner = MigrationRunner(engine, directory=DEFAULT_MIGRATIONS_DIR)
            assert runner.upgrade().applied_versions == ("0026", "0027", "0028")
            assert runner.verify() == ()
            with engine.connect() as connection:
                assert {key: connection.execute(text(sql)).scalars().all() for key, sql in SNAPSHOTS.items()} == before
            assert run_row(engine, "run-1")[:2] == (3, False)
            assert run_row(engine, "run-2")[:2] == (0, False)

            outcome = consumer_for(engine, FakeConsumer(), RecordingProducer()).process(make_record(old))
            assert outcome.action.value == "accept"
            with Session(engine) as session:
                assert session.get(Event, "old-3").derived_from is None
                assert session.scalar(select(func.count()).select_from(Event)) == 4
                assert session.get(PersistedSignal, "s").origin == "base_observation"
        finally:
            engine.dispose()


def test_many_writers_at_the_limit_store_exactly_the_limit(pg):
    limit(pg, max_events=20)
    store(pg, started())

    def write(index):
        stored = refused = 0
        for number in range(6):
            producer = RecordingProducer()
            item = document(f"w{index}-{number}", producer_id=f"p{index}", sequence_number=number + 1)
            outcome = consumer_for(pg, FakeConsumer(), producer).process(make_record(encoded(item)))
            assert outcome.committed
            stored += outcome.action.value == "accept"
            refused += len(producer.published)
        return stored, refused

    results, errors = _race(write)
    assert errors == []
    assert (sum(s for s, _ in results), sum(r for _, r in results)) == (20, WORKERS * 6 - 20)
    assert run_row(pg)[:2] == (20, True)
    with Session(pg) as session:
        assert session.scalar(select(func.count()).select_from(Event)) == 21
    assert codes(pg, "EVENT_REFUSED") == ["EVENT_LIMIT_EXCEEDED"] * (WORKERS * 6 - 20)
    store(pg, final({WORKER: 2}))
    assert run_row(pg).completeness == "INCOMPLETE"


def test_concurrent_deliveries_of_one_event_count_once(pg):
    limit(pg, max_events=1)
    _results, errors = _race(lambda _index: store(pg, document("same")))
    assert errors == []
    assert run_row(pg)[:2] == (1, False)


def test_a_refusal_racing_the_final_event_never_leaves_a_complete_run(pg):
    for attempt in range(6):
        run_id = f"race-{attempt}"
        seed(pg, run_id)
        if attempt == 0:
            limit(pg, max_events=1)
        ids = {"run_id": run_id}
        store(pg, document(f"{run_id}s", "run_started", {}, producer_id=WORKER, sequence_number=1, **ids),
              document(f"{run_id}a", sequence_number=1, **ids))
        last = document(
            f"{run_id}f", "run_completed", {"stop_reason": "COMPLETED", "last_sequence": {WORKER: 2, AGENT: 1}},
            producer_id=WORKER, sequence_number=2, **ids,
        )

        def deliver(index):
            item = last if index == 0 else document(f"{run_id}x{index}", sequence_number=index + 1, **ids)
            consumer_for(pg, FakeConsumer(), RecordingProducer()).process(make_record(encoded(item)))

        _results, errors = _race(deliver)
        assert errors == []
        assert run_row(pg, run_id).completeness == "INCOMPLETE"


def test_rows_read_per_insert_stay_constant_with_both_limits(pg_url):
    engine = create_engine(pg_url, future=True, pool_size=1, max_overflow=0)
    try:
        warm_up(engine)
        with engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO agent_versions (agent_version_id, agent_id, version, config, status, created_at, updated_at) "
                "SELECT 'av-t-1', agent_id, 'limits', '{}', 'draft', now(), now() FROM runs WHERE run_id = 'run-1'"
            ))
            connection.execute(text("UPDATE runs SET agent_version_id = 'av-t-1' WHERE run_id = 'run-1'"))
        limit(engine, max_events=300, max_payload_bytes=10_000)
        reads = reads_per_insert(engine, 300)
        assert run_row(engine).event_count == 300
        refused(engine, document("over-0", sequence_number=301))
        before = rows_read(engine)
        for number in range(1, 11):
            refused(engine, document(f"over-{number}", sequence_number=301 + number))
        repeated = rows_read(engine) - before
    finally:
        engine.dispose()
    assert max(reads) <= 8
    assert repeated <= 10 * 8
    assert max(reads[150:]) <= max(reads[:150])


def test_derived_from_keeps_null_and_empty_apart(pg):
    store(pg, document("null"), document("none", derived_from=[]), document("some", derived_from=["later"]))
    with pg.connect() as connection:
        rows = connection.execute(text("SELECT event_id, derived_from::text FROM events")).all()
    assert dict(rows) == {"null": None, "none": "[]", "some": '["later"]'}


def test_resolutions_refuse_changes_and_foreign_tenants(pg):
    seed(pg, "run-9", tenant_id="t-2")
    store(pg, document("u", "demo.step", {}))
    with Session(pg) as session:
        repository = GapResolutionRepository(session)
        repository.resolve("av-t-1", GapKind.EVENT_UNREGISTERED, "NAMESPACED_TYPE", Resolution.FIX_ADAPTER,
                           reason="mapped", resolved_by="owner", tenant_id="t-1")
        session.commit()
        (state,) = repository.states(tenant_id="t-1")
        assert state.status is GapStatus.CLOSED
    store(pg, document("u", "demo.step", {}))
    with Session(pg) as session:
        assert GapResolutionRepository(session).states()[0].status is GapStatus.CLOSED
    store(pg, document("u2", "demo.step", {}))
    with Session(pg) as session:
        assert GapResolutionRepository(session).states()[0].status is GapStatus.REGRESSED
    for statement in ("UPDATE coverage_gap_resolutions SET reason = 'x'", "DELETE FROM coverage_gap_resolutions"):
        with pytest.raises(DBAPIError, match="is append-only"):
            with pg.begin() as connection:
                connection.execute(text(statement))
    with pytest.raises(DBAPIError):
        with Session(pg) as session:
            session.add(CoverageGapResolution(
                tenant_id="t-1", agent_version_id="av-t-2", kind="EVENT_REFUSED", code="X",
                resolution="NOT_NOW", reason="r", resolved_by="o",
            ))
            session.flush()


def test_a_refused_insert_leaves_nothing_behind(pg):
    limit(pg, max_payload_bytes=5)
    with pytest.raises(EventLimitExceededError):
        store(pg, document("big"))
    with Session(pg) as session:
        assert session.scalar(select(func.count()).select_from(Event)) == 0
        EventRepository(session).mark_limit_refusal("run-1")
        EventRepository(session).mark_limit_refusal("no-such-run")
        session.commit()
        assert session.get(Run, "run-1").events_refused_by_limit is True
    assert gaps(pg) == []
