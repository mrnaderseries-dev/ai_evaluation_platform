"""PostgreSQL-only verification for the migration runner.

Everything here is skipped unless ``DATABASE_URL`` points at PostgreSQL. Skipped
is not passed: without a server these claims stay unverified, which is exactly
why they live here instead of being inferred from SQLite.

What only a real server can prove:

* the chain bootstraps a genuinely empty database and the ledger agrees with it;
* a failing transactional migration **rolls its DDL back** (SQLite's legacy
  transaction mode auto-commits DDL, so it cannot show this);
* two runners are mutually excluded by the advisory lock;
* the lock is released, not leaked onto a pooled connection.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from ai_eval_platform.migrations import (
    DEFAULT_MIGRATIONS_DIR,
    MigrationExecutionError,
    MigrationLedger,
    MigrationLockError,
    MigrationRunner,
    advisory_lock_key,
    discover,
    read_migration,
)
from tests.integration.postgres_support import fresh_database, requires_postgres

pytestmark = requires_postgres


def table_names(engine) -> set[str]:
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()

    return {row[0] for row in rows}


def test_the_chain_bootstraps_an_empty_database_and_records_each_migration():
    expected = discover(DEFAULT_MIGRATIONS_DIR)

    with fresh_database("ai_eval_runner") as url:
        engine = create_engine(url, future=True)

        try:
            result = MigrationRunner(engine).upgrade()

            assert result.applied_versions == tuple(
                migration.version for migration in expected
            )
            assert result.lock_kind == "postgresql-advisory"

            # The manifest must describe the real chain: every migration
            # declared objects and every declared object was found. Without
            # this, "validated" could silently mean "nothing was checked".
            assert result.validated_versions == result.applied_versions
            assert result.unvalidated_versions == ()
            assert MigrationRunner(engine).verify() == ()

            tables = table_names(engine)
            assert "agents" in tables
            assert "schema_migrations" in tables

            status = MigrationRunner(engine).status()
            assert status.pending == ()
            assert status.is_clean is True
            assert status.ledger_present is True
        finally:
            engine.dispose()


def test_a_second_upgrade_applies_nothing():
    with fresh_database("ai_eval_runner2") as url:
        engine = create_engine(url, future=True)

        try:
            runner = MigrationRunner(engine)
            runner.upgrade()

            second = runner.upgrade()

            assert second.applied == ()
            assert len(second.already_applied) == len(discover(DEFAULT_MIGRATIONS_DIR))
        finally:
            engine.dispose()


def test_a_failing_transactional_migration_rolls_its_ddl_back(tmp_path: Path):
    """The atomicity claim, on the only database that can demonstrate it."""
    (tmp_path / "0000_ok.sql").write_text(
        "CREATE TABLE runner_ok (id integer);\n", encoding="utf-8"
    )
    (tmp_path / "0001_bad.sql").write_text(
        "CREATE TABLE runner_bad (id integer);\n"
        "SELECT * FROM table_that_does_not_exist;\n",
        encoding="utf-8",
    )

    with fresh_database("ai_eval_runner3") as url:
        engine = create_engine(url, future=True)

        try:
            with pytest.raises(MigrationExecutionError):
                MigrationRunner(engine, directory=tmp_path).upgrade()

            tables = table_names(engine)

            assert "runner_ok" in tables
            assert "runner_bad" not in tables

            with engine.connect() as connection:
                applied = connection.exec_driver_sql(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).scalars().all()

            assert list(applied) == ["0000"]
        finally:
            engine.dispose()


def test_a_second_runner_is_blocked_by_the_advisory_lock():
    """A separate engine, so the holder is genuinely another session."""
    with fresh_database("ai_eval_runner4") as url:
        engine = create_engine(url, future=True)
        holder_engine = create_engine(url, future=True)

        try:
            key = advisory_lock_key()

            with holder_engine.connect() as holder:
                assert (
                    holder.execute(
                        text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
                    ).scalar()
                    is True
                )

                try:
                    with pytest.raises(MigrationLockError):
                        MigrationRunner(engine).upgrade()
                finally:
                    holder.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                    )
        finally:
            engine.dispose()
            holder_engine.dispose()


def test_a_resumed_migration_completes_on_postgres(tmp_path: Path):
    """Statement-level durability, then recovery from the recorded marker."""
    path = tmp_path / "0000_concurrent.sql"
    path.write_text(
        "-- migrate:mode=no-transaction\n"
        "CREATE TABLE resume_one (id integer);\n"
        "CREATE TABLE resume_two (id integer);\n",
        encoding="utf-8",
    )
    checksum = read_migration(path).checksum

    with fresh_database("ai_eval_runner6") as url:
        engine = create_engine(url, future=True)

        try:
            runner = MigrationRunner(engine, directory=tmp_path)

            # What an interruption looks like: statement 1 durably committed,
            # the process died before statement 2, and the ledger says so.
            with engine.begin() as connection:
                MigrationLedger(connection).ensure_table()
                connection.exec_driver_sql(
                    "CREATE TABLE resume_one (id integer)"
                )
                connection.exec_driver_sql(
                    "INSERT INTO schema_migrations "
                    "(version, checksum, state, execution_mode, phase, attempts) "
                    "VALUES ('0000', %s, 'applying', 'non_transactional', "
                    "'completed 1', 1)",
                    (checksum,),
                )

            plan = runner.plan_repair("0000")
            assert plan.resumable_from == 2

            outcome = runner.resume("0000")

            assert outcome.statement_count == 2
            tables = table_names(engine)
            assert "resume_one" in tables
            assert "resume_two" in tables

            with engine.connect() as connection:
                state = connection.exec_driver_sql(
                    "SELECT state FROM schema_migrations WHERE version = '0000'"
                ).scalar_one()

            assert state == "applied"
        finally:
            engine.dispose()


def test_the_advisory_lock_is_released_after_an_upgrade():
    with fresh_database("ai_eval_runner5") as url:
        engine = create_engine(url, future=True)
        other_engine = create_engine(url, future=True)

        try:
            MigrationRunner(engine).upgrade()

            key = advisory_lock_key()

            with other_engine.connect() as other:
                free = other.execute(
                    text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
                ).scalar()

                assert free is True, "the runner leaked its advisory lock"

                other.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                )
        finally:
            engine.dispose()
            other_engine.dispose()
