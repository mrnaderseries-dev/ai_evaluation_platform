"""Migration 0025: agent profiles, the coverage gap ledger and the unregistered mark."""

from __future__ import annotations

from sqlalchemy import create_engine

from ai_eval_platform.migrations import (
    check_expectations,
    discover,
    load_manifest,
    read_migration,
)
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.storage.coverage_gaps import GapKind
from ai_eval_platform.storage.models import Base

MIGRATION = "0025"
TABLES = ("agent_profiles", "coverage_gap_occurrences")


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def _sql() -> str:
    return _migration().path.read_text(encoding="utf-8")


def _expectations():
    return load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION]


def test_0025_follows_0024_and_its_checksum_matches():
    migration = _migration()
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))

    assert migration.filename == "0025_agent_profiles_and_coverage_gaps.sql"
    position = versions.index(MIGRATION)
    assert versions[position - 1 : position + 2] == ["0024", MIGRATION, "0026"]
    assert _expectations().checksum == read_migration(migration.path).checksum


def test_0025_adds_two_tables_and_one_nullable_column_and_rewrites_nothing():
    sql = _sql()

    assert sql.count("CREATE TABLE IF NOT EXISTS") == 2
    assert "ADD COLUMN IF NOT EXISTS registration VARCHAR(16);" in sql
    for forbidden in ("DROP TABLE", "DROP COLUMN", "DELETE FROM", "INSERT INTO", "UPDATE EVENTS"):
        assert forbidden not in sql.upper()
    assert "--" not in sql


def test_the_manifest_names_every_object_and_the_orm_satisfies_it():
    described = {item.describe() for item in _expectations().objects}

    assert described == {
        "table agent_profiles",
        "table coverage_gap_occurrences",
        "column events.registration",
        "constraint events.ck_events_registration",
        "constraint agent_profiles.uq_agent_profiles_version",
        "constraint agent_profiles.ck_agent_profiles_content_hash",
        "constraint coverage_gap_occurrences.uq_coverage_gap_occurrences_source",
        "constraint coverage_gap_occurrences.ck_coverage_gap_occurrences_kind",
        "index ix_agent_profiles_tenant_id",
        "index ix_coverage_gap_occurrences_tenant_id",
        "index ix_coverage_gap_occurrences_totals",
        "index ix_coverage_gap_occurrences_run_id",
        "index ix_events_run_started",
    }

    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, _expectations()) == ()
    finally:
        engine.dispose()


def test_the_sql_and_the_orm_name_the_same_columns_and_nullability():
    sql = _sql()

    for name in TABLES:
        start = sql.index(f"CREATE TABLE IF NOT EXISTS {name} (")
        lines = [line.strip() for line in sql[start : sql.index("\n);", start)].splitlines()[1:]]
        declared = {line.split()[0]: "NOT NULL" not in line for line in lines if line.split()[0].islower()}
        table = Base.metadata.tables[name]
        assert {column.name: column.nullable for column in table.columns} == declared


def test_0025_allows_exactly_the_ten_kinds_that_existed_before_0027():
    kinds = {kind.value for kind in GapKind} - {"AGENT_CALL_FAILED"}
    assert kinds == {
        "EVENT_REFUSED",
        "EVENT_UNREGISTERED",
        "FIELD_MISSING",
        "NOT_OBSERVABLE",
        "RUN_INCOMPLETE",
        "EVALUATION_REFUSED",
        "RUN_CONTRADICTORY",
        "UNEXPLAINED_FAILURE",
        "TOOL_UNDECLARED",
        "TOTALS_MISMATCH",
    }
    for kind in kinds:
        assert f"'{kind}'" in _sql()
    assert "AGENT_CALL_FAILED" not in _sql()


def test_both_tables_are_append_only_and_tenant_guarded_in_postgresql():
    sql = _sql()

    for table in TABLES:
        assert (
            f"BEFORE UPDATE OR DELETE ON {table}\n    FOR EACH ROW\n"
            "    EXECUTE FUNCTION coverage_ledger_append_only();"
        ) in sql
    assert "enforce_tenant_parent(\n        'agent_versions', 'agent_version_id', 'agent_version_id'\n    )" in sql
    assert "enforce_tenant_parent(\n        'runs', 'run_id', 'run_id'\n    )" in sql
