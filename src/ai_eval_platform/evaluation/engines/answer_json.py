from __future__ import annotations

import json
import re
from typing import Any

MAX_ANSWER_DEPTH = 200
MAX_NUMBER_DIGITS = 4300

_TEXT_OR_BRACKET = re.compile(
    r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?|[\[{]|[\]}]', re.DOTALL
)


class UnreadableAnswer(ValueError):
    pass


def _refuse_deep_text(text: str) -> None:
    depth = 0

    for found in _TEXT_OR_BRACKET.finditer(text):
        sign = found.group()

        if sign in ("[", "{"):
            depth += 1
        elif sign in ("]", "}"):
            depth -= 1

        if depth > MAX_ANSWER_DEPTH:
            raise UnreadableAnswer(
                f"it is nested deeper than {MAX_ANSWER_DEPTH} levels"
            )


def _whole_number(text: str) -> int:
    if len(text.lstrip("-")) <= MAX_NUMBER_DIGITS:
        try:
            return int(text)
        except ValueError:
            pass

    raise UnreadableAnswer(
        f"it holds a number with more than {MAX_NUMBER_DIGITS} digits"
    )


def read_answer_json(text: str) -> Any:
    _refuse_deep_text(text)
    return json.loads(text, parse_int=_whole_number)


__all__ = [
    "MAX_ANSWER_DEPTH",
    "MAX_NUMBER_DIGITS",
    "UnreadableAnswer",
    "read_answer_json",
]
