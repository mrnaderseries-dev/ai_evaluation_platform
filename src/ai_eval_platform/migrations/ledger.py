"""The migration ledger: what was applied, from which file, in which mode.

Two rules shape this module.

**The ledger never commits.** Every method writes through a caller-supplied
connection and leaves the transaction alone. That is what lets a transactional
migration and its ledger row commit atomically: one ``BEGIN`` around both means
a failed migration leaves *neither* the DDL nor a claim of success. A ledger
that committed on its own would be able to record an application that the
database rolled back -- the exact inconsistency this table exists to prevent.

**A state is a fact, not an intention.** ``applied`` is written only after the
work finished. ``applying`` exists for migrations that cannot run in a
transaction (``CREATE INDEX CONCURRENTLY``): partial DDL is real, so it has to
be visible, and a crash mid-file must read as "unfinished" rather than as
either "applied" or "never ran". ``failed`` is recorded for the same reason.

Transactional failures therefore leave **no row at all** -- correctly, because
nothing survived the rollback. They surface as exceptions, not as ledger
entries, and ``status`` reports the migration as pending, which is the truth.

The table is created here rather than in a migration because it must exist
before the first migration runs. It is deliberately *not* an ORM model: adding
it to ``Base.metadata`` would make ``create_all()`` create it, and the
migration-chain/ORM drift test would then report a table that no migration
creates. Migrations are the schema's history; the ledger is the history of
migrations, and the two are different things.
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.engine import Connection

#: Ledger table name. Matches Alembic's ``schema_migrations`` convention so an
#: operator's existing tooling is not surprised by a novel name.
LEDGER_TABLE = "schema_migrations"

APPLYING = "applying"
APPLIED = "applied"
FAILED = "failed"

STATES: frozenset[str] = frozenset({APPLYING, APPLIED, FAILED})

#: Bind type for ``applied_at``. Without it, a raw ``text()`` statement hands a
#: Python ``datetime`` straight to the DBAPI, which SQLite 3.12 deprecates and
#: which would not carry the timezone into PostgreSQL either. Declaring the type
#: lets SQLAlchemy render it per dialect.
_APPLIED_AT = bindparam("applied_at", type_=DateTime(timezone=True))

#: Environment variable identifying the operator/process applying migrations.
#: This is **operational metadata, not authentication**: it records which
#: process ran the step, and nothing in the runner treats it as proof of who
#: authorised it.
ACTOR_ENV = "AI_EVAL_MIGRATION_ACTOR"


def default_actor() -> str:
    """Describe the applying process without pretending to know a person."""
    actor = (os.getenv(ACTOR_ENV) or "").strip()

    if actor:
        return actor

    try:
        host = socket.gethostname()
    except OSError:  # pragma: no cover - hostname lookup failing is exotic
        host = "unknown-host"

    return f"{host}:{os.getpid()}"


def _ddl(timestamp_type: str) -> str:
    return f"""
CREATE TABLE IF NOT EXISTS {LEDGER_TABLE} (
    version        VARCHAR(16)  NOT NULL PRIMARY KEY,
    checksum       VARCHAR(64)  NOT NULL,
    state          VARCHAR(16)  NOT NULL,
    execution_mode VARCHAR(32)  NOT NULL,
    phase          VARCHAR(64),
    attempts       INTEGER      NOT NULL DEFAULT 0,
    applied_at     {timestamp_type},
    duration_ms    INTEGER,
    applied_by     VARCHAR(255),
    error          TEXT,
    CONSTRAINT ck_{LEDGER_TABLE}_state
        CHECK (state IN ('{APPLYING}', '{APPLIED}', '{FAILED}'))
)
""".strip()


@dataclass(frozen=True)
class LedgerEntry:
    """One row of the ledger, as read back."""

    version: str
    checksum: str
    state: str
    execution_mode: str
    phase: str | None
    attempts: int
    applied_at: datetime | None
    duration_ms: int | None
    applied_by: str | None
    error: str | None

    @property
    def is_applied(self) -> bool:
        return self.state == APPLIED


class MigrationLedger:
    """Read and write ``schema_migrations`` through one connection.

    Construct it inside the transaction the caller controls::

        with engine.begin() as connection:
            ledger = MigrationLedger(connection)
            ledger.ensure_table()
            ledger.record_applied(migration, duration_ms=12)
    """

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    @property
    def dialect(self) -> str:
        return self._connection.dialect.name

    # -- schema ---------------------------------------------------------

    def ensure_table(self) -> None:
        """Create the ledger if it is absent, in the caller's transaction.

        ``IF NOT EXISTS`` is honest here: the table's *presence* is the only
        thing being ensured. It is not used to skip migration work, which is
        why this does not weaken any migration's own guards.
        """
        timestamp_type = (
            "TIMESTAMP WITH TIME ZONE"
            if self.dialect == "postgresql"
            else "TIMESTAMP"
        )
        self._connection.exec_driver_sql(_ddl(timestamp_type))

    # -- reads ----------------------------------------------------------

    def load(self) -> dict[str, LedgerEntry]:
        """Every ledger row, keyed by version, ordered by version."""
        rows = self._connection.execute(
            text(
                f"SELECT version, checksum, state, execution_mode, phase, "
                f"attempts, applied_at, duration_ms, applied_by, error "
                f"FROM {LEDGER_TABLE} ORDER BY version"
            )
        ).mappings()

        return {row["version"]: self._entry(row) for row in rows}

    def get(self, version: str) -> LedgerEntry | None:
        row = self._connection.execute(
            text(
                f"SELECT version, checksum, state, execution_mode, phase, "
                f"attempts, applied_at, duration_ms, applied_by, error "
                f"FROM {LEDGER_TABLE} WHERE version = :version"
            ),
            {"version": version},
        ).mappings().first()

        return None if row is None else self._entry(row)

    def applied_versions(self) -> frozenset[str]:
        rows = self._connection.execute(
            text(
                f"SELECT version FROM {LEDGER_TABLE} WHERE state = :state"
            ),
            {"state": APPLIED},
        ).scalars()

        return frozenset(str(version) for version in rows)

    def unfinished(self) -> tuple[LedgerEntry, ...]:
        """Rows that claim work without having finished it, oldest version first.

        These are the rows an operator must resolve by hand: an interrupted
        non-transactional migration, or one that failed after changing the
        schema. The runner refuses to treat either as success.
        """
        rows = self._connection.execute(
            text(
                f"SELECT version, checksum, state, execution_mode, phase, "
                f"attempts, applied_at, duration_ms, applied_by, error "
                f"FROM {LEDGER_TABLE} "
                f"WHERE state IN (:applying, :failed) ORDER BY version"
            ),
            {"applying": APPLYING, "failed": FAILED},
        ).mappings()

        return tuple(self._entry(row) for row in rows)

    # -- writes ---------------------------------------------------------

    def record_started(self, migration: Any) -> None:
        """Mark a non-transactional migration as in progress **before** running it.

        Committed by the caller separately from the migration statements, which
        is the only way an interruption can be observed afterwards. Re-starting
        a previously failed or interrupted version increments ``attempts`` and
        clears the stale error, so the history stays readable.
        """
        updated = self._connection.execute(
            text(
                f"UPDATE {LEDGER_TABLE} "
                f"SET state = :state, checksum = :checksum, "
                f"execution_mode = :mode, phase = NULL, error = NULL, "
                f"applied_at = NULL, duration_ms = NULL, "
                f"attempts = attempts + 1, applied_by = :actor "
                f"WHERE version = :version AND state <> :applied"
            ),
            {
                "state": APPLYING,
                "checksum": migration.checksum,
                "mode": migration.mode,
                "actor": default_actor(),
                "version": migration.version,
                "applied": APPLIED,
            },
        ).rowcount

        if updated:
            return

        if self.get(migration.version) is not None:
            # Present and applied: never reopened.
            return

        self._connection.execute(
            text(
                f"INSERT INTO {LEDGER_TABLE} "
                f"(version, checksum, state, execution_mode, phase, attempts, "
                f"applied_at, duration_ms, applied_by, error) "
                f"VALUES (:version, :checksum, :state, :mode, NULL, 1, NULL, "
                f"NULL, :actor, NULL)"
            ),
            {
                "version": migration.version,
                "checksum": migration.checksum,
                "state": APPLYING,
                "mode": migration.mode,
                "actor": default_actor(),
            },
        )

    def record_applied(
        self,
        migration: Any,
        *,
        duration_ms: int | None = None,
    ) -> bool:
        """Record success. Returns ``False`` if the version was already applied.

        Two shapes, deliberately:

        * no row yet (transactional migration) -- insert ``applied`` in the same
          transaction as the DDL, so the row and the schema commit together;
        * a row in ``applying``/``failed`` (non-transactional) -- transition it.

        ``attempts`` is not incremented here: it counts *starts*, which
        :meth:`record_started` records. Counting a success as another attempt
        would make one clean run of a non-transactional migration report two.

        Returning ``False`` rather than raising lets the runner decide how loud
        a replay is; it must never be silent, so the runner reports it.
        """
        updated = self._connection.execute(
            text(
                f"UPDATE {LEDGER_TABLE} "
                f"SET state = :applied, phase = NULL, error = NULL, "
                f"applied_at = :applied_at, duration_ms = :duration_ms, "
                f"applied_by = :actor "
                f"WHERE version = :version AND state = :applying"
            ).bindparams(_APPLIED_AT),
            {
                "applied": APPLIED,
                "applying": APPLYING,
                "applied_at": datetime.now(timezone.utc),
                "duration_ms": duration_ms,
                "actor": default_actor(),
                "version": migration.version,
            },
        ).rowcount

        if updated:
            return True

        updated = self._connection.execute(
            text(
                f"UPDATE {LEDGER_TABLE} "
                f"SET state = :applied, phase = NULL, error = NULL, "
                f"applied_at = :applied_at, duration_ms = :duration_ms, "
                f"applied_by = :actor "
                f"WHERE version = :version AND state = :failed"
            ).bindparams(_APPLIED_AT),
            {
                "applied": APPLIED,
                "failed": FAILED,
                "applied_at": datetime.now(timezone.utc),
                "duration_ms": duration_ms,
                "actor": default_actor(),
                "version": migration.version,
            },
        ).rowcount

        if updated:
            return True

        if self.get(migration.version) is not None:
            return False

        self._connection.execute(
            text(
                f"INSERT INTO {LEDGER_TABLE} "
                f"(version, checksum, state, execution_mode, phase, attempts, "
                f"applied_at, duration_ms, applied_by, error) "
                f"VALUES (:version, :checksum, :state, :mode, NULL, 1, "
                f":applied_at, :duration_ms, :actor, NULL)"
            ).bindparams(_APPLIED_AT),
            {
                "version": migration.version,
                "checksum": migration.checksum,
                "state": APPLIED,
                "mode": migration.mode,
                "applied_at": datetime.now(timezone.utc),
                "duration_ms": duration_ms,
                "actor": default_actor(),
            },
        )

        return True

    def record_failed(
        self,
        version: str,
        *,
        error: str,
        duration_ms: int | None = None,
    ) -> bool:
        """Record a failure for a row that already exists.

        Only meaningful for non-transactional migrations: a transactional one
        that fails leaves no row, because the rollback removed it. Returns
        ``False`` when there is nothing to mark, which is the honest answer
        rather than inventing a row for work that left no trace.
        """
        updated = self._connection.execute(
            text(
                f"UPDATE {LEDGER_TABLE} "
                f"SET state = :failed, error = :error, duration_ms = :duration_ms, "
                f"applied_at = NULL "
                f"WHERE version = :version AND state = :applying"
            ),
            {
                "failed": FAILED,
                "applying": APPLYING,
                "error": error,
                "duration_ms": duration_ms,
                "version": version,
            },
        ).rowcount

        return bool(updated)

    def record_forced_applied(self, version: str, *, reason: str) -> bool:
        """Mark an unfinished migration applied **because a human decided it was**.

        This is the reconciliation escape hatch required when the schema and the
        ledger disagree and no automatic answer is safe. It is deliberately not
        reachable from ``upgrade()``: the caller must have inspected the
        database and given a reason.

        The reason is stored in ``error`` rather than being discarded, so a row
        that was forced is distinguishable from one that ran successfully --
        an applied row whose ``error`` is set is a human decision, not a result.
        """
        updated = self._connection.execute(
            text(
                f"UPDATE {LEDGER_TABLE} "
                f"SET state = :applied, phase = NULL, error = :note, "
                f"applied_at = :applied_at, applied_by = :actor "
                f"WHERE version = :version AND state IN (:applying, :failed)"
            ).bindparams(_APPLIED_AT),
            {
                "applied": APPLIED,
                "applying": APPLYING,
                "failed": FAILED,
                "note": f"force-applied: {reason}",
                "applied_at": datetime.now(timezone.utc),
                "actor": default_actor(),
                "version": version,
            },
        ).rowcount

        return bool(updated)

    def set_phase(self, version: str, phase: str | None) -> bool:
        """Record which phase of a multi-phase migration is running.

        Phase tracking is what makes an interrupted non-transactional migration
        resumable by a human: "applying, phase=indexes" is actionable in a way
        that "applying" alone is not.
        """
        updated = self._connection.execute(
            text(
                f"UPDATE {LEDGER_TABLE} SET phase = :phase "
                f"WHERE version = :version AND state = :applying"
            ),
            {"phase": phase, "version": version, "applying": APPLYING},
        ).rowcount

        return bool(updated)

    # -- internals ------------------------------------------------------

    def _entry(self, row: Any) -> LedgerEntry:
        return LedgerEntry(
            version=str(row["version"]),
            checksum=str(row["checksum"]),
            state=str(row["state"]),
            execution_mode=str(row["execution_mode"]),
            phase=row["phase"],
            attempts=int(row["attempts"]),
            applied_at=self._normalise_timestamp(row["applied_at"]),
            duration_ms=(
                None if row["duration_ms"] is None else int(row["duration_ms"])
            ),
            applied_by=row["applied_by"],
            error=row["error"],
        )

    def _normalise_timestamp(self, value: Any) -> datetime | None:
        """Return an aware UTC datetime, or ``None``.

        PostgreSQL returns an aware datetime for ``TIMESTAMPTZ``; SQLite returns
        a naive one. Treating the naive value as local time would silently shift
        every history timestamp, so it is labelled UTC explicitly -- the same
        rule ``analysis/relationship_service.py`` follows for the same reason.
        """
        if value is None:
            return None

        if not isinstance(value, datetime):
            return datetime.fromisoformat(str(value)).replace(tzinfo=timezone.utc)

        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)

        return value


__all__ = [
    "ACTOR_ENV",
    "APPLIED",
    "APPLYING",
    "FAILED",
    "LEDGER_TABLE",
    "STATES",
    "LedgerEntry",
    "MigrationLedger",
    "default_actor",
]
