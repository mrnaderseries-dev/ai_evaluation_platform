from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from .script_sets import ScriptSet

ACCEPTED = "ACCEPTED"
REJECTED = "REJECTED"
NOT_DECLARED = "NOT_DECLARED"
FORBIDDEN = "answer_must_not_contain"
REQUIRED = "answer_must_mention"
FIELDS = frozenset({FORBIDDEN, REQUIRED})
DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
QUOTES = dict.fromkeys(map(ord, "\u2018\u2019\u02bc\u2032"), "'")
MARKUP = dict.fromkeys(map(ord, "*`"))

Checks = dict[str, list[Any]]


class InvalidTextCheckError(Exception):
    pass


@dataclass(frozen=True)
class TextFinding:
    kind: str
    entry: str


@dataclass(frozen=True)
class TextResult:
    verdict: str
    findings: tuple[TextFinding, ...]


def normalise(text: str) -> str:
    visible = "".join(
        character
        for character in unicodedata.normalize("NFKC", text)
        if unicodedata.category(character) != "Cf"
    )
    return " ".join(visible.translate(DASHES | QUOTES | MARKUP).split()).casefold()


def _search(entry: Any, answer: str) -> tuple[str, bool]:
    if isinstance(entry, str) and normalise(entry):
        return entry, normalise(entry) in answer

    if (
        isinstance(entry, dict)
        and set(entry) == {"pattern"}
        and isinstance(entry["pattern"], str)
    ):
        try:
            pattern = re.compile(
                rf"(?<!\w)(?:{entry['pattern']})(?!\w)", re.IGNORECASE
            )
        except re.error:
            raise InvalidTextCheckError("A pattern is not valid.") from None

        if not pattern.search(""):
            return f"pattern {entry['pattern']}", bool(pattern.search(answer))

    raise InvalidTextCheckError("An entry must be a text or one 'pattern'.")


def _validate(checks: Checks) -> None:
    if not set(checks) <= FIELDS:
        raise InvalidTextCheckError(f"Only {sorted(FIELDS)} can be declared.")

    for entries in checks.values():
        if not isinstance(entries, list) or not entries:
            raise InvalidTextCheckError("A check needs a list with entries.")

        for entry in entries:
            _search(entry, "")


def check_answer(checks: Checks, answer: str) -> TextResult:
    _validate(checks)

    if not checks:
        return TextResult(NOT_DECLARED, ())

    text = normalise(answer)
    findings = []

    for field, kind, wanted in (
        (FORBIDDEN, "forbidden_text", False),
        (REQUIRED, "missing_text", True),
    ):
        for entry in checks.get(field, []):
            description, found = _search(entry, text)

            if found != wanted:
                findings.append(TextFinding(kind, description))

    return TextResult(REJECTED if findings else ACCEPTED, tuple(findings))


def load_text_checks(script_set: ScriptSet) -> dict[str, Checks]:
    cases = json.loads(script_set.cases.read_text(encoding="utf-8"))
    declared = {
        case["case_id"]: {k: v for k, v in case.items() if k.startswith("answer")}
        for case in cases
    }

    if script_set.text_checks is not None:
        separate = json.loads(script_set.text_checks.read_text(encoding="utf-8"))

        for case_id, checks in separate.items():
            if case_id not in declared:
                raise InvalidTextCheckError(f"No case has the id '{case_id}'.")

            if declared[case_id]:
                raise InvalidTextCheckError(f"'{case_id}' has checks in two places.")

            declared[case_id] = checks

    for checks in declared.values():
        _validate(checks)

    return {case_id: checks for case_id, checks in declared.items() if checks}
