"""SQLite engine construction for the migration runtime."""

from __future__ import annotations

from sqlalchemy.engine import Engine

from .database_errors import quiet_engine


def create_engine_for_sqlite(database_url: str) -> Engine:
    """Build an engine for a SQLite URL.

    Raises ``ValueError`` (naming the variable, not its value) when the URL is
    not a SQLite URL.
    """
    if not database_url.startswith("sqlite"):
        raise ValueError("DATABASE_URL must be a sqlite URL for this factory.")

    return quiet_engine(database_url, future=True)


__all__ = ["create_engine_for_sqlite"]
