from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
QUOTES = dict.fromkeys(map(ord, "\u2018\u2019\u02bc\u2032"), "'")
MARKUP = dict.fromkeys(map(ord, "*`"))


def normalize_answer(text: str) -> str:
    visible = "".join(
        character
        for character in unicodedata.normalize("NFKC", text)
        if unicodedata.category(character) != "Cf"
    )
    return " ".join(visible.translate(DASHES | QUOTES | MARKUP).split()).casefold()


@dataclass(frozen=True)
class TextCheck:
    value: str
    is_pattern: bool = False

    def found_in(self, normalized_answer: str) -> bool:
        if self.is_pattern:
            return bool(_compiled(self.value).search(normalized_answer))

        return normalize_answer(self.value) in normalized_answer


def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{pattern})(?!\w)", re.IGNORECASE)


def parse_text_check(entry: Any) -> TextCheck:
    if isinstance(entry, str) and normalize_answer(entry):
        return TextCheck(entry)

    if (
        isinstance(entry, Mapping)
        and set(entry) == {"pattern"}
        and isinstance(entry["pattern"], str)
    ):
        try:
            matches_nothing = _compiled(entry["pattern"]).search("")
        except re.error:
            raise ValueError("holds a pattern that is not valid.") from None

        if not matches_nothing:
            return TextCheck(entry["pattern"], is_pattern=True)

    raise ValueError(
        "entries must be a non-empty text or an object with one 'pattern' that "
        "does not match an empty text."
    )


__all__ = ["TextCheck", "normalize_answer", "parse_text_check"]
