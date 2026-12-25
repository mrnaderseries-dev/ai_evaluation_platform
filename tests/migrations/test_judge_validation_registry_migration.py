from __future__ import annotations

from sqlalchemy import create_engine

from ai_eval_platform.migrations import (
    check_expectations,
    discover,
    load_manifest,
    read_migration,
)
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.storage.models import Base

MIGRATION = "0022"
TABLES = (
    "judge_validation_item_sets",
    "judge_validation_label_sets",
    "judge_validation_studies",
    "judge_validation_item_set_exposures",
    "judge_validation_records",
)


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def _sql():
    return _migration().path.read_text(encoding="utf-8")


def _block(sql, table):
    start = sql.index(f"CREATE TABLE IF NOT EXISTS {table} (")
    return sql[start : sql.index("\n);", start)]


def test_0022_follows_0021_is_followed_by_0023_and_its_checksum_matches():
    migration = _migration()
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    manifest = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")

    assert migration.filename == "0022_judge_validation_registry.sql"
    assert versions[versions.index("0021") + 1] == MIGRATION
    assert versions[versions.index(MIGRATION) + 1] == "0023"
    assert manifest[MIGRATION].checksum == read_migration(migration.path).checksum


def test_0022_creates_exactly_the_five_registry_tables_and_alters_nothing():
    sql = _sql()
    assert sql.count("CREATE TABLE IF NOT EXISTS") == 5
    for table in TABLES:
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in sql
    for forbidden in ("ALTER TABLE", "DROP TABLE", "DELETE FROM", "INSERT INTO"):
        assert forbidden not in sql.upper()


def test_the_manifest_declares_every_registry_table_and_the_orm_satisfies_it():
    expectations = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION]
    described = {item.describe() for item in expectations.objects}
    for table in TABLES:
        assert f"table {table}" in described
    assert "constraint judge_validation_label_sets.ck_judge_validation_label_sets_human" in described
    assert "constraint judge_validation_records.uq_judge_validation_records_prior" in described
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, expectations) == ()
    finally:
        engine.dispose()


def test_the_0022_sql_and_the_orm_name_the_same_columns_nullability_and_checks():
    sql = _sql()
    for table_name in TABLES:
        block = _block(sql, table_name)
        table = Base.metadata.tables[table_name]
        declared = {line.strip().split()[0] for line in block.splitlines()[1:] if line.strip() and line.strip().split()[0].islower()}
        assert {column.name for column in table.columns} == declared, table_name
        for column in table.columns:
            line = next(item for item in block.splitlines() if item.strip().startswith(f"{column.name} "))
            assert ("NOT NULL" not in line) == column.nullable, (table_name, column.name)
        checks = {c.name for c in table.constraints if c.__class__.__name__ == "CheckConstraint"}
        in_sql = {part.split()[0] for part in block.split("CONSTRAINT ")[1:] if part.split()[1] == "CHECK"}
        assert checks == in_sql, table_name
        foreign = {(fk.parent.name, fk.column.table.name, fk.column.name, fk.ondelete) for fk in table.foreign_keys}
        for parent, target, key, ondelete in foreign:
            assert f"FOREIGN KEY ({parent}) REFERENCES {target} ({key}) ON DELETE {ondelete}" in block


def test_the_validated_checks_require_a_pinned_binding_a_window_and_human_labels():
    sql = _sql()
    assert "CHECK (label_origin = 'human')" in sql
    assert "CHECK (annotator_count >= 2)" in sql
    assert "CHECK (annotation_isolation_attested = TRUE)" in sql
    assert "status <> 'VALIDATED' OR (valid_until IS NOT NULL AND valid_until > valid_from AND model_binding_kind <> 'MUTABLE_ALIAS')" in sql
    assert "valid_until IS NULL OR valid_until <= valid_from + INTERVAL '180 days'" in sql
    assert "CHECK (status = 'VALIDATED' OR valid_until IS NULL)" in sql


def test_every_registry_table_is_append_only_in_postgresql():
    sql = _sql()
    assert "CREATE OR REPLACE FUNCTION judge_validation_registry_append_only()" in sql
    assert "RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;" in sql
    for table in TABLES:
        assert f"BEFORE UPDATE OR DELETE ON {table}\n    FOR EACH ROW\n    EXECUTE FUNCTION judge_validation_registry_append_only();" in sql


def test_the_lineage_and_tenant_guards_are_declared():
    sql = _sql()
    assert "CREATE OR REPLACE FUNCTION judge_validation_records_lineage()" in sql
    assert "prior.tenant_id IS DISTINCT FROM NEW.tenant_id" in sql
    assert "BEFORE INSERT ON judge_validation_records\n    FOR EACH ROW\n    EXECUTE FUNCTION judge_validation_records_lineage();" in sql
    assert "ON judge_validation_records (COALESCE(tenant_id, ''), manifest_hash, metric_name, risk_level)\n    WHERE prior_record_id IS NULL;" in sql
    for table, parent, key, child in (
        ("judge_validation_label_sets", "judge_validation_item_sets", "item_set_id", "item_set_id"),
        ("judge_validation_studies", "judge_validation_item_sets", "item_set_id", "item_set_id"),
        ("judge_validation_item_set_exposures", "judge_validation_studies", "study_id", "study_id"),
        ("judge_validation_records", "judge_validation_item_sets", "item_set_id", "item_set_id"),
        ("judge_validation_records", "judge_validation_studies", "study_id", "study_id"),
        ("judge_validation_records", "judge_validation_label_sets", "label_set_id", "label_set_id"),
    ):
        assert (
            f"BEFORE INSERT OR UPDATE ON {table}\n    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)\n"
            f"    EXECUTE FUNCTION enforce_tenant_parent(\n        '{parent}', '{key}', '{child}'\n    );"
        ) in sql
