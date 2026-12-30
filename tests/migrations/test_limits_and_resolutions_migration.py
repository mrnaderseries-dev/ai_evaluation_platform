"""Migration 0026: event count and limit mark on runs, derived_from, gap resolutions."""

from __future__ import annotations

from sqlalchemy import create_engine

from ai_eval_platform.migrations import check_expectations, discover, load_manifest, read_migration
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.storage.gap_resolutions import Resolution
from ai_eval_platform.storage.models import Base

MIGRATION = "0026"


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def _sql():
    return _migration().path.read_text(encoding="utf-8")


def _expectations():
    return load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION]


def test_0026_follows_0025_and_its_checksum_matches():
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    position = versions.index(MIGRATION)
    assert versions[position - 1 : position + 2] == ["0025", MIGRATION, "0027"]
    assert _expectations().checksum == read_migration(_migration().path).checksum


def test_it_deletes_nothing_and_changes_no_event():
    sql = _sql().upper()
    for forbidden in ("DROP TABLE", "DROP COLUMN", "DELETE FROM", "UPDATE EVENTS", "UPDATE PERSISTED_SIGNALS", "--"):
        assert forbidden not in sql
    assert sql.count("UPDATE RUNS") == 1


def test_the_manifest_names_every_object_and_the_orm_satisfies_it():
    assert {item.describe() for item in _expectations().objects} == {
        "table coverage_gap_resolutions",
        "column runs.event_count",
        "column runs.events_refused_by_limit",
        "column events.derived_from",
        "constraint runs.ck_runs_event_count",
        "constraint coverage_gap_resolutions.ck_coverage_gap_resolutions_kind",
        "constraint coverage_gap_resolutions.ck_coverage_gap_resolutions_resolution",
        "index ix_agent_profiles_newest",
        "index ix_coverage_gap_occurrences_states",
        "index ix_coverage_gap_resolutions_tenant_id",
        "index ix_coverage_gap_resolutions_latest",
    }
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, _expectations()) == ()
    finally:
        engine.dispose()


def test_the_table_and_the_orm_agree():
    sql = _sql()
    start = sql.index("CREATE TABLE IF NOT EXISTS coverage_gap_resolutions (")
    lines = [line.strip() for line in sql[start : sql.index("\n);", start)].splitlines()[1:]]
    declared = {line.split()[0]: "NOT NULL" not in line for line in lines if line.split()[0].islower()}
    table = Base.metadata.tables["coverage_gap_resolutions"]
    assert {column.name: column.nullable for column in table.columns} == declared
    for resolution in Resolution:
        assert f"'{resolution.value}'" in sql


def test_resolutions_are_append_only_and_tenant_guarded():
    sql = _sql()
    assert (
        "BEFORE UPDATE OR DELETE ON coverage_gap_resolutions\n    FOR EACH ROW\n"
        "    EXECUTE FUNCTION coverage_ledger_append_only();"
    ) in sql
    assert "enforce_tenant_parent(\n        'agent_versions', 'agent_version_id', 'agent_version_id'\n    )" in sql
