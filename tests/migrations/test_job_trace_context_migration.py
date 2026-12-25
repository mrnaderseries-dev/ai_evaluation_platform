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

MIGRATION = "0023"


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def _statements():
    lines = [
        line
        for line in _migration().path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("--")
    ]
    return " ".join(" ".join(lines).split())


def test_0023_follows_0022_is_followed_by_0024_and_its_checksum_matches():
    migration = _migration()
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    manifest = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")

    assert migration.filename == "0023_job_trace_context.sql"
    assert versions[versions.index("0022") + 1] == MIGRATION
    assert versions[versions.index(MIGRATION) + 1] == "0024"
    assert migration.is_transactional
    assert manifest[MIGRATION].checksum == read_migration(migration.path).checksum


def test_0023_adds_only_a_nullable_traceparent_column_without_default():
    assert _statements() == (
        "ALTER TABLE plan_executions ADD COLUMN IF NOT EXISTS traceparent VARCHAR(64);"
    )


def test_0023_declares_exactly_the_traceparent_column():
    expectations = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION]

    assert {item.describe() for item in expectations.objects} == {
        "column plan_executions.traceparent"
    }


def test_the_orm_column_matches_the_0023_column():
    column = Base.metadata.tables["plan_executions"].c.traceparent

    assert column.nullable is True
    assert column.type.length == 64
    assert column.default is None
    assert column.server_default is None


def test_the_orm_schema_satisfies_the_0023_expectations():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    expectations = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION]
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, expectations) == ()
    finally:
        engine.dispose()
