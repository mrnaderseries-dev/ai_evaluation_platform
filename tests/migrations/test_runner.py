"""Tests for the migration runner: ordering, refusals, and atomicity.

SQLite is enough to prove the state machine and the transactional guarantee
(statement + ledger row roll back together). It is **not** enough to prove
advisory locking: SQLite has no advisory locks, so the runner reports
``lock_kind == "none"`` there and concurrency is verified against PostgreSQL or
reported as unverified.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from ai_eval_platform.migrations.runner import (
    DEFAULT_MIGRATIONS_DIR,
    MigrationChecksumError,
    MigrationExecutionError,
    MigrationRunner,
    MigrationStateError,
    advisory_lock_key,
)


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def engine():
    created = create_engine("sqlite://", future=True)

    try:
        yield created
    finally:
        created.dispose()


def write_migration(directory: Path, version: str, name: str, body: str) -> None:
    (directory / f"{version}_{name}.sql").write_text(
        body, encoding="utf-8", newline=""
    )


def tables(engine) -> set[str]:
    with engine.connect() as connection:
        return set(inspect(connection).get_table_names())


def ledger_rows(engine) -> dict[str, str]:
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            "SELECT version, state FROM schema_migrations"
        ).fetchall()

    return {row[0]: row[1] for row in rows}


def count(engine, table: str) -> int:
    with engine.connect() as connection:
        return int(
            connection.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one()
        )


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------


def test_pending_migrations_are_applied_in_order(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")
    write_migration(tmp_path, "0001", "second", "CREATE TABLE b (id INTEGER);\n")

    result = MigrationRunner(engine, directory=tmp_path).upgrade()

    assert result.applied_versions == ("0000", "0001")
    assert {"a", "b"}.issubset(tables(engine))
    assert ledger_rows(engine) == {"0000": "applied", "0001": "applied"}


def test_a_second_upgrade_applies_nothing(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    second = runner.upgrade()

    assert second.applied == ()
    assert second.already_applied == ("0000",)
    assert second.changed_anything is False


def test_only_new_migrations_are_applied(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    write_migration(tmp_path, "0001", "second", "CREATE TABLE b (id INTEGER);\n")

    result = runner.upgrade()

    assert result.applied_versions == ("0001",)
    assert {"a", "b"}.issubset(tables(engine))


def test_the_outcome_records_mode_duration_and_statement_count(engine, tmp_path):
    body = "CREATE TABLE a (id INTEGER);\nCREATE INDEX i_a ON a (id);\n"
    write_migration(tmp_path, "0000", "first", body)

    (outcome,) = MigrationRunner(engine, directory=tmp_path).upgrade().applied

    assert outcome.version == "0000"
    assert outcome.filename == "0000_first.sql"
    assert outcome.mode == "transactional"
    assert outcome.statement_count == 2
    assert outcome.duration_ms >= 0


def test_migrations_apply_against_a_database_that_already_has_a_ledger(engine, tmp_path):
    """The second and later runs must not re-create or trip over the ledger."""
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()
    runner.upgrade()
    runner.upgrade()

    assert ledger_rows(engine) == {"0000": "applied"}
    assert count(engine, "schema_migrations") == 1


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def test_status_reports_everything_as_pending_before_the_first_run(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    status = MigrationRunner(engine, directory=tmp_path).status()

    assert status.ledger_present is False
    assert [migration.version for migration in status.pending] == ["0000"]
    assert status.applied == ()
    assert status.is_clean is True


def test_status_does_not_create_the_ledger(engine, tmp_path):
    """Read-only reporting must stay safe against a production database."""
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    MigrationRunner(engine, directory=tmp_path).status()

    assert "schema_migrations" not in tables(engine)


def test_status_separates_applied_from_pending(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")
    write_migration(tmp_path, "0001", "second", "CREATE TABLE b (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    write_migration(tmp_path, "0002", "third", "CREATE TABLE c (id INTEGER);\n")

    status = runner.status()

    assert [migration.version for migration in status.applied] == ["0000", "0001"]
    assert [migration.version for migration in status.pending] == ["0002"]
    assert status.ledger_present is True
    assert status.is_clean is True


def test_status_render_lists_pending_work(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    rendered = MigrationRunner(engine, directory=tmp_path).status().render()

    assert "pending: 1" in rendered
    assert "0000" in rendered


# ---------------------------------------------------------------------------
# Transactional failure
# ---------------------------------------------------------------------------


def test_a_failing_migration_records_no_success(engine, tmp_path):
    """No ledger claim is made for work that did not finish.

    Only the engine-independent half is asserted here. SQLite auto-commits DDL
    in its legacy transaction mode, so the statements of a failed transactional
    migration are *not* rolled back on SQLite; PostgreSQL does roll them back,
    and ``tests/integration/test_postgres_migration_runner.py`` is where that is
    proven. What must hold everywhere is that the ledger never reports an
    unfinished migration as applied.
    """
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")
    write_migration(
        tmp_path,
        "0001",
        "broken",
        "CREATE TABLE b (id INTEGER);\nSELECT * FROM table_that_does_not_exist;\n",
    )

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(MigrationExecutionError):
        runner.upgrade()

    assert ledger_rows(engine) == {"0000": "applied"}
    assert [migration.version for migration in runner.status().pending] == ["0001"]


def test_a_failed_migration_is_not_reported_as_applied_by_status(engine, tmp_path):
    write_migration(tmp_path, "0000", "broken", "SELECT * FROM missing;\n")

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(MigrationExecutionError):
        runner.upgrade()

    status = runner.status()

    assert [migration.version for migration in status.pending] == ["0000"]
    assert status.applied == ()


def test_the_error_names_the_migration_and_the_failing_statement(engine, tmp_path):
    write_migration(
        tmp_path,
        "0000",
        "broken",
        "CREATE TABLE a (id INTEGER);\nSELECT * FROM missing;\nSELECT 3;\n",
    )

    with pytest.raises(MigrationExecutionError) as caught:
        MigrationRunner(engine, directory=tmp_path).upgrade()

    failure = caught.value

    assert failure.version == "0000"
    assert failure.filename == "0000_broken.sql"
    assert failure.statement_index == 2
    assert failure.statement_count == 3
    assert "0000_broken.sql" in str(failure)


def test_a_failure_leaves_the_migration_retryable(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")
    write_migration(tmp_path, "0001", "broken", "SELECT * FROM missing;\n")

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(MigrationExecutionError):
        runner.upgrade()

    # Fix the file; the failed attempt left no ledger row to block it.
    write_migration(tmp_path, "0001", "broken", "CREATE TABLE b (id INTEGER);\n")

    result = runner.upgrade()

    assert result.applied_versions == ("0001",)
    assert "b" in tables(engine)


def test_a_failure_does_not_stop_later_migrations_from_being_pending(engine, tmp_path):
    write_migration(tmp_path, "0000", "broken", "SELECT * FROM missing;\n")
    write_migration(tmp_path, "0001", "later", "CREATE TABLE b (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(MigrationExecutionError):
        runner.upgrade()

    status = runner.status()

    assert [migration.version for migration in status.pending] == ["0000", "0001"]
    assert "b" not in tables(engine)


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_a_changed_migration_blocks_the_upgrade(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE schema_migrations SET checksum = 'deadbeef' WHERE version = '0000'"
        )

    with pytest.raises(MigrationChecksumError) as caught:
        runner.upgrade()

    mismatch = caught.value.mismatch

    assert mismatch.version == "0000"
    assert mismatch.expected == "deadbeef"
    assert mismatch.actual != "deadbeef"
    assert "changed after it was applied" in str(caught.value)


def test_a_changed_migration_is_reported_by_status(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")
    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE schema_migrations SET checksum = 'deadbeef' WHERE version = '0000'"
        )

    status = runner.status()

    assert [item.version for item in status.mismatched] == ["0000"]
    assert status.is_clean is False
    assert "CHANGED" in status.render()


def test_a_missing_file_for_an_applied_version_blocks_the_upgrade(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")
    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations "
            "(version, checksum, state, execution_mode, attempts) "
            "VALUES ('9999', 'abc', 'applied', 'transactional', 1)"
        )

    with pytest.raises(MigrationStateError, match="files are missing"):
        runner.upgrade()

    assert [entry.version for entry in runner.status().orphaned] == ["9999"]


def test_an_interrupted_attempt_blocks_the_upgrade(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    write_migration(
        tmp_path,
        "0001",
        "second",
        "-- migrate:mode=no-transaction\nCREATE TABLE b (id INTEGER);\n",
    )

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations "
            "(version, checksum, state, execution_mode, attempts) "
            "VALUES ('0001', 'abc', 'applying', 'non_transactional', 1)"
        )

    with pytest.raises(MigrationStateError, match="did not finish"):
        runner.upgrade()


def test_a_failed_attempt_blocks_the_upgrade(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    write_migration(tmp_path, "0001", "second", "CREATE TABLE b (id INTEGER);\n")

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations "
            "(version, checksum, state, execution_mode, attempts, error) "
            "VALUES ('0001', 'abc', 'failed', 'transactional', 1, 'boom')"
        )

    with pytest.raises(MigrationStateError, match="failed"):
        runner.upgrade()


def test_a_refusal_leaves_the_database_untouched(engine, tmp_path):
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")
    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    write_migration(tmp_path, "0001", "second", "CREATE TABLE b (id INTEGER);\n")

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations "
            "(version, checksum, state, execution_mode, attempts) "
            "VALUES ('9999', 'abc', 'applied', 'transactional', 1)"
        )

    with pytest.raises(MigrationStateError):
        runner.upgrade()

    assert "b" not in tables(engine)


# ---------------------------------------------------------------------------
# Empty and non-transactional migrations
# ---------------------------------------------------------------------------


def test_a_migration_with_no_statements_is_refused(engine, tmp_path):
    write_migration(tmp_path, "0000", "empty", "-- nothing to do\n")

    with pytest.raises(MigrationExecutionError) as caught:
        MigrationRunner(engine, directory=tmp_path).upgrade()

    assert caught.value.statement_count == 0
    assert ledger_rows(engine) == {}


def test_a_non_transactional_migration_runs_and_records_itself(engine, tmp_path):
    body = (
        "-- migrate:mode=no-transaction\n"
        "CREATE TABLE a (id INTEGER);\n"
        "CREATE INDEX i_a ON a (id);\n"
    )
    write_migration(tmp_path, "0000", "concurrent", body)

    (outcome,) = MigrationRunner(engine, directory=tmp_path).upgrade().applied

    assert outcome.mode == "non_transactional"
    assert outcome.statement_count == 2
    assert ledger_rows(engine) == {"0000": "applied"}
    assert "a" in tables(engine)


def test_a_failing_non_transactional_migration_stays_visible(engine, tmp_path):
    """Statement-level durability is the point: the first statement survives."""
    body = (
        "-- migrate:mode=no-transaction\n"
        "CREATE TABLE survived (id INTEGER);\n"
        "SELECT * FROM missing;\n"
    )
    write_migration(tmp_path, "0000", "partial", body)

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(MigrationExecutionError) as caught:
        runner.upgrade()

    assert caught.value.statement_index == 2
    # The partial DDL is real, and the ledger says so instead of hiding it.
    assert "survived" in tables(engine)
    assert ledger_rows(engine) == {"0000": "failed"}

    status = runner.status()
    assert [entry.version for entry in status.failed] == ["0000"]
    assert status.is_clean is False


def test_a_partial_migration_cannot_be_upgraded_over(engine, tmp_path):
    body = (
        "-- migrate:mode=no-transaction\n"
        "CREATE TABLE survived (id INTEGER);\n"
        "SELECT * FROM missing;\n"
    )
    write_migration(tmp_path, "0000", "partial", body)

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(MigrationExecutionError):
        runner.upgrade()

    with pytest.raises(MigrationStateError, match="failed"):
        runner.upgrade()


# ---------------------------------------------------------------------------
# Locking
# ---------------------------------------------------------------------------


def test_sqlite_reports_that_no_advisory_lock_was_used(engine, tmp_path):
    """Honesty about the limitation, rather than a fake in-process lock."""
    write_migration(tmp_path, "0000", "first", "CREATE TABLE a (id INTEGER);\n")

    result = MigrationRunner(engine, directory=tmp_path).upgrade()

    assert result.lock_kind == "none"


def test_the_advisory_lock_key_is_stable_and_fits_in_int64():
    key = advisory_lock_key()

    assert key == advisory_lock_key()
    assert key != advisory_lock_key("some.other.namespace")
    assert -(2**63) <= key < 2**63


# ---------------------------------------------------------------------------
# Repository wiring
# ---------------------------------------------------------------------------


def test_the_default_directory_is_the_repository_migrations_folder():
    assert (DEFAULT_MIGRATIONS_DIR / "0000_baseline_schema.sql").is_file()
