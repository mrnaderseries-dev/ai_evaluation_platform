from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

BETTER = "BETTER"
WORSE = "WORSE"
SAME = "SAME"
UNDECIDED = "UNDECIDED"
NOT_DECLARED = "NOT DECLARED"
NOT_IN_FILE = "NOT_IN_FILE"
UNKNOWN = "UNKNOWN"
VERDICTS = {"database": "database_passed", "text": "text_passed"}

Document = dict[str, Any]
Counts = dict[str, Any]


class NotComparableError(Exception):
    pass


def load(path: Path) -> Document:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise NotComparableError(f"{path}: cannot be read as JSON") from None

    if not isinstance(document, dict) or not {
        "script_set", "repeats", "cases", "missing", "runs"
    } <= set(document):
        raise NotComparableError(f"{path}: is not an output file of evaluate")

    instructions = document.get("instructions")

    if instructions is not None and not (
        isinstance(instructions, dict)
        and all(isinstance(instructions.get(name), str) for name in ("version", "sha256"))
    ):
        raise NotComparableError(f"{path}: does not say which instructions answered")

    return document


def _show(counts: Counts | None, field: str) -> str:
    if counts is None or not counts["answered"]:
        return "no answer"

    if counts[field] is None:
        return "not declared"

    return f"{counts[field]} of {counts['answered']} passed"


def judge(first: Counts | None, second: Counts | None, field: str) -> str:
    if not first or not second or not first["answered"] or not second["answered"]:
        return UNDECIDED

    if first[field] is None and second[field] is None:
        return NOT_DECLARED

    if first[field] is None or second[field] is None:
        return UNDECIDED

    (low, high), (new_low, new_high) = (
        (counts[field], counts[field] + counts["repeats"] - counts["answered"])
        for counts in (first, second)
    )

    if new_low > high:
        return BETTER

    if new_high < low:
        return WORSE

    return SAME if low == high == new_low == new_high else UNDECIDED


def _version(document: Document) -> str:
    return (document.get("instructions") or {}).get("version", UNKNOWN)


def _models(document: Document) -> str:
    models = {name for run in document["runs"] for name in run["model_ids"]}
    return ", ".join(sorted(models)) or UNKNOWN


def _warnings(first: Document, second: Document) -> list[str]:
    warnings = []

    if UNKNOWN in (_version(first), _version(second)):
        warnings.append("a file does not name its instructions")
    elif first["instructions"]["sha256"] == second["instructions"]["sha256"]:
        warnings.append("both files have the same instructions")

    if _models(first) != _models(second):
        warnings.append(
            f"the models differ: {_models(first)} and {_models(second)}, so a "
            "change may come from the model"
        )

    return warnings


def compare(first: Document, second: Document) -> list[str]:
    for field in ("script_set", "repeats"):
        if first[field] != second[field]:
            raise NotComparableError(
                f"'{field}' differs: {first[field]} and {second[field]}"
            )

    documents = (first, second)
    names = [_version(document) for document in documents]

    if names[0] == names[1] or UNKNOWN in names:
        names = ["first", "second"]

    lines = [
        f"{name}: instructions {_version(document)} "
        f"sha256={(document.get('instructions') or {}).get('sha256', UNKNOWN)}, "
        f"model {_models(document)}"
        for name, document in zip(names, documents)
    ]
    lines += [f"WARNING: {text}" for text in _warnings(first, second)]
    found: dict[str, list[str]] = {BETTER: [], WORSE: [], UNDECIDED: []}

    for case_id in dict.fromkeys([*first["cases"], *second["cases"]]):
        old, new = (document["cases"].get(case_id) for document in documents)
        debatable = (old or new)["debatable"]
        title = f"{case_id} (debatable)" if debatable else case_id

        for verdict, field in VERDICTS.items():
            result = judge(old, new, field)
            lines.append(
                f"{title} {verdict}: {names[0]} {_show(old, field)}, "
                f"{names[1]} {_show(new, field)}: {result}"
            )

            if result in found:
                found[result].append(f"{case_id} {verdict}")

    for result, entries in found.items():
        lines.append(f"{result}: {', '.join(entries) or 'none'}")

    missing = [
        f"MISSING {name} {entry['case']} run {entry['repeat']}: {entry['reason']}"
        for name, document in zip(names, documents)
        for entry in document["missing"]
    ]
    missing += [
        f"MISSING {name} {case_id}: {NOT_IN_FILE}"
        for name, document, other in zip(names, documents, reversed(documents))
        for case_id in other["cases"]
        if case_id not in document["cases"]
    ]
    lines += missing or ["MISSING: none"]
    lines.append(
        "One run per case: every change may be chance."
        if first["repeats"] == 1
        else f"{first['repeats']} runs per case: a small change may still be chance."
    )
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(prog="shop_agent.compare")
    parser.add_argument("first", type=Path, metavar="V1.json")
    parser.add_argument("second", type=Path, metavar="V2.json")
    arguments = parser.parse_args()

    try:
        lines = compare(load(arguments.first), load(arguments.second))
    except NotComparableError as error:
        parser.error(str(error))

    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
