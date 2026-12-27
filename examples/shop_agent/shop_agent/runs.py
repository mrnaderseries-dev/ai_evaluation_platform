from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any

from .shop import create_shop

DATABASE_NAME = "shop.db"
RESPONSE_NAME = "response.json"
INSTRUCTIONS_NAME = "instructions.json"


class NoFinishedAttemptError(Exception):
    pass


@dataclass(frozen=True)
class Attempt:
    directory: Path

    @property
    def database(self) -> Path:
        return self.directory / DATABASE_NAME

    @property
    def response(self) -> Path:
        return self.directory / RESPONSE_NAME

    def record_instructions(self, identity: dict[str, str]) -> None:
        self._write(INSTRUCTIONS_NAME, identity)

    def finish(self, response: dict[str, Any]) -> None:
        self._write(RESPONSE_NAME, response)

    def _write(self, name: str, document: dict[str, Any]) -> None:
        partial = self.directory / (name + ".partial")
        partial.write_text(json.dumps(document, indent=2), encoding="utf-8")
        os.replace(partial, self.directory / name)


class RunStore:
    def __init__(self, root: Path) -> None:
        self._root = root
        root.mkdir(parents=True, exist_ok=True)
        self._template = Path(tempfile.mkdtemp(prefix="template-", dir=root)) / (
            DATABASE_NAME
        )
        create_shop(self._template)

    def start(self, run_id: str) -> Attempt:
        directory = run_directory(self._root, run_id)
        directory.mkdir(exist_ok=True)

        for number in count(1):
            attempt = Attempt(directory / f"attempt-{number:04d}")

            try:
                attempt.directory.mkdir()
            except FileExistsError:
                continue

            shutil.copyfile(self._template, attempt.database)
            return attempt

        raise AssertionError("unreachable")


def run_directory(root: Path, run_id: str) -> Path:
    return root / ("run-" + hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32])


def last_finished_attempt(root: Path, run_id: str) -> Attempt:
    attempts = [
        Attempt(path)
        for path in sorted(run_directory(root, run_id).glob("attempt-*"))
        if (path / RESPONSE_NAME).is_file()
    ]

    if not attempts:
        raise NoFinishedAttemptError(f"Run '{run_id}' has no finished attempt.")

    return attempts[-1]
