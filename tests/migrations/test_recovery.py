"""Tests for recovering an interrupted non-transactional migration.

The design under test: the ledger records two markers per statement --
``statement N`` before it runs, ``completed N`` after it commits. Recovery is
automatic only when those markers make the answer knowable. When a statement
was in flight, its outcome is genuinely unknown, and the runner refuses to
guess from which tables happen to exist.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from ai_eval_platform.migrations import (
    MigrationChecksumError,
    MigrationLedger,
    MigrationRunner,
    MigrationStateError,
    parse_phase_index,
    read_migration,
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


TWO_STATEMENTS = (
    "-- migrate:mode=no-transaction\n"
    "CREATE TABLE t1 (id INTEGER);\n"
    "CREATE TABLE t2 (id INTEGER);\n"
)


def prepare(engine, directory, body: str = TWO_STATEMENTS, version="0000"):
    write_migration(directory, version, "concurrent", body)

    return read_migration(directory / f"{version}_concurrent.sql")


def seed_ledger(
    engine,
    migration,
    *,
    state: str = "applying",
    phase: str | None = None,
    mode: str = "non_transactional",
    checksum: str | None = None,
) -> None:
    """Write the ledger row an interrupted attempt would have left."""
    with engine.begin() as connection:
        MigrationLedger(connection).ensure_table()
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations "
            "(version, checksum, state, execution_mode, phase, attempts) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (
                migration.version,
                checksum if checksum is not None else migration.checksum,
                state,
                mode,
                phase,
            ),
        )


def tables(engine) -> set[str]:
    with engine.connect() as connection:
        return set(inspect(connection).get_table_names())


def row(engine, version: str = "0000"):
    with engine.connect() as connection:
        return connection.exec_driver_sql(
            "SELECT state, phase, error, attempts FROM schema_migrations "
            "WHERE version = ?",
            (version,),
        ).fetchone()


def create_table(engine, name: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(f"CREATE TABLE {name} (id INTEGER)")


# ---------------------------------------------------------------------------
# Phase marker parsing
# ---------------------------------------------------------------------------


def test_phase_markers_are_parsed_by_prefix():
    assert parse_phase_index("completed 2", "completed ") == 2
    assert parse_phase_index("statement 1", "statement ") == 1
    assert parse_phase_index("completed 2", "statement ") is None
    assert parse_phase_index("nonsense", "completed ") is None
    assert parse_phase_index(None, "completed ") is None


# ---------------------------------------------------------------------------
# Deciding where to resume
# ---------------------------------------------------------------------------


def test_a_completed_marker_says_exactly_where_to_continue(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    create_table(engine, "t1")
    seed_ledger(engine, migration, phase="completed 1")

    plan = MigrationRunner(engine, directory=tmp_path).plan_repair("0000")

    assert plan.resumable_from == 2
    assert plan.in_flight_statement is None
    assert plan.is_decidable is True
    assert plan.statement_count == 2
    assert "resume from: 2" in plan.render()


def test_an_in_flight_marker_makes_recovery_undecidable(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase="statement 2")

    plan = MigrationRunner(engine, directory=tmp_path).plan_repair("0000")

    assert plan.resumable_from is None
    assert plan.in_flight_statement == 2
    assert plan.is_decidable is False
    assert any("unknown" in line for line in plan.guidance)
    assert "cannot be determined" in plan.render()


def test_no_phase_marker_resumes_from_the_beginning(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase=None)

    assert MigrationRunner(engine, directory=tmp_path).plan_repair("0000").resumable_from == 1


def test_every_statement_completed_leaves_only_the_ledger_update(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase="completed 2")

    plan = MigrationRunner(engine, directory=tmp_path).plan_repair("0000")

    assert plan.resumable_from == 3  # one past the last statement
    assert any("runs nothing" in line for line in plan.guidance)


def test_plan_repair_refuses_an_applied_migration(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, state="applied", phase=None)

    with pytest.raises(MigrationStateError, match="already applied"):
        MigrationRunner(engine, directory=tmp_path).plan_repair("0000")


def test_plan_repair_refuses_a_version_without_a_ledger_row(engine, tmp_path):
    prepare(engine, tmp_path)

    with pytest.raises(MigrationStateError, match="nothing to repair"):
        MigrationRunner(engine, directory=tmp_path).plan_repair("0000")


# ---------------------------------------------------------------------------
# Resuming
# ---------------------------------------------------------------------------


def test_resume_does_not_re_run_a_completed_statement(engine, tmp_path):
    """Re-running statement 1 would fail: ``t1`` already exists."""
    migration = prepare(engine, tmp_path)
    create_table(engine, "t1")
    seed_ledger(engine, migration, phase="completed 1")

    outcome = MigrationRunner(engine, directory=tmp_path).resume("0000")

    assert outcome.statement_count == 2
    assert {"t1", "t2"} <= tables(engine)
    assert row(engine)[0] == "applied"
    assert row(engine)[3] == 2  # a resume is a second attempt


def test_resume_refuses_to_guess_an_in_flight_statement(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    create_table(engine, "t1")
    seed_ledger(engine, migration, phase="statement 2")

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(MigrationStateError, match="from_statement") as caught:
        runner.resume("0000")

    assert "statement 2 was in flight" in str(caught.value)
    assert "t2" not in tables(engine)  # nothing was executed by the refusal


def test_resume_accepts_an_explicit_statement_after_inspection(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    create_table(engine, "t1")
    seed_ledger(engine, migration, phase="statement 2")

    MigrationRunner(engine, directory=tmp_path).resume("0000", from_statement=2)

    assert {"t1", "t2"} <= tables(engine)
    assert row(engine)[0] == "applied"


def test_resume_from_the_beginning_runs_every_statement(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, state="failed", phase=None)

    MigrationRunner(engine, directory=tmp_path).resume("0000")

    assert {"t1", "t2"} <= tables(engine)
    assert row(engine)[0] == "applied"


def test_resume_marks_applied_without_running_anything_when_all_completed(
    engine, tmp_path
):
    migration = prepare(engine, tmp_path)
    create_table(engine, "t1")
    create_table(engine, "t2")
    seed_ledger(engine, migration, phase="completed 2")

    outcome = MigrationRunner(engine, directory=tmp_path).resume("0000")

    assert outcome.statement_count == 2
    assert row(engine)[0] == "applied"
    # Had it re-run anything, CREATE TABLE would have raised.
    assert {"t1", "t2"} <= tables(engine)


def test_resume_clears_the_previous_error(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    create_table(engine, "t1")
    seed_ledger(engine, migration, state="failed", phase="completed 1")

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE schema_migrations SET error = 'database went away' "
            "WHERE version = '0000'"
        )

    MigrationRunner(engine, directory=tmp_path).resume("0000")

    assert row(engine)[2] is None


def test_resume_records_a_new_failure(engine, tmp_path):
    body = (
        "-- migrate:mode=no-transaction\n"
        "CREATE TABLE t1 (id INTEGER);\n"
        "SELECT * FROM missing;\n"
    )
    migration = prepare(engine, tmp_path, body=body)
    create_table(engine, "t1")
    seed_ledger(engine, migration, phase="completed 1")

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(Exception):
        runner.resume("0000")

    state, _, error, _ = row(engine)

    assert state == "failed"
    assert "missing" in (error or "")


def test_resume_refuses_a_changed_file(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase="completed 1", checksum="deadbeef")

    with pytest.raises(MigrationChecksumError):
        MigrationRunner(engine, directory=tmp_path).resume("0000")


def test_resume_refuses_an_applied_migration(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, state="applied")

    with pytest.raises(MigrationStateError, match="already applied"):
        MigrationRunner(engine, directory=tmp_path).resume("0000")


def test_resume_refuses_a_transactional_row(engine, tmp_path):
    """Rolled-back work leaves no row; a row means someone edited the ledger."""
    write_migration(
        tmp_path, "0000", "plain", "CREATE TABLE t1 (id INTEGER);\n"
    )
    migration = read_migration(tmp_path / "0000_plain.sql")
    seed_ledger(engine, migration, state="applying", mode="transactional")

    with pytest.raises(MigrationStateError, match="transactional"):
        MigrationRunner(engine, directory=tmp_path).resume("0000")


def test_resume_refuses_an_unknown_version(engine, tmp_path):
    prepare(engine, tmp_path)

    with pytest.raises(MigrationStateError, match="No migration file"):
        MigrationRunner(engine, directory=tmp_path).resume("0999")


@pytest.mark.parametrize("statement", [0, -1, 4])
def test_resume_refuses_a_statement_outside_the_file(engine, tmp_path, statement):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase="completed 1")

    with pytest.raises(MigrationStateError, match="from_statement must be between"):
        MigrationRunner(engine, directory=tmp_path).resume(
            "0000", from_statement=statement
        )


def test_upgrade_continues_after_a_resume(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    create_table(engine, "t1")
    seed_ledger(engine, migration, phase="completed 1")
    write_migration(tmp_path, "0001", "later", "CREATE TABLE later (id INTEGER);\n")

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.resume("0000")

    result = runner.upgrade()

    assert result.applied_versions == ("0001",)
    assert "later" in tables(engine)


def test_upgrade_still_refuses_an_unfinished_migration(engine, tmp_path):
    """Recovery must stay a deliberate act, not something upgrade does for you."""
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase="completed 1")

    with pytest.raises(MigrationStateError, match="did not finish"):
        MigrationRunner(engine, directory=tmp_path).upgrade()

    assert "t2" not in tables(engine)


# ---------------------------------------------------------------------------
# Forced reconciliation
# ---------------------------------------------------------------------------


def test_forcing_requires_a_reason(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase="statement 1")

    with pytest.raises(MigrationStateError, match="reason"):
        MigrationRunner(engine, directory=tmp_path).force_applied(
            "0000", reason="   ", confirm="0000"
        )


def test_forcing_requires_typing_the_version(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase="statement 1")

    with pytest.raises(MigrationStateError, match="Confirmation mismatch"):
        MigrationRunner(engine, directory=tmp_path).force_applied(
            "0000", reason="verified by hand", confirm="yes"
        )


def test_forcing_records_the_decision_and_runs_nothing(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, phase="statement 1")

    outcome = MigrationRunner(engine, directory=tmp_path).force_applied(
        "0000", reason="schema verified by hand in psql", confirm="0000"
    )

    state, phase, note, _ = row(engine)

    assert state == "applied"
    assert phase is None
    assert note == "force-applied: schema verified by hand in psql"
    assert outcome.duration_ms is None  # nothing ran, so there is no duration
    assert outcome.statement_count == 2
    # It recorded the decision; it did not execute the migration.
    assert "t1" not in tables(engine)


def test_forcing_refuses_an_applied_migration(engine, tmp_path):
    migration = prepare(engine, tmp_path)
    seed_ledger(engine, migration, state="applied")

    with pytest.raises(MigrationStateError, match="already applied"):
        MigrationRunner(engine, directory=tmp_path).force_applied(
            "0000", reason="why not", confirm="0000"
        )


def test_forcing_refuses_a_version_with_no_row(engine, tmp_path):
    prepare(engine, tmp_path)

    with pytest.raises(MigrationStateError, match="no ledger row"):
        MigrationRunner(engine, directory=tmp_path).force_applied(
            "0000", reason="nothing happened", confirm="0000"
        )
