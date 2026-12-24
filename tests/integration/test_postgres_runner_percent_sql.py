from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine

from ai_eval_platform.migrations import MigrationRunner
from tests.integration.postgres_support import fresh_database, requires_postgres

pytestmark = requires_postgres

FORMAT_BODY = """CREATE TABLE pct_target (label TEXT NOT NULL);
CREATE OR REPLACE FUNCTION pct_quote(name TEXT)
RETURNS TEXT
LANGUAGE plpgsql
AS $body$
BEGIN
    RETURN format('%I', name);
END;
$body$;
"""

LIKE_BODY = """INSERT INTO pct_target (label) VALUES ('a%'), ('abc'), ('b');
CREATE VIEW pct_like AS SELECT label FROM pct_target WHERE label LIKE 'a%';
"""


def _write(directory: Path, version: str, name: str, body: str) -> None:
    (directory / f"{version}_{name}.sql").write_bytes(body.encode("utf-8"))


def test_format_with_percent_i_and_like_with_percent_run_unchanged(tmp_path: Path):
    _write(tmp_path, "0000", "format", FORMAT_BODY)
    _write(tmp_path, "0001", "like", LIKE_BODY)

    with fresh_database("ai_eval_runner_pct") as url:
        engine = create_engine(url, future=True)
        try:
            result = MigrationRunner(engine, directory=tmp_path).upgrade()

            assert result.applied_versions == ("0000", "0001")
            with engine.connect() as connection:
                assert connection.exec_driver_sql("SELECT pct_quote('Mixed Case')").scalar_one() == '"Mixed Case"'
                assert connection.exec_driver_sql("SELECT pct_quote('plain')").scalar_one() == "plain"
                liked = connection.exec_driver_sql("SELECT label FROM pct_like ORDER BY label").scalars().all()
                definition = connection.exec_driver_sql("SELECT prosrc FROM pg_proc WHERE proname = 'pct_quote'").scalar_one()
            assert liked == ["a%", "abc"]
            assert "format('%I', name)" in definition
        finally:
            engine.dispose()


def test_a_no_transaction_migration_with_percent_also_runs_unchanged(tmp_path: Path):
    _write(tmp_path, "0000", "format", FORMAT_BODY)
    _write(tmp_path, "0001", "like", "-- migrate:mode=no-transaction\n" + LIKE_BODY)

    with fresh_database("ai_eval_runner_pct_nt") as url:
        engine = create_engine(url, future=True)
        try:
            result = MigrationRunner(engine, directory=tmp_path).upgrade()

            assert result.applied_versions == ("0000", "0001")
            with engine.connect() as connection:
                liked = connection.exec_driver_sql("SELECT label FROM pct_like ORDER BY label").scalars().all()
            assert liked == ["a%", "abc"]
        finally:
            engine.dispose()
