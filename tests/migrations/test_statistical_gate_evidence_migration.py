from __future__ import annotations

from sqlalchemy import create_engine, inspect

from ai_eval_platform.migrations import (
    check_expectations,
    discover,
    load_manifest,
    read_migration,
)
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.storage.models import Base

MIGRATION = "0020"
TABLE = "statistical_gate_evidence"


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def test_0020_is_packaged_before_0021_and_its_checksum_matches():
    migration = _migration()
    manifest = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))

    assert migration.filename == "0020_statistical_gate_evidence.sql"
    assert versions[versions.index(MIGRATION) + 1] == "0021"
    assert manifest[MIGRATION].checksum == read_migration(migration.path).checksum


def test_0020_declares_the_statistical_gate_objects():
    described = {item.describe() for item in load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION].objects}

    assert described == {
        f"table {TABLE}",
        f"index ix_{TABLE}_content_hash",
        f"index ix_{TABLE}_tenant_id",
    }


def test_the_orm_schema_satisfies_the_0020_expectations():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    expectations = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION]
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, expectations) == ()
    finally:
        engine.dispose()


def test_the_0020_sql_and_the_orm_name_the_same_columns_and_constraints():
    sql = _migration().path.read_text(encoding="utf-8")
    table = Base.metadata.tables[TABLE]

    assert f"CREATE TABLE IF NOT EXISTS {TABLE}" in sql
    assert {column.name for column in table.columns} == {
        "statistical_gate_evidence_id",
        "execution_id",
        "tenant_id",
        "policy_version",
        "policy_content_hash",
        "method_version",
        "candidate_version_id",
        "baseline_version_id",
        "evaluation_run_ids",
        "report",
        "content_hash",
        "created_at",
    }
    for column in table.columns:
        assert column.name in sql
        assert column.nullable == (column.name in {"tenant_id", "baseline_version_id"})
    assert "PRIMARY KEY (statistical_gate_evidence_id)" in sql
    assert "UNIQUE (execution_id)" in sql
    assert "REFERENCES plan_executions (execution_id) ON DELETE RESTRICT" in sql
    assert "REFERENCES tenants (tenant_id) ON DELETE RESTRICT" in sql
    foreign_keys = {(fk.parent.name, fk.target_fullname, fk.ondelete) for fk in table.foreign_keys}
    assert foreign_keys == {
        ("execution_id", "plan_executions.execution_id", "RESTRICT"),
        ("tenant_id", "tenants.tenant_id", "RESTRICT"),
    }
    uniques = {tuple(c.name for c in constraint.columns) for constraint in table.constraints if constraint.__class__.__name__ == "UniqueConstraint"}
    assert uniques == {("execution_id",)}


def test_the_0020_sql_adds_only_the_tenant_guard_trigger_and_no_function_or_data_change():
    sql = _migration().path.read_text(encoding="utf-8")
    statements = [part.strip() for part in sql.split(";") if part.strip()]

    assert [statement.upper().split()[0:2] for statement in statements] == [
        ["CREATE", "TABLE"],
        ["CREATE", "INDEX"],
        ["CREATE", "INDEX"],
        ["DROP", "TRIGGER"],
        ["CREATE", "TRIGGER"],
    ]
    assert "CREATE OR REPLACE FUNCTION" not in sql.upper() and "CREATE FUNCTION" not in sql.upper()
    trigger = statements[-1]
    assert "trg_statistical_gate_evidence_tenant_parent" in trigger
    assert "BEFORE INSERT OR UPDATE ON statistical_gate_evidence" in trigger
    assert "WHEN (NEW.tenant_id IS NOT NULL)" in trigger
    assert "enforce_tenant_parent(\n        'plan_executions', 'execution_id', 'execution_id'\n    )" in trigger


def test_the_0020_guard_matches_the_evidence_bundle_guard_from_0014():
    (tenancy,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == "0014"]
    tenancy_sql = tenancy.path.read_text(encoding="utf-8")

    assert "CREATE OR REPLACE FUNCTION enforce_tenant_parent()" in tenancy_sql
    assert "EXECUTE FUNCTION enforce_tenant_parent(\n        'plan_executions', 'execution_id', 'execution_id'\n    );" in tenancy_sql
    assert "EXECUTE FUNCTION enforce_tenant_parent(\n        'plan_executions', 'execution_id', 'execution_id'\n    );" in _migration().path.read_text(encoding="utf-8")


def test_sqlite_creates_the_table_with_the_unique_execution_id():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        inspector = inspect(engine)
        uniques = [tuple(item["column_names"]) for item in inspector.get_unique_constraints(TABLE)]
        assert ("execution_id",) in uniques
    finally:
        engine.dispose()
