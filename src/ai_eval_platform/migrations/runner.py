"""Apply migrations: order, lock, execute, record.

The runner is the only thing that executes migrations, and it is an operations
step -- never part of application startup. Nothing in ``api/`` imports this
module, deliberately: an API process that applies schema changes races every
other replica of itself.

What ``upgrade`` refuses to do
------------------------------
* run while another runner holds the lock;
* run when a previous attempt is unfinished (``applying``) or failed;
* run when an applied migration's file has changed (checksum mismatch);
* run when the ledger names a version whose file is gone;
* skip a migration quietly.

Each refusal names what is wrong and leaves the database untouched. Refusing is
the whole safety model: a half-applied schema is worse than a stopped upgrade,
because the second one is visible.

Transactional migrations execute their statements and their ledger row inside a
single transaction, so the pair commits or rolls back together. Migrations that
declare ``-- migrate:mode=no-transaction`` run outside a transaction (that is
the point of the mode), record ``applying`` first, track their statement
position, and are left visible as unfinished if they break.

A caveat that must not be mistaken for a bug: the rollback half of that
guarantee is a property of the *database*. PostgreSQL rolls DDL back inside a
transaction. SQLite's legacy transaction mode auto-commits DDL, so on SQLite a
failed transactional migration can leave its earlier statements behind even
though no ledger row is written. PostgreSQL is the deployment target and the
only place the atomicity claim is verified.
"""

from __future__ import annotations

import hashlib
import time
import importlib.resources
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine

from .discovery import (
    NON_TRANSACTIONAL,
    MigrationFile,
    discover,
)
from .expectations import (
    ExpectationMismatch,
    ExpectationSet,
    MigrationManifestError,
    check_expectations,
    describe_mismatches,
    load_manifest,
)
from .ledger import (
    APPLIED,
    APPLYING,
    FAILED,
    LEDGER_TABLE,
    LedgerEntry,
    MigrationLedger,
)
from .sql_script import split_statements

#: Namespace for the PostgreSQL advisory lock. Fixed on purpose: two runners in
#: different processes must pick the same key, or they would not exclude each
#: other.
LOCK_NAMESPACE = "ai_eval_platform.schema_migrations"

#: Sentinel to signal that no directory override was supplied to
#: :class:`MigrationRunner`.
_MISSING = object()


def _migrations_package_dir() -> Path:
    """Return the directory that holds the migrations SQL files.

    Prefers the installed package data (a wheel that contains a ``migrations``
    directory next to the ``ai_eval_platform`` package) and falls back to the
    repository-style layout (a top-level ``migrations`` directory next to the
    ``src/ai_eval_platform`` package) where a checkout has not been packaged.
    """
    try:
        # Try the package-data path first. This works when the wheel is
        # installed: ai_eval_platform package and migrations live together.
        resource = importlib.resources.files("ai_eval_platform") / "migrations"
        candidate = Path(resource)
        if candidate.is_dir():
            return candidate
    except (ModuleNotFoundError, ImportError, FileNotFoundError):
        pass

    # Fall back to the repo-root layout used during development.
    try:
        return Path(__file__).resolve().parents[2] / "migrations"
    except NameError:
        # Frozen / non-standard environments fall back to the package directory.
        return Path(__file__).resolve().parent / "migrations"


DEFAULT_MIGRATIONS_DIR = _migrations_package_dir()


MIGRATION_STATEMENT_OPTIONS = {"no_parameters": True}


def _execute_migration_statement(connection: Any, statement: str) -> None:
    connection.exec_driver_sql(statement, execution_options=MIGRATION_STATEMENT_OPTIONS)


class MigrationError(Exception):
    """Base class for runner failures."""


class MigrationLockError(MigrationError):
    """Another runner is applying migrations right now."""


class MigrationStateError(MigrationError):
    """The ledger and the files disagree in a way that needs a human."""

    def __init__(self, message: str, *, versions: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.versions = tuple(versions)


class MigrationChecksumError(MigrationError):
    """An applied migration's content no longer matches what was applied."""

    def __init__(self, mismatch: "ChecksumMismatch") -> None:
        super().__init__(
            f"Migration {mismatch.filename!r} changed after it was applied: "
            f"ledger has {mismatch.expected}, file has {mismatch.actual}. "
            "Restore the file and deliver the correction as a new migration."
        )
        self.mismatch = mismatch


class MigrationValidationError(MigrationError):
    """A migration ran but the database does not contain what it declares.

    Raised before the ledger records success, so a validated failure can never
    become an applied row. For a transactional migration the underlying
    transaction is rolled back too.
    """

    def __init__(
        self,
        *,
        version: str,
        filename: str,
        mismatches: Sequence[ExpectationMismatch],
    ) -> None:
        super().__init__(
            f"Migration {filename or version} did not produce the schema it "
            "declares: "
            + describe_mismatches(mismatches)
            + "."
        )
        self.version = version
        self.filename = filename
        self.mismatches = tuple(mismatches)


class MigrationExecutionError(MigrationError):
    """A statement failed while applying a migration."""

    def __init__(
        self,
        *,
        version: str,
        filename: str,
        statement_index: int,
        statement_count: int,
        cause: BaseException,
    ) -> None:
        super().__init__(
            f"Migration {filename!r} failed at statement "
            f"{statement_index} of {statement_count}: "
            f"{type(cause).__name__}: {cause}"
        )
        self.version = version
        self.filename = filename
        self.statement_index = statement_index
        self.statement_count = statement_count
        self.cause = cause


def advisory_lock_key(namespace: str = LOCK_NAMESPACE) -> int:
    """A stable signed 64-bit key for ``pg_advisory_lock``."""
    digest = hashlib.sha256(namespace.encode("utf-8")).digest()[:8]

    return int.from_bytes(digest, "big", signed=True)


class AdvisoryLock:
    """Database-level mutual exclusion around one upgrade run.

    PostgreSQL has advisory locks, so two processes cannot apply migrations at
    the same time. SQLite has nothing equivalent; there the lock is reported as
    ``none`` rather than pretended, because an in-process lock would prove
    nothing about a second process.

    The lock is held on its own connection for the whole run. Advisory locks are
    session-scoped, so reusing a pooled connection that returns to the pool
    mid-run would release it early.
    """

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self._key = advisory_lock_key()
        self.kind = (
            "postgresql-advisory"
            if connection.dialect.name == "postgresql"
            else "none"
        )
        self.acquired = False

    @property
    def key(self) -> int:
        return self._key

    def acquire(self) -> None:
        if self.kind == "none":
            # Nothing to acquire; say so through ``kind`` instead of faking it.
            self.acquired = True
            return

        acquired = self._connection.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": self._key}
        ).scalar()

        if not acquired:
            raise MigrationLockError(
                "Another process is applying migrations "
                f"(advisory lock {self._key} is held)."
            )

        self.acquired = True

    def release(self) -> None:
        if self.kind == "none" or not self.acquired:
            return

        try:
            self._connection.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": self._key}
            )
        except Exception:  # pragma: no cover - releasing is best effort
            # The connection closing releases a session-level advisory lock
            # anyway; failing here must not mask the migration's own error.
            pass

        self.acquired = False

    def __enter__(self) -> "AdvisoryLock":
        self.acquire()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.release()


@dataclass(frozen=True)
class ChecksumMismatch:
    version: str
    filename: str
    expected: str
    actual: str


@dataclass(frozen=True)
class MigrationOutcome:
    """One migration applied during this run."""

    version: str
    filename: str
    mode: str
    #: ``None`` for a forced row: nothing was executed, so there is no duration
    #: to report. Reporting 0 would claim the migration ran instantly.
    duration_ms: int | None
    statement_count: int
    #: True when the manifest declared objects for this version and they were
    #: all found. False means nothing was declared, which is reported rather
    #: than silently treated as a pass.
    validated: bool = False


@dataclass(frozen=True)
class UpgradeResult:
    applied: tuple[MigrationOutcome, ...]
    already_applied: tuple[str, ...]
    lock_kind: str

    @property
    def applied_versions(self) -> tuple[str, ...]:
        return tuple(outcome.version for outcome in self.applied)

    @property
    def validated_versions(self) -> tuple[str, ...]:
        """Applied migrations whose declared schema was confirmed present."""
        return tuple(
            outcome.version for outcome in self.applied if outcome.validated
        )

    @property
    def unvalidated_versions(self) -> tuple[str, ...]:
        """Applied migrations with no declared expectations to check."""
        return tuple(
            outcome.version for outcome in self.applied if not outcome.validated
        )

    @property
    def changed_anything(self) -> bool:
        return bool(self.applied)


@dataclass(frozen=True)
class MigrationStatus:
    """What the files and the ledger say, compared."""

    pending: tuple[MigrationFile, ...] = ()
    applied: tuple[MigrationFile, ...] = ()
    applying: tuple[LedgerEntry, ...] = ()
    failed: tuple[LedgerEntry, ...] = ()
    mismatched: tuple[ChecksumMismatch, ...] = ()
    orphaned: tuple[LedgerEntry, ...] = ()
    ledger_present: bool = False

    @property
    def is_clean(self) -> bool:
        """True when nothing needs a human before an upgrade can run."""
        return not (self.applying or self.failed or self.mismatched or self.orphaned)

    @property
    def needs_attention(self) -> bool:
        return not self.is_clean

    def render(self) -> str:
        """A plain-text report, for an operator or a CLI wrapper."""
        lines = [
            f"ledger: {LEDGER_TABLE} ({'present' if self.ledger_present else 'absent'})",
            f"pending: {len(self.pending)}",
            f"applied: {len(self.applied)}",
        ]

        for migration in self.pending:
            lines.append(f"  pending  {migration.version}  {migration.name}")
        for entry in self.applying:
            phase = f" phase={entry.phase}" if entry.phase else ""
            lines.append(f"  APPLYING {entry.version}  interrupted{phase}")
        for entry in self.failed:
            lines.append(f"  FAILED   {entry.version}  {entry.error}")
        for mismatch in self.mismatched:
            lines.append(
                f"  CHANGED  {mismatch.filename}  ledger={mismatch.expected[:12]} "
                f"file={mismatch.actual[:12]}"
            )
        for entry in self.orphaned:
            lines.append(f"  ORPHANED {entry.version}  applied but no file found")

        return "\n".join(lines)


#: Phase marker written **before** a statement runs. The statement's outcome is
#: unknown if the attempt ends while this marker is current.
PHASE_STATEMENT_PREFIX = "statement "

#: Phase marker written **after** a statement committed. Everything up to and
#: including this number is durable, which is what makes recovery decidable.
PHASE_COMPLETED_PREFIX = "completed "


def parse_phase_index(phase: str | None, prefix: str) -> int | None:
    """Read the statement number out of a phase marker, or ``None``."""
    if not isinstance(phase, str) or not phase.startswith(prefix):
        return None

    try:
        value = int(phase[len(prefix) :].strip())
    except ValueError:
        return None

    return value if value >= 1 else None


@dataclass(frozen=True)
class RepairPlan:
    """What recovery of one unfinished migration would involve.

    ``resumable_from`` is set only when the ledger makes the answer knowable.
    When a statement was in flight, ``in_flight_statement`` is set and
    ``resumable_from`` is ``None``: the caller must inspect and choose.
    """

    version: str
    filename: str
    state: str
    mode: str
    phase: str | None
    statement_count: int
    resumable_from: int | None
    in_flight_statement: int | None
    guidance: tuple[str, ...] = ()

    @property
    def is_decidable(self) -> bool:
        return self.resumable_from is not None

    def render(self) -> str:
        lines = [
            f"repair {self.version} ({self.state})",
            f"  file: {self.filename}",
            f"  statements: {self.statement_count}",
            f"  phase: {self.phase or '-'}",
        ]

        if self.resumable_from is not None:
            lines.append(f"  resume from: {self.resumable_from}")
        else:
            lines.append("  resume from: cannot be determined automatically")

        lines.extend(f"  note: {line}" for line in self.guidance)

        return "\n".join(lines)


@dataclass
class MigrationRunner:
    """Discover, compare and apply migrations for one database."""

    engine: Engine
    directory: Path = DEFAULT_MIGRATIONS_DIR
    time_source: Callable[[], float] = field(default=time.perf_counter)
    #: Where the expectations manifest lives. ``None`` means
    #: ``<directory>/expectations.json``.
    manifest_path: Path | None = None
    #: When True, a migration with no declared expectations is refused instead
    #: of applied unvalidated. Off by default so a chain remains applicable by
    #: someone who has not written a manifest yet; the outcome reports which
    #: migrations were unvalidated either way.
    require_expectations: bool = False

    def __post_init__(self) -> None:
        self._manifest_cache: dict[str, ExpectationSet] | None = None

    # -- reads ----------------------------------------------------------

    def status(self) -> MigrationStatus:
        """Compare migrations on disk with the ledger. Never writes.

        Safe against a database whose ledger does not exist yet (a first
        deployment): everything is simply pending.
        """
        migrations = discover(self.directory)
        entries, present = self._ledger_rows()

        pending: list[MigrationFile] = []
        applied: list[MigrationFile] = []
        mismatched: list[ChecksumMismatch] = []
        known_versions: set[str] = set()

        for migration in migrations:
            known_versions.add(migration.version)
            entry = entries.get(migration.version)

            if entry is None or entry.state == FAILED:
                pending.append(migration)
                continue

            if entry.state == APPLIED:
                if entry.checksum != migration.checksum:
                    mismatched.append(
                        ChecksumMismatch(
                            version=migration.version,
                            filename=migration.filename,
                            expected=entry.checksum,
                            actual=migration.checksum,
                        )
                    )
                    continue

                applied.append(migration)

        return MigrationStatus(
            pending=tuple(pending),
            applied=tuple(applied),
            applying=tuple(
                entry for entry in entries.values() if entry.state == APPLYING
            ),
            failed=tuple(
                entry for entry in entries.values() if entry.state == FAILED
            ),
            mismatched=tuple(mismatched),
            orphaned=tuple(
                entry
                for version, entry in entries.items()
                if version not in known_versions
            ),
            ledger_present=present,
        )

    # -- writes ---------------------------------------------------------

    def upgrade(self) -> UpgradeResult:
        """Apply every pending migration, in order, under the advisory lock."""
        with self._lock() as lock_kind:
            self._ensure_ledger()
            status = self.status()
            self._refuse_unsafe_upgrade(status)
            self._refuse_schema_mismatch()

            outcomes: list[MigrationOutcome] = []
            already = tuple(migration.version for migration in status.applied)

            for migration in status.pending:
                outcomes.append(self._apply(migration))

            return UpgradeResult(
                applied=tuple(outcomes),
                already_applied=already,
                lock_kind=lock_kind,
            )

    # -- recovery -------------------------------------------------------

    def plan_repair(self, version: str) -> "RepairPlan":
        """Describe how an unfinished migration could be recovered. Read-only.

        Refuses for a migration that is applied or has no ledger row, because
        neither has anything to repair.
        """
        migration = self._migration_by_version(version)
        entry = self._ledger_entry(version)

        if entry is None:
            raise MigrationStateError(
                f"Version {version!r} has no ledger row; there is nothing to "
                "repair.",
                versions=(version,),
            )

        if entry.state == APPLIED:
            raise MigrationStateError(
                f"Version {version!r} is already applied; there is nothing to "
                "repair.",
                versions=(version,),
            )

        statements = self._statements(migration)
        resume_from, in_flight, guidance = self._recovery_point(
            entry, len(statements), migration
        )

        return RepairPlan(
            version=migration.version,
            filename=migration.filename,
            state=entry.state,
            mode=entry.execution_mode,
            phase=entry.phase,
            statement_count=len(statements),
            resumable_from=resume_from,
            in_flight_statement=in_flight,
            guidance=guidance,
        )

    def resume(
        self,
        version: str,
        *,
        from_statement: int | None = None,
    ) -> MigrationOutcome:
        """Continue an interrupted non-transactional migration.

        Refuses to guess. When the ledger says ``completed N`` the next
        statement is known and ``from_statement`` may be omitted. When it says
        ``statement N`` the outcome of N is unknowable, and the caller must name
        the statement to start from after inspecting the database.

        Only non-transactional migrations are resumable: a transactional one
        rolls back entirely, so an unfinished row for it means something edited
        the ledger by hand and needs a human, not a resume.
        """
        migration = self._migration_by_version(version)
        self._ensure_ledger()
        expectations = self._expectations_for(migration)

        with self._lock():
            entry = self._ledger_entry(version)

            if entry is None:
                raise MigrationStateError(
                    f"Version {version!r} has no ledger row; run upgrade() to "
                    "apply it instead.",
                    versions=(version,),
                )

            if entry.state == APPLIED:
                raise MigrationStateError(
                    f"Version {version!r} is already applied.",
                    versions=(version,),
                )

            self._require_unchanged_file(entry, migration)

            if migration.is_transactional:
                raise MigrationStateError(
                    f"Version {version!r} is transactional: a transactional "
                    "migration rolls back entirely, so an unfinished row means "
                    "the ledger was edited. Inspect the database and use "
                    "force_applied() if that is what you intend.",
                    versions=(version,),
                )

            statements = self._statements(migration)
            start = from_statement

            if start is None:
                start, in_flight, _ = self._recovery_point(
                    entry, len(statements), migration
                )

                if start is None:
                    raise MigrationStateError(
                        "Refusing to guess where to resume: statement "
                        f"{in_flight} was in flight and its effect is unknown. "
                        "Inspect it, then pass from_statement explicitly "
                        f"(from_statement={in_flight} if it did not take effect, "
                        f"from_statement={in_flight + 1} if it did).",
                        versions=(version,),
                    )

            if not 1 <= start <= len(statements) + 1:
                raise MigrationStateError(
                    f"from_statement must be between 1 and "
                    f"{len(statements) + 1} for {migration.filename!r}, got "
                    f"{start}.",
                    versions=(version,),
                )

            started = self.time_source()

            if start > len(statements):
                # Every statement already ran; only the bookkeeping is missing.
                # "All statements ran" is still not the same as "the schema is
                # right", so the declaration is checked before success is
                # recorded.
                with self.engine.begin() as connection:
                    validated = self._validate_schema(
                        connection, migration, expectations
                    )
                    recorded = MigrationLedger(connection).record_applied(
                        migration, duration_ms=self._elapsed_ms(started)
                    )

                if not recorded:
                    raise MigrationStateError(
                        f"Version {version!r} could not be marked applied.",
                        versions=(version,),
                    )

                return MigrationOutcome(
                    version=migration.version,
                    filename=migration.filename,
                    mode=migration.mode,
                    duration_ms=self._elapsed_ms(started),
                    statement_count=len(statements),
                    validated=validated,
                )

            return self._apply_without_transaction(
                migration,
                statements,
                started,
                start_index=start,
                expectations=expectations,
            )

    def force_applied(
        self,
        version: str,
        *,
        reason: str,
        confirm: str,
    ) -> MigrationOutcome:
        """Record a migration as applied because a human verified the schema.

        The last resort for a schema/ledger disagreement that no automatic
        action can resolve. It executes **nothing**: it writes the ledger row
        and stores the reason, so the decision is auditable afterwards.

        Two guards, both deliberate: a non-empty ``reason``, and ``confirm``
        equal to the version (a typed acknowledgement, not a boolean flag that
        can be passed by accident).
        """
        if not isinstance(reason, str) or not reason.strip():
            raise MigrationStateError(
                "A non-empty reason is required: a forced migration must say "
                "why it was safe to record it without running it."
            )

        if confirm != version:
            raise MigrationStateError(
                f"Confirmation mismatch: pass confirm={version!r} to force "
                f"version {version!r} to applied."
            )

        migration = self._migration_by_version(version)
        self._ensure_ledger()

        with self._lock():
            entry = self._ledger_entry(version)

            if entry is None:
                raise MigrationStateError(
                    f"Version {version!r} has no ledger row; there is no "
                    "attempt to reconcile.",
                    versions=(version,),
                )

            if entry.state == APPLIED:
                raise MigrationStateError(
                    f"Version {version!r} is already applied.",
                    versions=(version,),
                )

            self._require_unchanged_file(entry, migration)

            with self.engine.begin() as connection:
                recorded = MigrationLedger(connection).record_forced_applied(
                    version, reason=reason.strip()
                )

            if not recorded:
                raise MigrationStateError(
                    f"Version {version!r} could not be marked applied.",
                    versions=(version,),
                )

            statements = self._statements(migration)

            return MigrationOutcome(
                version=migration.version,
                filename=migration.filename,
                mode=migration.mode,
                duration_ms=None,
                statement_count=len(statements),
            )

    # -- guards ---------------------------------------------------------

    def _refuse_unsafe_upgrade(self, status: MigrationStatus) -> None:
        if status.mismatched:
            raise MigrationChecksumError(status.mismatched[0])

        problems: list[str] = []

        if status.orphaned:
            problems.append(
                "the ledger records versions whose files are missing: "
                + ", ".join(entry.version for entry in status.orphaned)
            )

        if status.applying:
            problems.append(
                "a previous attempt did not finish: "
                + ", ".join(
                    f"{entry.version}"
                    + (f" ({entry.phase})" if entry.phase else "")
                    for entry in status.applying
                )
            )

        if status.failed:
            problems.append(
                "a previous attempt failed: "
                + ", ".join(
                    f"{entry.version} ({entry.error})" for entry in status.failed
                )
            )

        if problems:
            raise MigrationStateError(
                "Refusing to upgrade: "
                + "; ".join(problems)
                + ". Resolve the ledger before re-running; re-executing is not "
                "equivalent to having succeeded.",
                versions=tuple(
                    [entry.version for entry in status.orphaned]
                    + [entry.version for entry in status.applying]
                    + [entry.version for entry in status.failed]
                ),
            )

    # -- execution ------------------------------------------------------

    def _apply(self, migration: MigrationFile) -> MigrationOutcome:
        script = migration.path.read_text(encoding="utf-8")
        statements = split_statements(script)

        if not statements:
            # A file with no statements would be recorded as applied while
            # doing nothing, which is indistinguishable from a migration that
            # silently lost its body.
            raise MigrationExecutionError(
                version=migration.version,
                filename=migration.filename,
                statement_index=0,
                statement_count=0,
                cause=ValueError("migration contains no executable statements"),
            )

        started = self.time_source()

        # Resolved before anything executes: a manifest that describes a
        # different file must stop the run before the database is touched.
        expectations = self._expectations_for(migration)

        if migration.mode == NON_TRANSACTIONAL:
            return self._apply_without_transaction(
                migration, statements, started, expectations=expectations
            )

        return self._apply_in_transaction(
            migration, statements, started, expectations=expectations
        )

    def _apply_in_transaction(
        self,
        migration: MigrationFile,
        statements: tuple[str, ...],
        started: float,
        *,
        expectations: ExpectationSet | None = None,
    ) -> MigrationOutcome:
        """Statements, schema validation and ledger row commit or roll back."""
        try:
            with self.engine.begin() as connection:
                for index, statement in enumerate(statements, start=1):
                    try:
                        _execute_migration_statement(connection, statement)
                    except Exception as cause:
                        raise MigrationExecutionError(
                            version=migration.version,
                            filename=migration.filename,
                            statement_index=index,
                            statement_count=len(statements),
                            cause=cause,
                        ) from cause

                # Validated inside the same transaction: a mismatch rolls the
                # DDL back on PostgreSQL, and in no case leaves an applied row.
                validated = self._validate_schema(
                    connection, migration, expectations
                )

                recorded = MigrationLedger(connection).record_applied(
                    migration,
                    duration_ms=self._elapsed_ms(started),
                )

                if not recorded:
                    # Someone applied this version between ``status()`` and now.
                    # Rolling back is the only safe response.
                    raise MigrationStateError(
                        f"Migration {migration.filename!r} was applied "
                        "concurrently; refusing to record it twice.",
                        versions=(migration.version,),
                    )
        except MigrationExecutionError:
            raise
        except MigrationValidationError:
            # Not a statement failure: the SQL was fine and the schema is
            # wrong. Wrapping it would hide which of the two happened.
            raise
        except MigrationStateError:
            raise
        except Exception as cause:
            raise MigrationExecutionError(
                version=migration.version,
                filename=migration.filename,
                statement_index=0,
                statement_count=len(statements),
                cause=cause,
            ) from cause

        return MigrationOutcome(
            version=migration.version,
            filename=migration.filename,
            mode=migration.mode,
            duration_ms=self._elapsed_ms(started),
            statement_count=len(statements),
            validated=validated,
        )

    def _apply_without_transaction(
        self,
        migration: MigrationFile,
        statements: tuple[str, ...],
        started: float,
        *,
        start_index: int = 1,
        expectations: ExpectationSet | None = None,
    ) -> MigrationOutcome:
        """Run each statement in autocommit, recording progress as it goes.

        Statement-level durability is the reason this mode exists, so the
        position is recorded before each statement: an interruption then says
        exactly where it stopped instead of leaving a migration that either
        looks untouched or looks complete.
        """
        with self.engine.begin() as connection:
            MigrationLedger(connection).record_started(migration)

        # PostgreSQL needs an autocommit connection so statements such as
        # ``CREATE INDEX CONCURRENTLY`` are allowed to run outside a
        # transaction block. Elsewhere one transaction *per statement* gives
        # the same statement-level durability without fighting the driver's
        # isolation settings.
        autocommit = (
            self.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
            if self.engine.dialect.name == "postgresql"
            else None
        )

        try:
            for index in range(start_index, len(statements) + 1):
                statement = statements[index - 1]

                # Two markers, on purpose. ``statement N`` is written before the
                # statement runs, so an interruption during it is detectable;
                # ``completed N`` is written after it commits, so a later
                # recovery knows exactly where it stands instead of inferring
                # progress from which objects happen to exist.
                with self.engine.begin() as phase_connection:
                    MigrationLedger(phase_connection).set_phase(
                        migration.version, f"{PHASE_STATEMENT_PREFIX}{index}"
                    )

                try:
                    if autocommit is not None:
                        _execute_migration_statement(autocommit, statement)
                    else:
                        with self.engine.begin() as statement_connection:
                            _execute_migration_statement(statement_connection, statement)
                except Exception as cause:
                    raise MigrationExecutionError(
                        version=migration.version,
                        filename=migration.filename,
                        statement_index=index,
                        statement_count=len(statements),
                        cause=cause,
                    ) from cause

                with self.engine.begin() as done_connection:
                    MigrationLedger(done_connection).set_phase(
                        migration.version, f"{PHASE_COMPLETED_PREFIX}{index}"
                    )
        except MigrationExecutionError as failure:
            self._record_failure(migration, str(failure))
            raise
        except Exception as cause:
            wrapped = MigrationExecutionError(
                version=migration.version,
                filename=migration.filename,
                statement_index=0,
                statement_count=len(statements),
                cause=cause,
            )
            self._record_failure(migration, str(wrapped))
            raise wrapped from cause
        finally:
            if autocommit is not None:
                autocommit.close()

        try:
            with self.engine.begin() as connection:
                validated = self._validate_schema(
                    connection, migration, expectations
                )
                recorded = MigrationLedger(connection).record_applied(
                    migration, duration_ms=self._elapsed_ms(started)
                )
        except MigrationValidationError as failure:
            # The statements already ran and are durable, so the disagreement
            # has to stay visible instead of looking like a clean no-op.
            self._record_failure(migration, str(failure))
            raise

        if not recorded:
            raise MigrationStateError(
                f"Migration {migration.filename!r} could not be marked applied; "
                "its ledger row is in an unexpected state.",
                versions=(migration.version,),
            )

        return MigrationOutcome(
            version=migration.version,
            filename=migration.filename,
            mode=migration.mode,
            duration_ms=self._elapsed_ms(started),
            statement_count=len(statements),
            validated=validated,
        )

    def _record_failure(self, migration: MigrationFile, error: str) -> None:
        """Leave a visible ``failed`` row; never mask the original error."""
        try:
            with self.engine.begin() as connection:
                MigrationLedger(connection).record_failed(
                    migration.version, error=error
                )
        except Exception:  # pragma: no cover - bookkeeping must not raise
            pass

    # -- internals ------------------------------------------------------

    # -- schema validation ----------------------------------------------

    def verify(self) -> tuple[ExpectationMismatch, ...]:
        """Check already-applied migrations against the live schema. Read-only.

        This is the detection half of the schema/ledger disagreement rule: a
        ledger row that says "applied" while the objects it declared are gone
        (dropped by hand, restored from an old backup, half-migrated) is
        reported here instead of being assumed fine.
        """
        manifest = self._manifest()

        if not manifest:
            return ()

        entries, present = self._ledger_rows()

        if not present:
            return ()

        applied = frozenset(
            version for version, entry in entries.items() if entry.state == APPLIED
        )
        mismatches: list[ExpectationMismatch] = []

        with self.engine.connect() as connection:
            for migration in discover(self.directory):
                if migration.version not in applied:
                    continue

                declared = manifest.get(migration.version)

                if declared is None:
                    continue

                self._require_manifest_matches(migration, declared)
                retired_later = [
                    item
                    for version, entry in manifest.items()
                    if version > migration.version and version in applied
                    for item in entry.retires
                ]
                mismatches.extend(
                    check_expectations(connection, declared.without(retired_later))
                )

        return tuple(mismatches)

    def _manifest(self) -> dict[str, ExpectationSet]:
        if self._manifest_cache is None:
            path = self.manifest_path or (
                Path(self.directory) / "expectations.json"
            )
            self._manifest_cache = load_manifest(path)

        return self._manifest_cache

    def _expectations_for(
        self, migration: MigrationFile
    ) -> ExpectationSet | None:
        declared = self._manifest().get(migration.version)

        if declared is None:
            if self.require_expectations:
                raise MigrationManifestError(
                    f"No expectations declared for {migration.version} "
                    f"({migration.filename}) and require_expectations is set."
                )

            return None

        self._require_manifest_matches(migration, declared)

        return declared

    @staticmethod
    def _require_manifest_matches(
        migration: MigrationFile, declared: ExpectationSet
    ) -> None:
        """A manifest written for different content describes the wrong file."""
        if declared.checksum != migration.checksum:
            raise MigrationManifestError(
                f"The manifest entry for {migration.version} describes checksum "
                f"{declared.checksum}, but {migration.filename} is "
                f"{migration.checksum}. Regenerate the manifest."
            )

    def _validate_schema(
        self,
        connection: Connection,
        migration: MigrationFile,
        expectations: ExpectationSet | None,
    ) -> bool:
        """Return True when declared objects were confirmed present.

        ``False`` means nothing was declared, which is reported rather than
        treated as a pass.
        """
        if expectations is None:
            return False

        mismatches = check_expectations(connection, expectations)

        if mismatches:
            raise MigrationValidationError(
                version=migration.version,
                filename=migration.filename,
                mismatches=mismatches,
            )

        return True

    def _refuse_schema_mismatch(self) -> None:
        mismatches = self.verify()

        if not mismatches:
            return

        raise MigrationValidationError(
            version=mismatches[0].version,
            filename="",
            mismatches=mismatches,
        )

    @contextmanager
    def _lock(self) -> Iterator[str]:
        """Hold the database-level lock for the duration of the block."""
        with self.engine.connect() as lock_connection:
            lock = AdvisoryLock(lock_connection)

            with lock:
                yield lock.kind

    def _migration_by_version(self, version: str) -> MigrationFile:
        for migration in discover(self.directory):
            if migration.version == version:
                return migration

        raise MigrationStateError(
            f"No migration file for version {version!r}.", versions=(version,)
        )

    def _statements(self, migration: MigrationFile) -> tuple[str, ...]:
        statements = split_statements(
            migration.path.read_text(encoding="utf-8")
        )

        if not statements:
            raise MigrationExecutionError(
                version=migration.version,
                filename=migration.filename,
                statement_index=0,
                statement_count=0,
                cause=ValueError("migration contains no executable statements"),
            )

        return statements

    @staticmethod
    def _require_unchanged_file(entry: LedgerEntry, migration: MigrationFile) -> None:
        """A changed file invalidates any recovery decision made from it."""
        if entry.checksum != migration.checksum:
            raise MigrationChecksumError(
                ChecksumMismatch(
                    version=migration.version,
                    filename=migration.filename,
                    expected=entry.checksum,
                    actual=migration.checksum,
                )
            )

    @staticmethod
    def _recovery_point(
        entry: LedgerEntry,
        statement_count: int,
        migration: MigrationFile,
    ) -> tuple[int | None, int | None, tuple[str, ...]]:
        """Where to resume from, or why it cannot be determined.

        Returns ``(resume_from, in_flight_statement, guidance)``. ``resume_from``
        is ``statement_count + 1`` when every statement already ran and only the
        ledger update is missing.
        """
        if migration.is_transactional:
            return (
                None,
                None,
                (
                    "A transactional migration should never leave an unfinished "
                    "ledger row. Inspect this row by hand before deciding: the "
                    "database may have been changed outside the runner.",
                ),
            )

        phase = entry.phase

        if phase is None:
            return (
                1,
                None,
                (
                    "No statement had started, so the migration can be re-run "
                    "from the beginning.",
                ),
            )

        if phase.startswith(PHASE_COMPLETED_PREFIX):
            done = parse_phase_index(phase, PHASE_COMPLETED_PREFIX)

            if done is None:
                return (
                    None,
                    None,
                    (
                        f"Phase marker {phase!r} could not be read; inspect the "
                        "ledger and choose from_statement explicitly.",
                    ),
                )

            if done >= statement_count:
                return (
                    statement_count + 1,
                    None,
                    (
                        f"All {statement_count} statement(s) completed. Only the "
                        "ledger update is missing, so resuming runs nothing.",
                    ),
                )

            return (
                done + 1,
                None,
                (
                    f"Statements 1..{done} completed; resume continues at "
                    f"{done + 1} of {statement_count}.",
                ),
            )

        if phase.startswith(PHASE_STATEMENT_PREFIX):
            in_flight = parse_phase_index(phase, PHASE_STATEMENT_PREFIX)

            return (
                None,
                in_flight,
                (
                    f"Statement {in_flight} was in flight when the attempt "
                    "ended, so its effect is unknown. Check whether it took "
                    "effect, then resume from that statement or the next one.",
                ),
            )

        return (
            None,
            None,
            (
                f"Phase marker {phase!r} is not recognised; inspect the ledger "
                "and choose from_statement explicitly.",
            ),
        )

    def _ledger_entry(self, version: str) -> LedgerEntry | None:
        entries, _ = self._ledger_rows()

        return entries.get(version)

    def _ensure_ledger(self) -> None:
        with self.engine.begin() as connection:
            MigrationLedger(connection).ensure_table()

    def _ledger_rows(self) -> tuple[dict[str, LedgerEntry], bool]:
        with self.engine.connect() as connection:
            if not inspect(connection).has_table(LEDGER_TABLE):
                return {}, False

            return MigrationLedger(connection).load(), True

    def _elapsed_ms(self, started: float) -> int:
        return max(0, int((self.time_source() - started) * 1000))


__all__ = [
    "AdvisoryLock",
    "ChecksumMismatch",
    "DEFAULT_MIGRATIONS_DIR",
    "LOCK_NAMESPACE",
    "MigrationChecksumError",
    "MigrationError",
    "MigrationExecutionError",
    "MigrationLockError",
    "MigrationOutcome",
    "MigrationRunner",
    "MigrationStateError",
    "MigrationStatus",
    "MigrationValidationError",
    "PHASE_COMPLETED_PREFIX",
    "PHASE_STATEMENT_PREFIX",
    "RepairPlan",
    "UpgradeResult",
    "advisory_lock_key",
    "parse_phase_index",
]
