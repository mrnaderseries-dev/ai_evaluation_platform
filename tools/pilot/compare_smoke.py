"""Compare a smoke run of the claim support judge with expected labels. See ``docs/evaluation/pilot_tools.md``."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from ai_eval_platform.evaluation.engines.claim_support_judge import ClaimSupportVerdict
from tools.pilot.run_claim_support import (
    RETRYABLE_FAILURE_KINDS,
    PilotRunError,
    is_terminal,
    jsonl_lines,
    strict_json,
)

EXPECTED_COLUMNS = ("item_id", "claim_id", "expected_label", "reason")
VERDICTS = tuple(item.value for item in ClaimSupportVerdict)
UNREADABLE = "UNREADABLE"
HUMAN_LABELS = {
    "supported": ClaimSupportVerdict.SUPPORTED.value,
    "contradicted": ClaimSupportVerdict.CONTRADICTED.value,
    "not_mentioned": ClaimSupportVerdict.NOT_SUPPORTED.value,
    "unclear": ClaimSupportVerdict.AMBIGUOUS.value,
    "ambiguous": ClaimSupportVerdict.AMBIGUOUS.value,
}
JUDGE_VOCABULARY = "judge vocabulary"
HUMAN_VOCABULARY = "human vocabulary"
JUDGE_COLUMNS = VERDICTS + (UNREADABLE,)
_USER_ROOT = "C:/Users/user" if os.name == "nt" else "/mnt/c/Users/user"
DEFAULT_PILOT_ITEMS = Path(f"{_USER_ROOT}/r10-pilot/items.jsonl")
DEFAULT_EVAL_ITEMS = Path(f"{_USER_ROOT}/r10-external/items_eval.jsonl")
DEFAULT_CQA_EVAL_ITEMS = Path(f"{_USER_ROOT}/r10-external/cqa_items_eval.jsonl")
DEFAULT_EVAL_FILES = (DEFAULT_EVAL_ITEMS, DEFAULT_CQA_EVAL_ITEMS)
NOTICE = "smoke results may be used for tuning; a smoke result never counts as validation."

EXIT_OK = 0
EXIT_INVALID = 2

_TRANSPORT_KINDS = frozenset(kind.value for kind in RETRYABLE_FAILURE_KINDS)


class CompareError(ValueError):
    pass


def _sha256_of(path: Path, name: str) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        raise CompareError(f"the {name} file cannot be read, so the input check cannot be made.") from None


def read_expected(path: Path) -> tuple[dict[tuple[str, str], str], str]:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError:
        raise CompareError("the expected file cannot be read.") from None
    except UnicodeDecodeError:
        raise CompareError("the expected file is not UTF-8.") from None
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader, None)
        if header is None or tuple(header) != EXPECTED_COLUMNS:
            raise CompareError(f"the expected file must have exactly the columns {', '.join(EXPECTED_COLUMNS)}.")
        expected: dict[tuple[str, str], str] = {}
        vocabularies: set[str] = set()
        for number, row in enumerate(reader, start=2):
            if len(row) != len(EXPECTED_COLUMNS):
                raise CompareError(f"expected file row {number} has {len(row)} fields, not {len(EXPECTED_COLUMNS)}.")
            values = dict(zip(EXPECTED_COLUMNS, row))
            if not values["item_id"] or not values["claim_id"]:
                raise CompareError(f"expected file row {number} has an empty item_id or claim_id.")
            label = values["expected_label"]
            if label in VERDICTS:
                vocabularies.add(JUDGE_VOCABULARY)
            elif label in HUMAN_LABELS:
                vocabularies.add(HUMAN_VOCABULARY)
            else:
                raise CompareError(f"expected file row {number} has an unknown expected_label.")
            if not values["reason"].strip():
                raise CompareError(f"expected file row {number} has an empty reason.")
            key = (values["item_id"], values["claim_id"])
            if key in expected:
                raise CompareError(f"expected file row {number} repeats an earlier claim.")
            expected[key] = values["expected_label"]
    except csv.Error:
        raise CompareError("the expected file is not a readable CSV file.") from None
    if not expected:
        raise CompareError("the expected file has no rows.")
    if len(vocabularies) != 1:
        raise CompareError("the expected file mixes the judge and the human vocabulary; use one of them.")
    vocabulary = vocabularies.pop()
    if vocabulary == HUMAN_VOCABULARY:
        expected = {key: HUMAN_LABELS[label] for key, label in expected.items()}
    return expected, vocabulary


def read_output(path: Path) -> tuple[str, dict[tuple[str, str], str]]:
    try:
        lines = jsonl_lines(path.read_bytes(), "the runner output")
        records = [strict_json(line) for line in lines]
    except OSError:
        raise CompareError("the runner output cannot be read.") from None
    except PilotRunError as exc:
        raise CompareError(f"the runner output is not readable: {exc}") from None
    header = records[0]
    if not isinstance(header, dict) or header.get("record") != "header" or not isinstance(header.get("input_sha256"), str):
        raise CompareError("the runner output does not start with a header that names its input hash.")

    final: dict[str, dict] = {}
    finished: set[str] = set()
    for number, record in enumerate(records[1:], start=2):
        if not isinstance(record, dict):
            raise CompareError(f"runner output line {number} is not an object.")
        if record.get("record") == "resume":
            continue
        item_id = record.get("item_id")
        if record.get("record") != "item" or not isinstance(item_id, str):
            raise CompareError(f"runner output line {number} is not an item record.")
        if item_id in finished:
            raise CompareError(f"runner output line {number}: the item has more than one final record.")
        final[item_id] = record
        if is_terminal(record):
            finished.add(item_id)

    observed: dict[tuple[str, str], str] = {}
    for item_id, record in final.items():
        claims = record.get("claims")
        if not isinstance(claims, list) or not all(isinstance(c, dict) and isinstance(c.get("claim_id"), str) for c in claims):
            raise CompareError(f"the record of item {item_id} has no valid claims list.")
        claim_ids = [c["claim_id"] for c in claims]
        status = record.get("status")
        if status == "judged":
            judgments = record.get("judgments")
            if not isinstance(judgments, list) or [j.get("claim_id") for j in judgments if isinstance(j, dict)] != claim_ids:
                raise CompareError(f"the judgments of item {item_id} do not match its claims.")
            for judgment in judgments:
                if judgment.get("verdict") not in VERDICTS:
                    raise CompareError(f"item {item_id} has a verdict outside the vocabulary.")
                observed[(item_id, judgment["claim_id"])] = judgment["verdict"]
        elif status == "error" and record.get("failure_kind") in _TRANSPORT_KINDS:
            raise CompareError(f"item {item_id} has an unresolved transport failure; continue the run with --resume.")
        elif status == "error" and record.get("failure_kind") == "invalid_output":
            for claim_id in claim_ids:
                observed[(item_id, claim_id)] = UNREADABLE
        else:
            raise CompareError(f"the record of item {item_id} has an unknown status or failure kind.")
    return header["input_sha256"], observed


def confusion(expected: Mapping, observed: Mapping) -> Counter:
    return Counter((expected[key], observed[key]) for key in expected)


def render(
    expected: Mapping[tuple[str, str], str], observed: Mapping[tuple[str, str], str], vocabulary: str = JUDGE_VOCABULARY
) -> str:
    table = confusion(expected, observed)
    width = max(len(name) for name in JUDGE_COLUMNS) + 1
    mapping = "" if vocabulary == JUDGE_VOCABULARY else ", mapped to judge verdicts"
    lines = [NOTICE, f"expected labels: {vocabulary}{mapping}", "", "expected \\ judge".ljust(width) + "".join(name.rjust(width) for name in JUDGE_COLUMNS)]
    for label in VERDICTS:
        lines.append(label.ljust(width) + "".join(str(table[(label, column)]).rjust(width) for column in JUDGE_COLUMNS))
    differing = sorted(key for key in expected if expected[key] != observed[key])
    lines.append("")
    lines.append(f"claims {len(expected)}, equal {len(expected) - len(differing)}, different {len(differing)}")
    for item_id, claim_id in differing:
        lines.append(f"{item_id}/{claim_id}: expected {expected[(item_id, claim_id)]}, judge {observed[(item_id, claim_id)]}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.pilot.compare_smoke",
        description="Compare a smoke run with expected labels. Never use it on pilot items.",
    )
    parser.add_argument("output", type=Path, help="runner output JSONL of a smoke run")
    parser.add_argument("expected", type=Path, help="CSV with item_id, claim_id, expected_label, reason")
    parser.add_argument("--pilot-items", type=Path, default=DEFAULT_PILOT_ITEMS, help="pilot items file whose hash is refused")
    parser.add_argument(
        "--eval-items",
        type=Path,
        action="append",
        default=None,
        help="evaluation set items file whose hash is refused; repeat for several (default: the ContractNLI and "
        "ConditionalQA evaluation items)",
    )
    return parser


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    stream = sys.stdout if out is None else out
    args = build_parser().parse_args(argv)
    try:
        input_sha256, observed = read_output(args.output)
        if input_sha256 == _sha256_of(args.pilot_items, "pilot items"):
            raise CompareError("the runner output was made from the pilot items; smoke comparison is refused.")
        for eval_items in args.eval_items or DEFAULT_EVAL_FILES:
            if input_sha256 == _sha256_of(eval_items, "evaluation set items"):
                raise CompareError("the runner output was made from an evaluation set; smoke comparison is refused.")
        expected, vocabulary = read_expected(args.expected)
        missing = sorted(set(expected) - set(observed))
        extra = sorted(set(observed) - set(expected))
        if missing or extra:
            raise CompareError(f"claims differ: {len(missing)} expected claims have no result, {len(extra)} results have no expectation.")
    except CompareError as exc:
        print(f"refused: {exc}", file=stream)
        return EXIT_INVALID
    print(render(expected, observed, vocabulary), file=stream)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
