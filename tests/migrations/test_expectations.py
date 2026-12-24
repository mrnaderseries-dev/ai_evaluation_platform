"""Tests for the schema-expectations manifest.

The manifest is what turns "the statements ran" into "the schema is right". Its
own integrity is tested first (a manifest that silently checks nothing would be
worse than no manifest), then the runner's four enforcement points: before
execution, before recording success, on resume, and on upgrade of an already
applied migration whose objects have since disappeared.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from ai_eval_platform.migrations import (
    DEFAULT_MIGRATIONS_DIR,
    MigrationLedger,
    MigrationManifestError,
    MigrationRunner,
    MigrationValidationError,
    check_expectations,
    discover,
    load_manifest,
    parse_manifest,
    read_migration,
)
from ai_eval_platform.migrations.expectations import (
    ExpectationSet,
    SchemaExpectation,
)


# ---------------------------------------------------------------------------
# Helpers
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


def checksum_of(directory: Path, version: str, name: str) -> str:
    return read_migration(directory / f"{version}_{name}.sql").checksum


def write_manifest(directory: Path, entries: dict) -> None:
    (directory / "expectations.json").write_text(
        json.dumps(entries), encoding="utf-8"
    )


def table_entry(name: str) -> dict:
    return {"kind": "table", "name": name}


def ledger_rows(engine) -> dict[str, str]:
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            "SELECT version, state FROM schema_migrations"
        ).fetchall()

    return {row[0]: row[1] for row in rows}


def tables(engine) -> set[str]:
    with engine.connect() as connection:
        return set(inspect(connection).get_table_names())


# ---------------------------------------------------------------------------
# Parsing the manifest
# ---------------------------------------------------------------------------


def test_a_valid_manifest_is_parsed_into_sets():
    manifest = parse_manifest(
        {
            "0000": {
                "checksum": "abc",
                "objects": [
                    {"kind": "table", "name": "agents"},
                    {"kind": "column", "table": "runs", "name": "status"},
                ],
            }
        }
    )

    assert set(manifest) == {"0000"}
    assert manifest["0000"].checksum == "abc"
    assert manifest["0000"].objects[0] == SchemaExpectation("table", "agents")
    assert manifest["0000"].of_kind("column")[0].table == "runs"


def test_an_unknown_object_kind_is_rejected():
    with pytest.raises(MigrationManifestError, match="unknown object kind"):
        parse_manifest(
            {
                "0000": {
                    "checksum": "abc",
                    "objects": [{"kind": "trigger", "name": "t"}],
                }
            }
        )


def test_an_entry_without_a_checksum_is_rejected():
    with pytest.raises(MigrationManifestError, match="checksum"):
        parse_manifest({"0000": {"objects": []}})


def test_a_non_version_key_is_rejected():
    with pytest.raises(MigrationManifestError, match="four-digit"):
        parse_manifest({"0": {"checksum": "abc", "objects": []}})


def test_a_column_without_a_table_is_rejected():
    with pytest.raises(MigrationManifestError, match="must name its table"):
        parse_manifest(
            {
                "0000": {
                    "checksum": "abc",
                    "objects": [{"kind": "column", "name": "id"}],
                }
            }
        )


def test_a_constraint_without_a_table_is_rejected():
    with pytest.raises(MigrationManifestError, match="must name its table"):
        parse_manifest(
            {
                "0000": {
                    "checksum": "abc",
                    "objects": [{"kind": "constraint", "name": "uq_x"}],
                }
            }
        )


def test_an_object_without_a_name_is_rejected():
    with pytest.raises(MigrationManifestError, match="has no name"):
        parse_manifest(
            {"0000": {"checksum": "abc", "objects": [{"kind": "table", "name": ""}]}}
        )


def test_a_missing_manifest_file_is_not_an_error(tmp_path):
    assert load_manifest(tmp_path / "absent.json") == {}


def test_every_packaged_migration_has_a_matching_manifest_entry():
    migrations = discover(DEFAULT_MIGRATIONS_DIR)
    manifest = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")

    assert {migration.version for migration in migrations} == set(manifest)

    for migration in migrations:
        assert manifest[migration.version].checksum == migration.checksum


def test_invalid_json_is_reported_with_the_path(tmp_path):
    path = tmp_path / "expectations.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(MigrationManifestError, match="not valid JSON"):
        load_manifest(path)


# ---------------------------------------------------------------------------
# Checking the database
# ---------------------------------------------------------------------------


def test_every_kind_is_found_when_present(engine):
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE guarded ("
            "id INTEGER NOT NULL, "
            "CONSTRAINT uq_guarded_id UNIQUE (id))"
        )
        connection.exec_driver_sql("CREATE INDEX ix_guarded_id ON guarded (id)")

        mismatches = check_expectations(
            connection,
            ExpectationSet(
                version="0000",
                checksum="abc",
                objects=(
                    SchemaExpectation("table", "guarded"),
                    SchemaExpectation("column", "id", "guarded"),
                    SchemaExpectation("index", "ix_guarded_id"),
                    SchemaExpectation("constraint", "uq_guarded_id", "guarded"),
                ),
            ),
        )

    assert mismatches == ()


@pytest.mark.parametrize(
    "expectation",
    [
        SchemaExpectation("table", "absent"),
        SchemaExpectation("column", "absent", "guarded"),
        SchemaExpectation("index", "ix_absent"),
        SchemaExpectation("constraint", "uq_absent", "guarded"),
    ],
)
def test_a_missing_object_is_reported_with_its_version(engine, expectation):
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE guarded (id INTEGER, "
            "CONSTRAINT uq_guarded_id UNIQUE (id))"
        )

        mismatches = check_expectations(
            connection,
            ExpectationSet(
                version="0007", checksum="abc", objects=(expectation,)
            ),
        )

    assert len(mismatches) == 1
    assert mismatches[0].version == "0007"
    assert mismatches[0].expectation == expectation


def test_an_empty_declaration_checks_nothing(engine):
    with engine.begin() as connection:
        assert (
            check_expectations(
                connection, ExpectationSet(version="0000", checksum="abc")
            )
            == ()
        )


# ---------------------------------------------------------------------------
# Runner enforcement
# ---------------------------------------------------------------------------


def test_a_matching_declaration_is_recorded_as_validated(engine, tmp_path):
    write_migration(tmp_path, "0000", "a", "CREATE TABLE made (id INTEGER);\n")
    write_manifest(
        tmp_path,
        {
            "0000": {
                "checksum": checksum_of(tmp_path, "0000", "a"),
                "objects": [table_entry("made")],
            }
        },
    )

    result = MigrationRunner(engine, directory=tmp_path).upgrade()

    assert result.validated_versions == ("0000",)
    assert result.unvalidated_versions == ()
    assert result.applied[0].validated is True


def test_a_migration_without_declarations_is_reported_as_unvalidated(
    engine, tmp_path
):
    write_migration(tmp_path, "0000", "a", "CREATE TABLE made (id INTEGER);\n")

    result = MigrationRunner(engine, directory=tmp_path).upgrade()

    assert result.unvalidated_versions == ("0000",)
    assert result.validated_versions == ()
    assert result.applied[0].validated is False


def test_a_migration_that_does_not_produce_its_declared_object_is_refused(
    engine, tmp_path
):
    write_migration(tmp_path, "0000", "a", "CREATE TABLE actual (id INTEGER);\n")
    write_manifest(
        tmp_path,
        {
            "0000": {
                "checksum": checksum_of(tmp_path, "0000", "a"),
                "objects": [table_entry("declared_but_absent")],
            }
        },
    )

    with pytest.raises(MigrationValidationError) as caught:
        MigrationRunner(engine, directory=tmp_path).upgrade()

    assert caught.value.version == "0000"
    assert "declared_but_absent" in str(caught.value)
    # No success was recorded. (SQLite may keep the DDL; see the runner's
    # docstring. The ledger is the claim that matters.)
    assert ledger_rows(engine) == {}


def test_require_expectations_refuses_an_undeclared_migration(engine, tmp_path):
    write_migration(tmp_path, "0000", "a", "CREATE TABLE made (id INTEGER);\n")

    runner = MigrationRunner(
        engine, directory=tmp_path, require_expectations=True
    )

    with pytest.raises(MigrationManifestError, match="require_expectations"):
        runner.upgrade()

    assert "made" not in tables(engine)  # refused before executing anything


def test_a_stale_manifest_is_refused_before_execution(engine, tmp_path):
    write_migration(tmp_path, "0000", "a", "CREATE TABLE made (id INTEGER);\n")
    write_manifest(
        tmp_path,
        {"0000": {"checksum": "deadbeef", "objects": [table_entry("made")]}},
    )

    with pytest.raises(MigrationManifestError, match="Regenerate the manifest"):
        MigrationRunner(engine, directory=tmp_path).upgrade()

    assert "made" not in tables(engine)
    assert ledger_rows(engine) == {}


def test_a_non_transactional_validation_failure_is_left_visible(engine, tmp_path):
    write_migration(
        tmp_path,
        "0000",
        "a",
        "-- migrate:mode=no-transaction\nCREATE TABLE actual (id INTEGER);\n",
    )
    write_manifest(
        tmp_path,
        {
            "0000": {
                "checksum": checksum_of(tmp_path, "0000", "a"),
                "objects": [table_entry("declared_but_absent")],
            }
        },
    )

    runner = MigrationRunner(engine, directory=tmp_path)

    with pytest.raises(MigrationValidationError):
        runner.upgrade()

    assert ledger_rows(engine) == {"0000": "failed"}
    assert [entry.version for entry in runner.status().failed] == ["0000"]


def test_verify_reports_an_object_dropped_after_the_fact(engine, tmp_path):
    write_migration(tmp_path, "0000", "a", "CREATE TABLE made (id INTEGER);\n")
    write_manifest(
        tmp_path,
        {
            "0000": {
                "checksum": checksum_of(tmp_path, "0000", "a"),
                "objects": [table_entry("made")],
            }
        },
    )

    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE made")

    mismatches = runner.verify()

    assert [mismatch.expectation.name for mismatch in mismatches] == ["made"]
    assert mismatches[0].version == "0000"


def test_upgrade_refuses_when_an_applied_object_has_disappeared(engine, tmp_path):
    """The schema/ledger disagreement rule: stop, do not carry on."""
    write_migration(tmp_path, "0000", "a", "CREATE TABLE made (id INTEGER);\n")
    write_manifest(
        tmp_path,
        {
            "0000": {
                "checksum": checksum_of(tmp_path, "0000", "a"),
                "objects": [table_entry("made")],
            }
        },
    )
    runner = MigrationRunner(engine, directory=tmp_path)
    runner.upgrade()  # applies 0000

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE made")

    # A later migration is pending, so "refused" must mean "not applied".
    write_migration(tmp_path, "0001", "b", "CREATE TABLE later (id INTEGER);\n")

    with pytest.raises(MigrationValidationError, match="did not produce the schema"):
        runner.upgrade()

    assert "later" not in tables(engine)


def test_resume_validates_before_recording_success(engine, tmp_path):
    body = (
        "-- migrate:mode=no-transaction\n"
        "CREATE TABLE t1 (id INTEGER);\n"
        "CREATE TABLE t2 (id INTEGER);\n"
    )
    write_migration(tmp_path, "0000", "a", body)
    write_manifest(
        tmp_path,
        {
            "0000": {
                "checksum": checksum_of(tmp_path, "0000", "a"),
                "objects": [table_entry("t1"), table_entry("never_created")],
            }
        },
    )

    runner = MigrationRunner(engine, directory=tmp_path)

    # An interrupted attempt that claims statement 1 completed.
    with engine.begin() as connection:
        MigrationLedger(connection).ensure_table()
        connection.exec_driver_sql("CREATE TABLE t1 (id INTEGER)")
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations "
            "(version, checksum, state, execution_mode, phase, attempts) "
            "VALUES ('0000', ?, 'applying', 'non_transactional', "
            "'completed 1', 1)",
            (checksum_of(tmp_path, "0000", "a"),),
        )

    with pytest.raises(MigrationValidationError):
        runner.resume("0000")

    # Statement 2 ran, so the row stays unfinished and records why. What it
    # must not do is claim success.
    assert ledger_rows(engine) == {"0000": "failed"}
