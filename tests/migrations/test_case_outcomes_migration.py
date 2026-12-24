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

MIGRATION = "0021"
TABLE = "case_outcomes"
COLUMNS = {
    "case_outcome_id",
    "tenant_id",
    "evidence_bundle_id",
    "evaluation_run_id",
    "case_id",
    "revision",
    "dataset_version_id",
    "case_outcome_version",
    "risk",
    "outcome",
    "outcome_rule",
    "reason_codes",
    "judge_manifest_hash",
    "judge_metric_name",
    "judge_risk_level",
    "judge_validated",
    "judge_reason_code",
    "judge_record_id",
    "judge_record_content_hash",
    "judge_resolved_at",
    "judge_tenant_id",
    "details",
    "content_hash",
    "computed_at",
}
NULLABLE = {
    "tenant_id",
    "judge_manifest_hash",
    "judge_metric_name",
    "judge_risk_level",
    "judge_reason_code",
    "judge_record_id",
    "judge_record_content_hash",
    "judge_resolved_at",
    "judge_tenant_id",
}


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def _sql():
    return _migration().path.read_text(encoding="utf-8")


def test_0021_is_packaged_after_0020_and_its_checksum_matches_the_manifest():
    migration = _migration()
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    manifest = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")

    assert migration.filename == "0021_case_outcomes.sql"
    assert versions[versions.index("0020") + 1] == MIGRATION
    assert manifest[MIGRATION].checksum == read_migration(migration.path).checksum


def test_0021_is_followed_by_the_registry_migration_0022():
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    assert versions[versions.index(MIGRATION) + 1] == "0022"


def test_0021_declares_the_case_outcome_objects():
    described = {item.describe() for item in load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION].objects}

    assert described == {
        f"table {TABLE}",
        f"index ix_{TABLE}_tenant_id",
        f"index ix_{TABLE}_evidence_bundle_id",
        f"index ix_{TABLE}_run_case",
        f"index ix_{TABLE}_content_hash",
        f"constraint {TABLE}.uq_{TABLE}_bundle_run_case_revision",
        f"constraint {TABLE}.ck_{TABLE}_revision_positive",
        f"constraint {TABLE}.ck_{TABLE}_risk",
        f"constraint {TABLE}.ck_{TABLE}_outcome",
        f"constraint {TABLE}.ck_{TABLE}_judge_risk_level",
        f"constraint {TABLE}.ck_{TABLE}_validated_has_record",
    }


def test_the_orm_schema_satisfies_the_0021_expectations():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    expectations = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION]
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, expectations) == ()
    finally:
        engine.dispose()


def test_the_0021_sql_and_the_orm_name_the_same_columns_and_constraints():
    sql = _sql()
    table = Base.metadata.tables[TABLE]

    assert f"CREATE TABLE IF NOT EXISTS {TABLE}" in sql
    assert {column.name for column in table.columns} == COLUMNS
    for column in table.columns:
        assert column.name in sql
        assert column.nullable == (column.name in NULLABLE), column.name
    assert "PRIMARY KEY (case_outcome_id)" in sql
    assert "CONSTRAINT uq_case_outcomes_bundle_run_case_revision UNIQUE (evidence_bundle_id, evaluation_run_id, case_id, revision)" in sql
    foreign_keys = {(fk.parent.name, fk.target_fullname, fk.ondelete) for fk in table.foreign_keys}
    assert foreign_keys == {
        ("tenant_id", "tenants.tenant_id", "RESTRICT"),
        ("evidence_bundle_id", "evidence_bundles.bundle_id", "RESTRICT"),
        ("evaluation_run_id", "evaluation_runs.evaluation_run_id", "RESTRICT"),
        ("case_id", "evaluation_cases.case_id", "RESTRICT"),
        ("dataset_version_id", "dataset_versions.dataset_version_id", "RESTRICT"),
    }
    for parent, target in (
        ("tenant_id", "tenants (tenant_id)"),
        ("evidence_bundle_id", "evidence_bundles (bundle_id)"),
        ("evaluation_run_id", "evaluation_runs (evaluation_run_id)"),
        ("case_id", "evaluation_cases (case_id)"),
        ("dataset_version_id", "dataset_versions (dataset_version_id)"),
    ):
        assert f"FOREIGN KEY ({parent}) REFERENCES {target} ON DELETE RESTRICT" in sql
    checks = {constraint.name for constraint in table.constraints if constraint.__class__.__name__ == "CheckConstraint"}
    assert checks == {
        "ck_case_outcomes_revision_positive",
        "ck_case_outcomes_risk",
        "ck_case_outcomes_outcome",
        "ck_case_outcomes_judge_risk_level",
        "ck_case_outcomes_validated_has_record",
    }
    for name in checks:
        assert f"CONSTRAINT {name} CHECK" in sql


def test_the_0021_validated_check_requires_a_record_id_and_a_64_hex_hash_on_postgresql():
    sql = _sql()
    assert "judge_validated = FALSE OR (judge_record_id IS NOT NULL AND judge_record_content_hash ~ '^[0-9a-f]{64}$')" in sql


def test_the_0021_sql_forbids_update_and_delete_and_guards_the_tenant():
    sql = _sql()
    upper = sql.upper()
    assert "CREATE OR REPLACE FUNCTION case_outcomes_append_only()" in sql
    assert "RAISE EXCEPTION 'case_outcomes is append-only'" in sql
    assert "BEFORE UPDATE OR DELETE ON case_outcomes" in sql
    assert "EXECUTE FUNCTION case_outcomes_append_only()" in sql
    assert "BEFORE INSERT OR UPDATE ON case_outcomes" in sql
    assert "FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)" in sql
    assert "enforce_tenant_parent(\n        'evidence_bundles', 'bundle_id', 'evidence_bundle_id'\n    )" in sql
    assert "ALTER TABLE" not in upper
    assert "DROP TABLE" not in upper


def test_0021_creates_only_the_case_outcomes_table():
    sql = _sql()
    assert sql.count("CREATE TABLE") == 1
    for absent in ("case_review_requests", "judge_validation_"):
        assert absent not in sql


def test_sqlite_creates_the_unique_identity():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        inspector = inspect(engine)
        uniques = [tuple(item["column_names"]) for item in inspector.get_unique_constraints(TABLE)]
        assert ("evidence_bundle_id", "evaluation_run_id", "case_id", "revision") in uniques
    finally:
        engine.dispose()
