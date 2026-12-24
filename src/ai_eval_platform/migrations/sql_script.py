"""Split a migration file into executable statements.

Splitting on ``;`` is wrong in ways that only appear in production:

* a semicolon inside a string literal (``'a;b'``) would cut a statement in half;
* an escaped quote (``'it''s'``) would end the literal early;
* a dollar-quoted body (``DO $$ ... ; ... $$``) contains semicolons that are
  part of one statement;
* a commented-out ``-- DROP TABLE x;`` would become executable.

So this is a small scanner, not a ``str.split(";")``. It drops comments (which
carry no meaning the database needs) and keeps literals and dollar-quoted
bodies byte-for-byte.

It is a separate implementation from the test helper in
``tests/integration/postgres_support.py``: production code must not import from
the test suite, and that helper also has to strip comments from files it is
about to re-apply, which is a different job.
"""

from __future__ import annotations

_DOLLAR_TAG_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def split_statements(script: str) -> tuple[str, ...]:
    """Return the executable statements in ``script``, in order.

    Comments are removed. Empty statements (``;;`` or a trailing ``;``) are
    dropped. A statement without a terminating semicolon is kept -- PostgreSQL
    accepts it, and silently discarding the last statement of a file would be a
    migration that reports success while doing less than it says.
    """
    statements: list[str] = []
    buffer: list[str] = []
    index = 0
    length = len(script)

    while index < length:
        pair = script[index : index + 2]
        char = script[index]

        if pair == "--":
            newline = script.find("\n", index)
            index = length if newline == -1 else newline + 1
            buffer.append("\n")
            continue

        if pair == "/*":
            index = _skip_block_comment(script, index)
            buffer.append(" ")
            continue

        if char == "'":
            end = _end_of_quoted(script, index, "'")
            buffer.append(script[index:end])
            index = end
            continue

        if char == '"':
            end = _end_of_quoted(script, index, '"')
            buffer.append(script[index:end])
            index = end
            continue

        if char == "$":
            tag = _dollar_tag(script, index)

            if tag is not None:
                end = script.find(tag, index + len(tag))

                if end == -1:
                    # An unterminated body is left intact so the database
                    # reports the syntax error, instead of this scanner
                    # guessing where the statement ended.
                    buffer.append(script[index:])
                    index = length
                else:
                    end += len(tag)
                    buffer.append(script[index:end])
                    index = end

                continue

        if char == ";":
            _flush(statements, buffer)
            buffer = []
            index += 1
            continue

        buffer.append(char)
        index += 1

    _flush(statements, buffer)

    return tuple(statements)


def _flush(statements: list[str], buffer: list[str]) -> None:
    statement = "".join(buffer).strip()

    if statement:
        statements.append(statement)


def _skip_block_comment(script: str, index: int) -> int:
    """Skip a ``/* ... */`` comment, honouring PostgreSQL's nesting."""
    depth = 0
    length = len(script)

    while index < length:
        pair = script[index : index + 2]

        if pair == "/*":
            depth += 1
            index += 2
            continue

        if pair == "*/":
            depth -= 1
            index += 2

            if depth == 0:
                return index

            continue

        index += 1

    return length


def _end_of_quoted(script: str, index: int, quote: str) -> int:
    """Return the index just past a quoted literal that starts at ``index``.

    A doubled quote (``''`` or ``""``) is an escaped quote, not the end.
    """
    index += 1
    length = len(script)
    doubled = quote * 2

    while index < length:
        if script[index] == quote:
            if script[index : index + 2] == doubled:
                index += 2
                continue

            return index + 1

        index += 1

    return length


def _dollar_tag(script: str, index: int) -> str | None:
    """Return the opening dollar-quote tag at ``index`` (``$$``, ``$fn$``).

    ``$1`` is a positional parameter, not a tag: the character after the tag
    must be another ``$``.
    """
    cursor = index + 1

    while cursor < len(script) and script[cursor] in _DOLLAR_TAG_CHARS:
        cursor += 1

    if cursor < len(script) and script[cursor] == "$":
        return script[index : cursor + 1]

    return None


__all__ = ["split_statements"]
