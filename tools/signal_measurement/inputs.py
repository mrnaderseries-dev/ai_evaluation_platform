from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_eval_platform.monitoring.behavior import RULE_IDS, RequiredTool, RunProfile, Visibility
from ai_eval_platform.monitoring.behavior import rules as rules_module
from ai_eval_platform.monitoring.behavior.models import Condition, ConditionKind

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parent.parent
SHOP_AGENT = REPOSITORY / "examples" / "shop_agent"
LABELLED_SET = "behavior"
DEFAULT_SET = "default"
HOLDOUT_SET = "holdout"
SET_FILES = {
    DEFAULT_SET: (SHOP_AGENT / "scripts.json", SHOP_AGENT / "cases.json"),
    LABELLED_SET: (SHOP_AGENT / "behavior" / "scripts.json", SHOP_AGENT / "behavior" / "cases.json"),
}
HOLDOUT_FILES = {
    HOLDOUT_SET: (
        SHOP_AGENT / "behavior_holdout" / "scripts.json",
        SHOP_AGENT / "behavior_holdout" / "cases.json",
    ),
}


class MeasurementInputError(Exception):
    pass


@dataclass(frozen=True)
class Case:
    script_set: str
    case_id: str
    question: str


@dataclass(frozen=True)
class Label:
    label: str
    kind: str


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def document_hash(document: Any) -> str:
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rule_source_hash() -> str:
    package = Path(rules_module.__file__).resolve().parent
    return document_hash(
        {path.name: path.read_text(encoding="utf-8").replace("\r\n", "\n") for path in sorted(package.glob("*.py"))}
    )


def load_cases(set_files: dict[str, tuple[Path, Path]] = SET_FILES) -> list[Case]:
    return [
        Case(name, entry["case_id"], entry["question"])
        for name, (_scripts, cases) in set_files.items()
        for entry in read_json(cases)
    ]


def parse_labels(entries: list[dict[str, Any]]) -> dict[str, Label]:
    labels: dict[str, Label] = {}

    for entry in entries:
        if entry["case_id"] in labels:
            raise MeasurementInputError(f"'{entry['case_id']}' has two labels.")

        if entry["label"] not in ("good", "bad"):
            raise MeasurementInputError(f"'{entry['case_id']}' is neither good nor bad.")

        labels[entry["case_id"]] = Label(entry["label"], entry["kind"])

    return labels


def expected_kinds(document: dict[str, Any]) -> dict[str, frozenset[str]]:
    rules = document["rules"]

    if set(rules) != set(RULE_IDS):
        raise MeasurementInputError("The expectations must name exactly the six rules.")

    return {rule_id: frozenset(rules[rule_id]["kinds"]) for rule_id in RULE_IDS}


class Profiles:
    def __init__(self, document: dict[str, Any]) -> None:
        self.visibility = Visibility(document["visibility"])
        self._by_question: dict[str, RunProfile] = {}

        for group in document["question_groups"]:
            profile = RunProfile.model_validate(
                {
                    **document["profile"],
                    "required_tools": [
                        RequiredTool(tool_name=name, condition=Condition(kind=ConditionKind.ALWAYS))
                        for name in group["required_tools"]
                    ],
                }
            )

            for question in group["questions"]:
                if question in self._by_question:
                    raise MeasurementInputError(f"A question is in two profile groups: {question}")

                self._by_question[question] = profile

    def for_question(self, question: str) -> RunProfile:
        if question not in self._by_question:
            raise MeasurementInputError(f"The profile has no group for the question: {question}")

        return self._by_question[question]
