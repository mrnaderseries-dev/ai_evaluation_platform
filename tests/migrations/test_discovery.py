"""Tests for migration discovery, ordering, checksums and mode directives.

Everything here runs against temporary directories; no database is touched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_eval_platform.migrations.discovery import (
    NON_TRANSACTIONAL,
    TRANSACTIONAL,
    MigrationDiscoveryError,
    checksum_for_text,
    discover,
    find_version_gaps,
    normalise_newlines,
    parse_filename,
    parse_mode,
    read_migration,
)
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR

MIGRATIONS = Path(DEFAULT_MIGRATIONS_DIR)


def write(directory: Path, name: str, body: str = "SELECT 1;\n") -> Path:
    path = directory / name
    path.write_text(body, encoding="utf-8", newline="")
    return path


# ---------------------------------------------------------------------------
# Filename parsing
# ---------------------------------------------------------------------------


def test_a_well_formed_name_is_split_into_version_and_name():
    assert parse_filename("0004_outbox_events.sql") == ("0004", "outbox_events")


def test_the_version_keeps_its_zero_padding():
    """Lexical order must equal numeric order, so the width is not cosmetic."""
    assert parse_filename("0010_agent_version_artifacts.sql")[0] == "0010"


@pytest.mark.parametrize(
    "filename",
    [
        "outbox.sql",                 # no version
        "4_outbox.sql",               # not zero-padded to four digits
        "00004_outbox.sql",           # too wide
        "0004_outbox-events.sql",     # hyphen is not snake_case
        "0004_.sql",                  # empty name
        "0004_outbox.txt",            # not a .sql file
        "0004_Outbox.sql",            # uppercase
    ],
)
def test_a_malformed_name_is_rejected_rather_than_skipped(filename):
    with pytest.raises(MigrationDiscoveryError):
        parse_filename(filename)


# ---------------------------------------------------------------------------
# Checksums
# ---------------------------------------------------------------------------


def test_the_checksum_is_a_lowercase_sha256_hex_digest():
    digest = checksum_for_text("SELECT 1;\n")

    assert len(digest) == 64
    assert digest == digest.lower()
    assert all(character in "0123456789abcdef" for character in digest)


def test_crlf_and_lf_produce_the_same_checksum():
    """Otherwise the ledger would depend on each checkout's line endings."""
    unix = "CREATE TABLE t (id int);\n-- done\n"
    windows = unix.replace("\n", "\r\n")

    assert normalise_newlines(windows) == unix
    assert checksum_for_text(windows) == checksum_for_text(unix)


def test_a_lone_carriage_return_is_normalised_too():
    assert normalise_newlines("a\rb") == "a\nb"


def test_editing_a_migration_changes_its_checksum():
    first = checksum_for_text("SELECT 1;\n")
    second = checksum_for_text("SELECT 2;\n")

    assert first != second


def test_trailing_whitespace_on_a_line_is_still_significant():
    """Only line endings are normalised; content is content."""
    assert checksum_for_text("SELECT 1;\n") != checksum_for_text("SELECT 1; \n")


# ---------------------------------------------------------------------------
# Execution mode directives
# ---------------------------------------------------------------------------


def test_a_file_without_a_directive_is_transactional():
    assert parse_mode("SELECT 1;\n", "0001_x.sql") == TRANSACTIONAL


def test_a_declared_non_transactional_migration_is_recognised():
    text = "-- migrate:mode=no-transaction\nCREATE INDEX CONCURRENTLY i ON t (c);\n"

    assert parse_mode(text, "0011_x.sql") == NON_TRANSACTIONAL


@pytest.mark.parametrize(
    "directive",
    [
        "--migrate:mode=no-transaction",
        "--  migrate:mode = no-transaction  ",
        "-- MIGRATE:MODE=NO-TRANSACTION",
    ],
)
def test_the_directive_tolerates_spacing_and_case(directive):
    assert parse_mode(f"{directive}\nSELECT 1;\n", "0011_x.sql") == NON_TRANSACTIONAL


def test_an_explicit_transactional_directive_is_accepted():
    assert (
        parse_mode("-- migrate:mode=transactional\nSELECT 1;\n", "0001_x.sql")
        == TRANSACTIONAL
    )


def test_conflicting_directives_are_rejected():
    text = "-- migrate:mode=transactional\n-- migrate:mode=no-transaction\n"

    with pytest.raises(MigrationDiscoveryError, match="conflicting"):
        parse_mode(text, "0011_x.sql")


def test_an_unknown_mode_value_is_rejected():
    with pytest.raises(MigrationDiscoveryError, match="unknown execution mode"):
        parse_mode("-- migrate:mode=maybe\n", "0011_x.sql")


def test_a_directive_inside_a_string_literal_is_not_treated_as_a_directive():
    """The pattern is anchored to a whole comment line, nothing looser."""
    assert parse_mode("SELECT '-- migrate:mode=no-transaction';\n", "0001_x.sql") == (
        TRANSACTIONAL
    )


# ---------------------------------------------------------------------------
# Discovery and ordering
# ---------------------------------------------------------------------------


def test_migrations_are_returned_in_version_order(tmp_path):
    write(tmp_path, "0002_second.sql")
    write(tmp_path, "0000_first.sql")
    write(tmp_path, "0001_middle.sql")

    found = discover(tmp_path)

    assert [item.filename for item in found] == [
        "0000_first.sql",
        "0001_middle.sql",
        "0002_second.sql",
    ]


def test_non_sql_files_are_ignored(tmp_path):
    write(tmp_path, "0000_first.sql")
    write(tmp_path, "README.md", "notes\n")
    write(tmp_path, "0001_backup.sql.bak", "SELECT 1;\n")

    assert [item.filename for item in discover(tmp_path)] == ["0000_first.sql"]


def test_two_files_claiming_the_same_version_are_rejected(tmp_path):
    write(tmp_path, "0004_alpha.sql")
    write(tmp_path, "0004_beta.sql")

    with pytest.raises(MigrationDiscoveryError, match="Duplicate migration version"):
        discover(tmp_path)


def test_a_malformed_file_in_the_directory_aborts_discovery(tmp_path):
    """A wrongly-named file must be an error, never silently skipped."""
    write(tmp_path, "0000_first.sql")
    write(tmp_path, "0001bad.sql")

    with pytest.raises(MigrationDiscoveryError):
        discover(tmp_path)


def test_a_missing_directory_is_an_error(tmp_path):
    with pytest.raises(MigrationDiscoveryError, match="does not exist"):
        discover(tmp_path / "nope")


def test_an_empty_directory_is_an_error(tmp_path):
    with pytest.raises(MigrationDiscoveryError, match="No .sql migrations"):
        discover(tmp_path)


def test_each_discovered_file_carries_its_checksum_and_mode(tmp_path):
    body = "-- migrate:mode=no-transaction\nCREATE INDEX CONCURRENTLY i ON t (c);\n"
    write(tmp_path, "0000_rebuild.sql", body)

    (migration,) = discover(tmp_path)

    assert migration.version == "0000"
    assert migration.name == "rebuild"
    assert migration.checksum == checksum_for_text(body)
    assert migration.mode == NON_TRANSACTIONAL
    assert migration.is_transactional is False


def test_discovery_is_deterministic(tmp_path):
    for index in range(5):
        write(tmp_path, f"000{index}_m{index}.sql")

    assert discover(tmp_path) == discover(tmp_path)


# ---------------------------------------------------------------------------
# Version gaps
# ---------------------------------------------------------------------------


def test_a_contiguous_chain_has_no_gaps(tmp_path):
    for index in range(4):
        write(tmp_path, f"000{index}_m{index}.sql")

    assert find_version_gaps(discover(tmp_path)) == ()


def test_a_missing_version_is_reported(tmp_path):
    write(tmp_path, "0000_a.sql")
    write(tmp_path, "0001_b.sql")
    write(tmp_path, "0003_d.sql")

    assert find_version_gaps(discover(tmp_path)) == ("0002",)


def test_no_migrations_means_no_gaps():
    assert find_version_gaps(()) == ()


# ---------------------------------------------------------------------------
# The repository's own chain
# ---------------------------------------------------------------------------


def test_the_repository_chain_is_discoverable_contiguous_and_transactional():
    """The real directory must satisfy the rules the runner will enforce."""
    found = discover(MIGRATIONS)

    assert found[0].filename == "0000_baseline_schema.sql"
    assert [item.version for item in found] == sorted(item.version for item in found)
    assert len({item.version for item in found}) == len(found)
    assert find_version_gaps(found) == ()

    # Nothing in this chain needs CREATE INDEX CONCURRENTLY today. If a
    # migration starts declaring no-transaction, this assertion is the prompt to
    # cover the non-transactional path in the runner tests before shipping it.
    assert {item.mode for item in found} == {TRANSACTIONAL}


def test_the_repository_checksum_matches_a_fresh_read():
    found = discover(MIGRATIONS)

    for migration in found:
        assert read_migration(migration.path).checksum == migration.checksum
