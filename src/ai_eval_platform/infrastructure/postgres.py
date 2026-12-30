"""PostgreSQL engine construction for every runtime.

This is the single place a PostgreSQL engine is built. ``storage.postgres``
delegates here so API, workers, consumers, the outbox relay and migrations
share the same pool policy; only the SQLite migration path uses different
settings, because SQLite has no connection pool to tune.
"""

from __future__ import annotations

import os

from sqlalchemy.engine import Engine

from .database_errors import quiet_engine

DEFAULT_POOL_SIZE = 10
DEFAULT_MAX_OVERFLOW = 20
POOL_RECYCLE_SECONDS = 1800


def postgres_engine_options() -> dict[str, object]:
    """Pool options shared by every PostgreSQL runtime."""
    return {
        "future": True,
        "pool_pre_ping": True,
        "pool_recycle": POOL_RECYCLE_SECONDS,
        "pool_size": int(os.getenv("DB_POOL_SIZE", str(DEFAULT_POOL_SIZE))),
        "max_overflow": int(
            os.getenv("DB_MAX_OVERFLOW", str(DEFAULT_MAX_OVERFLOW))
        ),
    }


def create_engine_for_postgres(database_url: str) -> Engine:
    """Build an engine for a PostgreSQL URL.

    Raises ``ValueError`` (naming the variable, not its value) when the URL is
    a SQLite URL.
    """
    if database_url.startswith("sqlite"):
        raise ValueError(
            "DATABASE_URL must be a PostgreSQL URL for this factory."
        )

    return quiet_engine(database_url, **postgres_engine_options())


__all__ = [
    "create_engine_for_postgres",
    "postgres_engine_options",
]
