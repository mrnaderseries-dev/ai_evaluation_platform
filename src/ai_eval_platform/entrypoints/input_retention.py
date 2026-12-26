"""Operator command that removes old agent input text and keeps its SHA-256.

It has no default age, it changes nothing without ``--apply``, and no runtime
starts it.

Usage::

    ai-eval-platform-input-retention --older-than-days 90
    ai-eval-platform-input-retention --older-than-days 90 --apply
"""

from __future__ import annotations

import argparse
import sys

from ai_eval_platform.infrastructure.config import (
    RuntimeConfigurationError,
    load_settings,
)
from ai_eval_platform.storage.input_retention import MAX_DAYS, InputRetention
from ai_eval_platform.storage.postgres import session_scope

PROGRAM = "ai-eval-platform-input-retention"


def _days(value: str) -> int:
    if not value.isascii() or not value.isdigit() or not 1 <= int(value[:9]) <= MAX_DAYS:
        raise argparse.ArgumentTypeError(
            f"it must be a whole number of days from 1 to {MAX_DAYS}"
        )
    return int(value)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description=(
            "Remove the stored input text older than a number of days from runs "
            "and run_started payloads. The SHA-256 stays."
        ),
    )
    parser.add_argument(
        "--older-than-days",
        type=_days,
        required=True,
        help="Age limit in days. There is no default.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Remove the text. Without it, only count.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    try:
        load_settings(require_database=True)
    except RuntimeConfigurationError as exc:
        print(f"{PROGRAM}: configuration error: {exc}", file=sys.stderr)
        return 2

    days = arguments.older_than_days

    try:
        retention = InputRetention(session_scope)
        found = retention.remove(days) if arguments.apply else retention.count(days)
    except Exception as exc:
        print(f"{PROGRAM}: operation failed: {type(exc).__name__}", file=sys.stderr)
        return 1

    print(
        f"{'removed' if arguments.apply else 'dry run, nothing changed'}: "
        f"older_than_days={days} runs={found.runs} "
        f"run_started_events={found.run_started_events}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
