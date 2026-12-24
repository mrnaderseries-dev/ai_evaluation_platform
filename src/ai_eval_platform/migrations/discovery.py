"""Deterministic discovery and validation of SQL migration files.

This module is deliberately pure: it reads files and computes hashes, and it
knows nothing about a database, a connection or a ledger. The runner composes
it, which is what makes ordering, duplicate detection and checksum rules
testable without PostgreSQL.

Why a checksum at all
---------------------
A migration that has already been applied is part of the schema's history.
Editing it after the fact produces a database that no longer matches the file,
with nothing in the system able to notice. The checksum is recorded when a
migration is applied, so a later edit is a detectable mismatch instead of an
invisible divergence.

Checksums are computed over **normalised** text (``\\r\\n`` and bare ``\\r``
become ``\\n``) on purpose. Hashing raw bytes would make the ledger depend on
each checkout's line-ending configuration: the same file would hash differently
after a ``git config core.autocrlf`` change, and every applied migration would
report as tampered. Normalising keeps the digest a property of the migration's
content rather than of the machine that read it.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

#: A migration whose statements and ledger write share one transaction.
TRANSACTIONAL = "transactional"

#: A migration that cannot run inside a transaction block (for example
#: ``CREATE INDEX CONCURRENTLY``). The runner records partial progress for
#: these instead of relying on rollback.
NON_TRANSACTIONAL = "non_transactional"

#: ``NNNN_snake_case_name.sql``. The zero-padded width is what makes lexical
#: order equal numeric order, so the rule is enforced rather than assumed.
_FILENAME_PATTERN = re.compile(
    r"^(?P<version>\d{4})_(?P<name>[a-z0-9]+(?:_[a-z0-9]+)*)\.sql$"
)

#: The only way to declare a non-transactional migration. A directive is used
#: instead of guessing from the SQL text because guessing is exactly how a
#: migration ends up half-applied and unnoticed.
_MODE_PATTERN = re.compile(
    r"^--\s*migrate:mode\s*=\s*(?P<value>[A-Za-z_-]+)\s*$",
    re.MULTILINE | re.IGNORECASE,
)

_MODE_VALUES: dict[str, str] = {
    "transactional": TRANSACTIONAL,
    "no-transaction": NON_TRANSACTIONAL,
    "no_transaction": NON_TRANSACTIONAL,
}


class MigrationDiscoveryError(ValueError):
    """Raised when migration files cannot be trusted enough to execute."""


@dataclass(frozen=True)
class MigrationFile:
    """One migration on disk, validated and hashed."""

    version: str
    name: str
    filename: str
    path: Path
    checksum: str
    mode: str

    @property
    def is_transactional(self) -> bool:
        return self.mode == TRANSACTIONAL

    def __str__(self) -> str:  # pragma: no cover - convenience only
        return self.filename


def normalise_newlines(text: str) -> str:
    """Convert every line ending to ``\\n`` so digests are platform-stable."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def checksum_for_text(text: str) -> str:
    """SHA-256 of ``text`` after newline normalisation, as lowercase hex."""
    normalised = normalise_newlines(text)
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def checksum_for_file(path: Path) -> str:
    """SHA-256 of a migration file's normalised content."""
    return checksum_for_text(path.read_text(encoding="utf-8"))


def parse_filename(filename: str) -> tuple[str, str]:
    """Return ``(version, name)`` for ``NNNN_name.sql``.

    Raises :class:`MigrationDiscoveryError` for anything else, rather than
    skipping it: a file that looks like a migration but is named wrongly must
    not be silently excluded from the chain.
    """
    match = _FILENAME_PATTERN.match(filename)

    if match is None:
        raise MigrationDiscoveryError(
            f"Migration file {filename!r} does not match NNNN_snake_case.sql."
        )

    return match.group("version"), match.group("name")


def parse_mode(text: str, filename: str) -> str:
    """Return the execution mode declared by the file, defaulting to transactional.

    A migration is transactional unless it says otherwise. That default is the
    safe one: a transactional migration that fails leaves nothing behind,
    whereas a non-transactional one that fails may leave half a change.
    """
    declared = [match.group("value").lower() for match in _MODE_PATTERN.finditer(text)]

    if not declared:
        return TRANSACTIONAL

    unique = set(declared)

    if len(unique) > 1:
        raise MigrationDiscoveryError(
            f"Migration {filename!r} declares conflicting execution modes: "
            + ", ".join(sorted(unique))
        )

    value = unique.pop()
    mode = _MODE_VALUES.get(value)

    if mode is None:
        raise MigrationDiscoveryError(
            f"Migration {filename!r} declares an unknown execution mode "
            f"{value!r}; expected one of {sorted(_MODE_VALUES)}."
        )

    return mode


def read_migration(path: Path) -> MigrationFile:
    """Build a :class:`MigrationFile` from one file on disk."""
    version, name = parse_filename(path.name)
    text = path.read_text(encoding="utf-8")

    return MigrationFile(
        version=version,
        name=name,
        filename=path.name,
        path=path,
        checksum=checksum_for_text(text),
        mode=parse_mode(text, path.name),
    )


def discover(directory: Path) -> tuple[MigrationFile, ...]:
    """Return every migration in ``directory``, ordered by version.

    Raises :class:`MigrationDiscoveryError` when the directory is missing, holds
    no migrations, contains a wrongly-named ``.sql`` file, or contains two files
    claiming the same version. Each of those would otherwise produce a chain
    that runs in an order nobody intended.
    """
    directory = Path(directory)

    if not directory.is_dir():
        raise MigrationDiscoveryError(
            f"Migration directory {directory} does not exist."
        )

    paths = sorted(
        (path for path in directory.iterdir() if path.is_file() and path.suffix == ".sql"),
        key=lambda path: path.name,
    )

    if not paths:
        raise MigrationDiscoveryError(f"No .sql migrations found in {directory}.")

    migrations = tuple(read_migration(path) for path in paths)
    _reject_duplicate_versions(migrations)

    return migrations


def _reject_duplicate_versions(migrations: tuple[MigrationFile, ...]) -> None:
    seen: dict[str, str] = {}

    for migration in migrations:
        previous = seen.get(migration.version)

        if previous is not None:
            raise MigrationDiscoveryError(
                f"Duplicate migration version {migration.version!r}: "
                f"{previous!r} and {migration.filename!r} both claim it."
            )

        seen[migration.version] = migration.filename


def find_version_gaps(migrations: tuple[MigrationFile, ...]) -> tuple[str, ...]:
    """Return versions missing between the lowest and highest, as ``NNNN``.

    A gap is not automatically an error -- a migration can be withdrawn before
    it is ever applied -- but it is worth reporting, because a gap in a chain
    that has been applied means an applied migration's file is gone.
    """
    if not migrations:
        return ()

    numbers = sorted({int(migration.version) for migration in migrations})
    present = set(numbers)
    missing = [
        number
        for number in range(numbers[0], numbers[-1] + 1)
        if number not in present
    ]

    return tuple(f"{number:04d}" for number in missing)


__all__ = [
    "MigrationDiscoveryError",
    "MigrationFile",
    "NON_TRANSACTIONAL",
    "TRANSACTIONAL",
    "checksum_for_file",
    "checksum_for_text",
    "discover",
    "find_version_gaps",
    "normalise_newlines",
    "parse_filename",
    "parse_mode",
    "read_migration",
]
