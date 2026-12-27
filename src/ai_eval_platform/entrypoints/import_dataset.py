"""Operator command that stores one dataset version of one tenant from a JSON file.

It checks the whole file first, writes in one transaction, finalizes the
version and never overwrites one. It declares no ``data_class`` and no
``quality_status`` itself: the file or an option does.

Usage::

    ai-eval-platform-import-dataset --tenant-id <tenant-id> --file cases.json \
        --version 1 --quality-status validated --evidence "review OPS-1" \
        --covers-requirement answer_correctness --covers-metric exact_match
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from ai_eval_platform.datasets.importer import (
    LIST_KEYS,
    QUALITY_STATUSES,
    DatasetImportError,
    parse_dataset_import,
    store_dataset_import,
)
from ai_eval_platform.infrastructure.config import (
    RuntimeConfigurationError,
    load_settings,
)
from ai_eval_platform.infrastructure.json_file import JsonFileError, read_json_object
from ai_eval_platform.storage.postgres import session_scope

PROGRAM = "ai-eval-platform-import-dataset"
OPTION_KEYS = ("data_class", "quality_status", *LIST_KEYS)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description=(
            "Store one dataset version from a JSON file. An option may add a "
            "declaration that the file lacks, but not change one."
        ),
    )
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--version", required=True, help="Version name of the dataset.")
    parser.add_argument("--data-class", help="For example SYNTHETIC. There is no default.")
    parser.add_argument(
        "--quality-status",
        help=f"One of {', '.join(sorted(QUALITY_STATUSES))}. There is no default.",
    )

    for option, key in (
        ("--evidence", "validation_evidence_refs"),
        ("--covers-requirement", "requirement_types_covered"),
        ("--covers-metric", "metrics_covered"),
        ("--covers-capability", "capabilities_covered"),
        ("--agent-type", "agent_types_supported"),
        ("--limitation", "limitations"),
    ):
        parser.add_argument(option, dest=key, nargs="+", metavar="TEXT")

    return parser.parse_args(argv)


def _options(arguments: argparse.Namespace) -> dict[str, Any]:
    return {
        key: getattr(arguments, key)
        for key in OPTION_KEYS
        if getattr(arguments, key) is not None
    }


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    try:
        item = parse_dataset_import(
            read_json_object(arguments.file),
            version=arguments.version,
            options=_options(arguments),
        )
    except (JsonFileError, DatasetImportError) as exc:
        print(f"{PROGRAM}: refused, nothing was written: {exc}", file=sys.stderr)
        return 1

    try:
        load_settings(require_database=True)
    except RuntimeConfigurationError as exc:
        print(f"{PROGRAM}: configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        with session_scope() as session:
            version = store_dataset_import(session, arguments.tenant_id, item)
            stored = (
                f"dataset_version_id={version.dataset_version_id} "
                f"cases={version.case_count} content_hash={version.content_hash}"
            )
    except DatasetImportError as exc:
        print(f"{PROGRAM}: refused, nothing was written: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"{PROGRAM}: operation failed: {type(exc).__name__}", file=sys.stderr)
        return 1

    print(stored)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
