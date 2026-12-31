"""Migration 0028: investigations of failed cases and the requests they send."""

from __future__ import annotations

import re

import pytest
from sqlalchemy import CheckConstraint, create_engine

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode, DetailCode
from ai_eval_platform.evaluation.investigation import (
    MAX_REQUESTS,
    ControlKind,
    Experiment,
    FailingVersion,
    InvestigationReason,
    RequestOutcome,
    StatementOrigin,
    VerdictCode,
)
from ai_eval_platform.migrations import check_expectations, discover, load_manifest, read_migration
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.migrations.sql_script import split_statements
from ai_eval_platform.schemas.events.lifecycle_events import FAILED_STOP_REASONS, ClaimedStopCode
from ai_eval_platform.storage.case_investigations import InvestigationState
from ai_eval_platform.storage.models import Base

MIGRATION = "0028"
CASES, REQUESTS = TABLES = ("case_investigations", "investigation_requests")
WITHOUT_OWNER_CHECK = {"tenants", "evaluation_cases", "dataset_versions"}
OWNER_CHECKED = {
    CASES: {"execution_id", "run_id", "failing_version_id", "other_version_id"},
    REQUESTS: {"investigation_id", "agent_version_id"},
}
CHANGES = {
    CASES: {
        "state", "not_investigated_reason", "verdict_code", "origin", "lease_owner", "lease_expires_at",
        "lease_token", "started_at", "ended_at",
    },
    REQUESTS: {
        "ended_at", "outcome", "failure_code", "stop_reason", "claimed_stop_code", "detail_code", "steps_agree",
    },
}


def _migration():
    (found,) = [m for m in discover(DEFAULT_MIGRATIONS_DIR) if m.version == MIGRATION]
    return found


def _sql():
    return _migration().path.read_text(encoding="utf-8")


def _flat(value):
    return " ".join(value.split())


def _expectations():
    return load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")[MIGRATION]


def _checks(table):
    return {
        item.name: _flat(str(item.sqltext))
        for item in Base.metadata.tables[table].constraints
        if isinstance(item, CheckConstraint)
    }


def _function(name):
    sql = _sql()
    start = sql.index(f"CREATE OR REPLACE FUNCTION {name}()")
    return _flat(sql[start : sql.index("$body$;", start)])


def test_0028_is_the_latest_and_its_checksum_matches():
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    assert versions[-2:] == ["0027", MIGRATION]
    assert _migration().filename == "0028_case_investigations.sql"
    assert _expectations().checksum == read_migration(_migration().path).checksum


def test_it_adds_two_tables_and_touches_no_other():
    sql = _sql()
    assert re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", sql) == list(TABLES)
    assert {statement.split()[0].upper() for statement in split_statements(sql)} == {"CREATE", "DROP"}
    assert set(re.findall(r"(?:INDEX IF NOT EXISTS \w+\s+| (?:DELETE|INSERT) )ON (\w+)", sql)) == set(TABLES)
    for forbidden in ("DROP TABLE", "DROP COLUMN", "DELETE FROM", "INSERT INTO", "ALTER ", "--"):
        assert forbidden not in sql.upper()


def test_the_manifest_names_every_object_and_the_orm_satisfies_it():
    declared = set()
    for table in map(Base.metadata.tables.get, TABLES):
        declared.add(f"table {table.name}")
        declared |= {f"index {index.name}" for index in table.indexes}
        declared |= {f"constraint {table.name}.{item.name}" for item in table.constraints if item.name}
    assert {item.describe() for item in _expectations().objects} == declared
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, _expectations()) == ()
    finally:
        engine.dispose()


@pytest.mark.parametrize("name", TABLES)
def test_the_table_and_the_orm_agree(name):
    sql = _sql()
    start = sql.index(f"CREATE TABLE IF NOT EXISTS {name} (")
    lines = [line.strip().rstrip(",") for line in sql[start : sql.index("\n);", start)].splitlines()[1:]]
    declared = {line.split()[0]: line for line in lines if line.split()[0].islower()}
    table = Base.metadata.tables[name]
    assert {column.name: column.nullable for column in table.columns} == {
        column: "NOT NULL" not in line for column, line in declared.items()
    }
    lengths = {column.name: getattr(column.type, "length", None) for column in table.columns}
    assert lengths == {
        column: int(found[1]) if (found := re.search(r"VARCHAR\((\d+)\)", line)) else None
        for column, line in declared.items()
    }
    keys = {f"FOREIGN KEY ({key.parent.name}) REFERENCES {key.column.table.name} ({key.column.name}) ON DELETE RESTRICT"
            for key in table.foreign_keys if key.ondelete == "RESTRICT"}
    assert keys == {line for line in lines if line.startswith("FOREIGN KEY")} and len(keys) == len(table.foreign_keys)


def test_one_investigation_per_run_and_one_open_request_per_investigation():
    sql = _flat(_sql())
    assert f"CONSTRAINT uq_{CASES}_run UNIQUE (run_id)" in sql
    assert f"CONSTRAINT uq_{REQUESTS}_number UNIQUE (investigation_id, experiment, request_number)" in sql
    assert f"uq_{REQUESTS}_open ON {REQUESTS} (investigation_id) WHERE ended_at IS NULL;" in sql


@pytest.mark.parametrize("table", TABLES)
def test_every_check_is_the_same_in_the_sql_and_in_the_orm(table):
    sql, checks = _flat(_sql()), _checks(table)
    assert len(checks) == sql.count(f"CONSTRAINT ck_{table}_")
    for name, text in checks.items():
        assert f"CONSTRAINT {name} CHECK ({text})" in sql


@pytest.mark.parametrize(("table", "check", "values"), [
    (CASES, "failing_version", FailingVersion),
    (CASES, "control_kind", ControlKind),
    (CASES, "state", InvestigationState),
    (CASES, "reason", set(InvestigationReason) - {InvestigationReason.CAN_BE_COMPARED}),
    (CASES, "verdict_code", VerdictCode),
    (CASES, "origin", StatementOrigin),
    (REQUESTS, "experiment", Experiment),
    (REQUESTS, "outcome", RequestOutcome),
    *((table, "failure_code", AgentFailureCode) for table in TABLES),
    *((table, "stop_reason", FAILED_STOP_REASONS) for table in TABLES),
    *((table, "claimed_stop_code", ClaimedStopCode) for table in TABLES),
    *((table, "detail_code", DetailCode) for table in TABLES),
])
def test_the_database_and_the_code_allow_the_same_names(table, check, values):
    text = _checks(table)[f"ck_{table}_{check}"]
    assert sorted(text.split("'")[1::2]) == sorted(item.value for item in values)


def test_the_database_and_the_code_allow_the_same_number_of_requests():
    text = _checks(REQUESTS)[f"ck_{REQUESTS}_number"]
    found = re.findall(r"experiment = '(\w+)' AND request_number <= (\d)", text)
    assert {Experiment(name): int(most) for name, most in found} == MAX_REQUESTS


@pytest.mark.parametrize(("table", "function"), [
    (CASES, "case_investigations_finish_once"), (REQUESTS, "investigation_requests_close_once"),
])
def test_the_trigger_fixes_every_other_column(table, function):
    names = [column.name for column in Base.metadata.tables[table].columns if column.name not in CHANGES[table]]
    body = _function(function)
    for side in ("NEW", "OLD"):
        (listed,) = re.findall(rf"\(({side}\.\w+(?:, {side}\.\w+)+)\)", body)
        assert sorted(listed.split(", ")) == sorted(f"{side}.{name}" for name in names)
    event = "INSERT OR UPDATE OR DELETE" if table == REQUESTS else "UPDATE OR DELETE"
    assert f"BEFORE {event} ON {table} FOR EACH ROW EXECUTE FUNCTION {function}();" in _flat(_sql())


@pytest.mark.parametrize("name", TABLES)
def test_every_parent_except_a_case_and_its_dataset_must_have_the_same_owner(name):
    checked = re.findall(
        rf"BEFORE INSERT ON {name} FOR EACH ROW WHEN \(NEW\.tenant_id IS NOT NULL\) "
        r"EXECUTE FUNCTION enforce_tenant_parent\( '(\w+)', '(\w+)', '(\w+)' \);",
        _flat(_sql()),
    )
    expected = [
        (key.column.table.name, key.column.name, key.parent.name)
        for key in Base.metadata.tables[name].foreign_keys
        if key.column.table.name not in WITHOUT_OWNER_CHECK
    ]
    assert sorted(checked) == sorted(expected)
    assert {column for _parent, _target, column in checked} == OWNER_CHECKED[name]
    assert _sql().count("enforce_tenant_parent(") == sum(map(len, OWNER_CHECKED.values()))
