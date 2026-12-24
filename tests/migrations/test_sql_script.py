"""Tests for the statement splitter.

Each case here is a way a naive ``script.split(";")`` produces a migration that
fails, or worse, succeeds while doing the wrong thing.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.migrations.sql_script import split_statements


def test_two_statements_are_separated():
    assert split_statements("CREATE TABLE a (id int); CREATE TABLE b (id int);") == (
        "CREATE TABLE a (id int)",
        "CREATE TABLE b (id int)",
    )


def test_a_final_statement_without_a_semicolon_is_kept():
    """Dropping it would be a migration that silently does less than it says."""
    assert split_statements("SELECT 1;\nSELECT 2") == ("SELECT 1", "SELECT 2")


def test_empty_statements_are_dropped():
    assert split_statements(";;\n; SELECT 1; ;") == ("SELECT 1",)


def test_an_empty_script_has_no_statements():
    assert split_statements("") == ()
    assert split_statements("   \n\t\n") == ()


def test_a_comment_only_script_has_no_statements():
    """So the runner can refuse it instead of recording a no-op as applied."""
    assert split_statements("-- nothing to do here\n/* or here */\n") == ()


def test_a_semicolon_inside_a_string_literal_does_not_split():
    assert split_statements("INSERT INTO t VALUES ('a;b');") == (
        "INSERT INTO t VALUES ('a;b')",
    )


def test_a_doubled_quote_is_an_escape_not_the_end_of_the_literal():
    # 'it''s; fine' is one literal; a naive scanner ends it at the first quote.
    assert split_statements("INSERT INTO t VALUES ('it''s; fine');") == (
        "INSERT INTO t VALUES ('it''s; fine')",
    )


def test_a_semicolon_inside_a_quoted_identifier_does_not_split():
    assert split_statements('CREATE TABLE "weird;name" (id int);') == (
        'CREATE TABLE "weird;name" (id int)',
    )


def test_a_line_comment_hides_a_semicolon():
    script = "SELECT 1; -- DROP TABLE t;\nSELECT 2;"
    assert split_statements(script) == ("SELECT 1", "SELECT 2")


def test_a_commented_out_statement_is_not_executable():
    assert split_statements("-- DELETE FROM t;\nSELECT 1;") == ("SELECT 1",)


def test_a_block_comment_hides_a_semicolon():
    script = "SELECT 1; /* DROP TABLE t; */ SELECT 2;"
    assert split_statements(script) == ("SELECT 1", "SELECT 2")


def test_nested_block_comments_are_handled():
    script = "SELECT 1; /* outer /* inner; */ still; */ SELECT 2;"
    assert split_statements(script) == ("SELECT 1", "SELECT 2")


def test_a_dollar_quoted_body_keeps_its_semicolons():
    script = (
        "DO $$ BEGIN\n"
        "  INSERT INTO t VALUES (1);\n"
        "  INSERT INTO t VALUES (2);\n"
        "END $$;\n"
        "SELECT 1;"
    )

    statements = split_statements(script)

    assert len(statements) == 2
    assert "END $$" in statements[0]
    assert "INSERT INTO t VALUES (1);" in statements[0]
    assert statements[1] == "SELECT 1"


def test_a_tagged_dollar_quote_is_handled():
    body = "$fn$ SELECT 'a;b'; $fn$"

    assert split_statements(f"CREATE FUNCTION f() RETURNS int AS {body} LANGUAGE sql;") == (
        f"CREATE FUNCTION f() RETURNS int AS {body} LANGUAGE sql",
    )


def test_a_positional_parameter_is_not_a_dollar_quote():
    assert split_statements("SELECT $1;") == ("SELECT $1",)


def test_an_unterminated_dollar_quote_is_left_intact():
    """Nothing is split off or discarded; PostgreSQL reports the syntax error."""
    script = "DO $$ BEGIN SELECT 1;"
    assert split_statements(script) == ("DO $$ BEGIN SELECT 1;",)


def test_an_unterminated_string_is_left_intact():
    assert split_statements("SELECT 'oops;") == ("SELECT 'oops;",)


@pytest.mark.parametrize(
    "script",
    [
        "CREATE INDEX i ON t (a);",
        "ALTER TABLE t ADD COLUMN c int; -- trailing\n",
        "BEGIN;\n  SELECT 1;\nCOMMIT;",
    ],
)
def test_ordinary_migration_sql_splits_predictably(script):
    statements = split_statements(script)

    assert statements
    assert all(statement.strip() for statement in statements)
