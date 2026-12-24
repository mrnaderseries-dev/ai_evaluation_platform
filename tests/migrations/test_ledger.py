"""Tests for the migration ledger's states, transitions and transaction rules.

These run on SQLite. That is enough for state-machine and "does it commit"
behaviour, and it is *not* enough for concurrency: SQLite serialises writers, so
nothing here proves what two PostgreSQL runners would do. That is verified
separately, against a real server, or reported as not verified.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.migrations.discovery import MigrationFile, read_migration
from ai_eval_platform.migrations.ledger import (
    ACTOR_ENV,
    APPLIED,
    APPLYING,
    FAILED,
    LedgerEntry,
    MigrationLedger,
    default_actor,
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


@pytest.fixture()
def connection(engine):
    with engine.connect() as conn:
        with conn.begin():
            MigrationLedger(conn).ensure_table()

        yield conn


@pytest.fixture()
def ledger(connection):
    return MigrationLedger(connection)


def migration(
    tmp_path: Path,
    version: str = "0001",
    name: str = "hardening",
    *,
    body: str = "SELECT 1;\n",
) -> MigrationFile:
    path = tmp_path / f"{version}_{name}.sql"
    path.write_text(body, encoding="utf-8", newline="")

    return read_migration(path)


def apply(connection, item: MigrationFile, duration_ms: int | None = 5) -> bool:
    with connection.begin():
        return MigrationLedger(connection).record_applied(
            item, duration_ms=duration_ms
        )


def fetch(connection, version: str) -> LedgerEntry | None:
    """Read one entry and close the transaction the read opens.

    A bare ``ledger.get()`` autobegins a transaction and leaves it open, which
    makes the *next* explicit ``connection.begin()`` fail. Closing the read
    keeps every transaction boundary in these tests deliberate.
    """
    with connection.begin():
        return MigrationLedger(connection).get(version)


# ---------------------------------------------------------------------------
# Table creation
# ---------------------------------------------------------------------------


def test_ensure_table_is_idempotent(connection):
    with connection.begin():
        MigrationLedger(connection).ensure_table()
        MigrationLedger(connection).ensure_table()

    with connection.begin():
        assert MigrationLedger(connection).load() == {}


def test_a_fresh_ledger_reports_nothing(ledger):
    assert ledger.load() == {}
    assert ledger.applied_versions() == frozenset()
    assert ledger.unfinished() == ()
    assert ledger.get("0000") is None


# ---------------------------------------------------------------------------
# Recording success
# ---------------------------------------------------------------------------


def test_an_applied_migration_records_its_checksum_mode_and_actor(
    connection, ledger, tmp_path
):
    item = migration(tmp_path)

    assert apply(connection, item) is True

    entry = ledger.get(item.version)

    assert entry is not None
    assert entry.state == APPLIED
    assert entry.is_applied is True
    assert entry.checksum == item.checksum
    assert entry.execution_mode == item.mode
    assert entry.attempts == 1
    assert entry.duration_ms == 5
    assert entry.phase is None
    assert entry.error is None
    assert entry.applied_by and ":" in entry.applied_by


def test_applied_at_is_timezone_aware_utc(connection, ledger, tmp_path):
    item = migration(tmp_path)

    apply(connection, item)

    applied_at = ledger.get(item.version).applied_at

    assert isinstance(applied_at, datetime)
    assert applied_at.tzinfo is not None
    assert applied_at.utcoffset() == timezone.utc.utcoffset(None)


def test_the_ledger_does_not_commit_on_its_own(connection, ledger, tmp_path):
    """A rolled-back transaction must leave no claim behind."""
    item = migration(tmp_path)

    transaction = connection.begin()
    ledger.record_applied(item, duration_ms=3)
    assert ledger.get(item.version) is not None  # visible inside the transaction
    transaction.rollback()

    assert ledger.get(item.version) is None
    assert ledger.applied_versions() == frozenset()


def test_a_transactional_failure_leaves_no_ledger_row(connection, ledger, tmp_path):
    """The realistic failure: the DDL and the row roll back together."""
    item = migration(tmp_path)

    transaction = connection.begin()
    ledger.record_applied(item, duration_ms=3)
    transaction.rollback()

    assert ledger.unfinished() == ()
    assert ledger.load() == {}


# ---------------------------------------------------------------------------
# Replays
# ---------------------------------------------------------------------------


def test_applying_the_same_migration_twice_is_reported_as_a_replay(
    connection, ledger, tmp_path
):
    item = migration(tmp_path)

    assert apply(connection, item, duration_ms=5) is True
    first = fetch(connection, item.version)

    assert apply(connection, item, duration_ms=99) is False

    second = fetch(connection, item.version)

    assert second.state == APPLIED
    assert second.attempts == 1
    assert second.duration_ms == 5
    assert second.applied_at == first.applied_at


def test_a_replay_does_not_rewrite_the_recorded_checksum(connection, ledger, tmp_path):
    """The mismatch must stay visible for the runner to report.

    If a replay silently updated the checksum, editing an applied migration
    would become undetectable -- which is the whole reason the column exists.
    """
    original = migration(tmp_path, body="SELECT 1;\n")

    apply(connection, original)

    edited = migration(tmp_path, body="SELECT 2;\n")
    assert edited.checksum != original.checksum

    assert apply(connection, edited) is False
    assert ledger.get(original.version).checksum == original.checksum


def test_record_started_never_reopens_an_applied_migration(connection, ledger, tmp_path):
    item = migration(tmp_path)

    apply(connection, item)

    with connection.begin():
        ledger.record_started(item)

    entry = ledger.get(item.version)

    assert entry.state == APPLIED
    assert entry.attempts == 1


# ---------------------------------------------------------------------------
# Non-transactional lifecycle
# ---------------------------------------------------------------------------


def test_a_started_migration_is_visible_as_unfinished(connection, ledger, tmp_path):
    item = migration(tmp_path, body="-- migrate:mode=no-transaction\nSELECT 1;\n")

    with connection.begin():
        ledger.record_started(item)

    entry = ledger.get(item.version)

    assert entry.state == APPLYING
    assert entry.applied_at is None
    assert ledger.applied_versions() == frozenset()
    assert [row.version for row in ledger.unfinished()] == [item.version]


def test_a_started_migration_can_be_completed(connection, ledger, tmp_path):
    item = migration(tmp_path, body="-- migrate:mode=no-transaction\nSELECT 1;\n")

    with connection.begin():
        ledger.record_started(item)

    assert apply(connection, item) is True

    entry = ledger.get(item.version)

    assert entry.state == APPLIED
    assert entry.attempts == 1  # one start, one success -- not two attempts
    assert entry.applied_at is not None


def test_a_failed_attempt_is_recorded_with_its_error(connection, ledger, tmp_path):
    item = migration(tmp_path, body="-- migrate:mode=no-transaction\nSELECT 1;\n")

    with connection.begin():
        ledger.record_started(item)

    with connection.begin():
        assert ledger.record_failed(
            item.version, error="index build timed out", duration_ms=1200
        ) is True

    entry = ledger.get(item.version)

    assert entry.state == FAILED
    assert entry.error == "index build timed out"
    assert entry.duration_ms == 1200
    assert entry.applied_at is None
    assert [row.version for row in ledger.unfinished()] == [item.version]


def test_a_failed_attempt_can_be_retried_and_completed(connection, ledger, tmp_path):
    item = migration(tmp_path, body="-- migrate:mode=no-transaction\nSELECT 1;\n")

    with connection.begin():
        ledger.record_started(item)
    with connection.begin():
        ledger.record_failed(item.version, error="boom")

    with connection.begin():
        ledger.record_started(item)

    retried = fetch(connection, item.version)

    assert retried.state == APPLYING
    assert retried.attempts == 2
    assert retried.error is None
    assert retried.applied_at is None

    assert apply(connection, item) is True

    entry = ledger.get(item.version)

    assert entry.state == APPLIED
    assert entry.attempts == 2
    assert ledger.unfinished() == ()


def test_a_failure_without_a_row_is_not_invented(ledger):
    """A transactional failure rolled back, so there is nothing to mark."""
    assert ledger.record_failed("9999", error="never recorded") is False
    assert ledger.load() == {}


def test_an_applied_row_cannot_be_marked_failed(connection, ledger, tmp_path):
    item = migration(tmp_path)
    apply(connection, item)

    assert ledger.record_failed(item.version, error="late failure") is False
    assert ledger.get(item.version).state == APPLIED


# ---------------------------------------------------------------------------
# Phase tracking
# ---------------------------------------------------------------------------


def test_a_phase_can_be_recorded_during_an_attempt(connection, ledger, tmp_path):
    item = migration(tmp_path, body="-- migrate:mode=no-transaction\nSELECT 1;\n")

    with connection.begin():
        ledger.record_started(item)
    with connection.begin():
        assert ledger.set_phase(item.version, "indexes") is True

    assert fetch(connection, item.version).phase == "indexes"

    # Completing the migration clears the phase: it no longer describes anything.
    assert apply(connection, item) is True
    assert fetch(connection, item.version).phase is None


def test_a_phase_cannot_be_recorded_for_a_migration_that_is_not_running(connection, ledger):
    assert ledger.set_phase("0001", "indexes") is False


# ---------------------------------------------------------------------------
# Ordering and reads
# ---------------------------------------------------------------------------


def test_entries_come_back_in_version_order(connection, ledger, tmp_path):
    first = migration(tmp_path, version="0002", name="second")
    second = migration(tmp_path, version="0001", name="first")

    apply(connection, first)
    apply(connection, second)

    assert list(ledger.load()) == ["0001", "0002"]
    assert ledger.applied_versions() == frozenset({"0001", "0002"})


def test_unfinished_lists_applying_and_failed_but_not_applied(connection, ledger, tmp_path):
    applied = migration(tmp_path, version="0000", name="base")
    running = migration(
        tmp_path, version="0001", name="run", body="-- migrate:mode=no-transaction\n"
    )
    broken = migration(
        tmp_path, version="0002", name="break", body="-- migrate:mode=no-transaction\n"
    )

    apply(connection, applied)

    with connection.begin():
        ledger.record_started(running)

    with connection.begin():
        ledger.record_started(broken)
    with connection.begin():
        ledger.record_failed(broken.version, error="nope")

    assert [row.version for row in ledger.unfinished()] == ["0001", "0002"]
    assert all(isinstance(row, LedgerEntry) for row in ledger.unfinished())


# ---------------------------------------------------------------------------
# The table defends itself
# ---------------------------------------------------------------------------


def test_the_state_column_rejects_a_value_nobody_defined(connection):
    with pytest.raises(IntegrityError):
        with connection.begin():
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations "
                "(version, checksum, state, execution_mode, attempts) "
                "VALUES ('0001', 'abc', 'bogus', 'transactional', 1)"
            )


# ---------------------------------------------------------------------------
# Actor attribution
# ---------------------------------------------------------------------------


def test_the_actor_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv(ACTOR_ENV, "deploy-bot")

    assert default_actor() == "deploy-bot"


def test_a_blank_actor_falls_back_to_the_process(monkeypatch):
    monkeypatch.setenv(ACTOR_ENV, "   ")

    actor = default_actor()

    assert ":" in actor
    assert actor.split(":")[-1].isdigit()


def test_the_actor_is_recorded_with_the_application(connection, ledger, tmp_path, monkeypatch):
    monkeypatch.setenv(ACTOR_ENV, "ops/alice")

    apply(connection, migration(tmp_path))

    assert ledger.get("0001").applied_by == "ops/alice"
