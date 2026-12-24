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

MIGRATION = "0018"


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def test_0018_is_packaged_and_its_manifest_checksum_matches():
    migration = _migration()
    manifest = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")

    assert migration.filename == "0018_evaluator_identity.sql"
    assert manifest[MIGRATION].checksum == read_migration(migration.path).checksum


def test_0018_declares_the_evaluator_identity_objects():
    expectations = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[
        MIGRATION
    ]

    described = {item.describe() for item in expectations.objects}

    assert described == {
        "table evaluator_manifests",
        "index ix_evaluator_manifests_metric_name",
        "column evaluation_runs.evaluator_set_hash",
        "index ix_evaluation_runs_evaluator_set_hash",
        "column evaluation_results.evaluator_manifest_hash",
        "index ix_evaluation_results_evaluator_manifest_hash",
    }


def test_the_orm_schema_satisfies_the_0018_expectations():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    expectations = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[
        MIGRATION
    ]

    try:
        with engine.connect() as connection:
            mismatches = check_expectations(connection, expectations)
    finally:
        engine.dispose()

    assert mismatches == ()


def test_the_0018_sql_names_the_same_objects_as_the_orm():
    sql = _migration().path.read_text(encoding="utf-8")
    tables = Base.metadata.tables

    assert "CREATE TABLE IF NOT EXISTS evaluator_manifests" in sql
    for column in tables["evaluator_manifests"].columns:
        assert column.name in sql
    assert "evaluator_set_hash VARCHAR(64)" in sql
    assert "evaluator_manifest_hash VARCHAR(64)" in sql
    assert "REFERENCES evaluator_manifests (manifest_hash) ON DELETE RESTRICT" in sql

    foreign_keys = {
        (fk.parent.name, fk.target_fullname, fk.ondelete)
        for fk in tables["evaluation_results"].foreign_keys
    }
    assert (
        "evaluator_manifest_hash",
        "evaluator_manifests.manifest_hash",
        "RESTRICT",
    ) in foreign_keys
