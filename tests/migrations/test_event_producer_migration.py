"""Migration 0024: event producers, the non-unique sequence index, run completeness."""

from __future__ import annotations

from sqlalchemy import Index, UniqueConstraint, create_engine, inspect, text

from ai_eval_platform.migrations import (
    check_expectations,
    discover,
    load_manifest,
    read_migration,
)
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.storage.models import Base

MIGRATION = "0024"
NEW_EVENT_COLUMNS = {
    "producer_id": 128,
    "evidence_basis": 16,
    "trace_id": 128,
    "session_id": 128,
}


def _manifest():
    return load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def _statements() -> str:
    lines = [
        line
        for line in _migration().path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("--")
    ]
    return " ".join(" ".join(lines).split())


def test_0024_follows_0023_is_followed_by_0025_and_its_checksum_matches():
    migration = _migration()
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))

    assert migration.filename == "0024_event_producers.sql"
    assert versions[versions.index("0023") + 1] == MIGRATION
    assert versions[versions.index(MIGRATION) + 1] == "0025"
    assert migration.is_transactional
    assert _manifest()[MIGRATION].checksum == read_migration(migration.path).checksum


def test_0024_adds_nullable_columns_drops_the_unique_constraint_and_adds_an_index():
    statements = _statements()

    for column, length in NEW_EVENT_COLUMNS.items():
        assert (
            f"ALTER TABLE events ADD COLUMN IF NOT EXISTS {column} VARCHAR({length});"
            in statements
        )
    assert (
        "ALTER TABLE runs ADD COLUMN IF NOT EXISTS completeness VARCHAR(16);"
        in statements
    )
    assert (
        "ALTER TABLE events DROP CONSTRAINT IF EXISTS uq_event_run_sequence;"
        in statements
    )
    assert (
        "CREATE INDEX IF NOT EXISTS ix_events_run_producer_sequence "
        "ON events (run_id, producer_id, sequence_number);"
    ) in statements
    assert "NOT NULL" not in statements
    assert "DEFAULT" not in statements
    assert "UPDATE " not in statements
    assert "DELETE " not in statements


def test_0024_declares_its_objects_and_retires_the_unique_constraint():
    expectations = _manifest()[MIGRATION]

    assert {item.describe() for item in expectations.objects} == {
        "column events.producer_id",
        "column events.evidence_basis",
        "column events.trace_id",
        "column events.session_id",
        "column runs.completeness",
        "index ix_events_run_producer_sequence",
        "constraint events.ck_events_evidence_basis",
        "constraint runs.ck_runs_completeness",
    }
    assert {item.describe() for item in expectations.retires} == {
        "constraint events.uq_event_run_sequence",
        "index uq_event_run_sequence",
    }


def test_the_orm_has_no_unique_sequence_and_a_run_producer_sequence_index():
    table = Base.metadata.tables["events"]

    assert not [
        item
        for item in table.constraints
        if isinstance(item, UniqueConstraint)
        and {column.name for column in item.columns} == {"run_id", "sequence_number"}
    ]
    (index,) = [
        item
        for item in table.indexes
        if isinstance(item, Index) and item.name == "ix_events_run_producer_sequence"
    ]
    assert [column.name for column in index.columns] == [
        "run_id",
        "producer_id",
        "sequence_number",
    ]
    assert index.unique is False

    for column, length in NEW_EVENT_COLUMNS.items():
        assert table.c[column].nullable is True
        assert table.c[column].type.length == length
        assert table.c[column].server_default is None

    completeness = Base.metadata.tables["runs"].c.completeness
    assert completeness.nullable is True
    assert completeness.type.length == 16


def test_the_orm_schema_satisfies_the_0024_expectations_and_its_retirements():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, _manifest()[MIGRATION]) == ()
    finally:
        engine.dispose()


def test_a_schema_that_still_holds_the_retired_constraint_fails_0024():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE UNIQUE INDEX uq_event_run_sequence "
                    "ON events (run_id, sequence_number)"
                )
            )
        with engine.connect() as connection:
            mismatches = check_expectations(connection, _manifest()[MIGRATION])
    finally:
        engine.dispose()

    assert [str(item) for item in mismatches] == [
        "index uq_event_run_sequence still present (retired by 0024)"
    ]


def test_0000_no_longer_requires_what_0024_retired():
    manifest = _manifest()
    retired = {item.describe() for item in manifest[MIGRATION].retires}
    declared_by_0000 = {item.describe() for item in manifest["0000"].objects}

    assert retired <= declared_by_0000


def test_the_check_constraints_name_the_closed_lists():
    events = {
        item.name: str(item.sqltext)
        for item in Base.metadata.tables["events"].constraints
        if item.name and item.name.startswith("ck_")
    }
    runs = {
        item.name: str(item.sqltext)
        for item in Base.metadata.tables["runs"].constraints
        if item.name and item.name.startswith("ck_")
    }

    assert events["ck_events_evidence_basis"] == (
        "evidence_basis IS NULL OR evidence_basis IN ('OBSERVED', 'CLAIMED')"
    )
    assert runs["ck_runs_completeness"] == (
        "completeness IS NULL OR completeness IN "
        "('COMPLETE', 'INCOMPLETE', 'CONTRADICTORY', 'UNKNOWN')"
    )
    assert "ck_events_evidence_basis" in _statements()
    assert "ck_runs_completeness" in _statements()


def test_sqlite_create_all_has_no_unique_sequence_index():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        inspector = inspect(engine)
        unique = [
            item
            for item in inspector.get_indexes("events")
            if item.get("unique")
        ] + inspector.get_unique_constraints("events")
    finally:
        engine.dispose()

    assert unique == []
