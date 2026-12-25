"""Declared schema expectations, checked before a migration counts as applied.

Why a manifest and not just a ledger
------------------------------------
A ledger row says "this migration ran". It does not say the schema ended up
right: a statement can succeed while doing something other than what the file
intended, and a non-transactional migration can be interrupted half-way. The
manifest states, per migration, which objects must exist afterwards, so
"applied" can be checked against the database instead of trusted.

Why it lives outside the migration files
----------------------------------------
Editing a migration after it was applied is exactly what the runner's checksum
exists to detect. So expectations are declared in a separate file keyed by
version **and checksum**: if a migration's content changes, its manifest entry
no longer describes it and the runner refuses rather than validating against a
stale description.

Why the entries are generated, not hand-written
-----------------------------------------------
They were produced by applying each migration to an empty PostgreSQL database
and diffing the catalog between migrations. Hand-writing several hundred object
names would be a transcription exercise, and a single typo would produce a
manifest that fails for the wrong reason. Adding a migration means regenerating
the manifest the same way: apply it, snapshot, append.

What this cannot prove
----------------------
Existence is not correctness. A column with the wrong type, a constraint with
the wrong predicate, or data that should have been migrated all pass. This
catches missing and half-applied structure; it does not replace a migration
review.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import inspect
from sqlalchemy.engine import Connection

#: The object kinds a manifest may declare.
TABLE = "table"
COLUMN = "column"
INDEX = "index"
CONSTRAINT = "constraint"

KINDS: frozenset[str] = frozenset({TABLE, COLUMN, INDEX, CONSTRAINT})

#: Kinds that must say which table they belong to.
_KINDS_REQUIRING_TABLE: frozenset[str] = frozenset({COLUMN, CONSTRAINT})

_VERSION_PATTERN = re.compile(r"^\d{4}$")


class MigrationManifestError(ValueError):
    """The manifest is absent where required, unreadable, or does not match."""


@dataclass(frozen=True)
class SchemaExpectation:
    """One object that must exist after a migration."""

    kind: str
    name: str
    table: str | None = None

    def describe(self) -> str:
        if self.table:
            return f"{self.kind} {self.table}.{self.name}"

        return f"{self.kind} {self.name}"


@dataclass(frozen=True)
class ExpectationSet:
    """Everything one migration promises about the schema."""

    version: str
    checksum: str
    objects: tuple[SchemaExpectation, ...] = ()
    retires: tuple[SchemaExpectation, ...] = ()

    def of_kind(self, kind: str) -> tuple[SchemaExpectation, ...]:
        return tuple(item for item in self.objects if item.kind == kind)

    def without(self, retired: Iterable[SchemaExpectation]) -> "ExpectationSet":
        removed = frozenset(retired)

        return ExpectationSet(
            version=self.version,
            checksum=self.checksum,
            objects=tuple(item for item in self.objects if item not in removed),
            retires=self.retires,
        )


@dataclass(frozen=True)
class ExpectationMismatch:
    """A declared object that is not in the database."""

    version: str
    expectation: SchemaExpectation
    retired: bool = False

    def __str__(self) -> str:
        if self.retired:
            return (
                f"{self.expectation.describe()} still present "
                f"(retired by {self.version})"
            )

        return f"{self.expectation.describe()} (declared by {self.version})"


def parse_manifest(payload: Any, *, source: str = "<manifest>") -> dict[str, ExpectationSet]:
    """Validate and convert the manifest's JSON payload.

    Strict on purpose: an unrecognised kind or a missing table name would
    silently check nothing, which is worse than refusing to start.
    """
    if not isinstance(payload, dict):
        raise MigrationManifestError(f"{source} must contain a JSON object.")

    manifest: dict[str, ExpectationSet] = {}

    for version, entry in payload.items():
        if not isinstance(version, str) or not _VERSION_PATTERN.match(version):
            raise MigrationManifestError(
                f"{source}: key {version!r} is not a four-digit migration version."
            )

        if not isinstance(entry, dict):
            raise MigrationManifestError(
                f"{source}: entry for {version} must be an object."
            )

        checksum = entry.get("checksum")

        if not isinstance(checksum, str) or not checksum.strip():
            raise MigrationManifestError(
                f"{source}: entry for {version} must declare a checksum."
            )

        raw_objects = entry.get("objects", [])

        if not isinstance(raw_objects, list):
            raise MigrationManifestError(
                f"{source}: 'objects' for {version} must be a list."
            )

        raw_retires = entry.get("retires", [])

        if not isinstance(raw_retires, list):
            raise MigrationManifestError(
                f"{source}: 'retires' for {version} must be a list."
            )

        unknown_keys = set(entry) - {"checksum", "objects", "retires"}

        if unknown_keys:
            raise MigrationManifestError(
                f"{source}: entry for {version} has unknown keys "
                f"{sorted(unknown_keys)}."
            )

        manifest[version] = ExpectationSet(
            version=version,
            checksum=checksum.strip(),
            objects=tuple(
                _parse_object(item, version=version, source=source)
                for item in raw_objects
            ),
            retires=tuple(
                _parse_object(item, version=version, source=source)
                for item in raw_retires
            ),
        )

    return manifest


def _parse_object(
    item: Any, *, version: str, source: str
) -> SchemaExpectation:
    if not isinstance(item, dict):
        raise MigrationManifestError(
            f"{source}: every object for {version} must be an object."
        )

    kind = item.get("kind")
    name = item.get("name")
    table = item.get("table")

    if kind not in KINDS:
        raise MigrationManifestError(
            f"{source}: unknown object kind {kind!r} for {version}; "
            f"expected one of {sorted(KINDS)}."
        )

    if not isinstance(name, str) or not name.strip():
        raise MigrationManifestError(
            f"{source}: object for {version} has no name."
        )

    if kind in _KINDS_REQUIRING_TABLE:
        if not isinstance(table, str) or not table.strip():
            raise MigrationManifestError(
                f"{source}: {kind} {name!r} for {version} must name its table."
            )

    return SchemaExpectation(
        kind=kind,
        name=name.strip(),
        table=table.strip() if isinstance(table, str) and table.strip() else None,
    )


def load_manifest(path: Path) -> dict[str, ExpectationSet]:
    """Read the manifest, or return nothing when the file does not exist.

    A missing manifest is not an error by itself: the chain has to remain
    applicable by someone who has not written one yet. Whether that is
    acceptable is the runner's decision (``require_expectations``), not this
    loader's.
    """
    path = Path(path)

    if not path.is_file():
        return {}

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MigrationManifestError(f"{path} is not valid JSON: {exc}") from exc

    return parse_manifest(payload, source=str(path))


def check_expectations(
    connection: Connection,
    expectations: ExpectationSet,
) -> tuple[ExpectationMismatch, ...]:
    """Return every declared object that is missing and every retired one still present."""
    if not expectations.objects and not expectations.retires:
        return ()

    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    columns: dict[str, set[str]] = {}
    index_names: set[str] | None = None
    constraint_names: dict[str, set[str]] = {}

    def columns_of(table: str) -> set[str]:
        if table not in columns:
            columns[table] = {
                str(column["name"])
                for column in inspector.get_columns(table)
            }

        return columns[table]

    def indexes() -> set[str]:
        nonlocal index_names

        if index_names is None:
            index_names = set()

            for table in tables:
                for index in inspector.get_indexes(table):
                    name = index.get("name")

                    if name:
                        index_names.add(str(name))

        return index_names

    def constraints_of(table: str) -> set[str]:
        if table not in constraint_names:
            found: set[str] = set()

            for group in (
                inspector.get_unique_constraints,
                inspector.get_check_constraints,
                inspector.get_foreign_keys,
            ):
                for item in group(table):
                    name = item.get("name")

                    if name:
                        found.add(str(name))

            primary_key = inspector.get_pk_constraint(table).get("name")

            if primary_key:
                found.add(str(primary_key))

            constraint_names[table] = found

        return constraint_names[table]

    mismatches: list[ExpectationMismatch] = []

    for expectation in expectations.objects:
        present = _is_present(
            expectation,
            tables=tables,
            columns_of=columns_of,
            indexes=indexes,
            constraints_of=constraints_of,
        )

        if not present:
            mismatches.append(
                ExpectationMismatch(
                    version=expectations.version, expectation=expectation
                )
            )

    for expectation in expectations.retires:
        present = _is_present(
            expectation,
            tables=tables,
            columns_of=columns_of,
            indexes=indexes,
            constraints_of=constraints_of,
        )

        if present:
            mismatches.append(
                ExpectationMismatch(
                    version=expectations.version,
                    expectation=expectation,
                    retired=True,
                )
            )

    return tuple(mismatches)


def _is_present(
    expectation: SchemaExpectation,
    *,
    tables: set[str],
    columns_of: Any,
    indexes: Any,
    constraints_of: Any,
) -> bool:
    if expectation.kind == TABLE:
        return expectation.name in tables

    if expectation.kind == COLUMN:
        table = expectation.table or ""
        return table in tables and expectation.name in columns_of(table)

    if expectation.kind == INDEX:
        return expectation.name in indexes()

    if expectation.kind == CONSTRAINT:
        table = expectation.table or ""
        return table in tables and expectation.name in constraints_of(table)

    return False  # pragma: no cover - kinds are validated at parse time


def describe_mismatches(mismatches: Iterable[ExpectationMismatch]) -> str:
    """A one-line-per-object description, for an operator or an exception."""
    return "; ".join(str(mismatch) for mismatch in mismatches)


__all__ = [
    "COLUMN",
    "CONSTRAINT",
    "ExpectationMismatch",
    "ExpectationSet",
    "INDEX",
    "KINDS",
    "MigrationManifestError",
    "SchemaExpectation",
    "TABLE",
    "check_expectations",
    "describe_mismatches",
    "load_manifest",
    "parse_manifest",
]
