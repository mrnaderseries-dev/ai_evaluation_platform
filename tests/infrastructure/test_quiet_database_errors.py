"""A database error names what failed and never repeats a value of a row."""

from __future__ import annotations

import psycopg
import pytest
from psycopg.pq import DiagnosticField
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from ai_eval_platform.infrastructure.database_errors import remove_row_values
from ai_eval_platform.infrastructure.postgres import create_engine_for_postgres
from ai_eval_platform.infrastructure.sqlite import create_engine_for_sqlite

SECRET = "ZEBRA-ANSWER"
PRIMARY = 'new row for relation "runs" violates check constraint "ck_runs_x"'


def test_both_engines_hide_parameters():
    for engine in (
        create_engine_for_postgres("postgresql+psycopg://user:password@localhost:5432/x"),
        create_engine_for_sqlite("sqlite+pysqlite:///:memory:"),
    ):
        assert engine.hide_parameters is True
        engine.dispose()


def test_an_error_of_the_sqlite_engine_has_no_parameter():
    engine = create_engine_for_sqlite("sqlite+pysqlite:///:memory:")
    with engine.connect() as connection:
        connection.execute(text("CREATE TABLE t (a TEXT CHECK (length(a) < 3))"))
        with pytest.raises(IntegrityError) as caught:
            connection.execute(text("INSERT INTO t VALUES (:a)"), {"a": SECRET})
    engine.dispose()
    assert SECRET not in str(caught.value) and "CHECK constraint failed" in str(caught.value)


def test_the_detail_of_postgres_is_removed_and_the_cause_stays():
    original = psycopg.errors.CheckViolation(
        f"{PRIMARY}\nDETAIL:  Failing row contains (run-1, {SECRET}).",
        info={DiagnosticField.MESSAGE_PRIMARY: PRIMARY.encode(), DiagnosticField.CONSTRAINT_NAME: b"ck_runs_x"},
    )
    shown = DBAPIError.instance("UPDATE runs", {}, original, psycopg.Error, hide_parameters=True)
    remove_row_values(shown, original)
    for error in (shown, original, shown.orig):
        assert SECRET not in str(error) and SECRET not in repr(error) and PRIMARY in str(error)
    assert isinstance(shown, IntegrityError) and original.diag.constraint_name == "ck_runs_x"


def test_an_error_without_server_details_is_unchanged():
    original = psycopg.OperationalError("connection failed: refused\nsecond line")
    shown = DBAPIError.instance("SELECT 1", {}, original, psycopg.Error, hide_parameters=True)
    before = str(shown), str(original)
    remove_row_values(shown, original)
    assert (str(shown), str(original)) == before
