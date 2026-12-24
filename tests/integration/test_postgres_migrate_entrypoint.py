"""The migrate console script, run as a subprocess against real PostgreSQL.

Exit codes are a runtime contract (0 applied, 1 runtime failure, 2 configuration
error) and were never exercised before Phase A4. These tests use a throwaway
database per test and the installed console script, so they cover argument
parsing, the environment, the runner and the advisory lock together.

Skipped only when ``DATABASE_URL`` is absent, like every other PostgreSQL test.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from ai_eval_platform.migrations import DEFAULT_MIGRATIONS_DIR, discover
from ai_eval_platform.migrations.runner import advisory_lock_key

DATABASE_URL = os.getenv("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="DATABASE_URL not configured; migrate entry-point tests skipped",
)

MIGRATE = "ai-eval-platform-migrate"
EXPECTED_MIGRATIONS = len(discover(DEFAULT_MIGRATIONS_DIR))


@pytest.fixture()
def database():
    admin = create_engine(DATABASE_URL, isolation_level="AUTOCOMMIT", future=True)
    name = f"ai_eval_migrate_{uuid.uuid4().hex[:10]}"

    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))

    url = make_url(DATABASE_URL).set(database=name).render_as_string(
        hide_password=False
    )

    try:
        yield url
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))

        admin.dispose()


def migrate_command() -> str:
    found = shutil.which(MIGRATE)
    assert found is not None, f"console script {MIGRATE} is not installed"
    return found


def run_migrate(
    url: str | None,
    *arguments: str,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()

    if url is None:
        environment.pop("DATABASE_URL", None)
    else:
        environment["DATABASE_URL"] = url

    if env_extra:
        environment.update(env_extra)

    return subprocess.run(
        [migrate_command(), *arguments],
        capture_output=True,
        text=True,
        timeout=120,
        env=environment,
    )


def test_check_on_an_empty_database_reports_every_pending_migration(database):
    result = run_migrate(database, "--check")

    assert result.returncode == 1, result.stderr
    assert f"pending: {EXPECTED_MIGRATIONS}" in result.stderr
    assert "pending migrations detected" in result.stderr
    assert "0000  baseline_schema" in result.stderr


def test_apply_exits_0_and_reports_every_applied_migration(database):
    result = run_migrate(database)

    assert result.returncode == 0, result.stderr
    assert f"applied {EXPECTED_MIGRATIONS} migration(s)" in result.stdout
    assert "0 already applied" in result.stdout


def test_check_after_apply_exits_0(database):
    assert run_migrate(database).returncode == 0

    result = run_migrate(database, "--check")

    assert result.returncode == 0, result.stderr
    assert "all migrations applied." in result.stdout


def test_a_second_apply_exits_0_and_applies_nothing(database):
    assert run_migrate(database).returncode == 0

    result = run_migrate(database)

    assert result.returncode == 0, result.stderr
    assert "applied 0 migration(s)" in result.stdout
    assert f"{EXPECTED_MIGRATIONS} already applied" in result.stdout


def test_a_missing_database_url_exits_2_naming_the_variable_only():
    result = run_migrate(None)

    assert result.returncode == 2, result.stderr
    assert "DATABASE_URL" in result.stderr


def test_an_invalid_database_url_exits_2_without_echoing_its_value():
    value = "not-a-database-url"
    result = run_migrate(value)

    assert result.returncode == 2, result.stderr
    assert "DATABASE_URL" in result.stderr
    assert value not in result.stdout
    assert value not in result.stderr


def test_a_lock_held_past_the_deadline_exits_1(database):
    engine = create_engine(database, future=True)
    key = advisory_lock_key()

    try:
        with engine.connect() as holder:
            holder.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})

            try:
                result = run_migrate(
                    database, env_extra={"MIGRATION_LOCK_WAIT_SECONDS": "0.5"}
                )
            finally:
                holder.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                )
    finally:
        engine.dispose()

    assert result.returncode == 1, result.stderr
    assert "migration failed" in result.stderr
    assert "Another process is applying migrations" in result.stderr


def test_an_invalid_lock_wait_exits_2_naming_the_variable(database):
    result = run_migrate(
        database, env_extra={"MIGRATION_LOCK_WAIT_SECONDS": "soon"}
    )

    assert result.returncode == 2, result.stderr
    assert "MIGRATION_LOCK_WAIT_SECONDS" in result.stderr
    assert "soon" not in result.stderr


def test_two_concurrent_applies_exit_0_and_leave_the_schema_correct(database):
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database
    command = migrate_command()

    processes = [
        subprocess.Popen(
            [command],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=environment,
        )
        for _ in range(2)
    ]
    results = [process.communicate(timeout=180) for process in processes]

    for process, (stdout, stderr) in zip(processes, results, strict=True):
        assert process.returncode == 0, f"{stdout}\n{stderr}"

    summary = re.compile(r"applied (\d+) migration\(s\); (\d+) already applied")
    applied: list[int] = []
    already: list[int] = []

    for stdout, _ in results:
        match = summary.search(stdout)
        assert match is not None, stdout
        applied.append(int(match.group(1)))
        already.append(int(match.group(2)))

    assert sorted(applied) == [0, EXPECTED_MIGRATIONS]
    assert sorted(already) == [0, EXPECTED_MIGRATIONS]

    engine = create_engine(database, future=True)

    try:
        with engine.connect() as connection:
            applied = connection.scalar(
                text("SELECT count(*) FROM schema_migrations")
            )

            assert applied == EXPECTED_MIGRATIONS
            assert connection.scalar(text("SELECT to_regclass('public.events')"))
    finally:
        engine.dispose()
