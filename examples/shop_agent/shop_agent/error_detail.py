from __future__ import annotations

import re
from typing import Any

MAX_DETAIL_LENGTH = 300
MAX_RAW_LENGTH = 4000
KEY_FRAGMENT_LENGTH = 8
REMOVED = "[removed]"
VALUE = r"[^\s,;\"'<>(){}\[\]]"
IDENTITY = (
    r"(?:user|account|acct|org|organi[sz]ation|customer|project|team|workspace"
    r"|tenant|member)"
)
IDENTIFIED = (
    re.compile(rf"(?i)\b({IDENTITY}[ _-]?id\W{{1,4}}(?:is\W+)?)()({VALUE}+)"),
    re.compile(rf"(?i)\b({IDENTITY}s?\s*[:=#]?\s*)([\"'`])(.+?)(?=\2)"),
    re.compile(rf"(?i)\b({IDENTITY}s?\s*[:=#]?\s*)()(?=\S*\d)({VALUE}+)"),
    re.compile(rf"(?i)\b(bearer\s+|key(?: provided)?\s*[:=]\s*)()({VALUE}+)"),
)
ANYWHERE = re.compile(
    rf"""
    {VALUE}*\*{{2,}}{VALUE}*
    | \b[\w.+-]+@[\w-]+(?:\.[\w-]+)+
    | \bsk-{VALUE}{{4,}}
    | \b(?:sk|pk|rk|gsk|hf|xai|pat|ghp|key|token|secret|user|usr|org|acct|account
        |proj|project|team|cus|ws|workspace|req)[-_](?={VALUE}*\d){VALUE}+
    | \b[0-9a-f]{{8}}(?:-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}\b
    | (?<![A-Za-z0-9])(?=[A-Za-z]*\d)[A-Za-z0-9]{{16,}}
    | (?<![\w-])(?=[\w-]*\d)(?=[\w-]*[A-Z])(?=[\w-]*[a-z])[\w-]{{20,}}
    | [A-Za-z0-9+=]{{24,}}
    | \b\d{{8,}}\b
    """,
    re.VERBOSE,
)


def _without_key(text: str, key: str) -> str:
    size = min(KEY_FRAGMENT_LENGTH, len(key))
    fragments = {key[start : start + size] for start in range(len(key) - size + 1)}
    pattern = "|".join(re.escape(fragment) for fragment in sorted(fragments))
    hidden = {
        position
        for match in re.finditer(f"(?=({pattern}))", text, re.IGNORECASE)
        for position in range(match.start(1), match.end(1))
    }
    return "".join(
        character if position not in hidden else REMOVED
        for position, character in enumerate(text)
        if position not in hidden or position - 1 not in hidden
    )


def _clean(text: str, key: str) -> str:
    if len(text) > MAX_RAW_LENGTH:
        text = text[:MAX_RAW_LENGTH].rpartition(" ")[0]

    spaced = "".join(" " if c.isspace() else c for c in text)
    line = " ".join("".join(c for c in spaced if c.isprintable()).split())
    line = _without_key(line, key)

    for pattern in IDENTIFIED:
        line = pattern.sub(rf"\1\2{REMOVED}", line)

    return ANYWHERE.sub(REMOVED, line)


def error_detail(code: Any, message: Any, key: str) -> str | None:
    parts = []

    if isinstance(code, (str, int)) and not isinstance(code, bool) and str(code):
        parts.append(f"code={_clean(str(code), key)}")

    if isinstance(message, str) and message.strip():
        parts.append(f"message={_clean(message, key)}")

    return " ".join(parts)[:MAX_DETAIL_LENGTH] or None
