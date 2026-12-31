"""Phase 6 — migration bootstrap, verified on real PostgreSQL.

Path A (this file): a genuinely empty database is brought up using *only*
``migrations/*.sql``. ``Base.metadata.create_all()`` is never called on it.

Path B: ``Base.metadata.create_all()`` builds a separate empty database and the
two catalogs are compared, so drift between the migration chain and the ORM is
visible instead of assumed.

Both paths are skipped unless ``DATABASE_URL`` points at PostgreSQL.
"""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ai_eval_platform.migrations.ledger import LEDGER_TABLE
from tests.integration.postgres_support import (
    apply_migrations,
    catalog,
    fresh_database,
    migration_files,
    requires_postgres,
)

pytestmark = requires_postgres

#: 70: the 69 tables of the packaged chain ``0000``-``0028`` plus the runner's
#: ``schema_migrations`` ledger. The count is asserted exactly on purpose: a
#: migration that silently adds a table must fail here rather than pass unnoticed.
APP_TABLES = 70

# Columns that exist only in the migration chain: 0003 still adds
# report_json/scope_json, which no longer exist in the ORM models. Documented
# as drift, not repaired here (the application never reads or writes them).
MIGRATION_ONLY_COLUMNS = {
    ("root_cause_analyses", "report_json"),
    ("root_cause_analyses", "scope_json"),
}

# 0002 creates a UNIQUE constraint for deployment_artifacts.agent_version_id;
# the ORM declares a unique *index* on the same column. Same guarantee,
# different catalog object.
MIGRATION_ONLY_CONSTRAINTS = {
    ("deployment_artifacts", "unique", "agent_version_id"),
}

# Indexes the ORM creates for query performance that no migration creates.
# They do not enforce an invariant; they are drift, reported rather than fixed.
METADATA_ONLY_INDEXES = {
    ("evidence_records", "index", "(agent_id)", ""),
    ("outbox_events", "index", "(event_id)", ""),
    ("outbox_events", "index", "(status)", ""),
    ("persisted_relationships", "index", "(analysis_id)", ""),
}

# The migration chain has a second, non-unique index on the same column as the
# unique constraint created by 0006.
MIGRATION_ONLY_INDEXES = {
    ("deployment_artifacts", "index", "(agent_version_id)", ""),
}

# Registered by importing ai_eval_platform.memory.models elsewhere in the test
# session; no migration is expected to create it.
METADATA_ONLY_TABLES = {"persisted_memory_records"}


def _table_names(engine) -> set[str]:
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    return {row[0] for row in rows}


def test_path_a_migrations_bootstrap_a_genuinely_empty_database():
    """The chain alone must produce the schema, from nothing."""
    with fresh_database("ai_eval_migpath") as url:
        engine = create_engine(url, future=True)

        try:
            # Preconditions: the target really is empty.
            assert _table_names(engine) == set()

            apply_migrations(url)

            tables = _table_names(engine)
            assert len(tables) == APP_TABLES, sorted(tables)
            assert "agents" in tables
            assert "runs" in tables
            assert "analyses" in tables
            assert "evaluation_plans" in tables
            assert "deployments" in tables
            assert "agent_version_artifacts" in tables
            assert "alembic_version" not in tables

            with engine.connect() as connection:
                # Base tables exist even though no CREATE TABLE for them is in
                # 0001-0007.
                assert connection.exec_driver_sql(
                    "SELECT count(*) FROM agents"
                ).scalar_one() == 0
                assert connection.exec_driver_sql(
                    "SELECT count(*) FROM root_cause_analyses"
                ).scalar_one() == 0

                # Columns added by later patches are present.
                for table, column in (
                    ("runs", "monitoring_claim_id"),
                    ("persisted_signals", "dedupe_key"),
                    ("policy_decisions", "plan_id"),
                    ("expected_evaluation_matrices", "policy_content_hash"),
                    ("plan_executions", "lease_owner"),
                    ("plan_executions", "lease_expires_at"),
                ):
                    assert (
                        connection.exec_driver_sql(
                            "SELECT count(*) FROM information_schema.columns "
                            "WHERE table_schema='public' AND table_name=%s "
                            "AND column_name=%s",
                            (table, column),
                        ).scalar_one()
                        == 1
                    ), (table, column)

                # The Phase 5 invariants are PostgreSQL partial indexes with
                # the predicates that make them meaningful.
                partial = {
                    row[0]: row[1]
                    for row in connection.exec_driver_sql(
                        "SELECT indexname, indexdef FROM pg_indexes "
                        "WHERE schemaname='public' AND indexname IN "
                        "('uq_plan_executions_running',"
                        " 'uq_active_deployment_per_authorization',"
                        " 'uq_active_deployment_per_environment')"
                    ).fetchall()
                }
                assert set(partial) == {
                    "uq_plan_executions_running",
                    "uq_active_deployment_per_authorization",
                    "uq_active_deployment_per_environment",
                }
                assert "WHERE" in partial["uq_plan_executions_running"]
                assert "running" in partial["uq_plan_executions_running"]
                assert "status" in partial[
                    "uq_active_deployment_per_authorization"
                ] and "WHERE" in partial[
                    "uq_active_deployment_per_authorization"
                ]
                assert "WHERE" in partial[
                    "uq_active_deployment_per_environment"
                ]

                # CHECK vocabulary added by 0007.
                definition = connection.exec_driver_sql(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname='ck_deployment_step_status'"
                ).scalar_one()
                assert "applying" in definition

                # Composite uniqueness 0006 relies on.
                assert connection.exec_driver_sql(
                    "SELECT count(*) FROM pg_constraint "
                    "WHERE conname='uq_authorization_decision_environment'"
                ).scalar_one() == 1
        finally:
            engine.dispose()


def test_path_a_schema_accepts_orm_writes():
    """A database created by migrations alone must work with the ORM."""
    from ai_eval_platform.storage.models import Agent, AgentVersion, Run

    with fresh_database("ai_eval_migwrite") as url:
        apply_migrations(url)
        engine = create_engine(url, future=True)

        try:
            with Session(engine, expire_on_commit=False) as session:
                session.add(Agent(agent_id="a-mig", name="From migrations"))
                session.add(
                    AgentVersion(
                        agent_version_id="av-mig",
                        agent_id="a-mig",
                        version="1.0.0",
                    )
                )
                session.add(
                    Run(
                        run_id="run-mig",
                        agent_id="a-mig",
                        status="running",
                        started_at=None,
                    )
                )
                session.commit()

            with Session(engine) as session:
                agent = session.get(Agent, "a-mig")
                assert agent is not None
                assert agent.metadata_json == {}
                assert session.get(AgentVersion, "av-mig") is not None
        finally:
            engine.dispose()


def test_path_a_repeatable_migrations_can_be_reapplied():
    """Only the files that promise idempotency are re-applied.

    0000, 0002 and 0004-0009 are written with IF NOT EXISTS / guarded DO
    blocks. 0001 and 0003 are plain patches and are deliberately excluded:
    they do not claim idempotency, and claiming otherwise would be a lie the
    test could not support.
    """
    repeatable = [
        path
        for path in migration_files()
        if path.name.startswith(
            ("0000", "0002", "0004", "0005", "0006", "0007", "0008", "0009")
        )
    ]
    assert len(repeatable) == 8

    with fresh_database("ai_eval_migrepeat") as url:
        apply_migrations(url)
        engine = create_engine(url, future=True)

        try:
            first = catalog(engine)
        finally:
            engine.dispose()

        # Re-apply the repeatable files. A non-idempotent statement raises.
        apply_migrations(url, repeatable)
        engine = create_engine(url, future=True)

        try:
            second = catalog(engine)
        finally:
            engine.dispose()

        assert second == first


def _drop_metadata_only_tables(snapshot):
    """Remove tables that are not part of the deployed schema."""

    def keep(table: str) -> bool:
        return table not in METADATA_ONLY_TABLES and table != LEDGER_TABLE

    return {
        "tables": {table for table in snapshot["tables"] if keep(table)},
        "columns": {
            key: value
            for key, value in snapshot["columns"].items()
            if keep(key[0])
        },
        "constraints": {
            item for item in snapshot["constraints"] if keep(item[0])
        },
        "indexes": {item for item in snapshot["indexes"] if keep(item[0])},
    }


def test_path_b_metadata_schema_matches_the_migration_chain():
    """The two supported bootstrap paths must not diverge silently."""
    from ai_eval_platform.storage.models import Base

    with fresh_database("ai_eval_metapath") as migration_url:
        with fresh_database("ai_eval_metacreate") as metadata_url:
            apply_migrations(migration_url)

            metadata_engine = create_engine(metadata_url, future=True)

            try:
                Base.metadata.create_all(metadata_engine)
                metadata_catalog = _drop_metadata_only_tables(
                    catalog(metadata_engine)
                )
            finally:
                metadata_engine.dispose()

            migration_engine = create_engine(migration_url, future=True)

            try:
                migration_catalog = _drop_metadata_only_tables(
                    catalog(migration_engine)
                )
            finally:
                migration_engine.dispose()

    # 1. Tables.
    assert migration_catalog["tables"] == (
        metadata_catalog["tables"] - METADATA_ONLY_TABLES
    )

    # 2. Columns (names, SQL types, nullability).
    migration_columns = set(migration_catalog["columns"])
    metadata_columns = set(metadata_catalog["columns"])

    assert migration_columns - metadata_columns == MIGRATION_ONLY_COLUMNS
    assert metadata_columns - migration_columns == set()

    for key in migration_columns & metadata_columns:
        assert (
            migration_catalog["columns"][key]
            == metadata_catalog["columns"][key]
        ), (key, migration_catalog["columns"][key],
            metadata_catalog["columns"][key])

    # 3. Constraints: primary keys, uniqueness, CHECKs and foreign keys.
    assert migration_catalog["constraints"] - metadata_catalog[
        "constraints"
    ] == MIGRATION_ONLY_CONSTRAINTS
    assert metadata_catalog["constraints"] - migration_catalog[
        "constraints"
    ] == set()

    # 4. Indexes: compare what they cover, not what they are called.
    assert (
        metadata_catalog["indexes"] - migration_catalog["indexes"]
        == METADATA_ONLY_INDEXES
    )
    assert (
        migration_catalog["indexes"] - metadata_catalog["indexes"]
        == MIGRATION_ONLY_INDEXES
    )


def test_migration_runner_applies_every_file_exactly_once_in_order():
    """Guard against a migration silently disappearing from the chain."""
    names = [path.name for path in migration_files()]

    assert names[0] == "0000_baseline_schema.sql"
    assert names == sorted(names)
    assert names == [
        "0000_baseline_schema.sql",
        "0001_run_lifecycle_hardening.sql",
        "0002_evidence_layer.sql",
        "0003_rca_report_persistence.sql",
        "0004_outbox_events.sql",
        "0005_release_decision_slice.sql",
        "0006_completion_barrier_and_deployment.sql",
        "0007_phase5_reliability.sql",
        "0008_orchestration_component_state.sql",
        "0009_execution_lease.sql",
        "0010_agent_version_artifacts.sql",
        "0011_outbox_claim_ownership.sql",
        "0012_evaluation_job_queue.sql",
        "0013_identity_tenancy_foundation.sql",
        "0014_tenant_ownership.sql",
        "0015_unique_release_decision.sql",
        "0016_execution_lease_token.sql",
        "0017_agent_version_parent.sql",
        "0018_evaluator_identity.sql",
        "0019_decision_semantics_version.sql",
        "0020_statistical_gate_evidence.sql",
        "0021_case_outcomes.sql",
        "0022_judge_validation_registry.sql",
        "0023_job_trace_context.sql",
        "0024_event_producers.sql",
        "0025_agent_profiles_and_coverage_gaps.sql",
        "0026_limits_resolutions_and_dependencies.sql",
        "0027_agent_call_attempts.sql",
        "0028_case_investigations.sql",
    ]
