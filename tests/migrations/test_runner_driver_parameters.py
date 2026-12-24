from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from ai_eval_platform.migrations.runner import MigrationRunner
from ai_eval_platform.migrations.sql_script import split_statements

PERCENT_BODY = (
    "CREATE TABLE pct (label TEXT NOT NULL);\n"
    "INSERT INTO pct (label) VALUES ('a%'), ('abc'), ('b%I');\n"
    "CREATE VIEW pct_like AS SELECT label FROM pct WHERE label LIKE 'a%';\n"
    "CREATE VIEW pct_format AS SELECT 'format(''%I'', x) %s %(name)s %%' AS marker;\n"
)


@pytest.fixture()
def engine():
    created = create_engine("sqlite://", future=True)
    try:
        yield created
    finally:
        created.dispose()


def _spy(engine):
    calls: list[tuple[str, str, object]] = []
    dialect = engine.dialect
    with_parameters = dialect.do_execute
    without_parameters = dialect.do_execute_no_params

    def do_execute(cursor, statement, parameters, context=None):
        calls.append(("with_parameters", statement, parameters))
        return with_parameters(cursor, statement, parameters, context)

    def do_execute_no_params(cursor, statement, context=None):
        calls.append(("no_parameters", statement, None))
        return without_parameters(cursor, statement, context)

    dialect.do_execute = do_execute
    dialect.do_execute_no_params = do_execute_no_params
    return calls


def _write(directory, version, name, body):
    path = directory / f"{version}_{name}.sql"
    path.write_bytes(body.encode("utf-8"))
    return path


def _migration_calls(calls, statements):
    return [call for call in calls if call[1] in statements]


@pytest.mark.parametrize("header", ["", "-- migrate:mode=no-transaction\n"])
def test_migration_statements_reach_the_driver_unchanged_and_without_parameters(engine, tmp_path, header):
    body = header + PERCENT_BODY
    _write(tmp_path, "0000", "percent", body)
    statements = split_statements(body)
    calls = _spy(engine)

    MigrationRunner(engine, directory=tmp_path).upgrade()

    executed = _migration_calls(calls, statements)
    assert [call[1] for call in executed] == list(statements)
    assert all(call[0] == "no_parameters" for call in executed), executed
    assert any("format('%I'" in statement or "format(''%I''" in statement for statement in statements)
    assert any("LIKE 'a%'" in statement for statement in statements)


def test_percent_sql_runs_with_its_literal_meaning(engine, tmp_path):
    _write(tmp_path, "0000", "percent", PERCENT_BODY)

    MigrationRunner(engine, directory=tmp_path).upgrade()

    with engine.connect() as connection:
        liked = connection.exec_driver_sql("SELECT label FROM pct_like ORDER BY label").scalars().all()
        marker = connection.exec_driver_sql("SELECT marker FROM pct_format").scalar_one()
    assert liked == ["a%", "abc"]
    assert marker == "format('%I', x) %s %(name)s %%"


def test_the_checksum_of_a_percent_migration_is_the_file_checksum(engine, tmp_path):
    from ai_eval_platform.migrations import read_migration

    path = _write(tmp_path, "0000", "percent", PERCENT_BODY)
    result = MigrationRunner(engine, directory=tmp_path).upgrade()

    with engine.connect() as connection:
        recorded = connection.exec_driver_sql("SELECT checksum FROM schema_migrations WHERE version = '0000'").scalar_one()
    assert result.applied_versions == ("0000",)
    assert recorded == read_migration(path).checksum
