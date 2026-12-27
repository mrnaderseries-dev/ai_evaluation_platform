from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from .answer_text import FORBIDDEN, REQUIRED, Checks, load_text_checks
from .checker import State, compare, expected_state, load_cases, read_state, seed_state
from .script_sets import DEFAULT_SET, SCRIPT_SETS
from .shop import Shop, ShopError, create_shop

DATASET = "shop-agent"
DATA_CLASS = "SYNTHETIC"
CANCEL = "cancel_order"
REFUND = "refund_order"
WRITE_TOOLS = (CANCEL, REFUND)
EXPORTED_SETS = (DEFAULT_SET, "hard")
TEXT_FIELDS = {REQUIRED: "must_mention", FORBIDDEN: "must_not_contain"}


class UnexportableCaseError(Exception):
    pass


def write_calls(case: dict[str, Any], seed: State) -> list[tuple[str, str]]:
    changes = case["expected_state"]["changes_from_seed"]

    if not changes:
        return []

    calls = [
        (CANCEL, order)
        for order, values in changes.get("orders", {}).items()
        if values.get("status") == "cancelled"
        and seed["orders"][order]["status"] != "cancelled"
    ]
    calls += [
        (REFUND, refund["order_id"])
        for refund_id, refund in changes.get("refunds", {}).items()
        if refund_id not in seed["refunds"]
    ]

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "shop.db"
        create_shop(path)
        shop = Shop(path)

        try:
            for tool, order in calls:
                getattr(shop, tool)(order)
        except ShopError as error:
            raise UnexportableCaseError(f"{case['case_id']}: {error}") from None

        if compare(seed, expected_state(seed, changes), read_state(path)):
            raise UnexportableCaseError(
                f"{case['case_id']}: no set of writes gives the expected state."
            )

    return calls


def _export_case(
    name: str, case: dict[str, Any], checks: Checks, seed: State
) -> dict[str, Any]:
    criteria: dict[str, Any] = {
        "expected_actions": {
            "write_tools": list(WRITE_TOOLS),
            "actions": [
                {"tool": tool, "arguments": {"order_id": order}, "count": 1}
                for tool, order in write_calls(case, seed)
            ],
        }
    }

    if checks:
        criteria["answer_text"] = {
            TEXT_FIELDS[field]: entries for field, entries in checks.items()
        }

    return {
        "external_case_id": case["case_id"],
        "question": case["question"],
        "expected_answer": None,
        "task_type": None,
        "difficulty": None,
        "metadata": {
            "evaluation_criteria": criteria,
            "shop_agent": {
                "script_set": name,
                "kind": case["kind"],
                "debatable": case.get("debatable", False),
            },
        },
    }


def export(names: list[str]) -> dict[str, Any]:
    seed = seed_state()
    cases = []

    for name in names:
        script_set = SCRIPT_SETS[name]
        checks = load_text_checks(script_set)
        cases += [
            _export_case(name, case, checks.get(case["case_id"], {}), seed)
            for case in load_cases(script_set.cases)
        ]

    return {
        "dataset": DATASET,
        "metadata": {"data_class": DATA_CLASS},
        "cases": cases,
    }


def main() -> int:
    parser = argparse.ArgumentParser(prog="shop_agent.platform_cases")
    parser.add_argument(
        "--sets", nargs="+", choices=EXPORTED_SETS, default=list(EXPORTED_SETS)
    )
    parser.add_argument("--output", type=Path, required=True, metavar="FILE.json")
    arguments = parser.parse_args()

    if len(set(arguments.sets)) != len(arguments.sets):
        parser.error("--sets: a set is given twice")

    document = export(arguments.sets)

    try:
        with arguments.output.open("x", encoding="utf-8") as file:
            file.write(json.dumps(document, indent=2) + "\n")
    except FileExistsError:
        parser.error("--output: the file exists and is not overwritten")
    except FileNotFoundError:
        parser.error("--output: the folder does not exist")

    print(f"{len(document['cases'])} cases, data class {DATA_CLASS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
