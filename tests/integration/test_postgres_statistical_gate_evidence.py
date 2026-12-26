from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.migrations import DEFAULT_MIGRATIONS_DIR, MigrationRunner, discover
from ai_eval_platform.storage.models import (
    Base,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    StatisticalGateEvidenceRecord,
    Tenant,
)
from ai_eval_platform.storage.repositories import StatisticalGateEvidenceRepository
from tests.integration.postgres_support import catalog, fresh_database, requires_postgres

pytestmark = requires_postgres

TABLE = "statistical_gate_evidence"
TRIGGER = "trg_statistical_gate_evidence_tenant_parent"
CREATED = datetime(2026, 12, 22, tzinfo=timezone.utc)
REPORT = {"method_version": "paired-gate/2", "metrics": []}


def _only(entries, table):
    if isinstance(entries, dict):
        return {key: value for key, value in entries.items() if key[0] == table}
    return {entry for entry in entries if entry[0] == table}


def _migrated(url):
    engine = create_engine(url, future=True)
    result = MigrationRunner(engine).upgrade()
    assert result.applied_versions == tuple(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    assert result.applied_versions[-1] == "0025"
    assert MigrationRunner(engine).verify() == ()
    return engine


def _seed(session):
    session.add_all(
        [
            Tenant(tenant_id="tenant-a", name="A", slug="tenant-a"),
            Tenant(tenant_id="tenant-b", name="B", slug="tenant-b"),
        ]
    )
    session.flush()
    for plan_id, tenant_id in (("plan-a", "tenant-a"), ("plan-unowned", None)):
        session.add(
            PersistedEvaluationPlan(
                plan_id=plan_id,
                agent_id="agent-1",
                agent_type="rag",
                from_agent_version_id="base-1",
                to_agent_version_id="cand-1",
                change_id="change-1",
                strategy_name="s",
                strategy_version="1",
                policy_version="3.0.0-test",
                content_hash="h" * 64,
                plan_payload={},
                tenant_id=tenant_id,
            )
        )
    session.flush()
    session.add(PersistedPlanExecution(execution_id="exec-a", plan_id="plan-a", status="completed", tenant_id="tenant-a", evaluation_run_ids=[]))
    session.add(PersistedPlanExecution(execution_id="exec-unowned", plan_id="plan-unowned", status="completed", tenant_id=None, evaluation_run_ids=[]))
    session.flush()


def _row(execution_id, tenant_id):
    return StatisticalGateEvidenceRecord(
        statistical_gate_evidence_id=f"sge-{execution_id}-{tenant_id}",
        execution_id=execution_id,
        tenant_id=tenant_id,
        policy_version="3.0.0-test",
        policy_content_hash="p" * 64,
        method_version="paired-gate/2",
        candidate_version_id="cand-1",
        baseline_version_id="base-1",
        evaluation_run_ids=[],
        report=REPORT,
        content_hash=content_hash(REPORT),
        created_at=CREATED,
    )


def test_the_packaged_chain_creates_0020_as_the_orm_declares_it():
    with fresh_database("ai_eval_sge_mig") as migrated_url, fresh_database("ai_eval_sge_orm") as orm_url:
        migrated = _migrated(migrated_url)
        orm = create_engine(orm_url, future=True)
        try:
            Base.metadata.create_all(orm)
            from_migrations = catalog(migrated)
            from_metadata = catalog(orm)

            assert TABLE in from_migrations["tables"]
            for key in ("columns", "constraints", "indexes"):
                assert _only(from_migrations[key], TABLE) == _only(from_metadata[key], TABLE), key
        finally:
            migrated.dispose()
            orm.dispose()


def test_the_0020_tenant_guard_trigger_is_installed():
    with fresh_database("ai_eval_sge_trg") as url:
        engine = _migrated(url)
        try:
            with engine.connect() as connection:
                rows = connection.exec_driver_sql(
                    "SELECT t.tgname, p.proname FROM pg_trigger t "
                    "JOIN pg_class c ON c.oid = t.tgrelid "
                    "JOIN pg_proc p ON p.oid = t.tgfoid "
                    "WHERE c.relname = %s AND NOT t.tgisinternal",
                    (TABLE,),
                ).fetchall()
            assert [tuple(row) for row in rows] == [(TRIGGER, "enforce_tenant_parent")]
        finally:
            engine.dispose()


def test_the_0020_tenant_guard_refuses_a_cross_tenant_row():
    with fresh_database("ai_eval_sge_cross") as url:
        engine = _migrated(url)
        try:
            with Session(engine) as session:
                _seed(session)
                session.add(_row("exec-a", "tenant-b"))
                with pytest.raises(DBAPIError, match="cross-tenant parent reference refused"):
                    session.flush()
                session.rollback()
        finally:
            engine.dispose()


def test_the_0020_tenant_guard_refuses_an_owned_row_on_an_unowned_execution():
    with fresh_database("ai_eval_sge_unowned") as url:
        engine = _migrated(url)
        try:
            with Session(engine) as session:
                _seed(session)
                session.add(_row("exec-unowned", "tenant-a"))
                with pytest.raises(DBAPIError, match="unowned parent"):
                    session.flush()
                session.rollback()
        finally:
            engine.dispose()


def test_the_repository_writes_a_same_tenant_row_and_an_unowned_row():
    with fresh_database("ai_eval_sge_ok") as url:
        engine = _migrated(url)
        try:
            with Session(engine) as session:
                _seed(session)
                repository = StatisticalGateEvidenceRepository(session)
                for execution_id in ("exec-a", "exec-unowned"):
                    repository.create(
                        execution_id=execution_id,
                        policy_version="3.0.0-test",
                        policy_content_hash="p" * 64,
                        method_version="paired-gate/2",
                        candidate_version_id="cand-1",
                        baseline_version_id="base-1",
                        evaluation_run_ids=(),
                        report=REPORT,
                        content_hash=content_hash(REPORT),
                        created_at=CREATED,
                    )
                session.commit()
                assert repository.get_for_execution("exec-a").tenant_id == "tenant-a"
                assert repository.get_for_execution("exec-unowned").tenant_id is None
        finally:
            engine.dispose()
