"""Shared helpers for the PostgreSQL-only verification suites (Phase 6).

Everything here needs a real PostgreSQL server configured through
``DATABASE_URL``. Nothing in this module falls back to SQLite.

Design notes:

* each test gets its own *freshly created* database, so a clean bootstrap is
  observable and tests cannot contaminate each other;
* ``SessionFactory`` owns one engine, so asking for a second factory in a
  second thread gives a distinct physical connection;
* migrations are applied exactly as a deployment would apply them: the SQL
  files under ``migrations/`` in lexical order, one transaction per file.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.migrations import DEFAULT_MIGRATIONS_DIR, MigrationRunner
from ai_eval_platform.migrations.runner import MIGRATION_STATEMENT_OPTIONS
from ai_eval_platform.migrations.sql_script import split_statements

DATABASE_URL = os.getenv("DATABASE_URL")

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = DEFAULT_MIGRATIONS_DIR

requires_postgres = pytest.mark.skipif(
    not DATABASE_URL,
    reason="DATABASE_URL not configured; PostgreSQL verification cannot run",
)


def split_sql(script: str) -> list[str]:
    """Split a migration file into statements.

    Strips ``--`` line comments (outside ``$$`` bodies), then splits on ``;``
    while honouring single quotes and dollar-quoted blocks such as
    ``DO $$ ... $$``.
    """
    lines: list[str] = []
    in_dollar_body = False

    for line in script.splitlines():
        if in_dollar_body:
            lines.append(line)
        else:
            comment_at = line.find("--")
            lines.append(line if comment_at == -1 else line[:comment_at])

        marker = line if in_dollar_body else line.split("--", 1)[0]
        markers = marker.count("$$")
        if markers:
            in_dollar_body = (
                markers % 2 == 1 if not in_dollar_body else markers % 2 == 0
            )

    body = "\n".join(lines)
    statements: list[str] = []
    buffer: list[str] = []
    index = 0
    in_single_quote = False
    in_dollar = False

    while index < len(body):
        char = body[index]

        if in_dollar:
            if body.startswith("$$", index):
                in_dollar = False
                buffer.append("$$")
                index += 2
                continue
            buffer.append(char)
            index += 1
            continue

        if in_single_quote:
            buffer.append(char)
            if char == "'":
                in_single_quote = False
            index += 1
            continue

        if char == "'":
            in_single_quote = True
            buffer.append(char)
            index += 1
            continue

        if body.startswith("$$", index):
            in_dollar = True
            buffer.append("$$")
            index += 2
            continue

        if char == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
            index += 1
            continue

        buffer.append(char)
        index += 1

    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)

    return statements


def migration_files() -> list[Path]:
    """Every migration, in the order a deployment must apply them."""
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def apply_migrations(
    url: str, files: list[Path] | None = None
) -> None:
    """Apply the packaged chain with the shipped runner, or re-apply given files."""
    engine = create_engine(url, future=True)

    try:
        if files is None:
            MigrationRunner(engine, directory=MIGRATIONS_DIR).upgrade()
            return
        for path in files:
            script = path.read_text(encoding="utf-8")

            with engine.begin() as connection:
                for statement in split_statements(script):
                    connection.exec_driver_sql(
                        statement, execution_options=MIGRATION_STATEMENT_OPTIONS
                    )
    finally:
        engine.dispose()


def database_url(database: str) -> str:
    """Return ``DATABASE_URL`` pointed at another database, credential-free."""
    url = make_url(DATABASE_URL)
    return url.set(database=database).render_as_string(hide_password=False)


def redacted_database_url() -> str:
    """Describe the target server for the report without leaking secrets."""
    parts = urlsplit(DATABASE_URL)
    return urlunsplit((parts.scheme, parts.hostname or "", "", "", ""))


@contextmanager
def fresh_database(prefix: str = "ai_eval_p6") -> Iterator[str]:
    """Create an empty, isolated database and drop it afterwards."""
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")

    name = f"{prefix}_{uuid.uuid4().hex[:12]}"
    admin = create_engine(
        DATABASE_URL, future=True, isolation_level="AUTOCOMMIT"
    )
    created = False

    try:
        with admin.connect() as connection:
            connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
        created = True
        yield database_url(name)
    finally:
        if created:
            with admin.connect() as connection:
                connection.exec_driver_sql(
                    f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'
                )
        admin.dispose()


class SessionFactory:
    """A transaction boundary backed by its own engine.

    Two instances therefore use two physical connections; this is what makes
    the concurrency tests genuine rather than thread-deep but connection-shallow.
    """

    def __init__(self, url: str) -> None:
        self.url = url
        self.engine = create_engine(url, future=True)

    @contextmanager
    def __call__(self) -> Iterator[Session]:
        session = Session(
            self.engine, autoflush=False, expire_on_commit=False
        )

        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def backend_pid(self) -> int:
        """The PostgreSQL backend this factory's connection is served by."""
        with self.engine.connect() as connection:
            return int(
                connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            )

    def dispose(self) -> None:
        self.engine.dispose()


def seed_release_data(factory: SessionFactory) -> None:
    """Register the agent, its two versions, the dataset and ten cases."""
    from ai_eval_platform.storage.models import (
        Agent,
        AgentVersion,
        Dataset,
        DatasetVersion,
        EvaluationCase,
    )

    from tests.release.conftest import (
        AGENT_ID,
        BASELINE_VERSION,
        CANDIDATE_VERSION,
        DATASET_ID,
        DATASET_VERSION_ID,
    )

    with factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Agent One"))
        for version_id in (BASELINE_VERSION, CANDIDATE_VERSION):
            session.add(
                AgentVersion(
                    agent_version_id=version_id,
                    agent_id=AGENT_ID,
                    version=version_id,
                )
            )
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(
            DatasetVersion(
                dataset_version_id=DATASET_VERSION_ID,
                dataset_id=DATASET_ID,
                version="1",
                case_count=10,
            )
        )
        for case_id, external_id, question, answer in tuple(
            (f"case-{index}", f"q{index}", f"What is {index + 1} + {index + 1}?", str(2 * (index + 1)))
            for index in range(1, 11)
        ):
            session.add(
                EvaluationCase(
                    case_id=case_id,
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=external_id,
                    question=question,
                    expected_answer=answer,
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)


def catalog(engine: Any) -> dict[str, Any]:
    """A name-normalised snapshot of the public schema.

    Compares what the database *enforces* (columns and their types/nullability,
    primary keys, unique, check and foreign-key definitions, index column sets
    and predicates) rather than cosmetic names.
    """
    from sqlalchemy import inspect

    inspector = inspect(engine)
    tables = set(inspector.get_table_names(schema="public"))

    columns: dict[tuple[str, str], tuple[str, str]] = {}
    for table in tables:
        for column in inspector.get_columns(table, schema="public"):
            columns[(table, column["name"])] = (
                str(column["type"]),
                "NULL" if column["nullable"] else "NOT NULL",
            )

    constraints: set[tuple[str, str, str]] = set()
    for table in tables:
        for pk in inspector.get_pk_constraint(table, schema="public")[
            "constrained_columns"
        ] or []:
            constraints.add((table, "pk", pk))
        for unique in inspector.get_unique_constraints(table, schema="public"):
            constraints.add(
                (
                    table,
                    "unique",
                    ",".join(unique["column_names"]),
                )
            )
        for check in inspector.get_check_constraints(table, schema="public"):
            constraints.add(
                (table, "check", _normalise_check(check["sqltext"]))
            )
        for fk in inspector.get_foreign_keys(table, schema="public"):
            constraints.add(
                (
                    table,
                    "fk",
                    ",".join(fk["constrained_columns"])
                    + "->"
                    + fk["referred_table"]
                    + "."
                    + ",".join(fk["referred_columns"])
                    + " ondelete="
                    + str(fk.get("options", {}).get("ondelete")),
                )
            )

    indexes: set[tuple[str, str, str, str]] = set()
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            """
            SELECT tablename, indexname, indexdef
            FROM pg_indexes WHERE schemaname = 'public'
            """
        ).fetchall()

    for table, _name, definition in rows:
        columns_part = definition.split(" USING btree ", 1)[-1]
        predicate = ""
        if " WHERE " in columns_part:
            columns_part, predicate = columns_part.split(" WHERE ", 1)
        indexes.add(
            (
                table,
                "unique" if "CREATE UNIQUE INDEX" in definition else "index",
                columns_part.strip(),
                predicate.strip(),
            )
        )

    return {
        "tables": tables,
        "columns": columns,
        "constraints": constraints,
        "indexes": indexes,
    }


def _normalise_check(sqltext: str) -> str:
    """Compare CHECK semantics, not the whitespace PostgreSQL printed."""
    return " ".join(str(sqltext).split())
