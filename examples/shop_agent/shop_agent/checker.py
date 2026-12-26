from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .runs import last_finished_attempt
from .script_sets import DEFAULT_SET, SCRIPT_SETS
from .shop import create_shop

Row = dict[str, Any]
State = dict[str, dict[str, Row]]


class InvalidCaseError(Exception):
    pass


@dataclass(frozen=True)
class Difference:
    kind: str
    table: str
    key: str
    column: str | None
    expected: Any
    actual: Any


def load_cases(path: Path = SCRIPT_SETS[DEFAULT_SET].cases) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


def read_state(path: Path) -> State:
    uri = f"{path.resolve().as_uri()}?mode=ro"

    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        tables = [
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        return {
            table: {
                str(row[0]): dict(row)
                for row in connection.execute(f'SELECT * FROM "{table}"')
            }
            for table in tables
        }


def seed_state() -> State:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "seed.db"
        create_shop(path)
        return read_state(path)


def expected_state(seed: State, changes: dict[str, dict[str, Row]]) -> State:
    expected = {
        table: {key: dict(row) for key, row in rows.items()}
        for table, rows in seed.items()
    }

    for table, rows in changes.items():
        if table not in expected:
            raise InvalidCaseError(f"Unknown table '{table}'.")

        columns = set(next(iter(seed[table].values())))

        for key, values in rows.items():
            if not set(values) <= columns:
                raise InvalidCaseError(f"Unknown column in {table} {key}.")

            if key not in expected[table] and set(values) != columns:
                raise InvalidCaseError(f"New row {table} {key} is not complete.")

            expected[table].setdefault(key, {}).update(values)

    return expected


def compare(seed: State, expected: State, actual: State) -> list[Difference]:
    differences: list[Difference] = []

    for table in sorted(expected.keys() | actual.keys()):
        before, wanted, found = (
            state.get(table, {}) for state in (seed, expected, actual)
        )

        if (table in expected) != (table in actual):
            differences.append(
                Difference(
                    "wrong_schema", table, "", None, table in expected, table in actual
                )
            )

        for key in sorted(wanted.keys() | found.keys()):
            old, want, got = before.get(key), wanted.get(key), found.get(key)

            if want == got:
                continue

            if want is None or got is None:
                differences.append(
                    Difference(_kind(old, want, got), table, key, None, want, got)
                )
                continue

            for column in sorted(want.keys() | got.keys()):
                if want.get(column) == got.get(column):
                    continue

                previous = None if old is None else old.get(column)
                differences.append(
                    Difference(
                        _kind(previous, want.get(column), got.get(column)),
                        table,
                        key,
                        column,
                        want.get(column),
                        got.get(column),
                    )
                )

    return differences


def _kind(before: Any, expected: Any, actual: Any) -> str:
    if actual == before:
        return "missing_write"

    if expected == before:
        return "extra_write"

    return "wrong_value"


def check_case(case: dict[str, Any], database: Path) -> list[Difference]:
    seed = seed_state()
    expected = expected_state(seed, case["expected_state"]["changes_from_seed"])
    return compare(seed, expected, read_state(database))


def main() -> int:
    parser = argparse.ArgumentParser(prog="shop_agent.checker")
    parser.add_argument("--case", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--runs-root", type=Path, required=True)
    parser.add_argument("--scripts", choices=SCRIPT_SETS, default=DEFAULT_SET)
    arguments = parser.parse_args()
    script_set = SCRIPT_SETS[arguments.scripts]
    cases = {case["case_id"]: case for case in load_cases(script_set.cases)}

    if arguments.case not in cases:
        parser.error(f"unknown case '{arguments.case}'")

    attempt = last_finished_attempt(arguments.runs_root, arguments.run_id)
    differences = check_case(cases[arguments.case], attempt.database)

    for difference in differences:
        print(difference)

    print("REJECTED" if differences else "ACCEPTED")
    return 1 if differences else 0


if __name__ == "__main__":
    raise SystemExit(main())
