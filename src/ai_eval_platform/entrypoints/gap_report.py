"""Read-only operator command: the most frequent refusals and gaps of one tenant.

Usage::

    ai-eval-platform-gap-report --tenant-id <tenant-id>
    ai-eval-platform-gap-report --tenant-id <tenant-id> --limit 20
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from typing import Any

from ai_eval_platform.evaluation.run_lifecycle import aware
from ai_eval_platform.infrastructure.config import (
    RuntimeConfigurationError,
    load_settings,
)
from ai_eval_platform.storage.gap_resolutions import (
    FrequentGaps,
    GapResolutionRepository,
)
from ai_eval_platform.storage.models import Tenant
from ai_eval_platform.storage.postgres import session_scope

PROGRAM = "ai-eval-platform-gap-report"
DEFAULT_LIMIT = 50
MAX_LIMIT = 1000
COLUMNS = ("kind", "code", "count", "first", "last", "example_run", "status")


def _tenant(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("it must not be empty")
    return value.strip()


def _limit(value: str) -> int:
    if not value.isascii() or not value.isdigit() or not 1 <= int(value[:9]) <= MAX_LIMIT:
        raise argparse.ArgumentTypeError(
            f"it must be a whole number from 1 to {MAX_LIMIT}"
        )
    return int(value)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description="List the most frequent refusals and coverage gaps of one tenant.",
    )
    parser.add_argument("--tenant-id", type=_tenant, required=True)
    parser.add_argument(
        "--limit",
        type=_limit,
        default=DEFAULT_LIMIT,
        help=f"Most lines to show, at most {MAX_LIMIT}. Default {DEFAULT_LIMIT}.",
    )
    return parser.parse_args(argv)


def _read(session: Any, tenant_id: str, limit: int) -> FrequentGaps | None:
    if session.get_bind().dialect.name == "postgresql":
        session.connection(
            execution_options={
                "isolation_level": "REPEATABLE READ",
                "postgresql_readonly": True,
            }
        )

    if session.get(Tenant, tenant_id) is None:
        return None
    return GapResolutionRepository(session).frequent(tenant_id, limit=limit)


def _moment(value: datetime) -> str:
    return aware(value).isoformat(timespec="seconds")


def _print(found: FrequentGaps, limit: int) -> None:
    if not found.rows:
        print("no refusal or coverage gap is recorded for this tenant")
        return

    print("\t".join(COLUMNS))

    for total, status in found.rows:
        print(
            "\t".join(
                (
                    total.kind,
                    total.code,
                    str(total.count),
                    _moment(total.first_seen),
                    _moment(total.last_seen),
                    total.example_run_id or "-",
                    status.value,
                )
            )
        )

    if found.cut:
        print(
            f"the list is cut: only the {limit} most frequent are shown; use a "
            f"higher --limit (at most {MAX_LIMIT}) to see more"
        )


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    try:
        load_settings(require_database=True)
    except RuntimeConfigurationError as exc:
        print(f"{PROGRAM}: configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        with session_scope() as session:
            found = _read(session, arguments.tenant_id, arguments.limit)
    except Exception as exc:
        print(f"{PROGRAM}: operation failed: {type(exc).__name__}", file=sys.stderr)
        return 1

    if found is None:
        print(f"{PROGRAM}: the tenant does not exist", file=sys.stderr)
        return 1

    _print(found, arguments.limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
