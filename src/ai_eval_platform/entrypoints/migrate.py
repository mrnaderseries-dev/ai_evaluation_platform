"""Migration command entry point.

Runs the migration runner against the configured database.

Safe under concurrency: PostgreSQL uses a database advisory lock, and the SQLite
lock is reported as ``none`` on purpose because an in-process lock would not
exclude a second process.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import time
from collections.abc import Mapping

MIGRATION_LOCK_WAIT_SECONDS = 300.0
MIGRATION_LOCK_RETRY_SECONDS = 1.0
MIGRATION_LOCK_WAIT_VARIABLE = "MIGRATION_LOCK_WAIT_SECONDS"


def _lock_wait_seconds(environ: Mapping[str, str] | None = None) -> float:
    source = os.environ if environ is None else environ
    raw = source.get(MIGRATION_LOCK_WAIT_VARIABLE)

    if raw is None:
        return MIGRATION_LOCK_WAIT_SECONDS

    try:
        value = float(raw)
    except ValueError:
        raise ValueError(
            f"{MIGRATION_LOCK_WAIT_VARIABLE} must be a positive number of seconds."
        ) from None

    if not math.isfinite(value) or value <= 0:
        raise ValueError(
            f"{MIGRATION_LOCK_WAIT_VARIABLE} must be a positive number of seconds."
        )

    return value


def _upgrade_when_lock_is_free(
    runner: object,
    *,
    wait_s: float = MIGRATION_LOCK_WAIT_SECONDS,
    retry_s: float = MIGRATION_LOCK_RETRY_SECONDS,
    clock=time.monotonic,
    sleep=time.sleep,
):
    from ai_eval_platform.migrations.runner import MigrationLockError

    deadline = clock() + max(wait_s, 0.0)
    announced = False

    while True:
        try:
            return runner.upgrade()
        except MigrationLockError:
            if clock() >= deadline:
                raise

            if not announced:
                print(
                    "ai-eval-platform-migrate: another process is applying "
                    "migrations; waiting for it to finish.",
                    file=sys.stderr,
                )
                announced = True

            sleep(retry_s)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-eval-platform-migrate",
        description="Apply pending SQL migrations to DATABASE_URL.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Report pending migrations without applying them.",
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="Check configuration, then exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Console script entry point. Returns 0 on success."""
    from ai_eval_platform.infrastructure.config import (
        RuntimeConfigurationError,
        load_settings,
    )
    from ai_eval_platform.observability.logging import setup_logging
    from ai_eval_platform.observability.tracing import configure_tracing
    from ai_eval_platform.infrastructure.postgres import (
        create_engine_for_postgres,
    )
    from ai_eval_platform.infrastructure.sqlite import create_engine_for_sqlite
    from ai_eval_platform.migrations import runner as migration_runner

    arguments = _parse_args(argv)

    if arguments.health:
        from ai_eval_platform.entrypoints.health import run_one

        return run_one("migrate")

    setup_logging("migrate")
    configure_tracing("ai-eval-platform-migrate")

    try:
        lock_wait_s = _lock_wait_seconds()
    except ValueError as exc:
        print(
            f"ai-eval-platform-migrate: configuration error: {exc}",
            file=sys.stderr,
        )
        return 2

    try:
        settings = load_settings(require_database=True)
    except RuntimeConfigurationError as exc:
        print(
            f"ai-eval-platform-migrate: configuration error: {exc}",
            file=sys.stderr,
        )
        return 2

    try:
        if settings.database_url.startswith("sqlite"):
            engine = create_engine_for_sqlite(settings.database_url)
        else:
            engine = create_engine_for_postgres(settings.database_url)
    except Exception:  # noqa: BLE001 - the client message can echo the URL
        print(
            "ai-eval-platform-migrate: configuration error: DATABASE_URL "
            "could not be used to create a database engine.",
            file=sys.stderr,
        )
        return 2

    try:
        runner = migration_runner.MigrationRunner(
            engine,
            directory=migration_runner.DEFAULT_MIGRATIONS_DIR,
        )

        if arguments.check:
            status = runner.status()

            if status.needs_attention:
                print(status.render(), file=sys.stderr)
                print(
                    "ai-eval-platform-migrate: the ledger needs attention "
                    "before an upgrade can run.",
                    file=sys.stderr,
                )
                return 1

            if status.pending:
                print(status.render(), file=sys.stderr)
                print(
                    "ai-eval-platform-migrate: pending migrations detected; "
                    "run without --check to apply.",
                    file=sys.stderr,
                )
                return 1

            print("ai-eval-platform-migrate: all migrations applied.")
            return 0

        result = _upgrade_when_lock_is_free(runner, wait_s=lock_wait_s)

        print(
            "ai-eval-platform-migrate: applied "
            f"{len(result.applied)} migration(s); "
            f"{len(result.already_applied)} already applied; "
            f"lock={result.lock_kind}."
        )
        return 0

    except Exception as exc:  # noqa: BLE001 - surface the error to the operator
        print(f"ai-eval-platform-migrate: migration failed: {exc}", file=sys.stderr)
        return 1

    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
