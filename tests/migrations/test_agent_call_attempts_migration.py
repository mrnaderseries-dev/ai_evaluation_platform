"""Migration 0027: one row for each request to an agent, and the ledger kind AGENT_CALL_FAILED."""

from __future__ import annotations

import pytest
from sqlalchemy import CheckConstraint, create_engine

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode
from ai_eval_platform.migrations import check_expectations, discover, load_manifest, read_migration
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.migrations.sql_script import split_statements
from ai_eval_platform.storage.agent_call_attempts import WORKER_LOST, AttemptCause, DetailCode, ReachedAgent
from ai_eval_platform.storage.coverage_gaps import GapKind
from ai_eval_platform.storage.models import Base

MIGRATION = "0027"
TABLE = "agent_call_attempts"
GAP_TABLES = ("coverage_gap_occurrences", "coverage_gap_resolutions")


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


def test_0027_follows_0026_and_its_checksum_matches():
    versions = sorted(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    position = versions.index(MIGRATION)
    assert versions[position - 1 : position + 2] == ["0026", MIGRATION, "0028"]
    assert _migration().filename == "0027_agent_call_attempts.sql"
    assert _expectations().checksum == read_migration(_migration().path).checksum


def test_it_adds_one_table_and_rewrites_no_row():
    sql = _sql()
    assert sql.count("CREATE TABLE IF NOT EXISTS") == 1
    starts = {statement.split()[0].upper() for statement in split_statements(sql)}
    assert starts == {"CREATE", "ALTER", "DROP"}
    for forbidden in ("DROP TABLE", "DROP COLUMN", "DELETE FROM", "INSERT INTO", "--"):
        assert forbidden not in sql.upper()


def test_the_manifest_names_every_object_and_the_orm_satisfies_it():
    names = ("number", "cause", "times", "open", "failure_code", "http_status", "reached_agent", "detail_code", "detail")
    assert {item.describe() for item in _expectations().objects} == {
        f"table {TABLE}",
        f"constraint {TABLE}.uq_{TABLE}_number",
        f"index ix_{TABLE}_tenant_id",
        f"index ix_{TABLE}_run_id",
        *(f"constraint {TABLE}.ck_{TABLE}_{name}" for name in names),
    }
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, _expectations()) == ()
    finally:
        engine.dispose()


def test_the_table_and_the_orm_agree():
    sql = _sql()
    start = sql.index(f"CREATE TABLE IF NOT EXISTS {TABLE} (")
    lines = [line.strip() for line in sql[start : sql.index("\n);", start)].splitlines()[1:]]
    declared = {line.split()[0]: "NOT NULL" not in line for line in lines if line.split()[0].islower()}
    table = Base.metadata.tables[TABLE]
    assert {column.name: column.nullable for column in table.columns} == declared
    assert f"CONSTRAINT uq_{TABLE}_number UNIQUE (execution_id, agent_version_id, case_id, attempt_number)" in sql
    keys = {(key.parent.name, key.target_fullname, key.ondelete) for key in table.foreign_keys}
    assert keys == {
        ("tenant_id", "tenants.tenant_id", "RESTRICT"),
        ("execution_id", "plan_executions.execution_id", "RESTRICT"),
        ("case_id", "evaluation_cases.case_id", "RESTRICT"),
        ("agent_version_id", "agent_versions.agent_version_id", "RESTRICT"),
        ("run_id", "runs.run_id", "RESTRICT"),
    }
    for column, target, _rule in keys:
        parent, name = target.split(".")
        assert f"FOREIGN KEY ({column}) REFERENCES {parent} ({name}) ON DELETE RESTRICT" in sql


@pytest.mark.parametrize("table", [TABLE, *GAP_TABLES])
def test_every_check_is_the_same_in_the_sql_and_in_the_orm(table):
    sql = _flat(_sql())
    checks = _checks(table)
    if table in GAP_TABLES:
        checks = {name: text for name, text in checks.items() if name.endswith("_kind")}
        for name in checks:
            assert f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name};" in sql
    assert checks
    for name, text in checks.items():
        assert f"CONSTRAINT {name} CHECK ({text})" in sql


@pytest.mark.parametrize(("table", "check", "values"), [
    (TABLE, "cause", AttemptCause),
    (TABLE, "reached_agent", ReachedAgent),
    (TABLE, "detail_code", DetailCode),
    (TABLE, "failure_code", [*AgentFailureCode, WORKER_LOST]),
    *((table, "kind", [kind.value for kind in GapKind]) for table in GAP_TABLES),
])
def test_the_database_and_the_code_allow_the_same_names(table, check, values):
    text = _checks(table)[f"ck_{table}_{check}"]
    assert sorted(text.split("'")[1::2]) == sorted(map(str, values))


def test_a_row_is_closed_once_never_deleted_and_tenant_guarded():
    sql = _sql()
    assert (
        f"BEFORE UPDATE OR DELETE ON {TABLE}\n    FOR EACH ROW\n"
        "    EXECUTE FUNCTION agent_call_attempts_close_once();"
    ) in sql
    for parent, key in (("runs", "run_id"), ("plan_executions", "execution_id"), ("agent_versions", "agent_version_id")):
        assert f"enforce_tenant_parent(\n        '{parent}', '{key}', '{key}'\n    )" in sql
    body = _flat(sql[sql.index("$body$") : sql.rindex("$body$")])
    fixed = (
        "attempt_id", "tenant_id", "execution_id", "case_id", "agent_version_id",
        "run_id", "attempt_number", "cause", "started_at",
    )
    for side in ("NEW", "OLD"):
        assert f"({', '.join(f'{side}.{name}' for name in fixed)})" in body
