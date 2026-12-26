"""PostgreSQL-backed gauges and scrape throttling."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from ai_eval_platform.observability import metrics
from ai_eval_platform.storage.models import (
    Base,
    OutboxEvent,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    Tenant,
)
from ai_eval_platform.storage.repositories import (
    JOB_STATUS_COMPLETED,
    JOB_STATUS_PENDING,
)

from tests.observability.helpers import value

BASE = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


def _database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()

    if not url:
        pytest.skip(
            "DATABASE_URL is not set; PostgreSQL gauge tests need a real "
            "database and are not run against SQLite."
        )

    return url


@pytest.fixture
def postgres_schema():
    admin = create_engine(_database_url(), future=True)
    schema = f"obs_gauge_{uuid.uuid4().hex[:10]}"

    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))

    engine = admin.execution_options(schema_translate_map={None: schema})
    tables = [
        Tenant.__table__,
        PersistedEvaluationPlan.__table__,
        PersistedPlanExecution.__table__,
        OutboxEvent.__table__,
    ]
    Base.metadata.create_all(engine, tables=tables)
    Session = sessionmaker(
        bind=engine, autoflush=False, expire_on_commit=False
    )

    @contextmanager
    def factory():
        session = Session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    try:
        yield factory
    finally:
        engine.dispose()

        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))

        admin.dispose()


def _seed(factory) -> None:
    with factory() as session:
        session.add(
            PersistedEvaluationPlan(
                plan_id="plan-gauge",
                agent_id="agent-1",
                agent_type="agentic_rag",
                from_agent_version_id="v1",
                to_agent_version_id="v2",
                change_id="change-gauge",
                strategy_name="agentic_rag",
                strategy_version="1",
                policy_version="policy-1",
                content_hash="hash",
                plan_payload={},
                created_at=BASE,
            )
        )
        session.add_all(
            [
                PersistedPlanExecution(
                    execution_id="gauge-pending",
                    plan_id="plan-gauge",
                    status=JOB_STATUS_PENDING,
                    attempt_count=0,
                    max_attempts=3,
                    evaluation_run_ids=[],
                    created_at=BASE,
                ),
                PersistedPlanExecution(
                    execution_id="gauge-completed",
                    plan_id="plan-gauge",
                    status=JOB_STATUS_COMPLETED,
                    attempt_count=1,
                    max_attempts=3,
                    evaluation_run_ids=[],
                    created_at=BASE,
                ),
                OutboxEvent(
                    event_id="outbox-gauge-1",
                    aggregate_type="release_decision",
                    aggregate_id="decision-1",
                    topic="release-decisions",
                    message_key="run-1",
                    payload={"event_id": "outbox-gauge-1"},
                    status="pending",
                    attempts=0,
                    created_at=BASE,
                ),
                OutboxEvent(
                    event_id="outbox-gauge-2",
                    aggregate_type="release_decision",
                    aggregate_id="decision-1",
                    topic="release-decisions",
                    message_key="run-1",
                    payload={"event_id": "outbox-gauge-2"},
                    status="claimed",
                    attempts=1,
                    created_at=BASE,
                ),
            ]
        )


def test_gauges_reflect_rows_and_reset_stale_statuses(postgres_schema):
    _seed(postgres_schema)
    metrics.register_database_gauges(
        postgres_schema, interval_seconds=0.0
    )

    metrics.render()

    assert value(metrics.JOBS_PENDING.name, status="pending") == 1
    assert value(metrics.JOBS_PENDING.name, status="completed") == 1
    assert value(metrics.OLDEST_PENDING_JOB_AGE.name) > 0
    assert value(metrics.OUTBOX_BACKLOG.name) == 2
    assert value(metrics.OUTBOX_OLDEST_PENDING_AGE.name) > 0

    with postgres_schema() as session:
        session.get(PersistedPlanExecution, "gauge-pending").status = (
            JOB_STATUS_COMPLETED
        )
        session.query(OutboxEvent).delete()

    metrics.render()

    assert value(metrics.JOBS_PENDING.name, status="pending") == 0
    assert value(metrics.JOBS_PENDING.name, status="completed") == 2
    assert value(metrics.OLDEST_PENDING_JOB_AGE.name) == 0
    assert value(metrics.OUTBOX_BACKLOG.name) == 0
    assert value(metrics.OUTBOX_OLDEST_PENDING_AGE.name) == 0


def test_twenty_concurrent_scrapes_refresh_the_database_at_most_once():
    calls = 0
    lock = threading.Lock()

    def factory():
        nonlocal calls

        with lock:
            calls += 1

        raise RuntimeError("no database in this test")

    metrics.register_database_gauges(factory, interval_seconds=3600.0)
    metrics.render()
    first = calls

    with ThreadPoolExecutor(max_workers=20) as pool:
        list(pool.map(lambda _: metrics.render(), range(20)))

    assert first == 1
    assert calls == 1


def test_first_refresh_runs_at_once_on_a_low_monotonic_clock(monkeypatch):
    now = 10.0
    runs: list[float] = []

    monkeypatch.setattr(metrics, "_refreshers", [])
    monkeypatch.setattr(
        metrics, "time", SimpleNamespace(monotonic=lambda: now)
    )
    metrics.register_refresher(
        lambda: runs.append(now), interval_seconds=3600.0
    )

    metrics.render()
    assert runs == [10.0]

    now = 3609.0
    metrics.render()
    assert runs == [10.0]

    now = 3610.0
    metrics.render()
    assert runs == [10.0, 3610.0]
