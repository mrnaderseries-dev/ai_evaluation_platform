"""One PostgreSQL engine policy for every runtime."""

from __future__ import annotations

import pytest

from ai_eval_platform.infrastructure.postgres import (
    create_engine_for_postgres,
    postgres_engine_options,
)
from ai_eval_platform.storage.postgres import dispose_engine, get_engine

DATABASE_URL = "postgresql+psycopg://user:password@localhost:5432/ai_eval_platform"


def _assert_shared_pool(engine) -> None:
    assert engine.pool.size() == 3
    assert engine.pool._max_overflow == 4
    assert engine.pool._pre_ping is True
    assert engine.pool._recycle == 1800


def test_postgres_factory_honours_pool_environment(monkeypatch):
    monkeypatch.setenv("DB_POOL_SIZE", "3")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "4")

    engine = create_engine_for_postgres(DATABASE_URL)

    try:
        _assert_shared_pool(engine)
    finally:
        engine.dispose()


def test_storage_engine_uses_the_shared_factory(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("DB_POOL_SIZE", "3")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "4")

    dispose_engine()

    try:
        _assert_shared_pool(get_engine())
        assert get_engine().pool.size() == postgres_engine_options()["pool_size"]
    finally:
        dispose_engine()


def test_postgres_factory_rejects_a_sqlite_url():
    with pytest.raises(ValueError, match="DATABASE_URL"):
        create_engine_for_postgres("sqlite+pysqlite:///:memory:")
